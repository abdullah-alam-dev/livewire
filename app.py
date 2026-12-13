"""LIVEWIRE server: FastAPI + one WebSocket + one static page.

Run:  uvicorn app:app   then open http://localhost:8000
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from livewire import __version__
from livewire.protocol import PROTOCOL_VERSION, Hello, ProtocolError, parse_client_message
from livewire.providers import ResilientBrain, build_brain
from livewire.session import Session, SessionManager

log = logging.getLogger("livewire")
STATIC = Path(__file__).parent / "static"
HELLO_TIMEOUT_S = 10.0


def _quiet_windows_resets(loop: asyncio.AbstractEventLoop) -> None:
    """Drop the proactor's ConnectionResetError log noise when a peer resets a socket.

    The reset itself is handled where it matters (provider fallback, socket resume); only the
    duplicate traceback that asyncio prints from ``_call_connection_lost`` is suppressed.
    """
    previous = loop.get_exception_handler()

    def handler(lp: asyncio.AbstractEventLoop, ctx: dict[str, Any]) -> None:
        if isinstance(ctx.get("exception"), ConnectionResetError) and \
                "_call_connection_lost" in repr(ctx.get("handle")):
            return
        (previous or (lambda l, c: l.default_exception_handler(c)))(lp, ctx)

    loop.set_exception_handler(handler)


def create_app(
    brain_factory: Callable[[], ResilientBrain] | None = None,
    *,
    debug: bool | None = None,
    sweep_interval_s: float = 60.0,
) -> FastAPI:
    manager = SessionManager(brain_factory or build_brain)
    sockets: dict[str, WebSocket] = {}
    debug = os.environ.get("LIVEWIRE_DEBUG") == "1" if debug is None else debug

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if sys.platform == "win32":
            _quiet_windows_resets(asyncio.get_running_loop())

        async def sweeper() -> None:
            while True:
                await asyncio.sleep(sweep_interval_s)
                await manager.sweep()

        task = asyncio.create_task(sweeper())
        try:
            yield
        finally:
            task.cancel()
            for s in list(manager.sessions.values()):
                await s.close()

    app = FastAPI(title="LIVEWIRE", version=__version__, lifespan=lifespan)
    app.state.manager = manager

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        probe = manager.brain_factory().status()
        return {"ok": True, "version": __version__, "brain": probe, "sessions": len(manager.sessions)}

    @app.get("/api/sessions/{sid}/export")
    async def export(sid: str) -> JSONResponse:
        s = manager.get(sid)
        if s is None:
            raise HTTPException(404, "unknown or expired session")
        return JSONResponse(
            s.export(),
            headers={"Content-Disposition": f'attachment; filename="livewire-session-{sid}.json"'},
        )

    if debug:
        @app.post("/api/debug/drop/{sid}")
        async def drop(sid: str) -> dict[str, Any]:
            """Abruptly close a session's socket (debug only) to exercise reconnect + resume."""
            ws = sockets.get(sid)
            if ws is None:
                raise HTTPException(404, "no live socket for that session")
            with contextlib.suppress(Exception):
                await ws.close(code=1012, reason="debug drop")
            return {"dropped": sid}

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        try:
            raw = await asyncio.wait_for(ws.receive_text(), HELLO_TIMEOUT_S)
            hello = parse_client_message(raw)
            if not isinstance(hello, Hello):
                raise ProtocolError("first message must be hello")
            if hello.protocol != PROTOCOL_VERSION:
                raise ProtocolError(f"protocol {hello.protocol} not supported (server speaks {PROTOCOL_VERSION})")
        except (asyncio.TimeoutError, ProtocolError, WebSocketDisconnect) as exc:
            with contextlib.suppress(Exception):
                await ws.send_json({"type": "error", "code": "bad_handshake", "message": str(exc)})
                await ws.close(code=4400)
            return

        await manager.sweep()
        session = manager.get(hello.session_id)
        resumed = session is not None
        if session is None:
            session = manager.create()
        old = sockets.get(session.id)
        if old is not None:  # same session opened elsewhere: newest socket wins
            with contextlib.suppress(Exception):
                await old.close(code=4001, reason="superseded")
        sockets[session.id] = ws
        outbox = session.attach(hello.last_seq, resumed=resumed)
        if hello.session_id and not resumed:
            log.info("session %s expired; started %s", hello.session_id, session.id)

        async def writer() -> None:
            try:
                while True:
                    ev = await outbox.get()
                    await ws.send_text(json.dumps(ev, separators=(",", ":")))
            except Exception:
                pass  # socket gone; reader side handles detach
            finally:
                session.detach(outbox)

        wtask = asyncio.create_task(writer())
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = parse_client_message(raw)
                except ProtocolError as exc:
                    await session.emit("error", code="bad_message", message=str(exc))
                    continue
                if isinstance(msg, Hello):
                    await session.emit("error", code="bad_message", message="hello already received")
                    continue
                try:
                    await session.handle(msg)
                except Exception as exc:  # a handler bug must not kill the conversation
                    log.exception("handler error")
                    await session.emit("error", code="internal", message=str(exc)[:200])
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            session.detach(outbox)
            if sockets.get(session.id) is ws:
                sockets.pop(session.id, None)
            wtask.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await wtask

    return app


logging.basicConfig(level=os.environ.get("LIVEWIRE_LOG", "INFO"))
app = create_app()
