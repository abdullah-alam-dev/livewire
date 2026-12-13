"""Session engine: state machine + turn runner + event log with resume.

One :class:`Session` per conversation. It outlives any single WebSocket: a
socket attaches an *outbox* queue drained by its own writer task, so emitting
never awaits the network and cancelling a reply (barge-in) can never cut a
socket write in half. Every server event gets a sequence
number and is kept in a bounded log, so a client that reconnects with
``hello{session_id, last_seq}`` receives exactly the events it missed — even
ones produced while it was offline (generation keeps running).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from . import __version__
from .chunker import SentenceChunker
from .degrade import changed as ladder_changed
from .degrade import decide
from .latency import ServerTimeline, merge_turn_metrics, session_summary
from .protocol import (
    PROTOCOL_VERSION,
    AsrFinal,
    AsrPartial,
    BargeIn,
    Caps,
    ClientTimings,
    ListenCancel,
    ListenStart,
    Ping,
    PlaybackDone,
    TextInput,
    TtsStarted,
    event,
)
from .brain import BrainContext
from .providers import Conversation, ResilientBrain
from .state import State, StateMachine

log = logging.getLogger("livewire.session")

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class Turn:
    id: int
    modality: str  # "voice" | "typed"
    user_text: str
    started_at: str = field(default_factory=_now_iso)
    reply: str = ""
    sentences: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    interrupted: str | None = None  # None | "generation" | "playback"
    interrupt_trigger: str | None = None
    generating: bool = True
    timeline: ServerTimeline = field(default_factory=ServerTimeline)
    asr_ms: float | None = None
    client: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)

    def recompute(self) -> dict[str, Any]:
        self.metrics = merge_turn_metrics(
            self.timeline.metrics(),
            modality=self.modality,
            asr_ms=self.asr_ms,
            client_ttft_ms=self.client.get("send_to_first_token_ms"),
            tts_start_ms=self.client.get("send_to_tts_start_ms"),
            e2e_ms=self.client.get("e2e_ms"),
        )
        self.metrics["first_output"] = self.client.get("first_output")
        return self.metrics

    def record(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "modality": self.modality,
            "started_at": self.started_at,
            "user": self.user_text,
            "reply": self.reply,
            "sentences": list(self.sentences),
            "sources": list(self.sources),
            "interrupted": self.interrupted,
            "interrupt_trigger": self.interrupt_trigger,
            "complete": not self.generating,
            "metrics": self.metrics or self.recompute(),
        }


class Session:
    LOG_SIZE = 5000

    def __init__(self, brain: ResilientBrain, session_id: str | None = None) -> None:
        self.id = session_id or secrets.token_urlsafe(9)
        self.brain = brain
        self.convo = Conversation()
        self.sm = StateMachine()
        self.turns: list[Turn] = []
        self.seq = 0
        self.log: deque[dict[str, Any]] = deque(maxlen=self.LOG_SIZE)
        self.outbox: asyncio.Queue[dict[str, Any]] | None = None
        self.task: asyncio.Task[None] | None = None
        self.caps: dict[str, Any] = {"mic": "unknown", "asr": "unsupported", "tts": "unsupported"}
        self.ladder = decide(self.caps, brain.status())
        self.degradations: list[dict[str, Any]] = []
        self.last_seen = time.monotonic()
        self.created_at = _now_iso()

    @property
    def state(self) -> State:
        return self.sm.state

    @property
    def transitions(self) -> list[tuple[str, str]]:
        return [(a.value, b.value) for a, b in self.sm.history]

    # -- transport -------------------------------------------------------------
    def attach(self, last_seq: int = 0, resumed: bool = False) -> asyncio.Queue[dict[str, Any]]:
        """Attach a new socket. Its outbox starts with the handshake, then every missed event.

        Runs without awaiting, so no event can slip between the replay and live delivery.
        """
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        missed, complete = self.missed_since(last_seq) if resumed else ([], True)
        hello = event("session", resumed=resumed, replay=len(missed), gap=not complete,
                      protocol=PROTOCOL_VERSION, version=__version__, **self.snapshot())
        q.put_nowait(hello)  # handshake carries no seq: it is not part of the replayable log
        for ev in missed:
            q.put_nowait(ev)
        self.outbox = q
        self.last_seen = time.monotonic()
        return q

    def detach(self, q: asyncio.Queue[dict[str, Any]] | None = None) -> None:
        if q is None or self.outbox is q:
            self.outbox = None
            self.last_seen = time.monotonic()

    @property
    def attached(self) -> bool:
        return self.outbox is not None

    async def emit(self, type_: str, **payload: Any) -> dict[str, Any]:
        ev = event(type_, **payload)
        self.seq += 1
        ev["seq"] = self.seq
        self.log.append(ev)
        if self.outbox is not None:
            self.outbox.put_nowait(ev)
        return ev

    def missed_since(self, last_seq: int) -> tuple[list[dict[str, Any]], bool]:
        """Events with seq > last_seq, and whether the log still covers that range."""
        if last_seq >= self.seq:
            return [], True
        oldest = self.log[0]["seq"] if self.log else self.seq + 1
        complete = last_seq + 1 >= oldest
        return [e for e in self.log if e["seq"] > last_seq], complete

    def snapshot(self) -> dict[str, Any]:
        return {
            "session_id": self.id,
            "state": self.state.value,
            "turns": [t.record() for t in self.turns],
            "ladder": self.ladder,
            "brain": self.brain.status(),
            "summary": self.summary(),
            "seq": self.seq,
        }

    # -- state machine -------------------------------------------------------
    async def set_state(self, target: State, reason: str = "") -> None:
        if target == self.state:
            return
        prev, _ = self.sm.to(target)  # raises InvalidTransition on an illegal move
        await self.emit("state", state=target.value, prev=prev.value, reason=reason)

    @property
    def current(self) -> Turn | None:
        return self.turns[-1] if self.turns else None

    def summary(self) -> dict[str, Any]:
        return session_summary(t.metrics or t.recompute() for t in self.turns)

    # -- message dispatch ------------------------------------------------------
    async def handle(self, msg: Any) -> None:
        self.last_seen = time.monotonic()
        if isinstance(msg, (TextInput, AsrFinal)):
            await self.user_input(msg)
        elif isinstance(msg, AsrPartial):
            await self.partial(msg.text)
        elif isinstance(msg, ListenStart):
            if self.state in (State.THINKING, State.SPEAKING):
                await self.barge_in("button")
            elif self.state in (State.IDLE, State.INTERRUPTED):
                await self.set_state(State.LISTENING, "listen_start")
        elif isinstance(msg, ListenCancel):
            if self.state in (State.LISTENING, State.INTERRUPTED):
                await self.set_state(State.IDLE, "listen_cancel")
        elif isinstance(msg, BargeIn):
            await self.barge_in(msg.trigger)
        elif isinstance(msg, TtsStarted):
            turn = self._turn(msg.turn_id)
            if turn is not None:
                await self.emit("tts_start", turn_id=turn.id)
        elif isinstance(msg, PlaybackDone):
            turn = self._turn(msg.turn_id)
            if turn is self.current and turn is not None and not turn.generating \
                    and self.state == State.SPEAKING:
                await self.set_state(State.IDLE, "playback_done")
        elif isinstance(msg, ClientTimings):
            await self.client_timings(msg)
        elif isinstance(msg, Caps):
            await self.update_caps(msg)
        elif isinstance(msg, Ping):
            await self.emit("pong", t=msg.t)

    def _turn(self, turn_id: int) -> Turn | None:
        if 1 <= turn_id <= len(self.turns):
            return self.turns[turn_id - 1]
        return None

    async def partial(self, text: str) -> None:
        if self.state in (State.IDLE, State.INTERRUPTED):
            await self.set_state(State.LISTENING, "speech")
        if self.state == State.LISTENING:
            await self.emit("partial_transcript", text=text)

    async def user_input(self, msg: TextInput | AsrFinal) -> None:
        text = msg.text.strip()
        voice = isinstance(msg, AsrFinal)
        if not text:
            await self.emit("error", code="empty_input", message="Nothing to answer: the input was empty.")
            if self.state == State.LISTENING:
                await self.set_state(State.IDLE, "empty_input")
            return
        if self.state in (State.THINKING, State.SPEAKING):
            await self.barge_in("voice" if voice else "typed")
        turn = Turn(id=len(self.turns) + 1, modality="voice" if voice else "typed", user_text=text)
        turn.timeline.mark_received()
        if voice:
            turn.asr_ms = msg.asr_ms
        self.turns.append(turn)
        await self.emit("final_transcript", turn_id=turn.id, text=text, modality=turn.modality)
        await self.set_state(State.THINKING, "final_transcript" if voice else "text_input")
        self.task = asyncio.create_task(self._run_turn(turn), name=f"turn-{self.id}-{turn.id}")

    async def _on_brain_degrade(self, info: dict[str, Any]) -> None:
        await self._apply_ladder(extra=info)

    async def _run_turn(self, turn: Turn) -> None:
        chunker = SentenceChunker()
        tl = turn.timeline
        try:
            async for source, tok in self.brain.stream(turn.user_text, self.convo, self._on_brain_degrade):
                tl.mark_token()
                turn.reply += tok
                if source not in turn.sources:
                    turn.sources.append(source)
                if self.state == State.THINKING:
                    await self.set_state(State.SPEAKING, "first_token")
                await self.emit("token", turn_id=turn.id, i=tl.tokens - 1, text=tok, source=source)
                for sentence in chunker.feed(tok):
                    await self._sentence(turn, sentence)
            rest = chunker.flush()
            if rest:
                await self._sentence(turn, rest)
        except asyncio.CancelledError:
            raise  # barge-in owns the bookkeeping
        except Exception as exc:  # last-resort guard: never leave the session stuck
            log.exception("turn %s failed", turn.id)
            turn.generating = False
            await self.emit("error", code="turn_failed", turn_id=turn.id, message=str(exc)[:200])
            if self.state in (State.THINKING, State.SPEAKING):
                await self.set_state(State.INTERRUPTED, "error")
                await self.set_state(State.IDLE, "error")
            return
        turn.generating = False
        self.convo.add(turn.user_text, turn.reply)
        await self.emit(
            "turn_end", turn_id=turn.id, reply=turn.reply, sources=turn.sources,
            interrupted=False, server=tl.metrics(),
        )
        await self._emit_metrics(turn)
        if self.state == State.THINKING:  # nothing was produced
            await self.set_state(State.IDLE, "empty_reply")
        elif self.state == State.SPEAKING and self.ladder["output"] != "speech":
            await self.set_state(State.IDLE, "text_only")  # no playback to wait for

    async def _sentence(self, turn: Turn, text: str) -> None:
        turn.timeline.mark_sentence()
        turn.sentences.append(text)
        await self.emit("sentence", turn_id=turn.id, index=len(turn.sentences) - 1, text=text)

    async def barge_in(self, trigger: str) -> None:
        turn = self.current
        if turn is None or self.state not in (State.THINKING, State.SPEAKING):
            return
        was_generating = turn.generating
        if self.task is not None and not self.task.done():
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
        turn.interrupted = "generation" if was_generating else "playback"
        turn.interrupt_trigger = trigger
        await self.set_state(State.INTERRUPTED, f"barge_in:{trigger}")
        if was_generating:
            turn.generating = False
            self.convo.add(turn.user_text, turn.reply)
            await self.emit(
                "turn_end", turn_id=turn.id, reply=turn.reply, sources=turn.sources,
                interrupted=True, server=turn.timeline.metrics(),
            )
            await self._emit_metrics(turn)
        if trigger in ("voice", "button"):
            await self.set_state(State.LISTENING, "barge_in")

    async def client_timings(self, msg: ClientTimings) -> None:
        turn = self._turn(msg.turn_id)
        if turn is None or turn.client.get("_restored"):
            return
        for k, v in msg.model_dump(exclude={"type", "turn_id"}).items():
            if v is not None:
                turn.client[k] = v
        await self._emit_metrics(turn)

    async def _emit_metrics(self, turn: Turn) -> None:
        await self.emit("metrics", turn_id=turn.id, turn=turn.recompute(), summary=self.summary())

    async def update_caps(self, msg: Caps) -> None:
        self.caps = msg.model_dump(exclude={"type"})
        await self._apply_ladder()

    async def _apply_ladder(self, extra: dict[str, Any] | None = None) -> None:
        new = decide(self.caps, self.brain.status())
        diff = ladder_changed(self.ladder, new)
        self.ladder = new
        if diff or extra:
            record = {"at": _now_iso(), "changed": diff, "ladder": new, **({"event": extra} if extra else {})}
            self.degradations.append(record)
            await self.emit("degradation", changed=diff, ladder=new, event=extra)
        # speech output disappeared while we wait for playback: don't hang in SPEAKING
        cur = self.current
        if new["output"] != "speech" and self.state == State.SPEAKING and cur and not cur.generating:
            await self.set_state(State.IDLE, "text_only")

    async def close(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task

    def export(self) -> dict[str, Any]:
        return {
            "livewire_version": __version__,
            "protocol": PROTOCOL_VERSION,
            "session_id": self.id,
            "created_at": self.created_at,
            "exported_at": _now_iso(),
            "brain": self.brain.status(),
            "ladder": self.ladder,
            "degradations": self.degradations,
            "turns": [t.record() for t in self.turns],
            "summary": self.summary(),
            "context": {
                "last_topic": self.convo.brain_ctx.last_topic,
                "last_reply": self.convo.brain_ctx.last_reply,
                "turn": self.convo.brain_ctx.turn,
            },
        }

    @classmethod
    def from_export(cls, brain: ResilientBrain, data: dict[str, Any]) -> "Session":
        """Rebuild a finished conversation from :meth:`export` output (used by the browser build
        to survive a page reload). Measured timings are restored as recorded, never recomputed."""
        s = cls(brain, session_id=data["session_id"])
        s.created_at = data.get("created_at", s.created_at)
        s.degradations = list(data.get("degradations", []))
        for rec in data.get("turns", []):
            t = Turn(id=rec["id"], modality=rec["modality"], user_text=rec["user"],
                     started_at=rec["started_at"], reply=rec["reply"], sentences=list(rec["sentences"]),
                     sources=list(rec["sources"]), interrupted=rec["interrupted"],
                     interrupt_trigger=rec.get("interrupt_trigger"), generating=False,
                     metrics=dict(rec["metrics"]))
            t.client = {"_restored": True}
            s.turns.append(t)
            s.convo.add(t.user_text, t.reply)
        ctx = data.get("context") or {}
        s.convo.brain_ctx = BrainContext(ctx.get("last_topic"), ctx.get("last_reply"), int(ctx.get("turn", 0)))
        return s


class SessionManager:
    def __init__(self, brain_factory: Callable[[], ResilientBrain], ttl_s: float = 900.0) -> None:
        self.brain_factory = brain_factory
        self.ttl_s = ttl_s
        self.sessions: dict[str, Session] = {}

    def create(self) -> Session:
        s = Session(self.brain_factory())
        self.sessions[s.id] = s
        return s

    def get(self, sid: str | None) -> Session | None:
        return self.sessions.get(sid) if sid else None

    async def sweep(self) -> int:
        """Drop sessions that have had no socket for longer than the TTL."""
        now = time.monotonic()
        dead = [s for s in self.sessions.values() if not s.attached and now - s.last_seen > self.ttl_s]
        for s in dead:
            await s.close()
            self.sessions.pop(s.id, None)
        return len(dead)
