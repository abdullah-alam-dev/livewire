"""Build the static GitHub Pages site: the same index.html, plus the Python engine for Pyodide.

    python scripts/build_site.py [out_dir]        # default: site/

Output: index.html (boot.js injected), boot.js, livewire.zip (livewire/*.py + web.py),
version.json (commit + build time), .nojekyll.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE_SKIP = {"bench.py"}  # needs a real socket client; not part of the in-browser engine


def commit() -> str:
    sha = os.environ.get("GITHUB_SHA")
    if sha:
        return sha
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def build(out: Path) -> Path:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    marker = "</head>"
    assert html.count(marker) == 1, "index.html must have exactly one </head>"
    html = html.replace(marker, '<script src="boot.js"></script>\n' + marker)
    (out / "index.html").write_text(html, encoding="utf-8")
    shutil.copy(ROOT / "static" / "boot.js", out / "boot.js")
    with zipfile.ZipFile(out / "livewire.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.write(ROOT / "web.py", "web.py")
        for f in sorted((ROOT / "livewire").glob("*.py")):
            if f.name not in ENGINE_SKIP:
                z.write(f, f"livewire/{f.name}")
    (out / "version.json").write_text(json.dumps({
        "commit": commit(),
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }), encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    return out


if __name__ == "__main__":
    out = build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "site")
    print(f"built {out}: " + ", ".join(sorted(p.name for p in out.iterdir())))
