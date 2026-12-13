"""Reply providers behind one async streaming interface, plus automatic fallback.

``Provider.stream(text, convo)`` is an async iterator of text tokens. The local
brain, any OpenAI-compatible endpoint and Gemini all implement it. The
:class:`ResilientBrain` wraps an optional remote provider: if it errors, or
misses its first-token / inter-token deadline, the local brain answers instead
and a ``degradation`` notice is raised. A failed provider is benched for a
cool-down period so later turns go straight to the local brain, then retried.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable, Mapping, Protocol

if TYPE_CHECKING:  # httpx is only needed by the remote providers, imported when one is used
    import httpx

from .brain import BrainContext, LocalBrain

log = logging.getLogger("livewire.providers")

SYSTEM_PROMPT = (
    "You are LIVEWIRE, a real-time voice assistant. Your words are spoken aloud: answer in one to "
    "three short sentences of plain speech, with no markdown, lists or emoji."
)


@dataclass
class Conversation:
    """Per-session conversational state shared by all providers."""

    brain_ctx: BrainContext = field(default_factory=BrainContext)
    history: list[dict[str, str]] = field(default_factory=list)  # {"role", "content"}
    max_history: int = 12

    def add(self, user: str, assistant: str) -> None:
        self.history += [{"role": "user", "content": user}, {"role": "assistant", "content": assistant}]
        del self.history[: -self.max_history]


class Provider(Protocol):
    name: str

    def stream(self, text: str, convo: Conversation) -> AsyncIterator[str]: ...


class ProviderError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Local brain adapter
# ---------------------------------------------------------------------------
class LocalProvider:
    name = "local"

    def __init__(self, brain: LocalBrain | None = None) -> None:
        self.brain = brain or LocalBrain()

    async def stream(self, text: str, convo: Conversation) -> AsyncIterator[str]:
        r = self.brain.reply(text, convo.brain_ctx)
        convo.brain_ctx = r.context  # committed up-front: deterministic given input + state
        async for tok in self.brain._emit(r.text):
            yield tok


# ---------------------------------------------------------------------------
# Remote providers (optional — never required)
# ---------------------------------------------------------------------------
def _new_client() -> httpx.AsyncClient:
    import httpx

    return httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0))


async def _sse_data(resp: httpx.Response) -> AsyncIterator[str]:
    """Yield the payload of each ``data:`` line of a server-sent-events stream."""
    async for line in resp.aiter_lines():
        if line.startswith("data:"):
            yield line[5:].strip()


class OpenAICompatProvider:
    """Any ``/chat/completions`` endpoint that supports ``stream: true`` (OpenAI, Ollama, vLLM, ...)."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        client: httpx.AsyncClient | None = None,
        name: str = "openai",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.client = client
        self.name = name

    async def stream(self, text: str, convo: Conversation) -> AsyncIterator[str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body = {
            "model": self.model,
            "stream": True,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *convo.history,
                         {"role": "user", "content": text}],
        }
        client = self.client or _new_client()
        try:
            async with client.stream("POST", f"{self.base_url}/chat/completions", json=body,
                                     headers=headers) as resp:
                if resp.status_code != 200:
                    raise ProviderError(f"{self.name} HTTP {resp.status_code}")
                finished = False
                async for data in _sse_data(resp):
                    if data == "[DONE]":
                        return
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError as exc:
                        raise ProviderError(f"{self.name} sent malformed JSON") from exc
                    for choice in chunk.get("choices") or []:
                        piece = (choice.get("delta") or {}).get("content")
                        if piece:
                            yield piece
                        finished = finished or bool(choice.get("finish_reason"))
                if not finished:  # connection closed without [DONE] or a finish_reason: truncated
                    raise ProviderError(f"{self.name} stream ended before completion")
        finally:
            if self.client is None:
                await client.aclose()


