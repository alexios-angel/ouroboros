"""Loops entered in more than one place given one: which ways go through the new block."""

from __future__ import annotations

from xdsl.dialects import cf
from xdsl.dialects.builtin import i1
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.dialects.pcode import (
    BoolOp,
    ConstOp,
    ReturnOp,
    UndefOp,
    compute,
    constant,
    int_type,
)
from ouroboros.passes.graph.cfg_to_scf import predecessors
from ouroboros.passes.pcode.entries import begin_outside, entered_twice, shared, single_entries
from ouroboros.sleigh.types import OPCODE_NUMBERS

# A block and what it is handed.
Way = tuple[Block, list[SSAValue]]


def asks(value: SSAValue, to: Way, other: Way) -> list[Operation]:
    flag = BoolOp.build(operands=[value], result_types=[i1])
    return [flag, cf.ConditionalBranchOp(flag.result, *to, *other)]


def two_ways_in() -> Region:
    """`if (7) goto one(7); goto two(9, 5); one(x): two(x, 5); two(y, z): if (y) one(y);
    return;`, where `z` is wider than the others."""
    one, end = Block(arg_types=[int_type(4)]), Block(arg_types=[int_type(4)])
    two = Block(arg_types=[int_type(4), int_type(8)])
    made = [ConstOp.of(7, 4), ConstOp.of(9, 4), ConstOp.of(5, 8)]
    seven, nine, wide = (op.result for op in made)
    start = Block([*made, *asks(seven, (one, [seven]), (two, [nine, wide]))])
    one.add_op(cf.BranchOp(two, one.args[0], wide))
    two.add_ops(asks(two.args[0], (one, [two.args[0]]), (end, [two.args[0]])))
    end.add_op(ReturnOp.create(operands=[end.args[0]]))
    return Region([start, one, two, end])


def test_a_loop_entered_twice_starts_with_a_block_that_says_where_to_go_on() -> None:
    region = two_ways_in()
    start, one, two, _ = region.blocks
    assert entered_twice(region) == ({one, two}, [one, two])
    single_entries(region)
    assert entered_twice(region) is None
    (gate,) = set(region.blocks) - {start, one, two, region.blocks.last}
    # Whatever went to the first goes to the gate, and only the way in to the other.
    assert [edge.source for edge in predecessors(one)] == [gate]
    assert {edge.source for edge in predecessors(two)} == {gate, one}
    assert {edge.source for edge in predecessors(gate)} == {start, two}


def test_the_new_block_is_handed_what_either_place_takes() -> None:
    region = two_ways_in()
    start, one = region.blocks[0], region.blocks[1]
    single_entries(region)
    (into_one,) = predecessors(one)
    ways = [edge.operands for edge in predecessors(into_one.source) if edge.source is start]
    # The value they both take is always set, and the other where the flag is.
    assert sorted(constant(flag) or 0 for flag, _, _ in ways) == [0, 1]
    for flag, both, wide in ways:
        assert constant(both) == (9 if constant(flag) else 7)
        assert isinstance(wide.owner, UndefOp) != bool(constant(flag))


def test_places_share_what_is_of_one_type() -> None:
    four, eight = int_type(4), int_type(8)
    first, other = Block(arg_types=[four, eight, four]), Block(arg_types=[eight, eight, four])
    assert shared(first, other) == ([four, eight, four, eight], [1, 3, 0])


def test_other_loops_keep_their_blocks() -> None:
    region = two_ways_in()
    start, one = region.blocks[0], region.blocks[1]
    assert start.first_op is not None and start.last_op is not None
    start.erase_op(start.last_op)
    start.add_op(cf.BranchOp(one, start.first_op.results[0]))
    before = region.clone()
    single_entries(region)
    assert region.is_structurally_equivalent(before)


def asked_twice(turn: str = "INT_EQUAL", number: int = 0) -> Region:
    """`if (p == 0) refill(); else use(p); refill: use(9); use(n): r = n + 3; if (r == 0)
    refill(); else use(r);`, with the last comparison and its number changeable."""
    four = int_type(4)
    start, refill, body = Block(arg_types=[four]), Block(), Block(arg_types=[four])

    def test(block: Block, value: SSAValue, name: str, last: int) -> None:
        number = ConstOp.of(last, 4)
        asked = compute(OPCODE_NUMBERS[name], (value, number.result), 1)
        block.add_ops([number, asked, *asks(asked.results[0], (refill, []), (body, [value]))])

    test(start, start.args[0], "INT_EQUAL", 0)
    nine, three = ConstOp.of(9, 4), ConstOp.of(3, 4)
    refill.add_ops([nine, cf.BranchOp(body, nine.result)])
    rest = compute(OPCODE_NUMBERS["INT_ADD"], (body.args[0], three.result), 4)
    body.add_ops([three, rest])
    test(body, rest.results[0], turn, number)
    return Region([start, refill, body])


def test_one_test_on_the_way_in_and_in_the_loop_is_done_once_at_its_start() -> None:
    region = asked_twice()
    assert entered_twice(region) is not None
    single_entries(region)
    assert entered_twice(region) is None
    tests = [block for block in region.blocks if isinstance(block.last_op, cf.ConditionalBranchOp)]
    assert len(tests) == 1
    assert not any(isinstance(op, UndefOp) for op in region.walk())


def test_two_tests_of_other_things_leave_the_loop_its_flag() -> None:
    for region in (asked_twice(number=1), asked_twice("INT_SLESS")):
        single_entries(region)
        assert entered_twice(region) is None
        ends = [block.last_op for block in region.blocks]
        assert sum(isinstance(op, cf.ConditionalBranchOp) for op in ends) == 3


def test_the_rest_of_a_turn_is_done_before_the_loop_in_blocks_of_its_own() -> None:
    region = two_ways_in()
    start, one, two, end = region.blocks
    assert single_entries(region, [2]) == 1
    assert entered_twice(region) is None
    (twin,) = set(region.blocks) - {start, one, two, end}
    assert [edge.source for edge in predecessors(twin)] == [start]
    assert [edge.source for edge in predecessors(two)] == [one]
    # It goes on to the start of the loop, or leaves, as a turn does.
    assert {edge.source for edge in predecessors(one)} == {start, twin, two}
    assert {edge.source for edge in predecessors(end)} == {twin, two}
    assert [op.name for op in twin.ops] == [op.name for op in two.ops]


def test_the_loop_may_start_at_the_other_place() -> None:
    region = two_ways_in()
    start, one, two, end = region.blocks
    assert single_entries(region, [3]) == 1
    (twin,) = set(region.blocks) - {start, one, two, end}
    assert [edge.source for edge in predecessors(twin)] == [start]
    assert {edge.source for edge in predecessors(two)} == {start, one, twin}


def test_a_turn_whose_values_are_used_after_the_loop_is_not_done_before_it() -> None:
    region = two_ways_in()
    _, one, two, end = region.blocks
    last = end.last_op
    assert last is not None
    last.operands[0] = two.args[0]
    before = len(region.blocks)
    assert not begin_outside(region, {one, two}, one, two)
    assert len(region.blocks) == before
    assert single_entries(region, [2]) is None
    assert single_entries(region, [0]) == 1
