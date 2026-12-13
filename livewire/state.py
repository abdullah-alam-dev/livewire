"""Conversation state machine: idle / listening / thinking / speaking / interrupted."""

from __future__ import annotations

from enum import Enum


class State(str, Enum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    INTERRUPTED = "interrupted"


S = State

#: Every legal transition. Anything else is a bug and raises.
TRANSITIONS: dict[State, frozenset[State]] = {
    S.IDLE: frozenset({S.LISTENING, S.THINKING}),
    # listening ends in a final transcript (thinking) or is cancelled (idle)
    S.LISTENING: frozenset({S.THINKING, S.IDLE}),
    # thinking: first token arrives (speaking), user barges in, or the reply is empty/failed
    S.THINKING: frozenset({S.SPEAKING, S.INTERRUPTED, S.IDLE}),
    # speaking: playback finishes (idle) or the user talks over it
    S.SPEAKING: frozenset({S.IDLE, S.INTERRUPTED}),
    # interrupted is transient: hand the floor back to the user
    S.INTERRUPTED: frozenset({S.LISTENING, S.THINKING, S.IDLE}),
}


class InvalidTransition(RuntimeError):
    pass


class StateMachine:
    def __init__(self) -> None:
        self.state: State = S.IDLE
        self.history: list[tuple[State, State]] = []

    def can(self, target: State) -> bool:
        return target in TRANSITIONS[self.state]

    def to(self, target: State) -> tuple[State, State]:
        if not self.can(target):
            raise InvalidTransition(f"{self.state.value} -> {target.value} is not allowed")
        prev, self.state = self.state, target
        self.history.append((prev, target))
        return prev, target

    @property
    def busy(self) -> bool:
        """True while a reply is being produced or played."""
        return self.state in (S.THINKING, S.SPEAKING)
