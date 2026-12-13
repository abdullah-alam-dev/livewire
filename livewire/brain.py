"""Deterministic local brain.

Intent detection + keyword-scored knowledge base + small talk + follow-up
context. Pure function of ``(text, BrainContext)``: the same input with the
same context always produces the same reply. No randomness, no clock reads.

Replies are streamed token by token through the same async interface the
optional LLM providers implement (see :mod:`livewire.providers`).
"""

from __future__ import annotations

import asyncio
import re
import zlib
from dataclasses import dataclass, replace
from typing import AsyncIterator

from .knowledge import TOPIC_BY_ID, TOPICS, Topic

_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
_TOKEN = re.compile(r"\s*\S+")

def normalize(text: str) -> str:
    text = text.lower().replace("’", "'")
    return " ".join(_WORD.findall(text))


def tokens_of(reply: str) -> list[str]:
    """Split a reply into streamable tokens; joining them restores the text exactly."""
    return _TOKEN.findall(reply)


@dataclass(frozen=True)
class BrainContext:
    """Conversation state the brain depends on. Immutable: each turn returns a new one."""

    last_topic: str | None = None
    last_reply: str | None = None
    turn: int = 0


@dataclass(frozen=True)
class BrainReply:
    text: str
    intent: str
    topic: str | None
    context: BrainContext


# ---------------------------------------------------------------------------
# Intent patterns (matched on normalised text, whole-word)
# ---------------------------------------------------------------------------
def _rx(*alts: str) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(alts) + r")\b")


GREETING = _rx("hi", "hello", "hey", "hiya", "howdy", "good morning", "good afternoon", "good evening", "yo")
FAREWELL = _rx("bye", "goodbye", "good bye", "see you", "see ya", "good night", "farewell", "later")
THANKS = _rx("thanks", "thank you", "thank u", "cheers", "appreciate it", "ty")
HOW_ARE_YOU = _rx("how are you", "how are you doing", "how's it going", "how is it going", "how do you do")
IDENTITY = _rx("who are you", "what are you", "your name", "what is your name", "are you human", "are you real")
HELP = _rx("help", "what can you do", "what do you know", "topics", "what can i ask", "capabilities")
FOLLOW_UP = _rx(
    "tell me more", "more", "go on", "continue", "elaborate", "why", "how so", "and then",
    "what else", "keep going", "expand", "details", "more detail", "more details", "example",
)
REPEAT = _rx("repeat", "say that again", "say again", "pardon", "come again", "what did you say")
STOP = _rx("stop", "cancel", "never mind", "nevermind", "shut up", "be quiet", "quiet")
CLOCK = _rx("what time", "time is it", "what day", "today's date", "what date", "the date", "weather")
PRONOUN_FOLLOW = _rx("it", "that", "this", "they", "them", "those")


def _short(norm: str, n: int = 6) -> bool:
    return len(norm.split()) <= n


def score_topic(norm: str, topic: Topic) -> int:
    """Phrase hits score 2 + words-in-phrase; single keyword hits score 2; title words 1."""
    padded = f" {norm} "
    score = 0
    for kw in topic.keywords:
        k = normalize(kw)
        if not k:
            continue
        if f" {k} " in padded:
            words = len(k.split())
            score += 2 + (words if words > 1 else 0)
    return score


def best_topic(norm: str) -> Topic | None:
    best: Topic | None = None
    best_score = 0
    for topic in TOPICS:  # deterministic order breaks ties
        s = score_topic(norm, topic)
        if s > best_score:
            best, best_score = topic, s
    return best


def _suggest(norm: str, k: int = 3) -> list[str]:
    """Deterministic topic suggestions (crc32, not Python's salted hash)."""
    start = zlib.crc32(norm.encode()) % len(TOPICS)
    return [TOPICS[(start + i * 7) % len(TOPICS)].title for i in range(k)]


