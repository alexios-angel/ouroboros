"""Gives a loop its one test back.

A compiler writes `while (t) { ... }` as `if (t) do { ... } while (t);`, and works each of
the two tests out from what it knows there: the first of what the loop starts with, the
second of what the next turn goes on with. Here the test is made once, of what the loop goes
round with, in a block of its own that the loop starts at. What the test is, is guessed: it
is one of the two, with each value that is handed to the loop there written as what it is in
the new block. The guess stands where the solver shows that on every way in it comes out as
the test on that way did, and that what follows the loop is handed the same.

A loop tested at its end alone gets a block for its test too. The values for the next turn
are set by then, so the test and what follows the loop read those.

A loop that begins with its test begins with nothing else. What is worked out for the test and
read after it as well is worked out again where it is read, so that nothing has to be set
before the loop can be left.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from xdsl.dialects import cf
from xdsl.ir import Block, Operation, Region, SSAValue, Use
from xdsl.traits import Pure

from ouroboros.core.bits import mask
from ouroboros.dialects.high import ArrayIndexOp, FieldAccessOp, PtrCastOp, SymbolOp
from ouroboros.dialects.pcode import (
    NUMBER_OF,
    BoolOp,
    Compute,
    ConstOp,
    LoadOp,
    compute,
    constant,
    size_of,
)
from ouroboros.passes.graph.dominance import DominatorTree
from ouroboros.passes.graph.edges import Edge, bits_of, predecessors, successor_edges
from ouroboros.passes.pcode.statements import CASTS
from ouroboros.sleigh.types import OPCODE_NUMBERS, OPCODES
from ouroboros.solver import expr as E
from ouroboros.solver.expr import Expr
from ouroboros.solver.solve import UNSAT, PythonSolver, check
from ouroboros.symbolic import semantics

# How many of the operations nearest to a loop's tests the solver is told of.
FOLLOWED = 200
# How many operations may be worked out again so that a loop's test stands alone.
AGAIN = 10
_DIVIDES = frozenset({"INT_DIV", "INT_SDIV", "INT_REM", "INT_SREM"})
_EQUALS = frozenset({"INT_EQUAL", "INT_NOTEQUAL"})
_WIDENS = frozenset({"INT_ZEXT", "INT_SEXT"})

# Says what a value is to the solver.
Reader = Callable[[SSAValue], Expr]


def named(op: Operation) -> str:
    """The name p-code has for a computation, or none."""
    return OPCODES[NUMBER_OF[type(op)]] if type(op) in NUMBER_OF else ""


def home(value: SSAValue) -> Block | None:
    """The block a value comes from."""
    return value.owner if isinstance(value.owner, Block) else value.owner.parent


# What the solver is told


def near(roots: Iterable[SSAValue]) -> set[Operation]:
    """The operations that work `roots` out, the nearest of them where there are many."""
    found: set[Operation] = set()
    work = deque(roots)
    while work and len(found) < FOLLOWED:
        op = work.popleft().owner
        if isinstance(op, Block) or op in found:
            continue
        if isinstance(op, LoadOp) or op.has_trait(Pure):
            found.add(op)
            work += op.operands
    return found


def last_loads(block: Block) -> Iterator[LoadOp]:
    """The loads of a block that would give the same at its end."""
    op = block.last_op
    while op is not None and (op.next_op is None or op.has_trait(Pure) or isinstance(op, LoadOp)):
        if isinstance(op, LoadOp):
            yield op
        op = op.prev_op


def worked_out(op: Operation, inputs: Sequence[Expr], bits: int) -> Expr | None:
    """What an operation gives of `inputs`, or None where the solver is not told."""
    if isinstance(op, BoolOp):
        return E.ne(inputs[0], E.const(0, inputs[0].width))
    if isinstance(op, PtrCastOp):
        return inputs[0]
    if isinstance(op, FieldAccessOp):
        return E.add(inputs[0], E.const(op.offset.data, bits))
    if isinstance(op, ArrayIndexOp):
        return E.add(inputs[0], E.mul(inputs[1], E.const(op.scale.data, bits)))
    if type(op) not in NUMBER_OF:
        return None
    return semantics.compute(NUMBER_OF[type(op)], inputs, bits)


class Meaning:
    """What values are to the solver on each of the `ways` to the start of a loop, and, where
    None is given for the way, as a turn of the loop began. What it is not told of is an
    unknown."""

    def __init__(self, ways: Sequence[Way]) -> None:
        handed = [value for way in ways for value in (*way.handed, *way.past.operands)]
        self.followed = near([*(way.test for way in ways), *handed])
        # The loads that give what memory holds at the test of a way. To the test at a loop's
        # end one from before the loop is not among them, as the loop may have written there.
        self.latest: dict[Way | None, set[LoadOp]] = {None: set()}
        self.latest.update((way, set(last_loads(way.side.source))) for way in ways)
        self.names: dict[object, str] = {}

    def reader(self, way: Way | None, given: Mapping[SSAValue, Expr]) -> Reader:
        """What each value is on a way, where those in `given` are known."""
        known = dict(given)

        def read(value: SSAValue) -> Expr:
            if value not in known:
                known[value] = self.meant(value, read, way)
            return known[value]

        return read

    def unknown(self, key: object, bits: int) -> Expr:
        return E.var(self.names.setdefault((key, bits), f"v{len(self.names)}"), bits)

    def meant(self, value: SSAValue, read: Reader, way: Way | None) -> Expr:
        op, bits = value.owner, bits_of(value)
        if isinstance(op, ConstOp):
            return E.const(op.number, bits)
        if isinstance(op, SymbolOp):
            return E.const(op.address.data, bits)
        # An operation in no block is one made for a new one.
        if isinstance(op, Block) or (op.parent is not None and op not in self.followed):
            return self.unknown(value, bits)
        inputs = [read(operand) for operand in op.operands]
        if isinstance(op, LoadOp):
            late = op.parent is None or op in self.latest[way]
            return self.unknown((way, inputs[0].number) if late else value, bits)
        found = worked_out(op, inputs, bits)
        if found is None:
            # The same computation of the same values gives the same.
            numbers = (part.number for part in inputs)
            return self.unknown((op.name, tuple(op.properties.items()), *numbers), bits)
        return found


def surely(claim: Expr, assumed: Iterable[Expr]) -> bool:
    """Whether `claim` holds wherever all of what is assumed does."""
    # The solver that is always there, so that the output is the same on every machine.
    return check([E.not_(claim), *assumed], solver=PythonSolver.name).status == UNSAT


# Loops


@dataclass(eq=False, slots=True)
class Loop:
    """The block a loop starts at, all its blocks, and the ways to its start."""

    head: Block
    body: set[Block]
    into: list[Edge]
    back: list[Edge]


def loop_of(head: Block, tree: DominatorTree) -> Loop | None:
    """The loop that starts at `head`, if one does."""
    edges = predecessors(head)
    back = [e for e in edges if e.source is head or tree.properly_dominates(head, e.source)]
    body = {head}
    work = [edge.source for edge in back]
    while work:
        block = work.pop()
        if block not in body:
            body.add(block)
            work += [edge.source for edge in predecessors(block)]
    return Loop(head, body, [e for e in edges if e not in back], back) if back else None


@dataclass(eq=False, slots=True)
class Way:
    """A way from a test to the start of a loop: the side of the test it is, a block that is
    on no other way, if there is one between, and what the loop is handed. The way past the
    loop may go through a block of its own as well."""

    side: Edge
    passed: Block | None
    handed: tuple[SSAValue, ...]
    out: Block | None = None

    @property
    def past(self) -> Edge:
        """The other side of the test."""
        if self.out is not None:
            return Edge(self.out, 0)
        return Edge(self.side.source, 1 - self.side.index)

    @property
    def ends(self) -> dict[Block, Block | None]:
        """Where the other side of the test leads, by the block it goes through, if any."""
        first = Edge(self.side.source, 1 - self.side.index).successor
        found: dict[Block, Block | None] = {first: None}
        if isinstance(first.last_op, cf.BranchOp) and gone_through(first):
            found.setdefault(first.last_op.successor, first)
        return found

    @property
    def numbers(self) -> list[int]:
        """Which of what the loop is handed are plain numbers."""
        return [at for at, value in enumerate(self.handed) if constant(value) is not None]

    @property
    def test(self) -> SSAValue:
        last = self.side.source.last_op
        assert isinstance(last, cf.ConditionalBranchOp)
        return last.cond


def harmless(op: Operation) -> bool:
    """Whether an operation may be worked out where it was not before."""
    if named(op) not in _DIVIDES:
        return op.has_trait(Pure)
    # A processor stops at a division by 0, and at one of the smallest number by -1.
    by = constant(op.operands[1])
    return by is not None and 0 < by < mask(bits_of(op.operands[1]))


def way_of(edge: Edge) -> Way | None:
    """The way that ends with `edge`, if it comes from a test."""
    block = edge.source
    if isinstance(block.last_op, cf.ConditionalBranchOp):
        return Way(edge, None, edge.operands)
    if not isinstance(block.last_op, cf.BranchOp):
        return None
    return Way(predecessors(block)[0], block, edge.operands) if gone_through(block) else None


def gone_through(block: Block) -> bool:
    """Whether a block is only come to from one side of a test, and what it works out may be
    worked out before that."""
    before = predecessors(block)
    alone = len(before) == 1 and isinstance(before[0].source.last_op, cf.ConditionalBranchOp)
    return alone and all(op is block.last_op or harmless(op) for op in block.ops)


def meet(ways: Sequence[Way]) -> bool:
    """Whether what the ways go to past the loop is one block, each through a block of its
    own where it takes that."""
    ends = [way.ends for way in ways]
    shared = next((block for block in ends[0] if all(block in each for each in ends)), None)
    if shared is None:
        return False
    for way, each in zip(ways, ends, strict=True):
        way.out = each[shared]
    return True


# The block of the test


def turned(test: Expr, side: int) -> Expr:
    """That control takes a side of a test: the first where it holds."""
    return E.not_(test) if side else test


class Gate:
    """The block of a loop's one test. It reads what the loop goes round with, and where it
    comes `after` the loop's last block, what is worked out in the loop as well. A place that
    several ways come to is seen as a loop that nothing goes back to the start of."""

    test: SSAValue
    # The side of the test the loop is on, and what is known where control leaves the loop.
    side: int
    left: list[list[Expr]]

    def __init__(self, loop: Loop, ways: Sequence[Way], after: bool = False) -> None:
        self.loop = loop
        self.ways = ways
        self.after = after
        self.block = Block(arg_types=[argument.type for argument in loop.head.args])
        self.ops: list[Operation] = []
        self.meaning = Meaning(ways)
        self.read = {way: self.meaning.reader(way, {}) for way in (None, *ways)}

    def seen(self, value: SSAValue, way: Way | None) -> Expr:
        """What a value of the block is on a way to it, or as a turn of the loop began."""
        handed = self.loop.head.args if way is None else way.handed
        given: dict[SSAValue, Expr] = {}
        given.update(zip(self.block.args, map(self.read[way], handed), strict=True))
        return self.meaning.reader(way, given)(value)

    def guesses(self, values: Sequence[SSAValue]) -> Iterator[tuple[Way, SSAValue]]:
        """What the value that is `values[k]` on way `k` may be in the block, with the way
        the guess comes from. The operations of the one that is kept are the block's."""
        asked = zip(self.ways, values, strict=True)
        tries = ((way, value, number) for way, value in asked for number in (None, *way.numbers))
        for way, value, number in tries:
            before = len(self.ops)
            made = Guess(self, way, number).of(value)
            if made is not None:
                yield way, made
            self.forget(before)

    def forget(self, kept: int = 0) -> None:
        """Take back the operations made after the first `kept`."""
        for op in reversed(self.ops[kept:]):
            op.erase()
        del self.ops[kept:]

    def agrees(
        self, value: SSAValue, wanted: Iterable[Expr], assumed: Iterable[Sequence[Expr]]
    ) -> bool:
        """Whether a value of the block is `wanted[k]` on each way `k`, where `assumed[k]`
        holds."""
        return all(
            surely(E.eq(self.seen(value, way), expected), known)
            for way, expected, known in zip(self.ways, wanted, assumed, strict=True)
        )

    def finds_test(self) -> bool:
        """Find the test that every way shares."""
        onward = [turned(self.read[way](way.test), way.side.index) for way in self.ways]
        for found, test in self.guesses([way.test for way in self.ways]):
            side = found.side.index
            # A turn began with the test holding.
            turn = turned(self.seen(test, None), side)
            turns = self.loop.body if self.loop.back else ()
            assumed = [[turn] if way.side.source in turns else [] for way in self.ways]
            if self.agrees(test, [turned(on, side) for on in onward], assumed):
                self.test, self.side = test, side
                self.left = [[*a, E.not_(on)] for a, on in zip(assumed, onward, strict=True)]
                return True
        return False

    def finds_past(self) -> list[SSAValue] | None:
        """What is handed past the loop, on every way the same."""
        found: list[SSAValue] = []
        for values in zip(*(way.past.operands for way in self.ways), strict=True):
            wanted = [self.read[way](value) for way, value in zip(self.ways, values, strict=True)]
            guesses = self.guesses(values)
            made = next((made for _, made in guesses if self.agrees(made, wanted, self.left)), None)
            if made is None:
                return None
            found.append(made)
        return found

    def joins(self) -> bool:
        """Do the tests of all ways in the block, where they are the same; whether they are."""
        past = self.finds_past() if self.finds_test() else None
        if past is None:
            self.forget()
            return False
        self.put(past)
        return True

    def put(self, past: Sequence[SSAValue]) -> None:
        """Send every way through the block, and from there on into the loop or past it."""
        head = self.loop.head
        region = head.parent
        assert region is not None
        kept = self.after or not self.loop.back
        ends = [(head, self.block.args if kept else ()), (self.ways[0].past.successor, past)]
        (then, given), (otherwise, others) = reversed(ends) if self.side else ends
        branch = cf.ConditionalBranchOp(self.test, then, given, otherwise, others)
        self.block.add_ops([*self.ops, branch])
        region.insert_block_before(self.block, head)
        for way in self.ways:
            self.lead_here(way, region)
            self.clear(way)

    def lead_here(self, way: Way, region: Region) -> None:
        """Have a way go to the block, what is worked out on it worked out before the test."""
        source = way.side.source
        last = source.last_op
        assert last is not None
        own = [block for block in (way.passed, way.out) if block is not None]
        for op in [op for block in own for op in tuple(block.ops)[:-1]]:
            op.detach()
            source.insert_op_before(op, last)
        source.erase_op(last)
        source.add_op(cf.BranchOp(self.block, *way.handed))
        for block in own:
            region.detach_block(block)
            block.erase(safe_erase=False)

    def clear(self, way: Way) -> None:
        """Take what nothing reads any more out of the block a way begins in. A load that only
        the test there read would else stand between that block and the test before it. What
        only the gate reads of a block it comes after goes to the gate."""
        source = way.side.source
        for op in reversed(tuple(source.ops)):
            readers = {use.operation.parent for value in op.results for use in value.uses}
            pure = op.has_trait(Pure)
            if not readers and (pure or isinstance(op, LoadOp)):
                source.erase_op(op)
            elif self.after and readers == {self.block} and self.again(op, way):
                op.detach()
                self.block.insert_op_before(op, cast("Operation", self.block.first_op))

    def again(self, op: Operation, way: Way) -> bool:
        """Whether an operation on a way may be worked out in the block, and gives the same."""
        late = op in self.meaning.latest[way]
        return late or harmless(op) or (self.after and op.has_trait(Pure))


