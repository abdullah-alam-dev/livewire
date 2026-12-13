import asyncio

import pytest

from livewire.brain import BrainContext, LocalBrain
from livewire.protocol import parse_client_message as P
from livewire.session import Session
from livewire.state import State
from tests.conftest import drain, local_brain

pytestmark = pytest.mark.anyio
VOICE = {"type": "caps", "mic": "granted", "asr": "available", "tts": "available"}
TEXT_ONLY = {"type": "caps", "mic": "unknown", "asr": "unsupported", "tts": "unsupported"}


async def new_session(pace=0.0, caps=VOICE):
    s = Session(local_brain(pace))
    q = s.attach()
    await s.handle(P(caps))
    drain(q)
    return s, q


async def finish(s):
    if s.task:
        await s.task


def types(evs):
    return [e["type"] if e["type"] != "state" else f"state:{e['state']}" for e in evs]


async def test_voice_turn_event_order():
    s, q = await new_session()
    await s.handle(P({"type": "asr_partial", "text": "what is"}))
    await s.handle(P({"type": "asr_final", "text": "what is dns", "asr_ms": 210}))
    await finish(s)
    t = types(drain(q))
    assert t[:5] == ["state:listening", "partial_transcript", "final_transcript", "state:thinking", "state:speaking"]
    assert t[5] == "token" and t[-2:] == ["turn_end", "metrics"]
    assert t.index("sentence") < t.index("turn_end")           # speech can start before the reply is done
    assert s.state is State.SPEAKING                            # waits for playback_done
    await s.handle(P({"type": "playback_done", "turn_id": 1}))
    assert s.state is State.IDLE


async def test_tokens_sentences_and_reply_agree():
    s, q = await new_session()
    await s.handle(P({"type": "text_input", "text": "explain barge in"}))
    await finish(s)
    evs = drain(q)
    toks = "".join(e["text"] for e in evs if e["type"] == "token")
    sents = [e["text"] for e in evs if e["type"] == "sentence"]
    end = next(e for e in evs if e["type"] == "turn_end")
    assert toks == end["reply"] == s.turns[0].reply
    assert " ".join(sents) == " ".join(toks.split()) and len(sents) >= 2
    assert [e["seq"] for e in evs] == list(range(evs[0]["seq"], evs[0]["seq"] + len(evs)))


async def test_barge_in_mid_generation_stops_tokens_and_listens():
    s, q = await new_session(pace=15)
    await s.handle(P({"type": "text_input", "text": "what is latency"}))
    await asyncio.sleep(0.08)
    await s.handle(P({"type": "barge_in", "trigger": "voice", "turn_id": 1}))
    evs = drain(q)
    await asyncio.sleep(0.1)
    assert drain(q) == []                                      # nothing leaks after cancellation
    t = types(evs)
    end = t.index("turn_end")
    assert "state:interrupted" in t[:end] and t[-1] == "state:listening"
    assert "token" not in t[end:]
    turn_end = evs[end]
    full = LocalBrain().reply("what is latency", BrainContext()).text
    assert turn_end["interrupted"] is True and 0 < len(turn_end["reply"]) < len(full)
    assert s.state is State.LISTENING and s.turns[0].interrupted == "generation"


async def test_barge_in_during_playback():
    s, q = await new_session()
    await s.handle(P({"type": "text_input", "text": "hi"}))
    await finish(s)
    drain(q)
    await s.handle(P({"type": "listen_start"}))                # pressing talk while it speaks
    assert types(drain(q)) == ["state:interrupted", "state:listening"]
    assert s.turns[0].interrupted == "playback" and s.turns[0].interrupt_trigger == "button"


async def test_typed_input_while_speaking_starts_new_turn():
    s, q = await new_session(pace=10)
    await s.handle(P({"type": "text_input", "text": "what is dns"}))
    await asyncio.sleep(0.05)
    await s.handle(P({"type": "text_input", "text": "what is git"}))
    await finish(s)
    t = types(drain(q))
    assert t.count("turn_end") == 2 and "state:interrupted" in t
    assert s.turns[0].interrupted == "generation" and s.turns[1].interrupted is None
    assert s.turns[1].reply.startswith("Git is")


async def test_text_only_client_returns_to_idle_without_playback():
    s, q = await new_session(caps=TEXT_ONLY)
    await s.handle(P({"type": "text_input", "text": "hello"}))
    await finish(s)
    assert types(drain(q))[-1] == "state:idle" and s.state is State.IDLE


async def test_tts_failure_while_waiting_for_playback_unblocks():
    s, q = await new_session()
    await s.handle(P({"type": "text_input", "text": "hello"}))
    await finish(s)
    drain(q)
    assert s.state is State.SPEAKING
    await s.handle(P({**VOICE, "tts": "error", "detail": "synthesis-failed"}))
    t = types(drain(q))
    assert t == ["degradation", "state:idle"] and s.ladder["output"] == "text"


async def test_client_timings_merge_into_metrics():
    s, q = await new_session()
    await s.handle(P({"type": "asr_final", "text": "what is p95", "asr_ms": 250.0}))
    await finish(s)
    drain(q)
    await s.handle(P({"type": "client_timings", "turn_id": 1, "send_to_first_token_ms": 3.0}))
    await s.handle(P({"type": "client_timings", "turn_id": 1, "send_to_tts_start_ms": 40.0,
                      "e2e_ms": 290.0, "first_output": "audio"}))
    m = drain(q)[-1]
    assert m["type"] == "metrics"
    t = m["turn"]
    assert (t["asr_ms"], t["client_ttft_ms"], t["tts_start_ms"], t["e2e_ms"]) == (250.0, 3.0, 40.0, 290.0)
    assert t["within_budget"] is True and m["summary"]["budget"]["passed"] == 1


async def test_empty_input_is_an_error_not_a_turn():
    s, q = await new_session()
    await s.handle(P({"type": "text_input", "text": "   "}))
    assert types(drain(q)) == ["error"] and s.turns == []


async def test_resume_replays_exactly_the_missed_events():
    s, q = await new_session()
    await s.handle(P({"type": "text_input", "text": "what is dns"}))
    await finish(s)
    seen = drain(q)
    cut = seen[4]["seq"]
    s.detach(q)
    await s.handle(P({"type": "playback_done", "turn_id": 1}))          # happens while offline
    q2 = s.attach(last_seq=cut, resumed=True)
    got = drain(q2)
    assert got[0]["type"] == "session" and got[0]["resumed"] and not got[0]["gap"]
    assert [e["seq"] for e in got[1:]] == list(range(cut + 1, s.seq + 1))
    assert got[-1]["state"] == "idle"


async def test_resume_reports_gap_when_log_overflowed():
    s = Session(local_brain())
    s.log = type(s.log)(maxlen=5)
    for i in range(10):
        await s.emit("pong", t=i)
    hello = s.attach(last_seq=1, resumed=True).get_nowait()
    assert hello["gap"] is True and len(hello["turns"]) == 0
