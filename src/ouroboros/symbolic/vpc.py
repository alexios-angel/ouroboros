"""The control flow of a function that runs as bytecode, after Pushan.

A virtualizing obfuscator turns a function into bytecode for a made-up
machine and ships an interpreter for it. Followed in the ordinary way, the
code shows the interpreter's loop (fetch, decode, dispatch, handler) and
nothing of the function. The function's own control flow is in how the
virtual program counter moves: the place that says which bytecode
instruction is next.

The design follows Sudhir et al., "Pushan: Trace-Free Deobfuscation of
Virtualization-Obfuscated Binaries" (NDSS 2027, arXiv:2603.18355), written
again here for this engine; none of its code is used. Three of its ideas
are in this module:

- A block is named by its address and by the virtual program counter it is
  entered with. The same handler reached for two bytecode instructions is
  two blocks, which is what brings the function's shape back.
- Nothing is asked about paths. Before each block the conditions gathered so
  far are dropped, so the solver is asked only whether a branch's own test
  can be true and can be false, and which values a computed jump's own
  expression can take. Each named block is walked once.
- A loop that runs a fixed number of times would be walked once and its exit
  never seen. When a block is reached again holding a different number in
  some place, that place is given an unknown there and the walk is done
  again, until no new place turns up.

The interpreter is not removed here: the result is the graph, and its
projection onto the virtual program counter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ouroboros.solver import expr as E
from ouroboros.solver.expr import Expr
from ouroboros.symbolic.engine import Engine
from ouroboros.symbolic.state import Place, State
from ouroboros.symbolic.summaries import Summaries

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis

# A block of the flat graph: its address, and the virtual program counter it
# is entered with (None where that is not a known number).
Node = tuple[int, int | None]


@dataclass(slots=True)
class FlatCFG:
    """What `recover` found. `complete` is False when a budget ran out or a
    computed jump could go anywhere, so blocks may be missing."""

    vpc: Place | None
    nodes: set[Node] = field(default_factory=set)
    edges: set[tuple[Node, Node]] = field(default_factory=set)
    complete: bool = True
    # How many times the walk was done before no new place needed an unknown.
    rounds: int = 0

    def virtual(self) -> set[tuple[int, int]]:
        """The moves of the virtual program counter: the function's own edges."""
        return {
            (a, b) for (_, a), (_, b) in self.edges if a is not None and b is not None and a != b
        }


def _pointer(analysis: Analysis, held: dict[Place, Expr], place: Place) -> int | None:
    """The pointer held at `place`, when every byte of it is a known number."""
    memory, where, offset = place
    values = []
    for index in range(analysis.language.default_space.size):
        part = held.get((memory, where, offset + index))
        if part is None or not part.is_const:
            return None
        values.append(part.const)
    return int.from_bytes(bytes(values), "big" if analysis.language.bigendian else "little")


def _engine() -> Engine:
    engine = Engine()
    engine.on_call = Summaries()
    return engine


def _places(analysis: Analysis, held: dict[Place, Expr]) -> list[Place]:
    """The registers and memory bytes among what a state holds; temporaries are left out."""
    spaces = analysis.language.spaces
    return [place for place in held if place[0] or spaces[place[1] or 0].name == "register"]


def find_vpc(analysis: Analysis, entry: int, blocks: int = 400) -> Place | None:
    """The register or stack slot that holds the virtual program counter, or None.

    The code is walked a little way from `entry`. The answer is the place
    that, at the starts of blocks, held the most different pointers into
    data the program cannot write: a pointer that moves through bytecode.
    """
    # ponytail: only a pointer kept whole in one place is found. A counter
    # added to a base, or one that moves between registers, needs the load
    # addresses watched instead (the paper's other finders).
    program = analysis.program
    size = analysis.language.default_space.size
    engine = _engine()
    start = State(analysis)
    start.pc = entry
    active = [start]
    seen: dict[Place, set[int]] = {}
    # A block is walked again only when some such pointer has moved, so a loop
    # of the program's own is walked once and its formulas stay small.
    walked: set[tuple[int, int, frozenset[tuple[Place, int]]]] = set()
    while active and len(walked) < blocks:
        state = active.pop(0)
        held = state.held()
        pointers = set()
        for place in _places(analysis, held):
            if place[2] % size:
                continue
            value = _pointer(analysis, held, place)
            segment = None if value is None else program.segment_at(value)
            if value is not None and segment and not segment.writable and not segment.executable:
                pointers.add((place, value))
                seen.setdefault(place, set()).add(value)
        key = (state.pc, state.at, frozenset(pointers))
        if key in walked:
            continue
        walked.add(key)
        state.path.clear()
        state.steps = 0
        active.extend(engine.step(state).sat)
    best = max(seen, key=lambda place: (len(seen[place]), place[0], -place[2]), default=None)
    return best if best is not None and len(seen[best]) >= 3 else None


def recover(
    analysis: Analysis,
    entry: int,
    vpc: Place | None = None,
    symbolize: bool = True,
    blocks: int = 20_000,
    rounds: int = 16,
) -> FlatCFG:
    """The flat graph of the function at `entry`, each block named with `vpc`.

    With `vpc` None every block is named by its address alone, which gives
    the ordinary graph. Calls of the program's own functions are followed;
    calls of imports are answered by their summaries.
    """
    program = analysis.program
    # A walked block: where the state is, and the virtual program counter.
    Key = tuple[int, int, int | None]
    unknowns: dict[Key, set[Place]] = {}
    found = FlatCFG(vpc)
    for done in range(1, rounds + 1):
        found.nodes, found.edges, found.complete, found.rounds = set(), set(), True, done
        engine = _engine()
        start = State(analysis)
        start.pc = entry
        work: list[tuple[Node | None, State]] = [(None, start)]
        first: dict[Key, dict[Place, Expr]] = {}
        grew = False
        while work:
            if len(first) >= blocks:
                found.complete = False
                break
            source, state = work.pop()
            held = state.held()
            counter = None if vpc is None else _pointer(analysis, held, vpc)
            row = program.execute(
                "SELECT start FROM blocks WHERE start <= ? AND stop > ?", (state.pc, state.pc)
            ).fetchone()
            node = (state.pc if row is None else row[0], counter)
            key = (state.pc, state.at, counter)
            found.nodes.add(node)
            # A state part-way through a block is the rest of that block, not an edge.
            if source is not None and (source != node or (state.pc, state.at) == (node[0], 0)):
                found.edges.add((source, node))
            if key in first:
                if symbolize:
                    # Walked already. A place that held a number then and holds
                    # something else now gets an unknown the next time round.
                    # ponytail: a place this state never touched is taken to
                    # agree, since the bytecode itself is such a place.
                    was = first[key]
                    new = {
                        place
                        for place in _places(analysis, held)
                        if (old := was.get(place)) is not None
                        and old.is_const
                        and held[place] is not old
                    }
                    if new:
                        unknowns.setdefault(key, set()).update(new)
                        grew = True
                continue
            for place in sorted(unknowns.get(key, ()), key=str):
                memory, where, offset = place
                name = f"vpc_{key[0]:x}_{key[1]}_{key[2]}_{int(memory)}_{where}_{offset}"
                state.put(place, E.var(name, 8))
            first[key] = state.held() if symbolize else {}
            # No path is carried: each test and each computed target is asked alone.
            state.path.clear()
            state.steps = 0
            after = engine.step(state)
            work.extend((node, following) for following in reversed(after.sat))
            if after.unconstrained or any(reason != "exit" for _, reason in after.ended):
                found.complete = False
        if not grew:
            return found
    found.complete = False
    return found
