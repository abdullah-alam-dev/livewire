from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from livewire.brain import LocalBrain  # noqa: E402
from livewire.providers import LocalProvider, ResilientBrain  # noqa: E402


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def local_brain(pace_ms: float = 0.0) -> ResilientBrain:
    return ResilientBrain(None, LocalProvider(LocalBrain(pace_ms=pace_ms)))


def drain(q) -> list[dict[str, Any]]:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def recv_until(ws, pred: Callable[[dict[str, Any]], bool], limit: int = 500) -> list[dict[str, Any]]:
    """Read events from a TestClient websocket until ``pred`` matches (inclusive)."""
    out = []
    for _ in range(limit):
        ev = ws.receive_json()
        out.append(ev)
        if pred(ev):
            return out
    raise AssertionError(f"predicate never matched in {limit} events: {[e['type'] for e in out][-20:]}")
