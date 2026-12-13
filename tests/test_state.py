import pytest

from livewire.state import TRANSITIONS, InvalidTransition, State, StateMachine

S = State


def test_happy_path_voice_turn():
    sm = StateMachine()
    for s in (S.LISTENING, S.THINKING, S.SPEAKING, S.IDLE):
        sm.to(s)
    assert [b for _, b in sm.history] == [S.LISTENING, S.THINKING, S.SPEAKING, S.IDLE]


def test_barge_in_path_returns_to_listening():
    sm = StateMachine()
    sm.to(S.THINKING); sm.to(S.SPEAKING)
    assert sm.busy
    sm.to(S.INTERRUPTED); sm.to(S.LISTENING)
    assert sm.state is S.LISTENING and not sm.busy


@pytest.mark.parametrize("path", [
    (S.SPEAKING,),                    # idle cannot speak without thinking
    (S.INTERRUPTED,),                 # nothing to interrupt
    (S.LISTENING, S.SPEAKING),        # must think first
    (S.THINKING, S.LISTENING),        # must go through interrupted
])
def test_illegal_transitions_raise(path):
    sm = StateMachine()
    with pytest.raises(InvalidTransition):
        for s in path:
            sm.to(s)


def test_every_state_can_reach_idle():
    for s in State:
        seen, frontier = {s}, [s]
        while frontier:
            for nxt in TRANSITIONS[frontier.pop()]:
                if nxt not in seen:
                    seen.add(nxt); frontier.append(nxt)
        assert S.IDLE in seen or s is S.IDLE
