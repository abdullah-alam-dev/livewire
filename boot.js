// LIVEWIRE static build: loads the Python engine (web.py + livewire/) into Pyodide
// and gives the page a socket-shaped object, so the same index.html works with
// no server. Only included by scripts/build_site.py; the FastAPI server never serves it.
(() => {
  "use strict";
  const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/";
  const STEP_TIMEOUT_MS = 90000;
  const SAVE_KEY = "livewire.saved.v1";
  window.LW_STATIC = true;

  const css = `
  #lw-boot{position:fixed;inset:0;z-index:50;display:flex;align-items:center;justify-content:center;background:#06080cee;backdrop-filter:blur(4px)}
  #lw-boot .card{width:min(440px,92vw);background:#0c1018;border:1px solid #1c2433;border-radius:14px;padding:22px 24px;font:13px/1.5 "Segoe UI",system-ui,sans-serif;color:#dbe4f0}
  #lw-boot h1{font:700 15px "JetBrains Mono",Consolas,monospace;letter-spacing:.2em;margin:0 0 4px}
  #lw-boot h1 b{color:#3ef0ff}
  #lw-boot p.sub{color:#7d8aa0;margin:0 0 16px}
  #lw-boot ol{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px;font:12px "JetBrains Mono",Consolas,monospace}
  #lw-boot li{display:flex;gap:10px;color:#4a5568}
  #lw-boot li i{width:16px;font-style:normal;text-align:center}
  #lw-boot li.run{color:#3ef0ff}#lw-boot li.run i:before{content:"◌"}
  #lw-boot li.ok{color:#34d399}#lw-boot li.ok i:before{content:"✓"}
  #lw-boot li.bad{color:#f87171}#lw-boot li.bad i:before{content:"✗"}
  #lw-boot li span.t{margin-left:auto;color:#7d8aa0}
  #lw-boot .err{display:none;margin-top:16px;padding:10px 12px;border:1px solid #5a1c1c;background:#1d0b0b;color:#fca5a5;border-radius:8px}
  #lw-boot .err button{margin-top:10px;background:#0d1a26;border:1px solid #1d3b57;color:#dbe4f0;border-radius:8px;padding:6px 14px;cursor:pointer;font:600 12px Consolas,monospace}`;
  const STEPS = [
    ["engine", "Downloading the Python engine (Pyodide)"],
    ["packages", "Loading pydantic"],
    ["app", "Loading LIVEWIRE"],
    ["session", "Restoring your saved session"],
    ["ready", "Ready"],
  ];

  function mountOverlay() {
    const style = document.createElement("style"); style.textContent = css; document.head.appendChild(style);
    const el = document.createElement("div"); el.id = "lw-boot"; el.setAttribute("role", "status");
    el.innerHTML = `<div class="card"><h1>LIVE<b>WIRE</b></h1>
      <p class="sub">Starting the real Python engine inside your browser. No server, no API key.</p>
      <ol>${STEPS.map(([k, label]) => `<li data-k="${k}"><i></i><span>${label}</span><span class="t"></span></li>`).join("")}</ol>
      <div class="err"><div class="msg"></div><button type="button">Retry</button></div></div>`;
    el.querySelector("button").onclick = () => location.reload();
    document.body.appendChild(el);
    return el;
  }

  function withTimeout(promise, what) {
    let t;
    return Promise.race([promise, new Promise((_, rej) => { t = setTimeout(() => rej(new Error(`${what} timed out`)), STEP_TIMEOUT_MS); })])
      .finally(() => clearTimeout(t));
  }

  function loadScript(src) {
    return new Promise((res, rej) => {
      const s = document.createElement("script"); s.src = src; s.crossOrigin = "anonymous";
      s.onload = res; s.onerror = () => rej(new Error(`could not download ${src}`));
      document.head.appendChild(s);
    });
  }

  // A WebSocket look-alike whose far end is web.Link inside Pyodide.
  function makeSocketClass(web) {
    return class PySocket {
      constructor() {
        this.readyState = 0;
        this.link = web.new_link((msg) => this.onmessage && this.onmessage({ data: msg }),
                                 (code, reason) => this.close(code, reason));
        setTimeout(() => { this.readyState = 1; this.onopen && this.onopen({}); }, 0);
      }
      send(data) { if (this.readyState === 1) this.link.send(String(data)); }
      close(code = 1000, reason = "") {
        if (this.readyState === 3) return;
        this.readyState = 3;
        try { this.link.close(); this.link.destroy(); } catch {}
        setTimeout(() => this.onclose && this.onclose({ code, reason }), 0);
      }
    };
  }

  window.LW_BOOT = new Promise((resolve) => {
    const start = async () => {
      const el = mountOverlay();
      const t0 = performance.now();
      let current = null;
      const step = (k) => {
        if (current) { const li = el.querySelector(`li[data-k="${current}"]`); li.className = "ok"; }
        current = k;
        const li = el.querySelector(`li[data-k="${k}"]`); li.className = "run";
        li.querySelector(".t").textContent = "";
        return () => { li.querySelector(".t").textContent = `${((performance.now() - t0) / 1000).toFixed(1)} s`; };
      };
      try {
        let done = step("engine");
        await withTimeout(loadScript(PYODIDE + "pyodide.js"), "downloading the engine");
        const pyodide = await withTimeout(loadPyodide({ indexURL: PYODIDE }), "starting the engine");
        done();
        done = step("packages");
        await withTimeout(pyodide.loadPackage(["pydantic"], { messageCallback: () => {}, errorCallback: (m) => console.warn(m) }), "loading pydantic");
        done();
        done = step("app");
        const r = await withTimeout(fetch("livewire.zip", { cache: "no-cache" }), "downloading LIVEWIRE");
        if (!r.ok) throw new Error(`could not download livewire.zip (HTTP ${r.status})`);
        pyodide.unpackArchive(await r.arrayBuffer(), "zip", { extractDir: "/home/pyodide/livewire_app" });
        pyodide.runPython("import sys; sys.path.insert(0, '/home/pyodide/livewire_app')");
        const web = pyodide.pyimport("web");
        done();
        done = step("session");
        web.configure((sid, json) => {
          try { localStorage.setItem(SAVE_KEY, json); localStorage.setItem("lw.session", sid); } catch {}
        });
        const saved = localStorage.getItem(SAVE_KEY);
        let restored = 0;
        if (saved) {
          try { web.restore(saved); restored = JSON.parse(saved).turns.length; }
          catch (e) { localStorage.removeItem(SAVE_KEY); console.warn("saved session was unreadable and was discarded", e); }
        }
        el.querySelector('li[data-k="session"] span').textContent = restored
          ? `Restored your saved session (${restored} turn${restored === 1 ? "" : "s"})` : "No saved session: starting fresh";
        done();
        step("ready")();
        el.querySelector('li[data-k="ready"]').className = "ok";
        window.LW_ENGINE = {
          kind: "pyodide " + pyodide.version,
          socket: makeSocketClass(web),
          exportJson: (sid) => web.export(sid),
          // stop saving first, so an in-flight turn cannot write the old session back
          reset: () => { web.configure(null); localStorage.removeItem(SAVE_KEY); localStorage.removeItem("lw.session"); },
        };
        setTimeout(() => el.remove(), 350);
        resolve();
      } catch (e) {
        const li = current && el.querySelector(`li[data-k="${current}"]`);
        if (li) li.className = "bad";
        const box = el.querySelector(".err");
        box.querySelector(".msg").textContent = `Could not start the engine: ${e && e.message ? e.message : e}. ` +
          "Check your connection (the engine loads from cdn.jsdelivr.net) and retry.";
        box.style.display = "block";
      }
    };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
  });
})();