class GeminiProvider:
    """Google Gemini ``streamGenerateContent`` over SSE."""

    name = "gemini"
    BASE = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(self, api_key: str, model: str = "gemini-2.0-flash",
                 client: httpx.AsyncClient | None = None, base_url: str | None = None) -> None:
        self.api_key = api_key
        self.model = model
        self.client = client
        self.base_url = (base_url or self.BASE).rstrip("/")

    async def stream(self, text: str, convo: Conversation) -> AsyncIterator[str]:
        contents = [
            {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
            for m in convo.history
        ]
        contents.append({"role": "user", "parts": [{"text": text}]})
        body = {"contents": contents, "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]}}
        url = f"{self.base_url}/models/{self.model}:streamGenerateContent?alt=sse"
        client = self.client or _new_client()
        try:
            async with client.stream("POST", url, json=body,
                                     headers={"x-goog-api-key": self.api_key}) as resp:
                if resp.status_code != 200:
                    raise ProviderError(f"gemini HTTP {resp.status_code}")
                finished = False
                async for data in _sse_data(resp):
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError as exc:
                        raise ProviderError("gemini sent malformed JSON") from exc
                    for cand in chunk.get("candidates") or []:
                        for part in (cand.get("content") or {}).get("parts") or []:
                            if part.get("text"):
                                yield part["text"]
                        finished = finished or bool(cand.get("finishReason"))
                if not finished:
                    raise ProviderError("gemini stream ended before completion")
        finally:
            if self.client is None:
                await client.aclose()


# ---------------------------------------------------------------------------
# Fallback wrapper
# ---------------------------------------------------------------------------
DegradeHook = Callable[[dict[str, Any]], Awaitable[None]]


class ResilientBrain:
    """Primary provider with deadlines, automatic local fallback and a cool-down breaker."""

    def __init__(
        self,
        primary: Provider | None,
        local: LocalProvider | None = None,
        *,
        first_token_timeout: float = 4.0,
        idle_timeout: float = 8.0,
        cooldown_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        config_note: str = "",
    ) -> None:
        self.primary = primary
        self.local = local or LocalProvider()
        self.first_token_timeout = first_token_timeout
        self.idle_timeout = idle_timeout
        self.cooldown_s = cooldown_s
        self.clock = clock
        self.down_until = 0.0
        self.degraded = False
        self.last_error: str | None = None
        self.config_note = config_note

    @property
    def active(self) -> str:
        if self.primary is None or self.clock() < self.down_until:
            return self.local.name
        return self.primary.name

    def status(self) -> dict[str, Any]:
        return {
            "configured": self.primary.name if self.primary else None,
            "active": self.active,
            "degraded": self.degraded,
            "reason": self.last_error or self.config_note or None,
        }

    async def stream(self, text: str, convo: Conversation,
                     on_degrade: DegradeHook | None = None) -> AsyncIterator[tuple[str, str]]:
        """Yield ``(source, token)`` pairs; ``source`` is the provider that produced the token."""
        if self.primary is None or self.clock() < self.down_until:
            async for tok in self.local.stream(text, convo):
                yield self.local.name, tok
            return

        produced = 0
        it = self.primary.stream(text, convo).__aiter__()
        error: str | None = None
        try:
            while True:
                timeout = self.first_token_timeout if produced == 0 else self.idle_timeout
                try:
                    tok = await asyncio.wait_for(it.__anext__(), timeout)
                except StopAsyncIteration:
                    break
                produced += 1
                yield self.primary.name, tok
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            error = (f"{self.primary.name} gave no first token within {self.first_token_timeout:g}s"
                     if produced == 0 else f"{self.primary.name} stalled for {self.idle_timeout:g}s")
        except Exception as exc:  # network errors, HTTP errors, bad payloads, provider bugs
            error = f"{self.primary.name} failed: {type(exc).__name__}: {exc}"[:200]
        finally:
            aclose = getattr(it, "aclose", None)
            if aclose is not None:
                try:
                    await aclose()
                except Exception:  # pragma: no cover - best effort cleanup
                    pass

        if error is None and produced == 0:
            error = f"{self.primary.name} returned an empty reply"

        if error is None:
            if self.degraded:
                self.degraded = False
                self.last_error = None
                if on_degrade:
                    await on_degrade({"rung": "brain", "status": "restored", "active": self.primary.name,
                                      "reason": f"{self.primary.name} is answering again"})
            return

        log.warning("provider fallback: %s", error)
        self.down_until = self.clock() + self.cooldown_s
        self.degraded = True
        self.last_error = error
        if on_degrade:
            await on_degrade({"rung": "brain", "status": "degraded", "active": self.local.name,
                              "reason": error, "partial": produced > 0,
                              "retry_after_s": self.cooldown_s})
        if produced:
            yield self.local.name, " "
        async for tok in self.local.stream(text, convo):
            yield self.local.name, tok


def build_brain(env: Mapping[str, str] | None = None) -> ResilientBrain:
    """Configure from environment. With nothing set, the local brain is used alone."""
    env = os.environ if env is None else env
    pace = float(env.get("LIVEWIRE_BRAIN_PACE_MS", "0") or 0)
    local = LocalProvider(LocalBrain(pace_ms=pace))
    kind = (env.get("LIVEWIRE_PROVIDER") or "local").strip().lower()
    kwargs = dict(
        first_token_timeout=float(env.get("LIVEWIRE_FIRST_TOKEN_TIMEOUT", "4")),
        idle_timeout=float(env.get("LIVEWIRE_IDLE_TIMEOUT", "8")),
        cooldown_s=float(env.get("LIVEWIRE_PROVIDER_COOLDOWN", "30")),
    )
    primary: Provider | None = None
    note = ""
    if kind == "openai":
        base = env.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
        key = env.get("OPENAI_API_KEY")
        if key or "api.openai.com" not in base:  # keyless local servers (Ollama, vLLM) are fine
            primary = OpenAICompatProvider(base, env.get("LIVEWIRE_MODEL", "gpt-4o-mini"), key)
        else:
            note = "LIVEWIRE_PROVIDER=openai but OPENAI_API_KEY is not set"
    elif kind == "gemini":
        key = env.get("GEMINI_API_KEY")
        if key:
            primary = GeminiProvider(key, env.get("LIVEWIRE_MODEL", "gemini-2.0-flash"))
        else:
            note = "LIVEWIRE_PROVIDER=gemini but GEMINI_API_KEY is not set"
    elif kind != "local":
        note = f"unknown LIVEWIRE_PROVIDER={kind!r}"
    if note:
        log.warning("%s; using the local brain", note)
    return ResilientBrain(primary, local, config_note=note, **kwargs)
