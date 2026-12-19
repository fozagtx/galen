"""Burr state machine. Each Burr action is a state's work; transitions come from the single legal-transition table.
The driver's request ("requested") must match a graph edge or the move is refused (R1)."""
from __future__ import annotations

from burr.core import ApplicationBuilder, State, action, expr

from .transitions import STATES, TRANSITIONS


def build_app(work):
    """work(name) -> None performs the state's work (side effects on the run); returns a Burr application at IDLE."""
    def mk(name):
        @action(reads=["requested"], writes=["last"])
        def _fn(state: State) -> State:
            work(name)
            return state.update(last=name)
        return _fn

    edges = [(a, b, expr(f"requested == '{b}'")) for a, tos in TRANSITIONS.items() for b in tos]
    return (ApplicationBuilder().with_actions(**{s: mk(s) for s in STATES}).with_transitions(*edges)
            .with_state(requested=None, last=None).with_entrypoint("IDLE").build())


def graph_legal(app, target: str) -> bool:
    """Ask Burr whether `target` is the next action from the current state."""
    app.update_state(app.state.update(requested=target))
    nxt = app.get_next_action()
    return nxt is not None and nxt.name == target


def advance(app, target: str) -> bool:
    if not graph_legal(app, target):
        app.update_state(app.state.update(requested=None))
        return False
    app.step()
    app.update_state(app.state.update(requested=None))
    return True
