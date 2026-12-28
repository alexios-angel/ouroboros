"""What `settle` leaves of a function, down to the order of the readers.

It runs `simplify` and folds what is settled then: loads of memory that cannot change,
jumps through a table, branches on what is known, and values that are one number on every
way that can run. What has to come of it is recorded. Those answers were first the ones of
the same folds in Python, with the constants xDSL's solver finds, which commit
24f0bf7b230c ("ouro-ir: test what could be broken unnoticed") has last.
"""

from __future__ import annotations

import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from tests.answers import recorded
from tests.support import SPACES, corpus_functions, shape_of
from xdsl.dialects import cf, func
from xdsl.dialects.builtin import ArrayAttr, IntAttr, IntegerAttr, ModuleOp, i1
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros import _ouro
from ouroboros.core.registry import registry
from ouroboros.dialects.pcode import (
    BoolOp,
    BranchIndOp,
    CallOp,
    ConstOp,
    LoadOp,
    StoreOp,
    compute,
    constant,
    int_type,
)
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode import flat, known_bits, rebuild
from ouroboros.passes.pcode import simplify as simplify_module
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.roads import DEFAULT_PASSES
from ouroboros.sleigh.types import OPCODE_NUMBERS

KEPT = recorded("settle")
GROUPS = (simplify_module.GROUP,)
WITH_BITS = (simplify_module.GROUP, known_bits.GROUP)
ADD, SUB, MULT, AND, LESS, WIDEN, SEXT, NOTEQUAL, PART = (
    OPCODE_NUMBERS[name]
    for name in (
        "INT_ADD", "INT_SUB", "INT_MULT", "INT_AND", "INT_LESS", "INT_ZEXT", "INT_SEXT",
        "INT_NOTEQUAL", "SUBPIECE",
    )
)  # fmt: skip
I1, I4, I8 = int_type(1), int_type(4), int_type(8)
# Where the tables of these functions are, and where the first block they lead to is.
TABLE, CODE = 0x2000, 0x1000


def printed(module: ModuleOp) -> tuple[str, list[list[tuple[int, int]]]]:
    text, _, links = shape_of(module)
    return text, links


def test_settle_leaves_what_is_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """At every `settle` of every function of the corpus, whichever pass asked."""
    settle = known_bits.settle
    met: Counter[Any] = Counter()

    def held(region: Region, context: FunctionContext, *asked: Any) -> bool:
        groups, variables = (*asked, 0)[:2]
        function = region.parent
        assert function is not None
        module = cast("ModuleOp", function.parent_op())
        program = context.analysis.program.path.parent.name
        before = printed(module)
        rested = settle(region, context, *asked)
        left = printed(module)
        KEPT.hold((program, before, groups, variables), (rested, left))
        met[groups] += 1
        met["changed"] += left != before
        met["a switch"] += left[0].count("cf.switch") > before[0].count("cf.switch")
        return rested

    for name in DEFAULT_PASSES:
        registry.get("passes", name)
    for name, module in list(sys.modules.items()):
        if name.startswith("ouroboros.") and getattr(module, "settle", None) is settle:
            monkeypatch.setattr(module, "settle", held)
    pipeline = PassPipeline()
    for analysis, entry in corpus_functions(tmp_path, whole_corpus=True):
        module = registry.get("frontends", analysis.frontend).lift(analysis, entry)
        pipeline.run_passes(module, FunctionContext(analysis, entry))
    # The pass `known_bits` only settles what the pass before it did not leave at rest.
    assert met[(*WITH_BITS, "mba")] >= 580 and met[WITH_BITS] >= 1, met
    assert met["changed"] > 100 and met["a switch"] >= 3, met


# -- functions made up here ---------------------------------------------------------------


@dataclass(frozen=True)
class Memory:
    """A program that has these numbers in memory from `TABLE` on, and code at `CODE`."""

    numbers: tuple[int, ...] = ()
    size: int = 4
    writable: bool = False
    name: str = ".rodata"
    pointer_size: int = 8
    imports: tuple[int, ...] = ()
    bigendian: bool = False

    def segment_at(self, address: int) -> Any:
        stop = TABLE + self.size * len(self.numbers)
        if CODE <= address < CODE + 0x100:
            return SimpleNamespace(stop=CODE + 0x100, writable=False, name=".text")
        if TABLE <= address < stop:
            return SimpleNamespace(stop=stop, writable=self.writable, name=self.name)
        return None

    def meta(self, name: str) -> int:
        return {"pointer_size": self.pointer_size}[name]

    def import_at(self, address: int) -> str | None:
        return "imported" if address in self.imports else None

    def read_int(self, address: int, size: int, *, bigendian: bool) -> int:
        order = "big" if bigendian else "little"
        wide = 1 << 8 * self.size
        held = b"".join((number % wide).to_bytes(self.size, order) for number in self.numbers)
        return int.from_bytes(held[address - TABLE :][:size], order)

    def context(self) -> FunctionContext:
        language = SimpleNamespace(bigendian=self.bigendian)
        return FunctionContext(cast("Any", SimpleNamespace(program=self, language=language)), 0)


