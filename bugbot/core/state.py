"""Bug-Bot execution lifecycle."""

from enum import Enum

from bugbot.core.errors import BugBotError


class RunState(str, Enum):
    PENDING = "pending"
    CLONING = "cloning"
    REPRODUCING = "reproducing"
    ANALYZING = "analyzing"
    PATCHING = "patching"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    FAILED = "failed"


TRANSITIONS = {
    RunState.PENDING: {RunState.CLONING, RunState.FAILED},
    RunState.CLONING: {RunState.REPRODUCING, RunState.FAILED},
    RunState.REPRODUCING: {RunState.ANALYZING, RunState.FAILED},
    RunState.ANALYZING: {RunState.PATCHING, RunState.FAILED},
    RunState.PATCHING: {RunState.VERIFYING, RunState.FAILED},
    RunState.VERIFYING: {RunState.PATCHING, RunState.COMPLETED, RunState.FAILED},
    RunState.COMPLETED: set(),
    RunState.FAILED: set(),
}


class RunLifecycle:
    def __init__(self):
        self.state = RunState.PENDING
        self.history = [self.state]

    def transition(self, new_state: RunState) -> None:
        if new_state is self.state:
            return  # retry within the same phase is not a transition
        if new_state not in TRANSITIONS[self.state]:
            raise BugBotError(
                f"Invalid transition: {self.state.value} -> {new_state.value}"
            )

        self.state = new_state
        self.history.append(new_state)
