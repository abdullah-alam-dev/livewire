"""Benchmark: drive synthetic turns over the real WebSocket protocol and print measured latencies.

    python -m livewire.bench                 # starts `uvicorn app:app` on a free port, 50 turns
    python -m livewire.bench --url ws://host:8000/ws --turns 100 --json bench.json

Each turn is a synthetic *voice* turn: three ``asr_partial`` messages followed by
``asr_final`` — exactly what the browser sends — with no audio involved. The
client reports itself as text-out (no speech synthesis exists here), so
"first output" means the first token arriving at this client. Nothing is
estimated: client numbers come from ``time.perf_counter`` around real socket
I/O, server numbers from the server's own ``turn_end`` / ``metrics`` events.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import websockets

from .latency import percentile

PROMPTS = (
    "hello", "what is barge-in", "tell me more", "what is latency", "why is the sky blue",
    "tell me more", "what is a websocket", "how does it work", "what is time to first token",
    "what is p95", "explain graceful degradation", "what is speech recognition", "what is text to speech",
    "what is echo cancellation", "what is a large language model", "what are tokens", "tell me more",
    "what is a transformer", "explain embeddings", "what is rag", "why do models hallucinate",
    "what is dns", "tcp vs udp", "what is http", "tell me about python", "what is recursion",
    "what is big o", "what is git", "what is docker", "tell me about black holes", "how fast is light",
    "explain photosynthesis", "what is dna", "what is gravity", "why does the moon have phases",
    "how do rainbows form", "how do vaccines work", "what is climate change", "how much sleep do i need",
    "what is compound interest", "what is inflation", "what is the pomodoro technique",
    "what is voice activity detection", "explain streaming", "what is the latency waterfall",
    "who are you", "what can you do", "what time is it", "what is the capital of atlantis", "thanks",
)

ROWS = (
    ("client_final_echo_ms", "send asr_final -> final_transcript (client)"),
    ("client_ttft_ms", "send asr_final -> first token (client)"),
    ("server_ttft_ms", "input received -> first token (server)"),
    ("server_first_sentence_ms", "input received -> first sentence (server)"),
    ("client_first_sentence_ms", "send -> first sentence (client)"),
    ("client_turn_ms", "send -> turn_end, full reply (client)"),
    ("server_tokens_per_s", "streaming rate, tokens/s (server)"),
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_local_server(pace_ms: float) -> tuple[str, subprocess.Popen[bytes]]:
    """Start ``uvicorn app:app`` in its own process, exactly as a user would run it."""
    port = _free_port()
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "LIVEWIRE_BRAIN_PACE_MS": str(pace_ms), "LIVEWIRE_PROVIDER": "local",
           "LIVEWIRE_LOG": "WARNING"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port),
         "--log-level", "warning"],
        cwd=root, env=env,
    )
    deadline = time.time() + 20
    while True:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1) as r:
                if r.status == 200:
                    break
        except OSError:
            pass
        if proc.poll() is not None or time.time() > deadline:
            proc.kill()
            raise RuntimeError("local server did not start")
        time.sleep(0.1)
    return f"ws://127.0.0.1:{port}/ws", proc


async def run(url: str, turns: int) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    async with websockets.connect(url, max_size=None) as ws:
        await ws.send(json.dumps({"type": "hello"}))
        hello = json.loads(await ws.recv())
        assert hello["type"] == "session", hello
        await ws.send(json.dumps({"type": "caps", "mic": "granted", "asr": "available", "tts": "unsupported"}))
        for n in range(turns):
            prompt = PROMPTS[n % len(PROMPTS)]
            words = prompt.split()
            for k in range(1, min(4, len(words) + 1)):
                await ws.send(json.dumps({"type": "asr_partial", "text": " ".join(words[:k])}))
            t_send = time.perf_counter()
            await ws.send(json.dumps({"type": "asr_final", "text": prompt}))
            r: dict[str, Any] = {"turn": n + 1, "prompt": prompt}
            turn_id = None
            while True:
                ev = json.loads(await ws.recv())
                t = time.perf_counter()
                kind = ev["type"]
                if kind == "final_transcript":
                    turn_id = ev["turn_id"]
                    r["client_final_echo_ms"] = (t - t_send) * 1000
                elif kind == "token" and ev["turn_id"] == turn_id and "client_ttft_ms" not in r:
                    r["client_ttft_ms"] = (t - t_send) * 1000
                    await ws.send(json.dumps({
                        "type": "client_timings", "turn_id": turn_id,
                        "send_to_first_token_ms": round(r["client_ttft_ms"], 3),
                        "e2e_ms": round(r["client_ttft_ms"], 3), "first_output": "text",
                    }))
                elif kind == "sentence" and ev["turn_id"] == turn_id and "client_first_sentence_ms" not in r:
                    r["client_first_sentence_ms"] = (t - t_send) * 1000
                elif kind == "turn_end" and ev["turn_id"] == turn_id:
                    r["client_turn_ms"] = (t - t_send) * 1000
                    s = ev["server"]
                    r["server_ttft_ms"] = s["ttft_ms"]
                    r["server_first_sentence_ms"] = s["first_sentence_ms"]
                    r["server_tokens_per_s"] = s["tokens_per_s"]
                    r["tokens"] = s["tokens"]
                elif kind == "metrics" and ev["turn_id"] == turn_id and "client_turn_ms" in r:
                    # the server's merged record must agree with what this client reported
                    if ev["turn"]["client_ttft_ms"] is not None:
                        break
                elif kind == "error":
                    raise RuntimeError(ev)
            results.append(r)
    return results


def summarize(results: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    out = {}
    for key, _ in ROWS:
        vals = [r[key] for r in results if r.get(key) is not None]
        out[key] = {"n": len(vals), "p50": percentile(vals, 50), "p95": percentile(vals, 95),
                    "max": max(vals) if vals else None}
    return out


def fmt(v: float | None, key: str) -> str:
    if v is None:
        return "-"
    return f"{v:,.0f}" if key.endswith("per_s") else f"{v:.2f}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m livewire.bench", description=__doc__.split("\n")[0])
    ap.add_argument("--turns", type=int, default=50)
    ap.add_argument("--url", help="WebSocket URL of a running server (default: start one locally)")
    ap.add_argument("--pace", type=float, default=0.0,
                    help="local-brain delay per token in ms when starting a local server (default 0)")
    ap.add_argument("--json", help="also write raw per-turn results + summary to this file")
    a = ap.parse_args(argv)

    server = None
    url = a.url
    if url is None:
        url, server = start_local_server(a.pace)
    t0 = time.perf_counter()
    try:
        results = asyncio.run(run(url, a.turns))
    finally:
        if server is not None:
            server.terminate()
            server.wait(timeout=10)
    wall = time.perf_counter() - t0
    summary = summarize(results)

    print(f"LIVEWIRE bench - {len(results)} synthetic voice turns over {url}")
    print(f"python {platform.python_version()} | {platform.system()} {platform.release()} | "
          f"{platform.machine()} | brain pace {a.pace:g} ms/token | wall {wall:.2f}s")
    print(f"{'stage':<46}{'p50':>10}{'p95':>10}{'max':>10}{'n':>5}")
    for key, label in ROWS:
        s = summary[key]
        unit = "" if key.endswith("per_s") else " ms"
        print(f"{label + unit:<46}{fmt(s['p50'], key):>10}{fmt(s['p95'], key):>10}{fmt(s['max'], key):>10}{s['n']:>5}")
    tokens = [r["tokens"] for r in results]
    print(f"tokens per reply: min {min(tokens)}, median {percentile(tokens, 50):.0f}, max {max(tokens)}")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"url": url, "pace_ms": a.pace, "python": platform.python_version(),
                       "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
                       "wall_s": wall, "summary": summary, "turns": results}, fh, indent=2)
        print(f"raw results written to {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
