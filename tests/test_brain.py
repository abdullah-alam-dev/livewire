import pytest

from livewire.brain import BrainContext, LocalBrain, best_topic, normalize, tokens_of
from livewire.knowledge import TOPICS

brain = LocalBrain()


def converse(*lines):
    ctx, out = BrainContext(), []
    for line in lines:
        r = brain.reply(line, ctx)
        ctx = r.context
        out.append(r)
    return out


def test_knowledge_base_size_and_quality():
    assert len(TOPICS) >= 40
    for t in TOPICS:
        assert t.answer.endswith((".", "!", "?")) and t.more.endswith((".", "!", "?"))
        assert t.answer != t.more and len(t.keywords) >= 1


def test_every_topic_is_reachable_by_its_first_keyword():
    misses = [t.id for t in TOPICS if best_topic(normalize(f"what is {t.keywords[0]}")).id != t.id]
    assert misses == []


def test_same_input_same_state_same_reply():
    a = [r.text for r in converse("hello", "what is dns", "tell me more", "who knows quantum foam")]
    b = [r.text for r in converse("hello", "what is dns", "tell me more", "who knows quantum foam")]
    assert a == b


def test_follow_up_uses_last_topic():
    r = converse("why is the sky blue", "tell me more", "how does it work")
    assert [x.intent for x in r] == ["knowledge", "follow_up", "follow_up"]
    assert r[1].text.startswith("The effect is called Rayleigh scattering")


def test_follow_up_without_context_is_honest():
    (r,) = converse("tell me more")
    assert r.intent == "follow_up_empty" and "nothing to expand" in r.text


def test_unknown_is_honest_and_does_not_invent():
    (r,) = converse("what is the capital of atlantis")
    assert r.intent == "unknown" and r.text.startswith("I don't know")
    assert r.context.last_topic is None


def test_small_talk_keeps_topic_context():
    r = converse("what is a black hole", "thanks", "tell me more")
    assert [x.intent for x in r] == ["knowledge", "thanks", "follow_up"]
    assert r[2].topic == "black_hole"


def test_repeat_and_clock_and_identity():
    r = converse("what is tcp", "say that again", "what time is it", "who are you", "stop", "stop, what is git")
    assert r[1].text == r[0].text
    assert r[2].intent == "clock" and r[3].intent == "identity"
    assert r[4].intent == "stop" and r[5].topic == "git"      # a question after "stop" is still answered


def test_tokens_roundtrip_exactly():
    text = "Hi, there.  Two  spaces kept? Yes!"
    assert "".join(tokens_of(text)) == text


@pytest.mark.anyio
async def test_stream_reply_matches_reply_text():
    reply, it = await brain.stream_reply("what is latency", BrainContext())
    assert "".join([t async for t in it]) == reply.text
