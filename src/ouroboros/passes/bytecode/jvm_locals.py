"""Tells the variables of a Java method apart, which share its numbered locals.

A compiler gives a local that is no longer needed to the next variable, of whatever type. Two
instructions with one number are of one variable where a value may go from one to the other:
the stores a load may read are one, and all that load any of them. A handler may be entered
from anywhere in what it guards, so what it loads may come from every store to that local.
"""

from __future__ import annotations

from collections.abc import Hashable, Mapping
from functools import reduce

from xdsl.ir import Block, Operation, Region

from ouroboros.dialects.bytecode import StackInstruction
from ouroboros.passes.graph.dominance import successors
from ouroboros.passes.graph.joined import Joined

# The letter the instructions for each type begin with; those for any other begin with an a.
LETTERS = {**dict.fromkeys("ZBCSI", "i"), "J": "l", "F": "f", "D": "d"}

# For each local, what may have put the value there: instructions, or what the method starts
# with, which is known by the local's number.
type Held = dict[int, frozenset[Hashable]]
NOTHING: frozenset[Hashable] = frozenset()


def plain(op: StackInstruction) -> tuple[str, str]:
    """The name of an instruction without what says which local or number it is for, and
    that: `iload_1` is `iload` of `1`."""
    name, argument = op.mnemonic.data, op.argument.data
    head, _, last = name.partition("_")
    return (head, last) if last.isdigit() or last == "m1" else (name, argument)


def local_of(op: Operation) -> int | None:
    """The local an instruction loads, stores or steps; None for any other."""
    if not isinstance(op, StackInstruction):
        return None
    name, argument = plain(op)
    if name != "iinc" and name[1:] not in ("load", "store"):
        return None
    return int(argument.split()[0])


def stores(op: Operation) -> bool:
    return isinstance(op, StackInstruction) and plain(op)[0][1:] == "store"


def sets(op: Operation) -> bool:
    """Whether an instruction puts something in a local: a store, or a step of a counter."""
    return stores(op) or (isinstance(op, StackInstruction) and op.mnemonic.data == "iinc")


def merged(one: Held, other: Held) -> Held:
    """What the locals hold where two ways meet."""
    return {slot: one.get(slot, NOTHING) | other.get(slot, NOTHING) for slot in one | other}


class Locals:
    """The variables of one method. Each is known by a key, which is the same for all the
    instructions that are of one variable. `given` has the type in each local the method starts
    with something in, and `handlers` each handler with the block it is gone to from."""

    def __init__(
        self, body: Region, given: Mapping[int, str], handlers: Mapping[Block, Block]
    ) -> None:
        self.given = given
        self.joined = Joined()
        first = body.blocks.first
        assert first is not None
        start: Held = {slot: frozenset((slot,)) for slot in given}
        # All that is ever put in each local.
        self.everywhere = start
        for op in filter(sets, body.walk()):
            slot = local_of(op)
            assert slot is not None
            self.everywhere = merged(self.everywhere, {slot: frozenset((op,))})
        entering = self._entering({first: start, **dict.fromkeys(handlers, self.everywhere)})
        for block, held in entering.items():
            self._followed(block, held, joins=True)
        needed = self._needed(body) if handlers else {}
        # The variables that a handler reads and that the tree would show it another value of.
        self.exposed = {
            key
            for handler, gate in handlers.items()
            for slot, keys in needed[handler].items()
            if entering[gate].get(slot) != self.everywhere.get(slot)
            for key in keys
        }

    def key(self, op: Hashable) -> Hashable:
        """The variable of an instruction, or of a local the method starts with."""
        return self.joined.find(op)

    def _entering(self, found: dict[Block, Held]) -> dict[Block, Held]:
        """What each block finds in the locals, from what the first and the handlers do."""
        work = list(found)
        while work:
            block = work.pop()
            left = self._followed(block, found[block])
            ways = {to: merged(found.get(to, {}), left) for to in successors(block)}
            changed = {to: held for to, held in ways.items() if held != found.get(to)}
            found.update(changed)
            work += changed
        return found

    def _followed(self, block: Block, held: Held, joins: bool = False) -> Held:
        """What the locals hold where a block ends, from what they do where it starts; with
        `joins`, what reads one is made one with what it may read."""
        held = dict(held)
        for op in block.ops:
            slot = local_of(op)
            if joins and slot is not None and not stores(op):
                self._join(op, held.get(slot, NOTHING))
            if slot is not None and sets(op):
                held[slot] = frozenset((op,))
        return held

    def _join(self, op: Operation, sources: frozenset[Hashable]) -> None:
        for source in sources:
            if self._letter(source) == self._letter(op):
                self.joined.join(source, op)

    def _letter(self, source: Hashable) -> str:
        """The letter of the instructions for what is in a local: one number may be of an
        object on one way and of a number on another."""
        if isinstance(source, StackInstruction):
            return plain(source)[0][0]
        assert isinstance(source, int)
        return LETTERS.get(self.given[source], "a")

    def _needed(self, body: Region) -> dict[Block, Held]:
        """The locals that are read from the start of each block on before they are set, each
        with the variables it is read as."""
        needed: dict[Block, Held] = {block: {} for block in body.blocks}
        changed = True
        while changed:
            changed = False
            for block in reversed(list(body.blocks)):
                after = reduce(merged, (needed[to] for to in successors(block)), {})
                found = self._needed_before(block, after)
                changed |= found != needed[block]
                needed[block] = found
        return needed

    def _needed_before(self, block: Block, after: Held) -> Held:
        found = dict(after)
        for op in reversed(list(block.ops)):
            slot = local_of(op)
            if slot is not None and stores(op):
                found.pop(slot, None)
            elif slot is not None:
                found[slot] = found.get(slot, NOTHING) | {self.key(op)}
        return found