def step_from(value: SSAValue) -> tuple[SSAValue, int] | None:
    """What a value is one step on from, and the number that adds."""
    step = value.owner
    if not isinstance(step, Compute) or named(step) != "INT_ADD":
        return None
    by = constant(step.inputs[1])
    return None if by is None else (step.inputs[0], by)


class Guess:
    """Values on a way written anew for a gate, from what the gate is handed there. A number
    may well stand somewhere else for something else, so of the numbers it is handed only the
    one at `number` counts."""

    def __init__(self, gate: Gate, way: Way, number: int | None = None) -> None:
        self.gate = gate
        self.way = way
        self.read = gate.read[way]
        self.known: dict[Expr, SSAValue] = {}
        self.done: dict[SSAValue, SSAValue | None] = {}
        # What the loop is handed one step on from, with what it is handed and the step.
        self.before: dict[Expr, tuple[SSAValue, int]] = {}
        for at, (value, argument) in enumerate(zip(way.handed, gate.block.args, strict=True)):
            if constant(value) is not None and at != number:
                continue
            self.known.setdefault(self.read(value), argument)
            if isinstance(value.owner, Operation) and named(value.owner) in _WIDENS:
                self.known.setdefault(self.read(value.owner.operands[0]), argument)
            if (stepped := step_from(value)) is not None and stepped[0] in gate.loop.head.args:
                self.before.setdefault(self.read(stepped[0]), (argument, stepped[1]))

    def of(self, value: SSAValue) -> SSAValue | None:
        """`value` in the gate, or None where that takes what is not to be had there."""
        if value not in self.done:
            self.done[value] = self.anew(value)
        return self.done[value]

    def anew(self, value: SSAValue) -> SSAValue | None:
        gate, op = self.gate, value.owner
        argument = self.known.get(self.read(value))
        if argument is not None:
            return argument if argument.type == value.type else self.low(argument, size_of(value))
        if (stepped := self.before.get(self.read(value))) is not None:
            return self.stepped_back(*stepped)
        kept = value if gate.after or home(value) not in gate.loop.body else None
        if isinstance(op, Block) or op not in gate.meaning.followed or not gate.again(op, self.way):
            return kept
        # Which bytes are taken of a number is no value that a loop goes round with.
        parts = op.operands[:1] if named(op) == "SUBPIECE" else op.operands
        made = {operand: self.of(operand) for operand in parts}
        new = {operand: value for operand, value in made.items() if value is not None}
        same = kept is not None and all(old is now for old, now in new.items())
        return kept if same or len(new) < len(made) else self.add(op.clone(new))

    def add(self, op: Operation) -> SSAValue:
        self.gate.ops.append(op)
        return op.results[0]

    def stepped_back(self, argument: SSAValue, by: int) -> SSAValue:
        """What the gate is handed as it was before the loop's last step."""
        size = size_of(argument)
        back = self.add(ConstOp.of(-by, size))
        return self.add(compute(OPCODE_NUMBERS["INT_ADD"], (argument, back), size))

    def low(self, argument: SSAValue, size: int) -> SSAValue:
        """The low bytes of what the gate is handed, where that was widened."""
        nothing = self.add(ConstOp.of(0, 4))
        return self.add(compute(OPCODE_NUMBERS["SUBPIECE"], (argument, nothing), size))


