// Simulated speech engines for headless browser tests (scripts/e2e_browser.py).
//
// They implement the same surface the page uses from the Web Speech API
// (SpeechRecognition start/stop/onresult/onend, speechSynthesis speak/cancel
// with utterance onstart/onend/onerror). Recognition results arrive only when
// the test calls __fake.asr.say(); synthesis "plays" for a fixed time per word
// without producing audio. Neither adds artificial delay before its events, so
// latencies measured against them are pipeline overhead, not engine speed.
(() => {
  const cfg = Object.assign({ asr: true, tts: true, wordMs: 60 }, window.__LW_TEST || {});
  const fake = (window.__fake = { asr: { instance: null, starts: 0 }, tts: { spoken: [], cancels: 0 } });

  if (!cfg.asr) {
    delete window.SpeechRecognition;
    delete window.webkitSpeechRecognition;
  } else {
    class FakeRecognition {
      constructor() {
        this.continuous = false; this.interimResults = false; this.lang = "en-US"; this.maxAlternatives = 1;
        this.running = false; this.results = []; this.pending = null;
        fake.asr.instance = this;
      }
      start() {
        if (this.running) throw new DOMException("recognition has already started", "InvalidStateError");
        this.running = true; this.results = []; this.pending = null; fake.asr.starts++;
        setTimeout(() => this.onstart && this.onstart(new Event("start")), 0);
      }
      stop() {
        if (!this.running) return;
        setTimeout(() => {
          if (this.pending != null) this._result(this.pending, true);
          this.pending = null; this.running = false;
          this.onend && this.onend(new Event("end"));
        }, 0);
      }
      abort() { this.pending = null; this.stop(); }
      _result(text, isFinal) {
        const r = [{ transcript: text, confidence: 0.92 }];
        r.isFinal = isFinal;
        let idx = this.results.length;
        if (idx && !this.results[idx - 1].isFinal) idx -= 1;      // update the open (interim) result
        this.results[idx] = r;
        this.onresult && this.onresult({ resultIndex: idx, results: this.results });
      }
    }
    window.SpeechRecognition = window.webkitSpeechRecognition = FakeRecognition;
    // Speak `text` into the running recogniser: cumulative interim results every
    // `stepMs`; in continuous mode the final follows the last interim at once,
    // otherwise it is delivered when the page calls stop() (push-to-talk release).
    fake.asr.say = (text, stepMs = 40) => new Promise((resolve, reject) => {
      const rec = fake.asr.instance;
      if (!rec || !rec.running) return reject(new Error("recogniser is not running"));
      const words = text.split(/\s+/);
      let i = 0;
      const tick = () => {
        i++;
        const partial = words.slice(0, i).join(" ");
        rec._result(partial, false);
        if (i < words.length) return setTimeout(tick, stepMs);
        if (rec.continuous) rec._result(partial, true); else rec.pending = partial;
        resolve();
      };
      setTimeout(tick, stepMs);
    });
  }

  if (!cfg.tts) {
    Object.defineProperty(window, "speechSynthesis", { value: undefined, configurable: true });
    delete window.SpeechSynthesisUtterance;
  } else {
    class FakeUtterance { constructor(text) { this.text = text; this.lang = "en-US"; } }
    const synth = {
      speaking: false, pending: false, queue: [], cur: null, timer: null,
      getVoices: () => [],
      speak(u) { this.queue.push(u); this.pending = true; this._pump(); },
      cancel() {
        const all = [this.cur, ...this.queue].filter(Boolean);
        this.queue = []; this.cur = null; this.speaking = false; this.pending = false;
        clearTimeout(this.timer); fake.tts.cancels++;
        all.forEach((u, i) => u.onerror && u.onerror({ error: i === 0 ? "interrupted" : "canceled" }));
      },
      _pump() {
        if (this.cur || !this.queue.length) return;
        const u = (this.cur = this.queue.shift());
        this.pending = this.queue.length > 0; this.speaking = true;
        setTimeout(() => {
          if (this.cur !== u) return;
          fake.tts.spoken.push(u.text);
          u.onstart && u.onstart({});
          const ms = cfg.wordMs * u.text.split(/\s+/).length;
          this.timer = setTimeout(() => {
            if (this.cur !== u) return;
            this.cur = null; this.speaking = this.queue.length > 0;
            u.onend && u.onend({});
            this._pump();
          }, ms);
        }, 0);
      },
    };
    Object.defineProperty(window, "speechSynthesis", { value: synth, configurable: true });
    window.SpeechSynthesisUtterance = FakeUtterance;
  }
})();
