"""Browser proof for the static (GitHub Pages / Pyodide) build.

    python scripts/build_site.py && python scripts/e2e_static.py            # serves site/ locally
    python scripts/e2e_static.py --url https://<user>.github.io/livewire/   # the live deployment

Drives the page in Chrome (Playwright, channel "chrome"). As in e2e_browser.py, only the two
speech *engines* are simulated (scripts/fake_speech.js); the Python engine is the real one,
running in Pyodide. Fails on any console error, uncaught page error or failed request.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
FAKE_JS = (ROOT / "scripts" / "fake_speech.js").read_text(encoding="utf-8")
RESULTS: list[tuple[str, bool]] = []
PROBLEMS: list[str] = []
BOOT_TIMEOUT = 120_000


def check(name: str, ok: Any, detail: Any = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail != "" else ""), flush=True)


def serve(directory: Path) -> str:
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

    handler = functools.partial(Quiet, directory=str(directory))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{httpd.server_address[1]}/"


def watch(page: Page, label: str) -> None:
    page.on("console", lambda m: m.type == "error" and PROBLEMS.append(f"{label} console: {m.text}"))
    page.on("pageerror", lambda e: PROBLEMS.append(f"{label} pageerror: {e}"))
    page.on("requestfailed", lambda r: PROBLEMS.append(f"{label} requestfailed: {r.url} {r.failure}"))
    page.on("response", lambda r: r.status >= 400 and PROBLEMS.append(f"{label} HTTP {r.status}: {r.url}"))


def boot(page: Page, url: str) -> float:
    t0 = time.time()
    page.goto(url)
    page.wait_for_selector("#lw-boot li[data-k=engine].run, #lw-boot li[data-k=engine].ok", timeout=15000)
    try:
        page.wait_for_function("window.LW_ENGINE && LW.link === 'connected'", timeout=BOOT_TIMEOUT)
    except Exception:
        print("  boot did not finish; loader says:", page.evaluate(
            "(document.getElementById('lw-boot') || {}).innerText"), "| problems:", PROBLEMS[:5])
        raise
    page.wait_for_selector("#lw-boot", state="detached", timeout=5000)
    return time.time() - t0


def typed(page: Page, text: str) -> None:
    page.fill("#text", text)
    page.press("#text", "Enter")


def turn(page: Page, n: int, field: str = "e2e_ms") -> dict[str, Any]:
    page.wait_for_function(
        f"LW.turns.get({n}) && LW.turns.get({n}).done && LW.turns.get({n}).metrics && "
        f"LW.turns.get({n}).metrics.{field} != null", timeout=20000)
    return page.evaluate(f"JSON.parse(JSON.stringify(LW.turns.get({n})))")


def main_flow(ctx: BrowserContext, url: str, shot: str | None) -> None:
    page = ctx.new_page()
    watch(page, "desktop")
    secs = boot(page, url)
    steps = page.evaluate("LW_ENGINE.kind")
    check("engine boots in the browser with visible progress", steps.startswith("pyodide 314"), f"{steps}, {secs:.1f}s")
    check("page says it runs in-browser with the local brain only",
          "Running entirely in your browser" in page.inner_text("#notices") and page.inner_text("#b-link small") == "in-browser")

    typed(page, "what is barge-in")
    t1 = turn(page, 1)
    m = t1["metrics"]
    check("typed question answered by the in-browser engine", t1["reply"].startswith("Barge-in means"),
          f"first audio {m['e2e_ms']} ms, ttft(engine) {m['ttft_ms']} ms")
    page.wait_for_function("LW.state === 'idle'", timeout=20000)

    page.hover("#talk"); page.mouse.down()
    page.wait_for_function("__fake.asr.instance && __fake.asr.instance.running")
    page.evaluate("__fake.asr.say('what is p95')")
    page.mouse.up()
    t2 = turn(page, 2)
    stages = [s["stage"] for s in t2["metrics"]["waterfall"]]
    check("voice turn: waterfall shows measured asr/ttft/stream/tts", stages == ["asr", "ttft", "stream", "tts"], stages)
    page.wait_for_function("LW.state === 'idle'", timeout=20000)
    if shot:
        page.screenshot(path=shot)

    typed(page, "explain graceful degradation")
    page.wait_for_function("LW.speaking === true", timeout=20000)
    page.hover("#talk"); page.mouse.down()
    stopped = page.evaluate("[speechSynthesis.speaking, LW.speaking]")
    page.wait_for_function("LW.state === 'listening'")
    page.mouse.up()
    page.wait_for_function("LW.turns.get(3) && LW.turns.get(3).done")
    check("barge-in stops speech instantly and listens", stopped == [False, False]
          and page.evaluate("LW.turns.get(3).interrupted") is not None)
    page.wait_for_function("LW.state === 'idle' || LW.state === 'listening'")

    page.click("#tabReplay")
    page.click("#prev"); page.click("#prev")
    replay = page.inner_text("#stepOut"), page.inner_text("#rpBody .u"), page.locator("#rpBody .wf-row").count()
    check("replay steps back to turn 1 with its waterfall", replay[0] == "turn 1 / 3" and replay[1] == "what is barge-in"
          and replay[2] >= 3, replay[0])
    page.click("#tabHud")

    with page.expect_download() as dl:
        page.click("#export")
    data = json.loads(Path(dl.value.path()).read_text(encoding="utf-8"))
    check("export JSON downloads all turns with timings", len(data["turns"]) == 3
          and all(t["metrics"]["ttft_ms"] is not None for t in data["turns"]))

    page.reload()
    page.wait_for_function("window.LW_ENGINE && LW.link === 'connected' && LW.turns.size === 3", timeout=BOOT_TIMEOUT)
    check("reload: conversation and timings restored", page.locator(".msg.bot").count() == 3
          and page.evaluate("LW.turns.get(1).metrics.ttft_ms") == t1["metrics"]["ttft_ms"])
    typed(page, "tell me more")
    t4 = turn(page, 4, "ttft_ms")
    check("reload: brain context kept (follow-up continues the last topic)",
          t4["reply"].startswith("Each rung is a designed decision"), t4["reply"][:40])

    with page.expect_navigation():
        page.click("#newSession")
    page.wait_for_function("window.LW_ENGINE && LW.link === 'connected'", timeout=BOOT_TIMEOUT)
    state = page.evaluate("[LW.turns.size, document.querySelectorAll('#log .msg').length]")
    check("NEW SESSION resets to an empty conversation", state == [0, 0], state)
    page.close()


def mobile_flow(ctx: BrowserContext, url: str) -> None:
    page = ctx.new_page()
    watch(page, "mobile")
    page.set_viewport_size({"width": 375, "height": 812})
    boot(page, url)
    overflow = page.evaluate("document.documentElement.scrollWidth")
    check("375 px wide: no horizontal overflow", overflow <= 375, f"scrollWidth {overflow}")
    typed(page, "what is dns")
    t = turn(page, 1)
    visible = page.locator("#text").is_visible() and page.locator("#talk").is_visible() and page.locator("#wfLive .wf").is_visible()
    check("375 px wide: question answered, controls and HUD visible", t["reply"].startswith("DNS is") and visible)
    page.close()


def cdn_failure(ctx: BrowserContext, url: str) -> None:
    page = ctx.new_page()
    page.route("**/cdn.jsdelivr.net/**", lambda route: route.abort())
    page.goto(url)
    page.wait_for_selector("#lw-boot .err", state="visible", timeout=30000)
    msg = page.inner_text("#lw-boot .err")
    check("CDN blocked: clear error with a Retry button, no hang", "Could not start the engine" in msg
          and page.locator("#lw-boot .err button").is_visible() and page.locator("#lw-boot li.bad").count() == 1)
    page.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="deployed site URL (default: serve ./site locally)")
    ap.add_argument("--screenshot")
    a = ap.parse_args()
    url = a.url or serve(ROOT / "site")
    print(f"static build at {url}")
    t0 = time.time()
    with sync_playwright() as pw, tempfile.TemporaryDirectory() as profile:
        # one persistent profile, so the engine is downloaded once and HTTP-cached like a real visit
        ctx = pw.chromium.launch_persistent_context(
            profile, channel="chrome", headless=True, viewport={"width": 1440, "height": 900},
            permissions=["microphone"], accept_downloads=True,
            args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        ctx.add_init_script("window.__LW_TEST = {asr: true, tts: true, wordMs: 60};")
        ctx.add_init_script(FAKE_JS)
        try:
            main_flow(ctx, url, a.screenshot)
            mobile_flow(ctx, url)
            cdn_failure(ctx, url)
        finally:
            ctx.close()
    check("zero console errors, page errors and failed requests", not PROBLEMS, "; ".join(PROBLEMS[:5]))
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed in {time.time() - t0:.1f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
