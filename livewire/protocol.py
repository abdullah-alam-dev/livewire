"""Typed WebSocket protocol.

Server -> client events are plain dicts built by :func:`event`; each carries a
monotonically increasing ``seq`` assigned by the session so a reconnecting
client can ask for everything it missed.

Client -> server messages are validated with pydantic into one of the
``ClientMessage`` models below. Anything malformed is rejected with an
``error`` event instead of crashing the socket.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

PROTOCOL_VERSION = 1

# ---------------------------------------------------------------------------
# Server -> client event types
# ---------------------------------------------------------------------------
SERVER_EVENTS = frozenset(
    {
        "session",  # handshake result (new or resumed session + snapshot)
        "state",  # state-machine transition
        "partial_transcript",
        "final_transcript",
        "token",
        "sentence",
        "tts_start",
        "turn_end",
        "metrics",  # merged per-turn metrics + session percentiles
        "degradation",
        "error",
        "pong",
    }
)


def event(type_: str, **payload: Any) -> dict[str, Any]:
    """Build a server event. ``seq`` is filled in by the session on emit."""
    if type_ not in SERVER_EVENTS:
        raise ValueError(f"unknown server event type: {type_}")
    return {"type": type_, **payload}


# ---------------------------------------------------------------------------
# Client -> server messages
# ---------------------------------------------------------------------------
_TEXT = Annotated[str, Field(max_length=2000)]


class _Msg(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Hello(_Msg):
    type: Literal["hello"]
    session_id: str | None = None
    last_seq: int = 0
    protocol: int = PROTOCOL_VERSION


class Caps(_Msg):
    """Client capability report — drives the degradation ladder."""

    type: Literal["caps"]
    mic: Literal["granted", "denied", "unavailable", "unknown"] = "unknown"
    asr: Literal["available", "unsupported", "error"] = "unsupported"
    tts: Literal["available", "unsupported", "error"] = "unsupported"
    detail: _TEXT = ""


class ListenStart(_Msg):
    type: Literal["listen_start"]


class ListenCancel(_Msg):
    type: Literal["listen_cancel"]


class AsrPartial(_Msg):
    type: Literal["asr_partial"]
    text: _TEXT


class AsrFinal(_Msg):
    type: Literal["asr_final"]
    text: _TEXT
    # client-clock milliseconds: speech end -> recogniser final result
    asr_ms: float | None = Field(default=None, ge=0)


class TextInput(_Msg):
    type: Literal["text_input"]
    text: _TEXT


class BargeIn(_Msg):
    type: Literal["barge_in"]
    turn_id: int | None = None
    trigger: Literal["voice", "button", "typed"] = "button"


class TtsStarted(_Msg):
    type: Literal["tts_started"]
    turn_id: int


class PlaybackDone(_Msg):
    type: Literal["playback_done"]
    turn_id: int


class ClientTimings(_Msg):
    """Durations measured on the client clock (ms). Never mixed with server clock."""

    type: Literal["client_timings"]
    turn_id: int
    send_to_first_token_ms: float | None = Field(default=None, ge=0)
    send_to_tts_start_ms: float | None = Field(default=None, ge=0)
    # end of user input (speech end for voice, send for typed) -> first output
    e2e_ms: float | None = Field(default=None, ge=0)
    first_output: Literal["audio", "text"] | None = None


class Ping(_Msg):
    type: Literal["ping"]
    t: float = 0


ClientMessage = Annotated[
    Union[
        Hello,
        Caps,
        ListenStart,
        ListenCancel,
        AsrPartial,
        AsrFinal,
        TextInput,
        BargeIn,
        TtsStarted,
        PlaybackDone,
        ClientTimings,
        Ping,
    ],
    Field(discriminator="type"),
]

_adapter: TypeAdapter[Any] = TypeAdapter(ClientMessage)


class ProtocolError(ValueError):
    pass


def parse_client_message(raw: str | bytes | dict[str, Any]) -> Any:
    """Parse and validate one client message, raising :class:`ProtocolError`."""
    try:
        if isinstance(raw, dict):
            return _adapter.validate_python(raw)
        return _adapter.validate_json(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(p) for p in first.get("loc", ()))
        raise ProtocolError(f"invalid message ({loc}: {first.get('msg')})") from None