def settled(module: ModuleOp, memory: Memory, groups: tuple[str, ...] = GROUPS) -> bool:
    """Settle a function, and hold what comes of it to the record. Whether it rested."""
    asked = printed(module), memory, groups
    rested = known_bits.settle(body_of(module), memory.context(), groups)
    KEPT.hold(asked, (rested, printed(module)))
    return rested


def function(*blocks: Block) -> ModuleOp:
    """A function that gives one number, made of these blocks. It takes what the first takes."""
    taken = tuple(argument.type for argument in blocks[0].args)
    return ModuleOp([func.FuncOp("f", (taken, (I4,)), Region(list(blocks)))])


def giving(number: int, *taken: Any) -> Block:
    """A block that gives a number back. It takes what is of these types, for nobody."""
    made = ConstOp.of(number, 4)
    return Block([made, func.ReturnOp(made.result)], arg_types=taken)


class Line:
    """Operations put one after another at the end of a block, each giving its value."""

    def __init__(self, block: Block) -> None:
        self.block = block

    def add(self, op: Operation) -> SSAValue:
        self.block.add_op(op)
        return op.results[0]

    def number(self, number: int, size: int) -> SSAValue:
        return self.add(ConstOp.of(number % (1 << 8 * size), size))

    def make(self, opcode: int, inputs: Sequence[SSAValue], size: int) -> SSAValue:
        return self.add(compute(opcode, inputs, size))

    def load(self, address: SSAValue, size: int) -> SSAValue:
        return self.add(LoadOp.of(address, size))

    def flag(self, value: SSAValue) -> SSAValue:
        return self.add(BoolOp.create(operands=(value,), result_types=(i1,)))


@dataclass(frozen=True)
class Jump:
    """A function that jumps through a table, by a number it is given."""

    # What keeps the index small: a test that lets it on where it is `below` a bound, one
    # that has it leave where it is `above` one, a `mask`, or `nothing`.
    kept: str = "below"
    # The bound, or the mask.
    bound: int = 4
    # The least number that has a case: the index is how far from it the number is.
    least: int = 0
    # How wide the number is, and whether the test looks at the index widened.
    size: int = 4
    widened: bool = False
    # The table, each entry by the place of the block it leads to, and whether it says
    # how far from the table that block is or where it is.
    entries: tuple[int, ...] = (0, 1, 2, 1)
    relative: bool = True
    # The blocks the jump is known to lead to, by their places.
    places: tuple[int, ...] = (0, 1, 2)
    # Where the number is in memory and read again after the test: what is done between.
    between: str | None = None
    # Whether numbers without a case are handed on, and which of the blocks only go on to
    # where these go.
    hands: bool = True
    hops: tuple[int, ...] = ()

    def memory(self, **more: Any) -> Memory:
        """A program with the table in it."""
        away = TABLE if self.relative else 0
        numbers = tuple(CODE + 0x10 * entry - away for entry in self.entries)
        return Memory(numbers, 4 if self.relative else 8, **more)

    def module(self) -> ModuleOp:
        """It takes the number, or a pointer to it, and gives the place of the block it led
        to, or 100."""
        taken = int_type(self.size if self.between is None else 8)
        entry, jumps = Block(arg_types=[taken]), Block()
        others = giving(100, *[taken] * self.hands)
        ends = [giving(place) for place in self.places]
        for hop in self.hops:
            ends[hop] = Block([cf.BranchOp(others)])
        index = self.end_with_the_test(Line(entry), jumps, others)
        self.end_with_the_jump(Line(jumps), entry.args[0], index, ends)
        return function(entry, jumps, *ends, others)

    def index_of(self, line: Line, given: SSAValue) -> SSAValue:
        number = given if self.between is None else line.load(given, self.size)
        if not self.least:
            return number
        return line.make(ADD, (number, line.number(-self.least, self.size)), self.size)

    def end_with_the_test(self, line: Line, jumps: Block, others: Block) -> SSAValue:
        given = line.block.args[0]
        index = self.index_of(line, given)
        if self.between == "a store ahead of the test":
            line.block.add_op(StoreOp.of(given, given))
        if self.kept in ("mask", "nothing"):
            line.block.add_op(cf.BranchOp(jumps))
            return index
        tested = line.make(WIDEN, (index,), 8) if self.widened else index
        bound = line.number(self.bound, 8 if self.widened else self.size)
        handed = [given] * self.hands
        below = self.kept == "below"
        flag = line.flag(line.make(LESS, (tested, bound) if below else (bound, tested), 1))
        ways = (jumps, [], others, handed) if below else (others, handed, jumps, [])
        line.block.add_op(cf.ConditionalBranchOp(flag, *ways))
        return index

    def end_with_the_jump(
        self, line: Line, given: SSAValue, index: SSAValue, ends: Sequence[Block]
    ) -> None:
        if self.between == "a store":
            line.block.add_op(StoreOp.of(given, given))
        if self.between == "a call":
            line.block.add_op(CallOp.create(properties={"target": IntAttr(0x3000)}))
        if self.between is not None:
            index = self.index_of(line, given)
        if self.kept == "mask":
            index = line.make(AND, (index, line.number(self.bound, self.size)), self.size)
        targets = ArrayAttr([IntAttr(CODE + 0x10 * place) for place in self.places])
        jump = BranchIndOp.build(
            operands=[self.target(line, index)],
            successors=[ends],
            properties={"targets": targets},
        )
        line.block.add_op(jump)

    def target(self, line: Line, index: SSAValue) -> SSAValue:
        """Where the jump goes by an index."""
        wide = line.make(WIDEN, (index,), 8) if self.size < 8 else index
        table, size = line.number(TABLE, 8), 4 if self.relative else 8
        offset = line.make(MULT, (wide, line.number(size, 8)), 8)
        entry = line.load(line.make(ADD, (offset, table), 8), size)
        if not self.relative:
            return entry
        return line.make(ADD, (line.make(SEXT, (entry,), 8), table), 8)


