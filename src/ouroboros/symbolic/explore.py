"""Moves symbolic states between named stashes until they are used up.

A technique is something that looks at each state before it is stepped and
may send it to another stash. The order of work is fixed (the newest active
state first), every loop is bounded in steps, and nothing depends on time,
so a run repeats exactly.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Final

from ouroboros.symbolic.engine import Engine
from ouroboros.symbolic.state import State

ACTIVE: Final = "active"
FOUND: Final = "found"
AVOIDED: Final = "avoided"
ENDED: Final = "ended"
UNSAT: Final = "unsat"
UNCONSTRAINED: Final = "unconstrained"
CUT: Final = "cut"
RETURNED: Final = "returned"

# Looks at a state about to be stepped; gives the stash it goes to instead, or None.
Technique = Callable[[State], str | None]


def find(addresses: Iterable[int]) -> Technique:
    wanted = frozenset(addresses)
    return lambda state: FOUND if state.pc in wanted and state.at == 0 else None


def avoid(addresses: Iterable[int]) -> Technique:
    unwanted = frozenset(addresses)
    return lambda state: AVOIDED if state.pc in unwanted else None


def loop_bound(most: int) -> Technique:
    """Cuts a state that has entered the same block more than `most` times."""
    return lambda state: CUT if state.history.count(state.pc) > most else None


def length_limit(blocks: int) -> Technique:
    return lambda state: CUT if len(state.history) >= blocks else None


class Manager:
    def __init__(self, engine: Engine, start: State, techniques: Iterable[Technique] = ()) -> None:
        self.engine = engine
        self.techniques = list(techniques)
        self.stashes: dict[str, list[State]] = {
            name: []
            for name in (ACTIVE, FOUND, AVOIDED, ENDED, UNSAT, UNCONSTRAINED, CUT, RETURNED)
        }
        self.stashes[ACTIVE].append(start)
        # Why each ended state ended, in the order they ended.
        self.reasons: list[str] = []

    def run(self, steps: int = 10_000, until_found: int = 0) -> Manager:
        """Step states, depth first, for at most `steps` blocks."""
        active = self.stashes[ACTIVE]
        for _ in range(steps):
            if not active or (until_found and len(self.stashes[FOUND]) >= until_found):
                break
            state = active.pop()
            moved = next((to for t in self.techniques if (to := t(state)) is not None), None)
            if moved is not None:
                self.stashes[moved].append(state)
                continue
            after = self.engine.step(state)
            # The first successor is stepped first, so runs go the same way each time.
            active.extend(reversed(after.sat))
            self.stashes[UNSAT].extend(after.unsat)
            self.stashes[RETURNED].extend(after.returned)
            self.stashes[UNCONSTRAINED].extend(found for found, _ in after.unconstrained)
            for ended, reason in after.ended:
                self.stashes[ENDED].append(ended)
                self.reasons.append(reason)
        return self