class LocalBrain:
    name = "local"

    def __init__(self, pace_ms: float = 0.0) -> None:
        #: optional delay per token, to emulate a remote model's streaming rate.
        #: 0 by default: the local brain streams as fast as the event loop allows.
        self.pace_ms = max(0.0, float(pace_ms))

    # -- pure reply logic ---------------------------------------------------
    def reply(self, text: str, ctx: BrainContext) -> BrainReply:
        norm = normalize(text)
        nxt = replace(ctx, turn=ctx.turn + 1)

        def done(reply: str, intent: str, topic: str | None, keep_topic: bool = False) -> BrainReply:
            new_topic = ctx.last_topic if keep_topic else topic
            return BrainReply(reply, intent, topic, replace(nxt, last_topic=new_topic, last_reply=reply))

        if not norm:
            return done("I didn't catch anything there. Could you say that again?", "empty", None, True)

        topic = best_topic(norm)

        if REPEAT.search(norm) and _short(norm) and ctx.last_reply:
            return BrainReply(ctx.last_reply, "repeat", ctx.last_topic, nxt)
        if STOP.search(norm) and _short(norm, 4) and topic is None:
            return done("Okay, stopping. I'm listening whenever you're ready.", "stop", None, True)
        if CLOCK.search(norm) and topic is None:
            return done(
                "I can't check the clock, the date or the weather. This local brain is fully offline and "
                "deterministic, so it never reads live data.",
                "clock", None, True,
            )
        if HOW_ARE_YOU.search(norm) and topic is None:
            return done(
                "I'm running smoothly, thanks for asking. Every stage of this reply is being timed, so "
                "check the waterfall to see exactly how smoothly.",
                "how_are_you", None, True,
            )
        if IDENTITY.search(norm) and topic is None:
            return done(
                "I'm LIVEWIRE's local brain, a deterministic responder with "
                f"{len(TOPICS)} built-in topics. I'm not a large language model, so I'll tell you honestly "
                "when something is outside what I know.",
                "identity", None, True,
            )
        if HELP.search(norm) and topic is None:
            sample = ", ".join(t.title for t in TOPICS[:4])
            return done(
                f"I know {len(TOPICS)} topics, from how this app works to science and computing. "
                f"Try asking about {sample}, or about black holes, DNS or compound interest. "
                "After any answer, say tell me more.",
                "help", None, True,
            )
        if FOLLOW_UP.search(norm) and (topic is None or (ctx.last_topic and topic.id == ctx.last_topic)):
            if ctx.last_topic:
                t = TOPIC_BY_ID[ctx.last_topic]
                return done(t.more, "follow_up", t.id)
            if _short(norm, 4):
                return done(
                    "There's nothing to expand on yet. Ask me about a topic first, then say tell me more.",
                    "follow_up_empty", None,
                )
        if topic is not None:
            return done(topic.answer, "knowledge", topic.id)
        if ctx.last_topic and PRONOUN_FOLLOW.search(norm) and _short(norm, 8):
            t = TOPIC_BY_ID[ctx.last_topic]
            return done(t.more, "follow_up", t.id)
        if GREETING.search(norm) and _short(norm):
            return done(
                "Hi, I'm LIVEWIRE. Ask me anything about voice AI, latency, science or computing, and "
                "watch the waterfall measure every millisecond of my reply.",
                "greeting", None, True,
            )
        if THANKS.search(norm) and _short(norm):
            return done("You're welcome. What else would you like to know?", "thanks", None, True)
        if FAREWELL.search(norm) and _short(norm):
            return done("Goodbye. Your session and its timings stay available in the replay panel.",
                        "farewell", None, True)

        ideas = _suggest(norm)
        return done(
            "I don't know about that, and I'd rather say so than guess. "
            f"I'm the offline local brain with {len(TOPICS)} topics. "
            f"You could ask about {ideas[0]}, {ideas[1]} or {ideas[2]}.",
            "unknown", None,
        )

    # -- streaming interface -------------------------------------------------
    async def stream_reply(self, text: str, ctx: BrainContext) -> tuple[BrainReply, AsyncIterator[str]]:
        r = self.reply(text, ctx)
        return r, self._emit(r.text)

    async def _emit(self, reply: str) -> AsyncIterator[str]:
        for tok in tokens_of(reply):
            if self.pace_ms:
                await asyncio.sleep(self.pace_ms / 1000.0)
            else:
                await asyncio.sleep(0)  # yield so barge-in can cancel between tokens
            yield tok