def switches_in(module: ModuleOp) -> list[cf.SwitchOp]:
    return [op for op in body_of(module).walk() if isinstance(op, cf.SwitchOp)]


EVERY_JUMP = [
    Jump(kept, bound, least, size, widened, relative=relative)
    for (kept, bound), least, size, widened, relative in product(
        (("below", 4), ("above", 3), ("mask", 3)),
        (0, 5, -2),
        (1, 4, 8),
        (False, True),
        (True, False),
    )
    # What is as wide as an address is not widened, and a mask is no test.
    if not (widened and (size == 8 or kept == "mask"))
]


@pytest.mark.parametrize("jump", EVERY_JUMP, ids=str)
def test_a_jump_through_a_table_is_a_switch(jump: Jump) -> None:
    module = jump.module()
    assert settled(module, jump.memory())
    (switch,) = switches_in(module)
    numbers = switch.case_values
    assert numbers is not None
    # What a mask leaves of a number is what the jump goes by, and the last there is of that
    # has no case: nothing else is left for the default.
    wanted = range(3) if jump.kept == "mask" else range(jump.least, jump.least + 4)
    assert list(numbers.get_values()) == list(wanted)


ONE_WAY = {
    "too many cases": Jump(bound=4097, entries=(0,) * 4097),
    "an index past the table": Jump(bound=5),
    "an entry that leads nowhere known": Jump(entries=(0, 1, 7, 1)),
    "nothing keeps the index small": Jump("nothing"),
    "no index is below zero": Jump(bound=0),
    "a mask with a hole": Jump("mask", 5, entries=(0,) * 8),
    "a mask of nothing": Jump("mask", 0),
    "a mask too wide": Jump("mask", 0x1FFF, entries=(0,) * 0x2000),
    "more indexes than the number has": Jump(bound=300, size=1, widened=True, entries=(0,) * 300),
    "a store before the number is read again": Jump(between="a store"),
    "a call before the number is read again": Jump(between="a call"),
    "a store ahead of the test": Jump(between="a store ahead of the test"),
}


@pytest.mark.parametrize("jump", ONE_WAY.values(), ids=ONE_WAY)
def test_a_jump_nobody_knows_every_way_of_stays_one(jump: Jump) -> None:
    module = jump.module()
    settled(module, jump.memory())
    assert not switches_in(module)


