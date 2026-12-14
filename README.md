# ⚡ LIVEWIRE

**Talk to an AI. Watch every millisecond.**

**▶ Live demo: https://abdullah-alam-dev.github.io/livewire/** (Chrome or Edge recommended for voice; nothing to install, no API key)

[![ci](https://github.com/abdullah-alam-dev/livewire/actions/workflows/ci.yml/badge.svg)](https://github.com/abdullah-alam-dev/livewire/actions/workflows/ci.yml)

LIVEWIRE is a real-time voice AI that shows its work. Every turn gets a measured latency waterfall (speech end → recognition → first token → streaming → first audio). You can talk over it and it stops and listens (barge-in). When the mic, the speech engine, the model provider or the network fails, a designed degradation ladder keeps the conversation going.

It runs with **no API key and no paid service**. The browser's Web Speech API handles recognition and synthesis, and a deterministic local brain streams the replies. Gemini or any OpenAI-compatible endpoint can be plugged in behind the same streaming interface, and it falls back automatically when the provider fails.

![LIVEWIRE console: a voice turn and a typed turn, with the measured latency waterfall and session p50/p95](docs/waterfall.png)

<sub>Screenshot from the automated browser run (`scripts/e2e_browser.py`) in headless Chrome 158. The page, protocol, server and timings are real. The **speech engines are simulated** (no microphone audio or speakers in a headless run) and add no artificial delay. So the ASR and first-audio bars here show LIVEWIRE's own pipeline overhead, not how fast Google's recogniser or a real voice is. With real speech in Chrome those bars get longer, and the HUD measures whatever they actually are.</sub>

---

## Quickstart

```bash
python -m venv .venv && .venv/Scripts/activate      # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
uvicorn app:app
```

Open **http://localhost:8000** in Chrome or Edge. Then hold **TALK** (or <kbd>Space</kbd>) and speak, turn on **HANDS-FREE**, or type. To interrupt a reply, talk, press TALK, press <kbd>Esc</kbd> or type.

Requires Python 3.11+. The test suite passes in fresh virtual environments on Python 3.11.18 and 3.14 installed only from `requirements.txt`.

## Live demo: the same Python engine, running in your browser

GitHub Pages can only serve static files, so the live demo runs LIVEWIRE's Python engine inside the page with [Pyodide](https://pyodide.org) 314.0.8 (CPython 3.14 compiled to WebAssembly). It uses the same session engine, protocol validation, state machine, local brain, sentence chunker and latency math. `livewire/gateway.py` is the framework-free API that both transports share:

| | `uvicorn app:app` (server) | Live demo (static) |
|---|---|---|
| Transport | WebSocket → `app.py` | a socket-shaped object → `web.py` in Pyodide, same messages |
| Brain | local, or OpenAI-compatible / Gemini with fallback | **local brain only.** Providers need outbound HTTP streaming, which the in-browser engine does not do. |
| Speech | browser Web Speech API | the same |
| Survives a reload | server keeps the session (15 min) | finished turns are saved to `localStorage` and restored, including the brain's follow-up context |
| Socket-drop rung | reconnect + resume | not applicable (no network between page and engine) |
| "Server" timings | server process | the Pyodide engine in the same tab. The browser's `performance.now()` resolution limits these to about 0.1 ms. |

On first load the page shows real progress: downloading the engine from jsDelivr, loading pydantic, loading LIVEWIRE, restoring your saved session, ready. If the CDN is unreachable it says so and offers **Retry** instead of hanging. **NEW SESSION** clears the saved conversation. The site is built by `scripts/build_site.py` and deployed by CI to the `gh-pages` branch on every push to `master`.

## How it works

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser (static/index.html)
    participant S as FastAPI /ws (session engine)
    participant R as ResilientBrain
    participant P as Provider (optional)
    participant L as Local brain

    B->>S: asr_partial … (live words while you speak)
    B->>S: asr_final {text, asr_ms}
    S-->>B: final_transcript, state: thinking
    S->>R: stream(text)
    alt provider configured and healthy
        R->>P: SSE stream (first-token + idle deadlines)
        P-->>R: tokens
    else error / timeout / truncated stream
        R-->>S: degradation (brain → local)
        R->>L: same question
        L-->>R: tokens
    end
    R-->>S: tokens
    S-->>B: state: speaking, token … sentence … token … sentence
    Note over B: speechSynthesis speaks sentence 1<br/>while later tokens still stream
    B->>S: tts_started, client_timings {send→first token, send→first audio, e2e}
    S-->>B: turn_end, metrics {turn waterfall, session p50/p95}
    B->>S: playback_done → state: idle
    Note over B,S: barge-in at any point: browser cancels audio locally,<br/>server cancels the generation task → interrupted → listening
```

```mermaid
stateDiagram-v2
    [*] --> idle
    idle --> listening: speech / talk pressed
    idle --> thinking: typed input
    listening --> thinking: final transcript
    listening --> idle: cancelled
    thinking --> speaking: first token
    thinking --> interrupted: barge-in
    thinking --> idle: empty reply / error
    speaking --> idle: playback done (or text-only client)
    speaking --> interrupted: barge-in
    interrupted --> listening: voice / button barge-in
    interrupted --> thinking: typed over the reply
    interrupted --> idle
```

**Streaming everywhere.** Recognition sends partial words. The brain streams tokens. An incremental sentence chunker (`livewire/chunker.py`) emits each sentence as soon as it is complete, and it does not split on decimals like 3.14 or abbreviations like *e.g.* or *Dr.* The browser speaks sentence 1 while the rest of the reply is still arriving.

**Sessions outlive sockets.** Every server event carries a sequence number and is kept in a bounded per-session log (5,000 events). A socket attaches an outbox queue that its own writer task drains, so cancelling a reply can never interrupt a socket write halfway. On reconnect the client sends `hello {session_id, last_seq}` and receives exactly the events it missed, including tokens generated while it was offline. If the log no longer reaches back that far, or the page was reloaded, the client rebuilds the conversation from the snapshot in the handshake.

### Protocol

| Client → server | Purpose |
|---|---|
| `hello {session_id?, last_seq, protocol}` | handshake: new session or resume |
| `caps {mic, asr, tts, detail}` | what works in this browser; drives the degradation ladder |
| `listen_start`, `listen_cancel` | push-to-talk pressed / nothing heard |
| `asr_partial {text}`, `asr_final {text, asr_ms}` | recognition output |
| `text_input {text}` | typed input |
| `barge_in {trigger: voice\|button\|typed}` | interrupt the reply |
| `tts_started`, `playback_done`, `client_timings` | browser-side marks |
| `ping` | keep-alive |

Server → client events are `session`, `state`, `partial_transcript`, `final_transcript`, `token`, `sentence`, `tts_start`, `turn_end`, `metrics`, `degradation`, `error` and `pong`. Client messages are validated with pydantic (`livewire/protocol.py`). A malformed message gets an `error` event and the socket stays open.

## The latency HUD: what each number is

Two clocks exist and **they are never subtracted from each other**. The server uses `time.perf_counter` marks. The browser uses `performance.now()` marks and reports *durations* only, so no clock synchronisation is needed.

| Stage | Clock | Definition |
|---|---|---|
| **ASR** | browser | end of speech → final transcript. "End of speech" is the latest moment the browser can observe: TALK released (push-to-talk), otherwise the last interim result (hands-free). |
| **First token (server)** | server | input received → first token produced |
| **First token (browser)** | browser | message sent → first token event received |
| **First sentence** | server | input received → first complete sentence |
| **Tokens/s** | server | (tokens − 1) / (last token − first token) |
| **TTS start** | browser | message sent → first `onstart` from speech synthesis |
| **First output (e2e)** | browser | end of input (speech end, or send for typed turns) → first audio. If speech output is off, this is the first token on screen. |
| **transport + render** | both | browser first-token time minus server first-token time |

The **budget line is 800 ms** to first output. Each turn passes or fails on its measured e2e, and the session table shows p50/p95 for each stage (linear-interpolated percentiles, hand-checked in `tests/test_latency.py`). If a stage did not happen, for example ASR on a typed turn, it is left out. It is never drawn as an estimate.

## Measured benchmark

`python -m livewire.bench` starts `uvicorn app:app` as a separate process and drives **50 synthetic voice turns** over the real WebSocket protocol. Each turn is 3 × `asr_partial`, then `asr_final`, exactly what the browser sends, but with no audio. The bench client has no speech synthesis, so it reports itself as text-out.

Actual output of the run behind this table (Intel Core i5-6300U laptop, 16 GB RAM, Windows 10, Python 3.11.18, local brain, no pacing):

| Stage (50 turns) | p50 | p95 | max |
|---|---:|---:|---:|
| send `asr_final` → `final_transcript` (client) | 1.37 ms | 4.77 ms | 20.84 ms |
| send `asr_final` → first token (client) | 1.66 ms | 5.61 ms | 20.90 ms |
| input received → first token (server) | 0.68 ms | 2.25 ms | 3.06 ms |
| input received → first sentence (server) | 3.59 ms | 8.60 ms | 13.39 ms |
| send → first sentence (client) | 4.83 ms | 11.39 ms | 21.82 ms |
| send → `turn_end`, full reply (client) | 8.49 ms | 17.54 ms | 23.46 ms |
| streaming rate (server) | 5,308 tok/s | 6,990 tok/s | 9,367 tok/s |

Replies were 9–40 tokens (median 28). The whole run took 0.60 s of wall time.

**How to read this honestly.** These numbers measure LIVEWIRE's own overhead: the protocol, session engine, sentence chunking, socket, and a local brain that is a keyword matcher, not a neural network. That is why tokens/s is in the thousands. A real LLM adds its own time to first token, typically hundreds of milliseconds, and streams far slower. Real speech recognition and synthesis add their own latency too. None of those are in this table, because none were measured here. Run the bench on your machine with `python -m livewire.bench --json out.json`. `--pace <ms>` adds a fixed delay per token to the local brain if you want to see how a slower stream looks in the HUD.

## Graceful-degradation ladder

The floor is **typed input, text output and the local brain**. That needs nothing but this server and any browser, so the conversation never dead-ends.

| Rung | Trigger | What happens | Proven by |
|---|---|---|---|
| 1. Voice in, speech out | mic granted, recognition and synthesis available | full experience | E2E: voice turn |
| 2. Typed in | mic permission denied, no mic, recognition unsupported or failing (`network`, `audio-capture`, repeated errors) | TALK and HANDS-FREE disabled, notice explains why, MIC/ASR badge red, typing continues | E2E: mic denied; `tests/test_degrade.py` |
| 3. Text out | no `speechSynthesis`, or synthesis errors or stays silent for 3 s | replies are text only, server stops waiting for playback, e2e measures to first token on screen | E2E: no Web Speech API; `test_tts_failure_while_waiting_for_playback_unblocks` |
| 4. Local brain | provider HTTP error, connection refused, no first token within the deadline (4 s default), stall between tokens (8 s), or a stream that ends without `[DONE]` / `finish_reason` | local brain answers the same question. If the provider died mid-reply, its partial text stays and the local brain continues the turn, with a visible hand-off marker. BRAIN badge shows `local (fallback)`. The provider is retried after a 30 s cool-down and a "recovered" notice appears when it works again. | E2E: HTTP 503, mid-stream drop, refused connection, silent provider, recovery; `tests/test_providers.py` |
| 5. Reconnecting | WebSocket dropped | LINK badge turns amber, auto-reconnect with backoff (250 ms → 4 s), same session resumed, missed events replayed, typed messages queued offline and sent on reconnect | E2E: socket drop + resume, offline queue, page reload; `test_socket_drop_mid_reply_then_resume_loses_nothing` |

## Optional model providers

The local brain is used unless you configure a provider:

```bash
# Gemini
LIVEWIRE_PROVIDER=gemini GEMINI_API_KEY=... LIVEWIRE_MODEL=<gemini model id> uvicorn app:app
# OpenAI or any OpenAI-compatible server (Ollama, vLLM, LM Studio, ...). Keyless local servers are allowed.
LIVEWIRE_PROVIDER=openai OPENAI_BASE_URL=http://localhost:11434/v1 LIVEWIRE_MODEL=llama3.2 uvicorn app:app
```

| Variable | Default | Meaning |
|---|---|---|
| `LIVEWIRE_PROVIDER` | `local` | `local`, `openai`, `gemini` |
| `LIVEWIRE_MODEL` | `gpt-4o-mini` / `gemini-2.0-flash` | model id sent to the provider |
| `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `GEMINI_API_KEY` | | provider endpoint / credentials |
| `LIVEWIRE_FIRST_TOKEN_TIMEOUT` | `4` | seconds before falling back if no token arrives |
| `LIVEWIRE_IDLE_TIMEOUT` | `8` | seconds of silence mid-stream before falling back |
| `LIVEWIRE_PROVIDER_COOLDOWN` | `30` | seconds a failed provider stays benched |
| `LIVEWIRE_BRAIN_PACE_MS` | `0` | optional per-token delay for the local brain |
| `LIVEWIRE_DEBUG` | off | `1` enables `POST /api/debug/drop/{session}` (used by the E2E run) |

The provider adapters (`livewire/providers.py`) are complete. They are tested against mocked SSE responses in both wire formats and, in the browser E2E run, against a real local OpenAI-compatible SSE server. **They were not run against the live OpenAI or Gemini APIs while building this, because no keys were used.** Default model ids change over time, so set `LIVEWIRE_MODEL` explicitly.

## The local brain

`livewire/brain.py` and `livewire/knowledge.py` give you:

- **42 built-in topics:** how LIVEWIRE works (barge-in, latency, TTFT, percentiles, WebSockets, ASR, TTS, VAD, echo cancellation), AI/ML, computing, science and everyday topics. Each has an answer and a "tell me more".
- **Intents:** greeting, thanks, farewell, how-are-you, identity, help, repeat, stop, clock/weather (declined honestly), follow-up ("tell me more", "why", "how does it work").
- **Context:** it remembers the last topic across small talk.
- **Honesty:** when it doesn't know, it says *"I don't know about that, and I'd rather say so than guess"* and suggests real topics.
- **Determinism:** it is a pure function of `(text, BrainContext)`, with no randomness and no clock. Suggestions use `crc32`, not Python's salted `hash`.

## Session replay and export

Every turn is recorded with its transcript, reply, sentences, which brain produced it, the modality, whether and how it was interrupted, and the merged stage timings. The **Replay** tab steps through turns, showing each turn's waterfall. **EXPORT JSON** downloads `GET /api/sessions/{id}/export`, which contains turns, timings, session percentiles and the history of degradation decisions. If the server is unreachable, it exports the browser's own copy instead.

## Tests

```bash
pytest -q                                   # 70 tests, about 3 s
pip install -r requirements-dev.txt         # Playwright (uses your installed Chrome; no browser download)
python scripts/e2e_browser.py --screenshot docs/waterfall.png   # 37 browser checks against real servers
python scripts/build_site.py && python scripts/e2e_static.py   # 14 checks on the Pyodide static build
```

CI (`.github/workflows/ci.yml`) runs on every push to `master`. It runs pytest and the bench on Python 3.11 and 3.14, then both browser suites in Chrome, then builds the static site and deploys it to `gh-pages` as `github-actions[bot]`.

| Suite | What it covers |
|---|---|
| `test_protocol.py` | message validation, closed event set |
| `test_state.py` | legal/illegal transitions, barge-in path |
| `test_chunker.py` | sentence boundaries, decimals, abbreviations, chunking stays the same regardless of token size |
| `test_latency.py` | hand-checked percentile, TTFT, tokens/s, waterfall, budget math |
| `test_brain.py` | determinism, follow-up context, honest fallback, every topic reachable |
| `test_providers.py` | fallback on error, timeout, mid-stream failure, truncation; cool-down/restore; OpenAI + Gemini SSE parsing |
| `test_degrade.py` | every ladder rung |
| `test_session.py` | event order, barge-in mid-generation and mid-playback, typed interruption, playback/TTS edge cases, resume and gap detection |
| `test_server.py` | real WebSocket turn, malformed input, handshake/protocol check, **drop mid-reply + resume with no gaps or duplicates**, export, debug endpoint gating |

`scripts/e2e_static.py` checks the static build, locally or with `--url` against the live site. It covers the engine booting with progress, a typed turn and a voice turn, barge-in, replay, export, reload persistence with brain context, NEW SESSION, the 375 px wide layout, and a blocked CDN showing Retry. It also fails on any console error, page error or failed request.

`scripts/e2e_browser.py` drives the real page in Chrome. The only fakes are the two speech *engines* (`scripts/fake_speech.js`). They implement the Web Speech API surface the page uses and produce results only when the test "speaks". It checks a push-to-talk voice turn, a typed turn, barge-in by button, by voice (hands-free) and by typing, the echo guard, mic denied, no Web Speech API, the full provider-failure ladder, and socket drop + resume + offline queue + page reload.

## Browser support

| Browser | Voice in | Speech out | Notes |
|---|---|---|---|
| Chrome / Edge (desktop) | ✅ Web Speech recognition | ✅ | Recognition streams your audio to the browser vendor's cloud service, so it needs internet. Without it, LIVEWIRE drops to typed input. |
| Firefox | ❌ (no `SpeechRecognition`) | ✅ `speechSynthesis` | typed in, speech out |
| Safari | ⚠️ exposes `webkitSpeechRecognition` | ✅ | **not tested** |
| Any browser without the Speech API | ❌ | ❌ | typed in, text out: fully working floor |

**What was actually verified:** headless Google Chrome 158 on Windows 10 and Google Chrome on GitHub's Ubuntu runners (CI), all with simulated speech engines. That covers the server build, the static build served locally, and the live site at the URL above (`scripts/e2e_static.py --url ...`, 14/14). Chrome's real microphone permission flow was also exercised (fake capture device, and a denied context). **A live spoken conversation with real Google recognition and real synthesis was not exercised in these automated runs.** The code paths are the ones the simulated engines drive, but real-engine latency, accuracy and quirks are for you to observe in the HUD. The live demo's first load downloads Python from jsDelivr: about 30 s on the build laptop's connection, sometimes much slower on a cold CDN. The loader shows each step and offers Retry if a step fails or takes longer than 90 s.

## Limitations

- **Single process, in-memory sessions.** Sessions expire 15 minutes after their last socket closes, and a server restart starts fresh sessions (the client says so). Horizontal scaling would need a shared session store.
- **Barge-in on loudspeakers.** Hands-free barge-in relies on recognised words. An echo guard ignores recognised speech that mostly matches what LIVEWIRE just said, but loud speakers can still leak through. Headphones are the reliable setup, and push-to-talk / <kbd>Esc</kbd> always work.
- **End of speech is approximated** by the browser-observable moment (TALK release or the last interim result). The Web Speech API does not expose the recogniser's internal endpointing time.
- **No authentication or rate limiting.** Session ids are 72-bit random tokens. Don't expose it publicly as-is.
- The local brain is a keyword/intent matcher with 42 topics. It is not a language model, and it says so.
- Bench numbers are local and loopback only. See "How to read this honestly" above.

## Roadmap

- Server-side streaming ASR/TTS (e.g. Whisper / Piper) as alternative rungs with the same timing marks
- Audio-level VAD barge-in with acoustic echo reference
- Persisted sessions (SQLite) and replay import
- Per-stage budgets and an exportable latency report
- Live-API contract tests for providers, gated on keys in CI

## Project layout

```
app.py                  FastAPI app: /, /ws, /api/health, /api/sessions/{id}/export
web.py                  in-browser transport for the static build (Pyodide)
static/index.html       the whole frontend (HTML/CSS/vanilla JS, no build step)
static/boot.js          static build only: loads Pyodide + the engine, progress and retry UI
livewire/gateway.py     framework-free API shared by app.py and web.py
livewire/protocol.py    typed client messages + server event set
livewire/state.py       conversation state machine
livewire/session.py     session engine: turns, barge-in, event log, resume, export
livewire/chunker.py     incremental sentence chunker
livewire/latency.py     timelines, percentiles, waterfall, budget
livewire/brain.py       deterministic local brain
livewire/knowledge.py   42-topic knowledge base
livewire/providers.py   provider interface, OpenAI-compatible + Gemini, fallback wrapper
livewire/degrade.py     degradation-ladder decisions
livewire/bench.py       python -m livewire.bench
scripts/                browser E2E (server + static), simulated speech engines, build_site.py
tests/                  pytest suite
```

## License

MIT. See [LICENSE](LICENSE).
