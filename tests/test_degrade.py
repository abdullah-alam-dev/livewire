from livewire.degrade import changed, decide

OK_BRAIN = {"configured": None, "active": "local", "degraded": False, "reason": None}
FULL = {"mic": "granted", "asr": "available", "tts": "available"}


def test_full_voice_is_rung_one():
    d = decide(FULL, OK_BRAIN)
    assert (d["input"], d["output"], d["rung"], d["notices"]) == ("voice", "speech", 1, [])


def test_mic_denied_falls_to_typed_with_notice():
    d = decide({**FULL, "mic": "denied"}, OK_BRAIN)
    assert d["input"] == "typed" and d["output"] == "speech" and d["rung"] == 2
    assert "denied" in d["notices"][0] and d["badges"]["mic"] == "fail"


def test_no_speech_api_is_typed_in_text_out():
    d = decide({"mic": "unknown", "asr": "unsupported", "tts": "unsupported"}, OK_BRAIN)
    assert (d["input"], d["output"], d["rung"]) == ("typed", "text", 3)
    assert any("Firefox" in n for n in d["notices"])


def test_provider_failure_switches_brain_badge():
    brain = {"configured": "gemini", "active": "local", "degraded": True, "reason": "gemini HTTP 503"}
    d = decide(FULL, brain)
    assert d["brain"] == "local" and d["badges"]["brain"] == "fallback" and d["rung"] == 4
    assert "gemini HTTP 503" in d["notices"][0]


def test_socket_drop_is_top_rung_and_changes_are_reported():
    a = decide(FULL, OK_BRAIN)
    b = decide(FULL, OK_BRAIN, link="reconnecting")
    assert b["rung"] == 5 and b["badges"]["link"] == "fail"
    assert changed(a, b) == ["rung", "badge:link"] and changed(None, a) == ["initial"]
