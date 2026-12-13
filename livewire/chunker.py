"""Incremental sentence chunker: feed streamed tokens, get complete sentences out.

Speech synthesis starts on the first complete sentence instead of waiting for
the whole reply. A sentence ends at ``.``, ``!`` or ``?`` (optionally followed
by closing quotes/brackets) *followed by whitespace* — so decimals like 3.14,
and common abbreviations like "e.g." or "Dr." do not split.
"""

from __future__ import annotations

import re

ABBREVIATIONS = frozenset(
    {"e.g.", "i.e.", "etc.", "vs.", "mr.", "mrs.", "ms.", "dr.", "prof.", "st.", "no.", "approx.", "u.s."}
)
_END = re.compile(r"[.!?]+[\"')\]]*(?=\s)")


class SentenceChunker:
    def __init__(self, min_chars: int = 2) -> None:
        self.buf = ""
        self.min_chars = min_chars

    def feed(self, token: str) -> list[str]:
        """Add a token; return any sentences that are now complete."""
        self.buf += token
        out: list[str] = []
        pos = 0
        for m in _END.finditer(self.buf):
            end = m.end()
            candidate = self.buf[pos:end].strip()
            last_word = candidate.rsplit(None, 1)[-1].lower() if candidate else ""
            if last_word in ABBREVIATIONS or len(candidate) < self.min_chars:
                continue
            out.append(candidate)
            pos = end
        if pos:
            self.buf = self.buf[pos:]
        return out

    def flush(self) -> str | None:
        """Return whatever is left (a final sentence without trailing whitespace)."""
        rest, self.buf = self.buf.strip(), ""
        return rest or None
