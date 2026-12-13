"""Graceful-degradation ladder: a pure decision over what is actually working.

Rungs, from richest to most basic — the conversation never dead-ends:

1. **voice in, speech out** – mic granted, speech recognition and synthesis work
2. **typed in**              – mic denied/missing or recognition unsupported/failed
3. **text out**              – speech synthesis unsupported or failed
4. **local brain**           – remote provider timed out / failed (or none configured)
5. **reconnecting**          – socket dropped; the client resumes the same session

Typed input + text output + local brain is the floor, and it needs nothing
but a browser and this server.
"""

from __future__ import annotations

from typing import Any

MIC_NOTICE = {
    "denied": "Microphone permission was denied, so typed input is active. Allow the mic in your "
              "browser's site settings to talk.",
    "unavailable": "No microphone is available, so typed input is active.",
}
ASR_NOTICE = {
    "unsupported": "This browser has no Web Speech recognition (Firefox, for example), so type to talk. "
                   "Replies still stream live.",
    "error": "Speech recognition failed, so input switched to typing.",
}
TTS_NOTICE = {
    "unsupported": "Speech synthesis is unavailable in this browser, so replies are text only.",
    "error": "Speech synthesis failed, so replies are text only.",
}


def decide(caps: dict[str, Any], brain: dict[str, Any], link: str = "connected") -> dict[str, Any]:
    """Return the active modalities, per-badge status and human-readable notices."""
    mic = caps.get("mic", "unknown")
    asr = caps.get("asr", "unsupported")
    tts = caps.get("tts", "unsupported")
    detail = caps.get("detail") or ""
    notices: list[str] = []

    voice_in = mic in ("granted", "unknown") and asr == "available"
    if mic in MIC_NOTICE:
        notices.append(MIC_NOTICE[mic])
    if asr in ASR_NOTICE:
        msg = ASR_NOTICE[asr]
        if asr == "error" and detail:
            msg = f"Speech recognition failed ({detail}), so input switched to typing."
        notices.append(msg)
    speech_out = tts == "available"
    if tts in TTS_NOTICE:
        notices.append(TTS_NOTICE[tts])
    brain_ok = not brain.get("degraded")
    if not brain_ok and brain.get("reason"):
        notices.append(f"The model provider failed ({brain['reason']}), so the local brain is answering.")
    elif brain.get("configured") is None and brain.get("reason"):
        notices.append(f"{brain['reason']}, so the local brain is answering.")

    rung = 1
    if not voice_in:
        rung = 2
    if not speech_out:
        rung = max(rung, 3)
    if not brain_ok:
        rung = max(rung, 4)
    if link != "connected":
        rung = 5

    return {
        "input": "voice" if voice_in else "typed",
        "output": "speech" if speech_out else "text",
        "brain": brain.get("active", "local"),
        "rung": rung,
        "badges": {
            "mic": "ok" if mic == "granted" else ("off" if mic == "unknown" else "fail"),
            "asr": "ok" if asr == "available" else "fail",
            "tts": "ok" if speech_out else "fail",
            "brain": "ok" if brain_ok else "fallback",
            "link": "ok" if link == "connected" else "fail",
        },
        "notices": notices,
    }


def changed(old: dict[str, Any] | None, new: dict[str, Any]) -> list[str]:
    """Which modality keys differ between two ladder decisions."""
    if old is None:
        return ["initial"]
    return [k for k in ("input", "output", "brain", "rung") if old.get(k) != new.get(k)] + [
        f"badge:{b}" for b in new["badges"] if old["badges"].get(b) != new["badges"][b]
    ]