def one_test(loop: Loop) -> bool:
    """Make the tests before a loop and those at its end one test at its start. False where
    they are not the same."""
    edges = (*loop.back, *loop.into)
    ways = [way for edge in edges if (way := way_of(edge)) is not None]
    if len(ways) != len(edges) or not meet(ways):
        return False
    gate = Gate(loop, ways)
    if not gate.joins():
        return False
    for old, new in zip(loop.head.args, gate.block.args, strict=True):
        old.replace_all_uses_with(new)
    for old in reversed(loop.head.args):
        loop.head.erase_arg(old)
    return True


def asked_after(gate: Gate, way: Way) -> tuple[SSAValue, list[SSAValue]]:
    """A test at a loop's end, and what is handed past the loop, by what the next turn goes on
    with."""
    guess = Guess(gate, way)
    steps, guess.before = guess.before, {}
    # What the last block of a loop has is there after it, so nothing is out of reach. Only
    # what a turn began with goes, as it would be kept for this alone.
    test, *past = (guess.of(value) or value for value in (way.test, *way.past.operands))
    began = [steps.get(guess.read(value)) for value in way.past.operands]
    past = [guess.stepped_back(*b) if b else value for b, value in zip(began, past, strict=True)]
    return test, past


def test_after(loop: Loop, tree: DominatorTree) -> bool:
    """Make the test at a loop's end of what the next turn goes on with, set before it. False
    where neither the test nor anything after the loop reads that."""
    edge = loop.back[0]
    source = edge.source
    if len(loop.back) > 1 or not isinstance(source.last_op, cf.ConditionalBranchOp):
        return False
    way = Way(edge, None, edge.operands)
    if way.past.successor in loop.body or all(home(value) is not source for value in way.handed):
        return False
    gate = Gate(loop, [way], after=True)
    test, past = asked_after(gate, way)
    gate.test, gate.side = test, edge.index
    for old, new in zip(way.handed, gate.block.args, strict=True):
        for use in uses_after(old, loop, tree):
            use.operation.operands[use.index] = new
    if not any(argument.uses or argument in (test, *past) for argument in gate.block.args):
        gate.forget()
        return False
    gate.put(past)
    return True


