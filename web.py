"""In-browser engine for the static (GitHub Pages) build, run by Pyodide.

The page normally talks to ``app.py`` over a WebSocket. In the static build,
``static/boot.js`` loads this module in Pyodide and gives the page a
socket-shaped object whose messages go to :class:`Link` instead of the
network. The session engine, protocol validation, state machine, local
brain, sentence chunker and latency math are the same Python code the server
runs, via the shared :class:`livewire.gateway.Gateway`.

Browser constraints, handled explicitly:

* **No sockets:** the remote model providers (OpenAI-compatible, Gemini) need
  outbound HTTP streaming, so the static build uses the local brain only.
  ``httpx`` is never imported here.
* **No server between page loads:** after every finished turn the session is
  exported to ``localStorage`` (through a JS callback), and :func:`restore`
  rebuilds it on the next load. "New session" clears it.
* **One thread:** everything runs on Pyodide's asyncio event loop. Nothing blocks.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable

from livewire.gateway import Gateway, HandshakeError
from livewire.providers import build_brain
from livewire.session import Session

#: the static build never reads the environment: local brain, no pacing
gateway = Gateway(lambda: build_brain({"LIVEWIRE_PROVIDER": "local"}))
_saver: Callable[[str, str], Any] | None = None


def configure(saver: Callable[[str, str], Any] | None) -> None:
    """Register ``saver(session_id, export_json)``, called after each finished turn."""
    global _saver
    _saver = saver


def restore(raw: str) -> str:
    """Rebuild a saved session (export JSON) and return its id."""
    data = json.loads(raw)
    s = Session.from_export(gateway.manager.brain_factory(), data)
    gateway.manager.sessions[s.id] = s
    return s.id


def export(sid: str) -> str | None:
    data = gateway.export(sid)
    return None if data is None else json.dumps(data)


def health() -> str:
    return json.dumps(gateway.health())


class Link:
    """One page connection: the in-browser counterpart of the WebSocket endpoint in app.py."""

    def __init__(self, deliver: Callable[[str], Any], on_close: Callable[[int, str], Any]) -> None:
        self.deliver = deliver
        self.on_close = on_close
        self.inbox: asyncio.Queue[str] = asyncio.Queue()
        self.session: Session | None = None
        self.outbox: asyncio.Queue[dict[str, Any]] | None = None
        self.tasks: list[asyncio.Task[None]] = [asyncio.ensure_future(self._reader())]

    def send(self, raw: str) -> None:
        self.inbox.put_nowait(raw)

    async def _reader(self) -> None:
        try:
            self.session, self.outbox = await gateway.open(await self.inbox.get())
        except HandshakeError as exc:
            self.deliver(json.dumps({"type": "error", "code": "bad_handshake", "message": str(exc)}))
            self.on_close(4400, "bad handshake")
            return
        self.tasks.append(asyncio.ensure_future(self._writer()))
        while True:
            await gateway.dispatch(self.session, await self.inbox.get())

    async def _writer(self) -> None:
        assert self.session is not None and self.outbox is not None
        while True:
            ev = await self.outbox.get()
            self.deliver(json.dumps(ev, separators=(",", ":")))
            if ev["type"] == "metrics" and _saver is not None:
                self._save()

    def _save(self) -> None:
        assert self.session is not None
        if any(t.generating for t in self.session.turns):
            return  # only persist finished turns
        try:
            _saver(self.session.id, json.dumps(self.session.export()))
        except Exception:  # storage full or blocked: the live conversation is unaffected
            pass

    def close(self) -> None:
        for t in self.tasks:
            t.cancel()
        if self.session is not None and self.outbox is not None:
            self.session.detach(self.outbox)


def new_link(deliver: Callable[[str], Any], on_close: Callable[[int, str], Any]) -> Link:
    return Link(deliver, on_close)