SWITCHES = {
    "as many cases as there may be": (Jump(bound=4096, entries=(0,) * 4096), 4096),
    "one case": (Jump("mask", 1), 1),
    "the number is read again": (Jump(between="nothing"), 4),
    "nothing is handed on": (Jump(hands=False), 4),
    "a case that goes where the others go": (Jump(hands=False, hops=(1,)), 2),
    "every case goes where the others go": (Jump(hands=False, hops=(0, 1, 2)), 0),
    "a mask, and a case that goes where the last goes": (
        Jump("mask", 3, hands=False, hops=(1,)),
        3,
    ),
    "one address is there twice": (Jump(places=(0, 1, 1, 2)), 4),
    "a mask as wide as it may be": (Jump("mask", 0xFFF, entries=(0, 1) * 0x800), 4095),
}


@pytest.mark.parametrize(("jump", "cases"), SWITCHES.values(), ids=SWITCHES)
def test_a_switch_has_a_case_for_each_number_with_a_way_of_its_own(jump: Jump, cases: int) -> None:
    module = jump.module()
    assert settled(module, jump.memory())
    (switch,) = switches_in(module)
    assert len(switch.case_blocks) == cases


def two_ways_to_the_jump(module: ModuleOp) -> None:
    """Numbers above 100 go to the jump as well, past the test."""
    entry, jumps = list(body_of(module).blocks)[:2]
    first = Block(arg_types=[I4])
    line = Line(first)
    flag = line.flag(line.make(LESS, (line.number(100, 4), first.args[0]), 1))
    entry.args[0].replace_all_uses_with(first.args[0])
    entry.erase_arg(entry.args[0])
    body_of(module).insert_block_before(first, entry)
    first.add_op(cf.ConditionalBranchOp(flag, jumps, [], entry, []))


def both_ways_lead_to_the_jump(module: ModuleOp) -> None:
    entry, jumps = list(body_of(module).blocks)[:2]
    test = entry.last_op
    assert isinstance(test, cf.ConditionalBranchOp)
    flag = test.cond
    test.detach()
    test.erase()
    entry.add_op(cf.ConditionalBranchOp(flag, jumps, [], jumps, []))


def another_test(module: ModuleOp) -> None:
    """The index is not to be the bound, which says nothing of how large it is."""
    less = next(op for op in body_of(module).walk() if op.name == "pcode.int_less")
    other = compute(NOTEQUAL, less.operands, 1)
    block = less.parent
    assert block is not None
    block.insert_op_before(other, less)
    less.results[0].replace_all_uses_with(other.result)


@pytest.mark.parametrize("change", [two_ways_to_the_jump, both_ways_lead_to_the_jump, another_test])
def test_only_a_bound_on_the_one_way_to_a_jump_is_a_bound(
    change: Callable[[ModuleOp], None],
) -> None:
    module = Jump().module()
    change(module)
    settled(module, Jump().memory())
    assert not switches_in(module)


@pytest.mark.parametrize(
    ("memory", "found"),
    [
        ({}, True),
        ({"bigendian": True}, True),
        ({"writable": True}, False),
        # The loader fills these in once, unless an entry is for something imported.
        ({"writable": True, "name": ".got"}, True),
        ({"writable": True, "name": ".data.rel.ro"}, True),
        ({"writable": True, "name": ".got", "imports": (TABLE + 8,)}, False),
        ({"writable": True, "name": ".got", "pointer_size": 4}, False),
    ],
)
def test_a_table_is_read_where_the_program_cannot_write(memory: Any, found: bool) -> None:
    jump = Jump(relative=False)
    module = jump.module()
    settled(module, jump.memory(**memory))
    assert bool(switches_in(module)) is found


def a_load(address: int, size: int) -> ModuleOp:
    """Reads memory at an address, and stores what it read where it is told to."""
    entry = Block(arg_types=[I8])
    line = Line(entry)
    loaded = line.load(line.number(address, 16), size)
    entry.add_op(StoreOp.of(entry.args[0], loaded))
    entry.add_op(func.ReturnOp(line.number(1, 4)))
    return function(entry)


NUMBERS = Memory((0x11223344, 0x55667788, 0x99AABBCC, 0))
# What the loader fills in: an address, nothing, and a number that is no address.
FILLED = Memory((CODE, 0, 77), 8, writable=True, name=".got")