def uses_after(value: SSAValue, loop: Loop, tree: DominatorTree) -> list[Use]:
    """Where a value made in the loop is read once the loop has ended by its last block."""
    if home(value) not in loop.body:
        return []
    last = loop.back[0].source
    readers = [(use, cast("Block", use.operation.parent)) for use in value.uses]
    return [use for use, block in readers if tree.properly_dominates(last, block)]


def restore_next(region: Region, seen: set[Block]) -> bool:
    """Give a loop that starts at none of the blocks `seen` its one test back. False where
    there is no more to give one."""
    tree = DominatorTree(region)
    for head in tree.order:
        if head in seen:
            continue
        seen.add(head)
        loop = loop_of(head, tree)
        if loop is not None and (one_test(loop) or test_after(loop, tree)):
            return True
    return False


def stepped_by(loop: Loop, way: Way, counter: SSAValue) -> int | None:
    """The number a turn adds to `counter`, which the loop goes round with, for the next one.
    None where it does something else, or where what follows the loop reads the counter."""
    if counter not in loop.head.args:
        return None
    step = way.handed[loop.head.args.index(counter)].owner
    if not isinstance(step, Compute) or named(step) != "INT_ADD" or step.inputs[0] is not counter:
        return None
    read_in = {use.operation.parent for use in counter.uses}
    if counter in way.past.operands or not read_in <= loop.body:
        return None
    return constant(step.inputs[1])


