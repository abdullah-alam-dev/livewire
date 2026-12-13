"""Framework-free gateway: the conversation API without any web framework.

Both transports use it:

* ``app.py`` – FastAPI WebSocket server (``uvicorn app:app``)
* ``web.py`` – in-browser engine for the static GitHub Pages build (Pyodide)

A transport only has to move JSON strings: it hands the first message to
:meth:`Gateway.open`, every later one to :meth:`Gateway.dispatch`, and drains
the returned outbox queue to the client.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from . import __version__
from .protocol import PROTOCOL_VERSION, Hello, ProtocolError, parse_client_message
from .providers import ResilientBrain
from .session import Session, SessionManager

log = logging.getLogger("livewire.gateway")


class HandshakeError(ValueError):
    """The first message was not a valid ``hello`` for this protocol version."""


class Gateway:
    def __init__(self, brain_factory: Callable[[], ResilientBrain], ttl_s: float = 900.0) -> None:
        self.manager = SessionManager(brain_factory, ttl_s=ttl_s)

    async def open(self, raw: str | bytes | dict[str, Any]) -> tuple[Session, asyncio.Queue[dict[str, Any]]]:
        """Validate the handshake, then resume the requested session or start a new one."""
        try:
            hello = parse_client_message(raw)
        except ProtocolError as exc:
            raise HandshakeError(str(exc)) from None
        if not isinstance(hello, Hello):
            raise HandshakeError("first message must be hello")
        if hello.protocol != PROTOCOL_VERSION:
            raise HandshakeError(f"protocol {hello.protocol} not supported (server speaks {PROTOCOL_VERSION})")
        await self.manager.sweep()
        session = self.manager.get(hello.session_id)
        resumed = session is not None
        if session is None:
            session = self.manager.create()
            if hello.session_id:
                log.info("session %s expired; started %s", hello.session_id, session.id)
        return session, session.attach(hello.last_seq, resumed=resumed)

    async def dispatch(self, session: Session, raw: str | bytes) -> None:
        """Handle one client message. Bad input becomes an ``error`` event, never an exception."""
        try:
            msg = parse_client_message(raw)
        except ProtocolError as exc:
            await session.emit("error", code="bad_message", message=str(exc))
            return
        if isinstance(msg, Hello):
            await session.emit("error", code="bad_message", message="hello already received")
            return
        try:
            await session.handle(msg)
        except Exception as exc:  # a handler bug must not kill the conversation
            log.exception("handler error")
            await session.emit("error", code="internal", message=str(exc)[:200])

    def export(self, sid: str) -> dict[str, Any] | None:
        s = self.manager.get(sid)
        return None if s is None else s.export()

    def health(self) -> dict[str, Any]:
        probe = self.manager.brain_factory().status()
        return {"ok": True, "version": __version__, "brain": probe, "sessions": len(self.manager.sessions)}

    async def sweep(self) -> int:
        return await self.manager.sweep()

    async def close(self) -> None:
        for s in list(self.manager.sessions.values()):
            await s.close()