@pytest.mark.parametrize(
    ("memory", "address", "size", "read"),
    [
        (NUMBERS, TABLE, 4, 0x11223344),
        (NUMBERS, TABLE + 3, 1, 0x11),
        (NUMBERS, TABLE + 2, 4, 0x77881122),
        (NUMBERS, TABLE, 16, 0x99AABBCC5566778811223344),
        (NUMBERS, TABLE + 12, 4, 0),
        (replace(NUMBERS, bigendian=True), TABLE + 2, 4, 0x33445566),
        (NUMBERS, TABLE + 16, 1, None),
        (NUMBERS, TABLE + 14, 4, None),
        (NUMBERS, (1 << 64) + TABLE, 4, None),
        (replace(NUMBERS, writable=True), TABLE, 4, None),
        (FILLED, TABLE, 8, CODE),
        (FILLED, TABLE, 4, None),
        (FILLED, TABLE + 8, 8, None),
        (FILLED, TABLE + 16, 8, None),
    ],
)
def test_a_load_of_memory_that_cannot_change_is_the_number_there(
    memory: Memory, address: int, size: int, read: int | None
) -> None:
    module = a_load(address, size)
    assert settled(module, memory)
    (store,) = (op for op in body_of(module).walk() if isinstance(op, StoreOp))
    assert constant(store.value) == read


@pytest.mark.parametrize("through_a_flag", [True, False])
@pytest.mark.parametrize("number", [0, 1])
@pytest.mark.parametrize("ways", [1, 2])
def test_a_branch_on_a_constant_goes_one_way(through_a_flag: bool, number: int, ways: int) -> None:
    ends = [giving(place) for place in range(ways)]
    entry = Block(arg_types=[I4])
    line = Line(entry)
    if through_a_flag:
        condition = line.flag(line.number(number, 4))
    else:
        made = ConstOp.create(properties={"value": IntegerAttr(number, i1)}, result_types=(i1,))
        condition = line.add(made)
    entry.add_op(cf.ConditionalBranchOp(condition, ends[0], [], ends[-1], []))
    module = function(entry, *ends)
    assert settled(module, NUMBERS)
    left = list(body_of(module).blocks)
    # A condition that is a constant itself is settled only where its two ways differ.
    split = ways == 1 and not through_a_flag
    assert isinstance(left[0].last_op, cf.ConditionalBranchOp) is split
    (end,) = (block.last_op for block in left[1:])
    assert isinstance(end, func.ReturnOp)
    assert constant(end.arguments[0]) == (0 if number or ways == 1 else 1)


def met_from(known_flag: bool, one_branch: bool) -> ModuleOp:
    """Two ways hand a block a 5 and a 6, both made in the first block. It gives what it is
    handed.

    The ways are the two of one branch, or two blocks of their own. The flag that says
    which is taken is that of a constant, and then the first way is, or of a number
    nobody knows.
    """
    entry, meet = Block(arg_types=[I4]), Block(arg_types=[I4])
    line = Line(entry)
    five, six = line.number(5, 4), line.number(6, 4)
    flag = line.flag(five if known_flag else entry.args[0])
    meet.add_op(func.ReturnOp(meet.args[0]))
    if one_branch:
        entry.add_op(cf.ConditionalBranchOp(flag, meet, [five], meet, [six]))
        return function(entry, meet)
    left, right = Block([cf.BranchOp(meet, five)]), Block([cf.BranchOp(meet, six)])
    entry.add_op(cf.ConditionalBranchOp(flag, left, [], right, []))
    return function(entry, left, right, meet)


@pytest.mark.parametrize(
    ("known_flag", "one_branch", "handed"),
    [(True, False, 5), (False, False, None), (False, True, None), (True, True, 5)],
)
def test_a_block_is_handed_what_the_ways_that_can_be_taken_hand_it(
    known_flag: bool, one_branch: bool, handed: int | None
) -> None:
    module = met_from(known_flag, one_branch)
    assert settled(module, NUMBERS)
    end = body_of(module).blocks[-1].last_op
    assert isinstance(end, func.ReturnOp)
    assert constant(end.arguments[0]) == handed


def round_and_round() -> ModuleOp:
    """A loop that carries a 5, which it would change to a 6 where it is no 5."""
    entry, loop, change = Block(arg_types=[I8]), Block(arg_types=[I8, I8]), Block()
    join, leave = Block(arg_types=[I8]), Block(arg_types=[I8])
    entry.add_op(cf.BranchOp(loop, Line(entry).number(5, 8), entry.args[0]))
    line, carried = Line(loop), loop.args[0]
    differs = line.flag(line.make(NOTEQUAL, (carried, line.number(5, 8)), 1))
    loop.add_op(cf.ConditionalBranchOp(differs, change, [], join, [carried]))
    change.add_op(cf.BranchOp(join, Line(change).number(6, 8)))
    line, carried = Line(join), join.args[0]
    less = line.make(SUB, (loop.args[1], line.number(1, 8)), 8)
    ways = (loop, [carried, less], leave, [carried])
    join.add_op(cf.ConditionalBranchOp(line.flag(less), *ways))
    line = Line(leave)
    leave.add_op(func.ReturnOp(line.make(PART, (leave.args[0], line.number(0, 4)), 4)))
    return function(entry, loop, change, join, leave)