def ask_of_next(loop: Loop) -> None:
    """`x != 6` at the end of a loop, of which the next turn goes on with `x + 1`, as
    `x + 1 != 7`, so that the counter is stepped before it is tested and not after."""
    way = way_of(loop.back[0]) if len(loop.back) == 1 else None
    flag = None if way is None else way.test.owner
    test = flag.input.owner if isinstance(flag, BoolOp) else None
    if way is None or not isinstance(test, Compute) or named(test) not in _EQUALS:
        return
    counter, last = test.inputs[0], constant(test.inputs[1])
    by = stepped_by(loop, way, counter)
    if last is None or by is None:
        return
    size = size_of(counter)
    ops: list[Operation] = [ConstOp.of(by, size), ConstOp.of(last + by, size)]
    ops.append(compute(OPCODE_NUMBERS["INT_ADD"], (counter, ops[0].results[0]), size))
    after = ops[-1].results[0]
    ops.append(compute(OPCODE_NUMBERS[named(test)], (after, ops[1].results[0]), 1))
    ops.append(BoolOp.build(operands=[ops[-1].results[0]], result_types=[way.test.type]))
    way.side.source.insert_ops_before(ops, cast("Operation", way.side.source.last_op))
    cast("Operation", way.side.source.last_op).operands[0] = ops[-1].results[0]
    handed = zip(loop.head.args, loop.back[0].operands, strict=True)
    loop.back[0].assign([after if argument is counter else old for argument, old in handed])


