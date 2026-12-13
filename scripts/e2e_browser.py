"""End-to-end browser proof: drives the real page in Chrome against real uvicorn servers.

    pip install -r requirements-dev.txt
    python scripts/e2e_browser.py              # uses the installed Google Chrome (channel "chrome")
    python scripts/e2e_browser.py --screenshot docs/waterfall.png

Everything is real except the two speech *engines*: recognition results and
synthesis playback come from scripts/fake_speech.js (no microphone audio or
speakers in a headless run). The page code, WebSocket protocol, server,
state machine, microphone permission flow, timings and degradation logic are
the production ones.

Scenarios: voice turn (push-to-talk) · typed turn · barge-in by button, by
voice (hands-free) and by typing · echo guard · mic permission denied · no
Web Speech API · provider failure (error, mid-stream drop, recovery,
connection refused) · socket drop with resume and an offline-queued message.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from playwright.sync_api import Browser, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
FAKE_JS = (ROOT / "scripts" / "fake_speech.js").read_text(encoding="utf-8")
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: Any = "") -> None:
    RESULTS.append((name, bool(ok), str(detail)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail != "" else ""), flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, **env: str) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        full_env = {**os.environ, "LIVEWIRE_LOG": "WARNING", **env}
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(self.port),
             "--log-level", "warning"], cwd=ROOT, env=full_env)
        deadline = time.time() + 20
        while True:
            try:
                with urllib.request.urlopen(self.url + "/api/health", timeout=1):
                    break
            except OSError:
                if time.time() > deadline or self.proc.poll() is not None:
                    raise RuntimeError("server failed to start")
                time.sleep(0.1)

    def get(self, path: str) -> Any:
        with urllib.request.urlopen(self.url + path, timeout=5) as r:
            return json.loads(r.read())

    def post(self, path: str) -> Any:
        req = urllib.request.Request(self.url + path, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    def stop(self) -> None:
        self.proc.terminate()
        self.proc.wait(timeout=10)


# ---------------------------------------------------------------------------
# A tiny OpenAI-compatible SSE server, so the provider path runs for real.
# ---------------------------------------------------------------------------
class FakeLLM:
    REPLY = "This answer is streamed by an OpenAI compatible endpoint over server sent events. It arrived chunk by chunk."

    def __init__(self) -> None:
        self.mode = "ok"
        self.requests = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                outer.requests += 1
                self.rfile.read(int(self.headers.get("content-length", 0)))
                if outer.mode == "error":
                    self.send_response(503)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                words = outer.REPLY.split(" ")
                for i, w in enumerate(words):
                    if outer.mode == "midfail" and i == 4:
                        self.connection.shutdown(socket.SHUT_RDWR)  # abrupt drop mid-stream
                        return
                    chunk = {"choices": [{"delta": {"content": (" " if i else "") + w}}]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    self.wfile.flush()
                    time.sleep(0.01)
                self.wfile.write(b"data: [DONE]\n\n")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def shutdown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


# ---------------------------------------------------------------------------
# page helpers
# ---------------------------------------------------------------------------
def open_page(browser: Browser, server: Server, *, mic: bool = True, asr: bool = True, tts: bool = True,
              word_ms: int = 60) -> Page:
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1,
                              permissions=["microphone"] if mic else [])
    ctx.add_init_script(f"window.__LW_TEST = {json.dumps({'asr': asr, 'tts': tts, 'wordMs': word_ms})};")
    ctx.add_init_script(FAKE_JS)
    page = ctx.new_page()
    page.on("pageerror", lambda e: check("no uncaught page errors", False, e))
    page.goto(server.url)
    page.wait_for_function("window.LW && LW.link === 'connected'")
    return page


def typed(page: Page, text: str) -> None:
    page.fill("#text", text)
    page.press("#text", "Enter")


def wait_turn(page: Page, n: int, field: str = "e2e_ms", timeout: int = 10000) -> dict[str, Any]:
    page.wait_for_function(
        f"LW.turns.get({n}) && LW.turns.get({n}).done && LW.turns.get({n}).metrics && "
        f"LW.turns.get({n}).metrics.{field} != null", timeout=timeout)
    return page.evaluate(f"JSON.parse(JSON.stringify(LW.turns.get({n})))")


def badge(page: Page, name: str) -> str:
    return page.inner_text(f"#b-{name} small")


def notices(page: Page) -> str:
    return " | ".join(page.locator("#notices .notice span").all_inner_texts())


def say_ptt(page: Page, text: str) -> None:
    """Hold TALK, speak through the simulated recogniser, release."""
    page.hover("#talk")
    page.mouse.down()
    page.wait_for_function("__fake.asr.instance && __fake.asr.instance.running")
    page.evaluate("t => __fake.asr.say(t)", text)
    page.mouse.up()


# ---------------------------------------------------------------------------
# scenarios
# ---------------------------------------------------------------------------
def scenario_voice_and_barge_in(browser: Browser, shot: str | None) -> None:
    print("voice turn, typed turn, barge-in, echo guard")
    srv = Server()
    try:
        page = open_page(browser, srv)
        page.wait_for_function("LW.micLive === true")
        check("full capabilities -> no degradation notices", notices(page).strip() == "", notices(page))
        check("mic granted -> MIC badge live, voice in", badge(page, "mic") == "live" and "voice in" in page.inner_text("#modeText"),
              page.inner_text("#modeText"))

        typed(page, "what is p95")
        t1 = wait_turn(page, 1)
        check("typed turn answered with audio output", t1["modality"] == "typed" and t1["metrics"]["first_output"] == "audio",
              f"e2e {t1['metrics']['e2e_ms']} ms")
        page.wait_for_function("LW.state === 'idle'", timeout=15000)

        say_ptt(page, "what is barge in")
        t2 = wait_turn(page, 2)
        m = t2["metrics"]
        stages = [s["stage"] for s in m["waterfall"]]
        check("voice turn answered end-to-end", t2["modality"] == "voice" and t2["reply"].startswith("Barge-in means"))
        check("voice turn waterfall has asr/ttft/stream/tts measured", stages == ["asr", "ttft", "stream", "tts"], stages)
        check("first output is audio and within budget", m["first_output"] == "audio" and m["within_budget"] is True,
              f"e2e {m['e2e_ms']} ms, asr {m['asr_ms']} ms, ttft(server) {m['ttft_ms']} ms, ttft(browser) {m['client_ttft_ms']} ms")
        page.wait_for_function("LW.state === 'idle'", timeout=15000)
        check("playback finished -> server state idle", True)

        if shot:
            page.screenshot(path=shot, full_page=False)
            check("screenshot written", Path(shot).exists(), shot)

        # --- barge-in by pressing TALK while it speaks ---
        typed(page, "explain graceful degradation")
        page.wait_for_function("LW.speaking === true")
        cancels = page.evaluate("__fake.tts.cancels")
        page.hover("#talk")
        page.mouse.down()
        stopped = page.evaluate("[speechSynthesis.speaking, LW.speaking, __fake.tts.cancels]")
        check("barge-in (button): speech stops instantly, locally", stopped == [False, False, cancels + 1], stopped)
        page.wait_for_function("LW.state === 'listening'")
        check("barge-in (button): server returns to listening", True)
        page.wait_for_function("__fake.asr.instance.running")
        page.evaluate("__fake.asr.say('what is dns')")
        page.mouse.up()
        t4 = wait_turn(page, 4)
        t3 = page.evaluate("JSON.parse(JSON.stringify(LW.turns.get(3)))")
        check("interrupted turn marked, follow-up answered",
              t3["interrupted"] in ("generation", "playback") and t4["reply"].startswith("DNS is"), t3["interrupted"])
        page.wait_for_function("LW.state === 'idle'", timeout=15000)

        # --- hands-free: voice barge-in + echo guard ---
        page.click("#handsfree")
        page.wait_for_function("__fake.asr.instance.running && __fake.asr.instance.continuous")
        typed(page, "what is echo cancellation")
        page.wait_for_function("LW.speaking === true")
        spoken = page.evaluate("__fake.tts.spoken[__fake.tts.spoken.length - 1]")
        page.evaluate("t => __fake.asr.say(t, 5)", " ".join(spoken.split()[:6]))   # its own voice leaking back
        page.wait_for_timeout(150)
        check("echo guard: own speech does not interrupt", page.evaluate("LW.speaking") is True)
        page.evaluate("__fake.asr.say('stop, what is git', 5)")
        page.wait_for_function("LW.turns.get(6) && LW.turns.get(6).done")
        t5 = page.evaluate("JSON.parse(JSON.stringify(LW.turns.get(5)))")
        t6 = page.evaluate("JSON.parse(JSON.stringify(LW.turns.get(6)))")
        check("barge-in (voice, hands-free): reply cut, new question answered",
              t5["interrupted"] is not None and t6["modality"] == "voice" and t6["reply"].startswith("Git is"),
              f"turn5 interrupted={t5['interrupted']}")

        # --- typing over a reply ---
        page.click("#handsfree")
        typed(page, "what is a transformer")
        page.wait_for_function("LW.speaking === true")
        typed(page, "what is rag")
        t8 = wait_turn(page, 8)
        t7 = page.evaluate("JSON.parse(JSON.stringify(LW.turns.get(7)))")
        check("barge-in (typed): previous reply cut, new one answered",
              t7["interrupted"] is not None and t8["reply"].startswith("Retrieval augmented"))

        exp = srv.get(f"/api/sessions/{page.evaluate('LW.sessionId')}/export")
        check("server export has all 8 turns with timings",
              len(exp["turns"]) == 8 and all(t["metrics"]["ttft_ms"] is not None for t in exp["turns"]))
        page.context.close()
    finally:
        srv.stop()


def scenario_mic_denied(pw: Any) -> None:
    print("mic permission denied")
    srv = Server()
    browser = pw.chromium.launch(channel="chrome", headless=True)   # no auto-accept flag: prompts are denied
    try:
        page = open_page(browser, srv, mic=False)
        # Chrome may already report the permission as denied (detected at load, no click needed);
        # otherwise pressing TALK triggers getUserMedia, which is refused.
        if page.is_enabled("#talk"):
            page.click("#talk")
        page.wait_for_function("LW.caps.mic === 'denied'", timeout=10000)
        check("denial detected via " + ("permission query at load" if page.evaluate("!mic.stream") else "getUserMedia"), True)
        page.wait_for_selector("text=Microphone permission was denied")
        check("mic denied -> notice + MIC badge denied + TALK disabled",
              badge(page, "mic") == "denied" and page.is_disabled("#talk"))
        check("mode switches to typed input", page.inner_text("#modeText").startswith("typed in"))
        typed(page, "what is dns")
        t = wait_turn(page, 1)
        check("typed turn still works with speech output", t["reply"].startswith("DNS is"), t["metrics"]["first_output"])
        page.context.close()
    finally:
        browser.close()
        srv.stop()


def scenario_no_speech_api(browser: Browser) -> None:
    print("no Web Speech API (Firefox-like)")
    srv = Server()
    try:
        page = open_page(browser, srv, asr=False, tts=False)
        page.wait_for_selector("text=no Web Speech recognition")
        check("ASR + TTS badges show unsupported", badge(page, "asr") == "unsupported" and badge(page, "tts") == "unsupported")
        check("notices explain typed in / text out", "text only" in notices(page), notices(page))
        typed(page, "why is the sky blue")
        t = wait_turn(page, 1)
        check("typed in, text out: turn completes, first output = text",
              t["metrics"]["first_output"] == "text" and t["reply"].startswith("The sky is blue"),
              f"e2e {t['metrics']['e2e_ms']} ms")
        page.wait_for_function("LW.state === 'idle'")
        check("server does not wait for playback that cannot happen", True)
        page.context.close()
    finally:
        srv.stop()


def scenario_provider_failure(browser: Browser) -> None:
    print("model provider failure ladder")
    llm = FakeLLM()
    srv = Server(LIVEWIRE_PROVIDER="openai", OPENAI_BASE_URL=f"http://127.0.0.1:{llm.port}/v1",
                 LIVEWIRE_PROVIDER_COOLDOWN="2", LIVEWIRE_FIRST_TOKEN_TIMEOUT="6")
    try:
        page = open_page(browser, srv)
        check("brain badge shows the configured provider", badge(page, "brain") == "openai")
        typed(page, "hello")
        t1 = wait_turn(page, 1, "ttft_ms")
        check("provider answers over SSE", t1["sources"] == ["openai"] and t1["reply"] == FakeLLM.REPLY)

        llm.mode = "midfail"
        typed(page, "what is dns")
        t2 = wait_turn(page, 2, "ttft_ms")
        page.wait_for_selector("text=local brain took over")
        handoff = page.locator(".handoff").count()
        check("mid-stream drop -> local brain continues the same turn",
              t2["sources"] == ["openai", "local"] and handoff == 1 and "DNS is" in t2["reply"], t2["sources"])
        check("brain badge flips to fallback", badge(page, "brain") == "local (fallback)", badge(page, "brain"))

        llm.mode = "ok"
        typed(page, "what is git")
        t3 = wait_turn(page, 3, "ttft_ms")
        check("during cool-down the provider is skipped", t3["sources"] == ["local"])

        time.sleep(2.2)
        typed(page, "how are you")
        t4 = wait_turn(page, 4, "ttft_ms")
        page.wait_for_selector("text=Model provider recovered")
        check("after cool-down provider is retried and restored",
              t4["sources"] == ["openai"] and badge(page, "brain") == "openai")

        llm.mode = "error"
        typed(page, "what is http")
        t5 = wait_turn(page, 5, "ttft_ms")
        check("HTTP 503 -> local brain answers", t5["sources"] == ["local"] and t5["reply"].startswith("HTTP is"))

        time.sleep(2.2)
        llm.shutdown()
        typed(page, "what is tcp")
        t6 = wait_turn(page, 6, "ttft_ms")
        exp = srv.get(f"/api/sessions/{page.evaluate('LW.sessionId')}/export")
        reasons = [d["event"]["reason"] for d in exp["degradations"] if d.get("event")]
        check("connection refused -> local brain answers", t6["sources"] == ["local"]
              and "ConnectError" in reasons[-1], reasons[-1])

        # a provider that accepts the request but never sends a token hits the first-token deadline
        hang = socket.socket()
        hang.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # the old port may sit in TIME_WAIT (Linux)
        hang.bind(("127.0.0.1", llm.port))
        hang.listen()                                   # accepts connections, never answers
        time.sleep(2.2)
        typed(page, "what is udp")
        t7 = wait_turn(page, 7, "ttft_ms", timeout=15000)
        exp = srv.get(f"/api/sessions/{page.evaluate('LW.sessionId')}/export")
        last = [d["event"]["reason"] for d in exp["degradations"] if d.get("event")][-1]
        check("silent provider -> first-token deadline -> local brain answers",
              t7["sources"] == ["local"] and "no first token within 6s" in last, last)
        hang.close()
        page.context.close()
    finally:
        srv.stop()


def scenario_socket_drop(browser: Browser) -> None:
    print("socket drop + resume")
    srv = Server(LIVEWIRE_DEBUG="1", LIVEWIRE_BRAIN_PACE_MS="25")
    try:
        page = open_page(browser, srv)
        typed(page, "explain graceful degradation")
        page.wait_for_function("LW.turns.get(1) && LW.turns.get(1).reply.length > 20")
        sid = page.evaluate("LW.sessionId")
        srv.post(f"/api/debug/drop/{sid}")
        page.wait_for_function("LW.link === 'reconnecting'")
        check("drop detected -> LINK badge reconnecting", badge(page, "link") == "reconnecting")
        page.wait_for_function("LW.link === 'connected'", timeout=10000)
        page.wait_for_selector("text=Session resumed")
        t1 = wait_turn(page, 1, "ttft_ms")
        exp = srv.get(f"/api/sessions/{sid}/export")
        bubble = page.evaluate("document.querySelector('.msg.bot[data-turn=\"1\"] .body').textContent")
        check("same session resumed", page.evaluate("LW.sessionId") == sid)
        full = exp["turns"][0]["reply"]
        check("reply streamed across the drop is complete, no gaps or duplicates",
              t1["reply"] == full == bubble and exp["turns"][0]["interrupted"] is None and len(full) > 100,
              f"{len(full)} chars")
        page.wait_for_function("LW.state === 'idle'", timeout=15000)

        # submit through the page's own input path the instant the socket closes, so it is offline for sure
        page.evaluate("""() => ws.addEventListener('close', () => {
            submitText('what is dns'); window.__queued = outQueue.length; }, { once: true })""")
        srv.post(f"/api/debug/drop/{sid}")
        page.wait_for_function("window.__queued !== undefined")
        queued = page.evaluate("window.__queued")
        t2 = wait_turn(page, 2, "ttft_ms")
        check("message typed while offline was queued, delivered and answered",
              queued == 1 and t2["reply"].startswith("DNS is"), f"queued={queued}")
        page.reload()
        page.wait_for_function("window.LW && LW.link === 'connected' && LW.turns.size === 2")
        check("page reload rebuilds the conversation from the server snapshot",
              page.locator(".msg.bot").count() == 2 and page.evaluate("LW.sessionId") == sid)
        page.context.close()
    finally:
        srv.stop()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--screenshot", help="save a screenshot of the console after the typed turn")
    a = ap.parse_args()
    t0 = time.time()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True,
                                     args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        try:
            scenario_voice_and_barge_in(browser, a.screenshot)
            scenario_no_speech_api(browser)
            scenario_provider_failure(browser)
            scenario_socket_drop(browser)
        finally:
            browser.close()
        scenario_mic_denied(pw)
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed in {time.time() - t0:.1f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
