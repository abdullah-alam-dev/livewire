import pytest

from livewire.protocol import (
    AsrFinal, BargeIn, ClientTimings, Hello, ProtocolError, TextInput, event, parse_client_message,
)


def test_parses_each_message_kind():
    assert isinstance(parse_client_message('{"type":"hello"}'), Hello)
    assert isinstance(parse_client_message({"type": "text_input", "text": "hi"}), TextInput)
    m = parse_client_message({"type": "asr_final", "text": "hi", "asr_ms": 120.5})
    assert isinstance(m, AsrFinal) and m.asr_ms == 120.5
    assert parse_client_message({"type": "barge_in", "trigger": "voice"}).trigger == "voice"
    assert isinstance(parse_client_message({"type": "barge_in"}), BargeIn)


@pytest.mark.parametrize("raw", [
    '{"type":"nope"}',                                   # unknown type
    '{"type":"text_input"}',                             # missing field
    '{"type":"text_input","text":"hi","extra":1}',       # unexpected field
    '{"type":"asr_final","text":"x","asr_ms":-5}',       # negative duration
    '{"type":"barge_in","trigger":"telepathy"}',          # bad enum
    'not json',
])
def test_rejects_malformed_messages(raw):
    with pytest.raises(ProtocolError):
        parse_client_message(raw)


def test_text_length_is_bounded():
    with pytest.raises(ProtocolError):
        parse_client_message({"type": "text_input", "text": "x" * 2001})


def test_client_timings_accepts_partial_reports():
    m = parse_client_message({"type": "client_timings", "turn_id": 3, "send_to_first_token_ms": 4.2})
    assert isinstance(m, ClientTimings) and m.e2e_ms is None


def test_server_event_types_are_closed():
    assert event("token", text="a") == {"type": "token", "text": "a"}
    with pytest.raises(ValueError):
        event("made_up")