def test_a_constant_survives_a_loop_whose_changing_path_never_runs() -> None:
    module = round_and_round()
    assert settled(module, NUMBERS)
    blocks = body_of(module).blocks
    end = blocks[-1].last_op
    assert isinstance(end, func.ReturnOp) and constant(end.arguments[0]) == 5
    assert len(blocks) == 4
    # Nothing more to find the second time.
    before = printed(module)
    assert settled(module, NUMBERS) and printed(module) == before


def wide_numbers() -> ModuleOp:
    """One way of two is taken, and hands on numbers of more than one word and of a byte."""
    entry, ways = Block(arg_types=[I8, I4]), (Block(), Block())
    meet = Block(arg_types=[I4, int_type(16), I1])
    line = Line(entry)
    five, big, top = line.number(5, 4), line.number((1 << 100) + 7, 16), line.number(0x80, 1)
    entry.add_op(cf.ConditionalBranchOp(line.flag(five), ways[0], [], ways[1], []))
    # The second way, which never runs, adds to a number nobody knows.
    for way, other in zip(ways, (five, entry.args[1]), strict=True):
        way.add_op(cf.BranchOp(meet, Line(way).make(ADD, (other, five), 4), big, top))
    line = Line(meet)
    for made in (
        line.make(ADD, (meet.args[1], meet.args[1]), 16),
        # The top bit of a byte is carried up.
        line.make(SEXT, (meet.args[2],), 4),
    ):
        meet.add_op(StoreOp.of(entry.args[0], made))
    meet.add_op(func.ReturnOp(meet.args[0]))
    return function(entry, *ways, meet)


def test_numbers_are_worked_out_at_their_widths() -> None:
    module = wide_numbers()
    assert settled(module, NUMBERS)
    stores = [op.value for op in body_of(module).walk() if isinstance(op, StoreOp)]
    assert [constant(value) for value in stores] == [2 * ((1 << 100) + 7), 0xFFFFFF80]


# -- what the program answers -------------------------------------------------------------


def two_loads() -> ModuleOp:
    """Adds two numbers that are in memory, at `TABLE` and right after."""
    line = Line(Block())
    first, second = (line.load(line.number(TABLE + at, 8), 4) for at in (0, 4))
    line.block.add_op(func.ReturnOp(line.make(ADD, (first, second), 4)))
    return function(line.block)


@pytest.mark.parametrize("is_held", [False, True], ids=["laid out", "held"])
def test_what_the_program_raises_goes_up(is_held: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """It is asked nothing more then, and the function is still what it was."""
    asked: list[int] = []

    def unreadable(_: Any, address: int, *__: Any) -> int:
        asked.append(address)
        raise LookupError("the program cannot be read")

    monkeypatch.setattr(known_bits, "read_only", unreadable)
    module, context = two_loads(), NUMBERS.context()
    before = printed(module)
    if is_held:
        context.held = _ouro.Function(flat.write(body_of(module), SPACES).numbers)
    held = context.held
    written = held.numbers() if is_held else None
    with pytest.raises(LookupError, match="the program cannot be read"):
        known_bits.settle_held(module, context, GROUPS)
    assert asked == [TABLE]
    assert context.held is held and printed(module) == before
    assert not is_held or held.numbers() == written


@pytest.mark.parametrize(
    ("answer", "raised"),
    [(None, None), (1 << 512, None), (-1, OverflowError), ("seven", TypeError)],
    ids=["nothing known", "too long", "below zero", "no number"],
)
def test_only_a_number_that_fits_is_put_in_the_place_of_a_load(
    answer: Any, raised: type[Exception] | None
) -> None:
    module = two_loads()
    written = flat.write(body_of(module))
    before = printed(module)
    if raised is not None:
        with pytest.raises(raised):
            _ouro.settle(written.numbers, GROUPS, lambda *_: answer)
        return
    rebuild.put(body_of(module), written, _ouro.settle(written.numbers, GROUPS, lambda *_: answer))
    assert printed(module) == before