def restore(region: Region) -> None:
    """Give each loop of a region its one test back. The region is as `simplify_regions` leaves
    it, so that no block is handed anything where a single way leads to it."""
    tree = DominatorTree(region)
    for loop in [loop_of(head, tree) for head in tree.order]:
        if loop is not None:
            ask_of_next(loop)
    seen: set[Block] = set()
    while restore_next(region, seen):
        pass


# Tests that stand alone


def free_tests(region: Region) -> None:
    """Have each loop that begins with a test begin with nothing else."""
    tree = DominatorTree(region)
    for loop in [loop_of(head, tree) for head in tree.order]:
        if loop is not None:
            free_start(loop, tree)


def free_start(loop: Loop, tree: DominatorTree) -> None:
    """Have a loop begin with its test alone, where it leaves for what comes after the loop.
    A test right after it is the loop's as well where it leaves for the same place."""
    block, left, after = loop.head, None, comes_after(loop, tree)
    while (ways := sides(block, loop)) is not None:
        on, past = ways
        place = (past.successor, *past.operands)
        if past.successor not in after or left not in (None, place):
            return
        if not freed(ways, loop, tree) or on.successor is loop.head:
            return
        block, left = on.successor, place


def comes_after(loop: Loop, tree: DominatorTree) -> list[Block]:
    """What may be written after a loop: the ways out with the most choices to follow."""
    weights = {
        edge.successor: sum(
            len(successor_edges(after)) > 1 for after in tree.subtree(edge.successor)
        )
        for block in loop.body
        for edge in successor_edges(block)
        if edge.successor not in loop.body
    }
    return [end for end, weight in weights.items() if weight == max(weights.values())]


def sides(block: Block, loop: Loop) -> tuple[Edge, Edge] | None:
    """The side of the test a block of a loop ends with by which the loop goes on, and the
    other one."""
    if not isinstance(block.last_op, cf.ConditionalBranchOp):
        return None
    on, past = sorted(successor_edges(block), key=lambda edge: edge.successor not in loop.body)
    return on, past


