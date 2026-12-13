"""Latency measurement and math.

Two clocks exist and they are never mixed:

* **server clock** – ``time.perf_counter`` marks taken in this process
  (input received, first token, first sentence, last token).
* **client clock** – ``performance.now()`` durations measured in the browser
  (ASR, send -> first token, send -> TTS start, input end -> first output),
  reported back as *durations*, so no clock synchronisation is required.

Every number in the HUD is derived from these measured marks; nothing is
estimated.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

#: First-output budget (speech end / send -> first audio). Pass/fail in the HUD.
BUDGET_MS = {"e2e_ms": 800.0}

#: Stages summarised per session (p50/p95).
SUMMARY_STAGES = (
    "asr_ms",
    "ttft_ms",
    "client_ttft_ms",
    "first_sentence_ms",
    "tokens_per_s",
    "tts_start_ms",
    "e2e_ms",
)


def percentile(values: Iterable[float], p: float) -> float | None:
    """Linear-interpolated percentile (same definition as numpy's default).

    ``rank = p/100 * (n-1)``; interpolate between the neighbouring order
    statistics. Returns ``None`` for an empty input.
    """
    xs = sorted(v for v in values if v is not None and not math.isnan(v))
    if not xs:
        return None
    if not 0 <= p <= 100:
        raise ValueError("p must be within [0, 100]")
    rank = p / 100 * (len(xs) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (rank - lo)


def _r(x: float | None, nd: int = 1) -> float | None:
    return None if x is None else round(x, nd)


@dataclass
class ServerTimeline:
    """Server-clock marks for one turn, in milliseconds since an arbitrary origin."""

    clock: Callable[[], float] = field(default=lambda: time.perf_counter() * 1000.0, repr=False)
    received: float | None = None
    first_token: float | None = None
    first_sentence: float | None = None
    last_token: float | None = None
    tokens: int = 0

    def mark_received(self) -> None:
        self.received = self.clock()

    def mark_token(self) -> None:
        now = self.clock()
        if self.first_token is None:
            self.first_token = now
        self.last_token = now
        self.tokens += 1

    def mark_sentence(self) -> None:
        if self.first_sentence is None:
            self.first_sentence = self.clock()

    def metrics(self) -> dict[str, Any]:
        return server_metrics(
            self.received, self.first_token, self.first_sentence, self.last_token, self.tokens
        )


def server_metrics(
    received: float | None,
    first_token: float | None,
    first_sentence: float | None,
    last_token: float | None,
    tokens: int,
) -> dict[str, Any]:
    """Pure function over server marks (ms). Hand-checked in tests."""

    def d(a: float | None, b: float | None) -> float | None:
        return None if a is None or b is None else b - a

    stream_ms = d(first_token, last_token)
    # decode rate counts the intervals between tokens: n tokens span n-1 gaps
    tps = None
    if tokens >= 2 and stream_ms is not None and stream_ms > 0:
        tps = (tokens - 1) / (stream_ms / 1000.0)
    return {
        "ttft_ms": _r(d(received, first_token), 3),
        "first_sentence_ms": _r(d(received, first_sentence), 3),
        "gen_ms": _r(d(received, last_token), 3),
        "stream_ms": _r(stream_ms, 3),
        "tokens": tokens,
        "tokens_per_s": _r(tps, 1),
    }


def merge_turn_metrics(
    server: dict[str, Any],
    *,
    modality: str,
    asr_ms: float | None = None,
    client_ttft_ms: float | None = None,
    tts_start_ms: float | None = None,
    e2e_ms: float | None = None,
) -> dict[str, Any]:
    """Combine server-clock and client-clock *durations* into one record."""
    m = dict(server)
    m.update(
        modality=modality,
        asr_ms=_r(asr_ms) if modality == "voice" else None,
        client_ttft_ms=_r(client_ttft_ms),
        tts_start_ms=_r(tts_start_ms),
        e2e_ms=_r(e2e_ms),
    )
    budget = BUDGET_MS["e2e_ms"]
    m["budget_ms"] = budget
    m["within_budget"] = None if e2e_ms is None else e2e_ms <= budget
    # network + client overhead = client-observed TTFT minus server-observed TTFT
    if client_ttft_ms is not None and server.get("ttft_ms") is not None:
        m["transport_ms"] = _r(max(0.0, client_ttft_ms - server["ttft_ms"]))
    else:
        m["transport_ms"] = None
    m["waterfall"] = waterfall(m)
    return m


def waterfall(m: dict[str, Any]) -> list[dict[str, Any]]:
    """Waterfall segments on a common axis where 0 = end of user input.

    * ``asr``     [0, asr]                       speech end -> final transcript
    * ``ttft``    [asr, asr + client_ttft]       send -> first token on screen
    * ``stream``  [.., .. + stream_ms]           token streaming (server clock)
    * ``tts``     [asr, asr + tts_start]         send -> first audio
    Only stages that were actually measured are included.
    """
    segs: list[dict[str, Any]] = []
    t0 = m.get("asr_ms") or 0.0
    if m.get("asr_ms") is not None:
        segs.append({"stage": "asr", "start": 0.0, "end": _r(t0)})
    ttft = m.get("client_ttft_ms")
    if ttft is None:
        ttft = m.get("ttft_ms")
    if ttft is not None:
        segs.append({"stage": "ttft", "start": _r(t0), "end": _r(t0 + ttft)})
        if m.get("stream_ms"):  # a one-token reply has no streaming phase to draw
            segs.append(
                {"stage": "stream", "start": _r(t0 + ttft), "end": _r(t0 + ttft + m["stream_ms"])}
            )
    if m.get("tts_start_ms") is not None:
        segs.append({"stage": "tts", "start": _r(t0), "end": _r(t0 + m["tts_start_ms"])})
    return segs


def session_summary(turn_metrics: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """p50 / p95 / n per stage plus budget pass rate, from measured turns only."""
    rows = [m for m in turn_metrics if m]
    out: dict[str, Any] = {}
    for stage in SUMMARY_STAGES:
        vals = [m[stage] for m in rows if m.get(stage) is not None]
        out[stage] = {
            "n": len(vals),
            "p50": _r(percentile(vals, 50), 1),
            "p95": _r(percentile(vals, 95), 1),
        }
    judged = [m["within_budget"] for m in rows if m.get("within_budget") is not None]
    out["budget"] = {
        "target_ms": BUDGET_MS["e2e_ms"],
        "judged": len(judged),
        "passed": sum(1 for j in judged if j),
    }
    return out
