"""Moves symbolic states between named stashes until they are used up.

A technique is something that looks at each state before it is stepped and
may send it to another stash. The order of work is fixed (the newest active
state first), every loop is bounded in steps, and nothing depends on time,
so a run repeats exactly.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable, Sequence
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

# Picks which of the waiting active states to step next; gives its index.
Selector = Callable[[list[State]], int]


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


def slice_only(blocks: Iterable[int]) -> Technique:
    """Cuts a state about to step a block outside `blocks`, so only a slice runs."""
    inside = frozenset(blocks)
    return lambda state: None if state.pc in inside else CUT


def follow_trace(trace: Sequence[int]) -> Technique:
    """Cuts a state whose next block leaves a recorded run of block addresses.

    `state.history` is the blocks already stepped, so the block about to run is
    trace position `len(state.history)`; a state that has run the whole trace is
    left to end on its own.
    """
    path = tuple(trace)

    def technique(state: State) -> str | None:
        step = len(state.history)
        return CUT if step < len(path) and state.pc != path[step] else None

    return technique


# The default order: depth first, newest active state first (as run always did).
def newest(active: list[State]) -> int:
    return len(active) - 1


def random_order(seed: int) -> Selector:
    """Picks a waiting state at random, repeatably from `seed`."""
    rng = random.Random(seed)
    return lambda active: rng.randrange(len(active))


def unique_first() -> Selector:
    """Prefers the newest waiting state whose block has not been stepped before."""
    seen: set[int] = set()

    def select(active: list[State]) -> int:
        index = next(
            (i for i in range(len(active) - 1, -1, -1) if active[i].pc not in seen),
            len(active) - 1,
        )
        seen.add(active[index].pc)
        return index

    return select


class Manager:
    def __init__(
        self,
        engine: Engine,
        start: State,
        techniques: Iterable[Technique] = (),
        select: Selector = newest,
    ) -> None:
        self.engine = engine
        self.techniques = list(techniques)
        self.select = select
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
            state = active.pop(self.select(active))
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