def freed(ways: tuple[Edge, Edge], loop: Loop, tree: DominatorTree) -> bool:
    """Work out again what a block makes for its test, where anything after the test reads
    it. False where the block does more than that, or there would be too much of it."""
    on, past = ways
    *ops, last = on.source.ops
    test = needs(ops, last.operands[:1])
    if not all(only_read(op, test) for op in ops):
        return False
    if any(value.owner in ops for value in past.operands):
        return False
    spots = where_read(ops, ways, loop, tree)
    needed = {
        spot: needs(ops, [use.operation.operands[use.index] for use in uses])
        for spot, uses in spots.items()
    }
    if not worth_it(needed, right_after(ways)):
        return False
    for spot, uses in spots.items():
        repeat(needed[spot], uses, on if spot is on.successor else spot)
    for op in reversed(ops):
        if not any(value.uses for value in op.results):
            on.source.erase_op(op)
    return True


def worth_it(needed: Mapping[Block, Sequence[Operation]], near: Sequence[Block]) -> bool:
    """Whether operations may be done again in each block: not too many, and no load but in
    the blocks `near` the test."""
    late = [op for block, again in needed.items() if block not in near for op in again]
    count = sum(map(len, needed.values()))
    return count <= AGAIN and not any(isinstance(op, LoadOp) for op in late)


def right_after(ways: tuple[Edge, Edge]) -> list[Block]:
    """The blocks a test leads to that memory is the same in as in the test."""
    on, past = ways
    alone = len(predecessors(past.successor)) == 1
    return [on.successor, past.successor] if alone else [on.successor]


def where_read(
    ops: Sequence[Operation], ways: tuple[Edge, Edge], loop: Loop, tree: DominatorTree
) -> dict[Block, list[Use]]:
    """Where what operations make is read, but for the test of their block, by the block to
    work it out again in: the first after the test that every way to the reader takes."""
    first, *left = right_after(ways)
    spots: dict[Block, list[Use]] = {}
    for use in [use for op in ops for use in read_after(op)]:
        reader = cast("Block", use.operation.parent)
        before = [to for to in left if tree.properly_dominates(to, reader)]
        spot = first if reader in loop.body else next(iter(before), reader)
        spots.setdefault(spot, []).append(use)
    return spots


def read_after(op: Operation) -> list[Use]:
    """Where what an operation makes is read, but for the test its block ends with."""
    last = None if op.parent is None else op.parent.last_op
    return [
        use
        for value in op.results
        for use in value.uses
        if use.operation.parent is not op.parent or (use.operation is last and use.index)
    ]


def only_read(op: Operation, test: Sequence[Operation]) -> bool:
    """Whether an operation changes nothing, and what it makes is written where the test made
    of others reads it: once, or as often as wanted where it is a name or widens one."""
    given = op.operands[0].owner if named(op) in CASTS else op
    has_name = isinstance(given, Block) or given.parent is not op.parent
    reads = sum(use.operation in test for value in op.results for use in value.uses)
    still = op.has_trait(Pure) or isinstance(op, LoadOp)
    return still and (reads < 2 or has_name)


def needs(ops: Sequence[Operation], values: Iterable[SSAValue]) -> list[Operation]:
    """Those of a block's operations that some values take, in their order."""
    wanted = set(values)
    found = []
    for op in reversed(ops):
        if not wanted.isdisjoint(op.results):
            wanted.update(op.operands)
            found.append(op)
    return found[::-1]


def repeat(ops: Sequence[Operation], uses: Iterable[Use], where: Block | Edge) -> None:
    """Do operations again at the start of a block, or on a way to one, and have what reads
    them read those. A way that is not the only one gets a block for it."""
    made: dict[SSAValue, SSAValue] = {}
    again = [op.clone(made) for op in ops]
    for use in uses:
        use.operation.operands[use.index] = made[use.operation.operands[use.index]]
    to = where.successor if isinstance(where, Edge) else where
    if isinstance(where, Block) or len(predecessors(to)) == 1:
        to.insert_ops_before(again, cast("Operation", to.first_op))
        return
    between = Block([*again, cf.BranchOp(to, *where.operands)])
    cast("Region", to.parent).insert_block_before(between, to)
    where.set_successor(between)
    where.assign(())
