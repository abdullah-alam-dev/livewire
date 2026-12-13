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
from livewire.gateway import Gateway, HandshakeError
from livewire.providers import ResilientBrain, build_brain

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
    gateway = Gateway(brain_factory or build_brain)
    sockets: dict[str, WebSocket] = {}
    debug = os.environ.get("LIVEWIRE_DEBUG") == "1" if debug is None else debug

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if sys.platform == "win32":
            _quiet_windows_resets(asyncio.get_running_loop())

        async def sweeper() -> None:
            while True:
                await asyncio.sleep(sweep_interval_s)
                await gateway.sweep()

        task = asyncio.create_task(sweeper())
        try:
            yield
        finally:
            task.cancel()
            await gateway.close()

    app = FastAPI(title="LIVEWIRE", version=__version__, lifespan=lifespan)
    app.state.gateway = gateway
    app.state.manager = gateway.manager

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return gateway.health()

    @app.get("/api/sessions/{sid}/export")
    async def export(sid: str) -> JSONResponse:
        data = gateway.export(sid)
        if data is None:
            raise HTTPException(404, "unknown or expired session")
        return JSONResponse(
            data, headers={"Content-Disposition": f'attachment; filename="livewire-session-{sid}.json"'},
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
            session, outbox = await gateway.open(raw)
        except (asyncio.TimeoutError, HandshakeError, WebSocketDisconnect) as exc:
            with contextlib.suppress(Exception):
                await ws.send_json({"type": "error", "code": "bad_handshake", "message": str(exc)})
                await ws.close(code=4400)
            return

        old = sockets.get(session.id)
        if old is not None:  # same session opened elsewhere: newest socket wins
            with contextlib.suppress(Exception):
                await old.close(code=4001, reason="superseded")
        sockets[session.id] = ws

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
                await gateway.dispatch(session, await ws.receive_text())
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
