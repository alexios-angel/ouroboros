"""A function written out as numbers and put back: nothing moves but what the answer moves."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from tests.support import (
    REG,
    SPACES,
    carried_by,
    corpus_functions,
    every_form,
    leave,
    listed,
    noted,
    shape_of,
    small,
    ssa_steps,
    through_the_pipeline,
    unchanged,
    well_linked,
)
from xdsl.dialects import cf, func, test
from xdsl.dialects.builtin import (
    ArrayAttr,
    DenseArrayBase,
    DenseIntElementsAttr,
    FileLineColLoc,
    Float32Type,
    IntAttr,
    IntegerAttr,
    IntegerType,
    ModuleOp,
    Signedness,
    StringAttr,
    UnitAttr,
    VectorType,
    i1,
    i32,
    i64,
)
from xdsl.ir import Attribute, Block, Operation, Region
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import registry
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    AT,
    BoolOp,
    BranchIndOp,
    CallIndOp,
    CallOp,
    CallOtherOp,
    ConstOp,
    InputOp,
    LoadOp,
    ReadOp,
    UndefOp,
    VarnodeAttr,
    WriteOp,
    _number,
    compute,
    int_type,
)
from ouroboros.passes.context import body_of
from ouroboros.passes.graph import simplify_regions
from ouroboros.passes.pcode import flat, rebuild
from ouroboros.sleigh.types import OPCODE_NUMBERS

ADD = OPCODE_NUMBERS["INT_ADD"]
BRANCH = flat._NAMED[cf.BranchOp]
# A number 128 bits wide whose low half has its top bit set, and its halves as written.
WIDE = (3 << 64) | (1 << 63) | 5
WIDE_HALVES = (-(1 << 63) + 5, 3)
# One 256 bits wide whose third word has its top bit set too, and its four words.
WIDER = (9 << 192) | (1 << 191) | WIDE
WIDER_WORDS = (*WIDE_HALVES, -(1 << 63), 9)


def chain(first: Any) -> list[tuple[int, ...]]:
    """A list of readers as it is linked, both ways."""
    found = []
    use = first
    while use is not None:
        found.append(
            (id(use), id(use._operation), use._index, id(use._prev_use), id(use._next_use))
        )
        use = use._next_use
    return found


def every_link(region: Region) -> list[Any]:
    """Every link `put` writes, by the objects linked: what an unchanged answer leaves alone."""
    found: list[Any] = [id(region._first_block), id(region._last_block)]
    for block in region.blocks:
        found.append(
            (
                *map(id, (block, block.parent, block._prev_block, block._next_block)),
                *map(id, (block._first_op, block._last_op)),
                chain(block.first_use),
                [
                    (id(a), a.index, id(a.block), id(a._type), chain(a.first_use))
                    for a in block._args
                ],
            )
        )
        for op in block.ops:
            found.append(
                (
                    *map(id, (op, op.parent, op._prev_op, op._next_op)),
                    [id(value) for value in op._operands],
                    [id(use) for use in op._operand_uses],
                    [id(successor) for successor in op._successors],
                    [id(use) for use in op._successor_uses],
                    [(id(r), id(r._type), chain(r.first_use)) for r in op.results],
                    str(op.properties),
                    str(op.attributes),
                )
            )
    return found


def a_block(*ops: Operation) -> Region:
    return Region([Block(ops)])


def carries(*words: int) -> tuple[int, ...]:
    """What a constant carries: one thing, the first in its table, a number of these words."""
    return 1, 1, flat.NUMBER, len(words), *words


def words_written(number: int, size: int) -> list[int]:
    """The words of a constant of `size` bytes, as they are written."""
    numbers = flat.write(a_block(ConstOp.of(number, size), func.ReturnOp())).numbers
    assert numbers[:3] == [flat.VERSION, 1, 8 * size]
    # Between its class and what it carries it says that nothing is not written.
    at = numbers.index(flat.CONST) + 2
    assert numbers[at - 1] == 0
    count = numbers[at + 3]
    words = numbers[at + 4 : at + 4 + count]
    # It reads nothing, makes one value of the only type and leads nowhere, and after it
    # come the return, nobody who reads the value and nothing that leads here.
    after = [0, 1, 0, 0, flat._KIND[func.ReturnOp], 0, 0, 0, 0, 0, 0, 0]
    assert numbers[at:] == [*carries(*words), *after]
    return words


@pytest.fixture
def no_class_met(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kinds are given in the order classes are met, so a test of them starts with none."""
    monkeypatch.setattr(flat, "_KIND", {})
    monkeypatch.setattr(flat, "_OTHERS", [])


@pytest.mark.usefixtures("no_class_met")
def test_a_function_is_written_as_the_layout_says() -> None:
    _, region = small()
    # Its return, made an operation of a class that is in no table.
    returned = region.blocks[1].last_op
    assert returned is not None
    Rewriter.replace_op(returned, test.TestTermOp(operands=returned.operands))
    written = flat.write(region)
    assert written.numbers == [
        *(8,),  # the version
        *(1, 32),  # one type, 32 bits wide
        *(1, 1, 0),  # one other class: it ends a block and is not dead unread
        *(3,),  # three blocks
        *(1, 0, 4),  # the first has one argument, of type 0, and four operations
        # A constant: all it carries is written, a number of one word, 5, and it has one
        # result of type 0.
        *(flat.CONST, 0, 1, 1, flat.NUMBER, 1, 5, 0, 1, 0, 0),
        *(ADD, 0, 0, 2, 0, 1, 1, 0, 0),  # the sum of values 0 and 1: one result of type 0
        *(ADD, 0, 0, 2, 2, 2, 1, 0, 0),  # the sum of value 2 and itself
        *(BRANCH, 0, 0, 1, 2, 0, 1, 2),  # a branch that hands value 2 to block 2
        *(1, 0, 1),  # the second has one argument, of type 0, and one operation
        *(flat.OTHER, 0, 0, 1, 4, 0, 0),  # the one of another class, which reads value 4
        *(1, 0, 1),  # the third has one argument too
        *(BRANCH, 0, 0, 1, 5, 0, 1, 1),  # and hands it to block 1
        *(1, 1, 0),  # the first block's argument is read by operation 1, as operand 0
        *(1, 1, 1),  # the constant by operation 1, as operand 1
        *(3, 3, 0, 2, 1, 2, 0),  # the sum by the branch, then as the doubling's second and first
        *(0,),  # the doubled sum by nobody
        *(1, 4, 0),  # the second block's argument by the one of another class
        *(1, 5, 0),  # the third's by its branch
        *(0,),  # nothing leads to the first block
        *(1, 5, 0),  # the third block's branch leads to the second, as its successor 0
        *(1, 3, 0),  # and the first block's to the third
    ]
    assert [len(written.blocks), len(written.ops), len(written.values)] == [3, 6, 6]
    assert written.types == [int_type(4)]
    # A number is written as signed 64-bit words, the lowest first,
    assert words_written(WIDE, 16) == [*WIDE_HALVES]
    assert words_written(WIDER, 32) == [*WIDER_WORDS]
    # and as many of them as it takes, whatever its width.
    assert words_written(5, 1) == words_written(5, 64) == [5] and words_written(0, 16) == []
    assert words_written((1 << 64) - 1, 8) == words_written((1 << 64) - 1, 16) == [-1]
    longest = {bit: len(words_written(1 << bit, 64)) for bit in (0, 63, 64, 127, 128, 192, 511)}
    assert longest == {0: 1, 63: 1, 64: 2, 127: 2, 128: 3, 192: 4, 511: 8}


def chosen(cases: dict[int, Block], default: Block) -> tuple[Region, cf.SwitchOp]:
    """A function that goes by the number it takes, and hands that on where one is taken."""
    entry = Block(arg_types=[int_type(4)])
    number = entry.args[0]
    handed = [[number] * len(block.args) for block in cases.values()]
    numbers = DenseIntElementsAttr.from_list(  # ty: ignore[no-matching-overload]
        VectorType(number.type, [len(cases)]), list(cases)
    )
    taken = [number] * len(default.args)
    switch = cf.SwitchOp(number, default, taken, numbers, list(cases.values()), handed)
    entry.add_op(switch)
    return Region([entry, *dict.fromkeys([default, *cases.values()])]), switch


def test_a_switch_is_written_with_its_cases_and_what_it_hands_each() -> None:
    takes, alone = Block([leave()], arg_types=[int_type(4)]), Block([leave()])
    region, switch = chosen({0xFFFFFFFF: alone, 5: takes}, takes)
    written = flat.write(region)
    # The numbers of its cases are read with their sign.
    carried = (1, flat.COUNTS, 3, 1, 0, 1, 2, flat.INTS, 2, -1, 5)
    for numbers in (written.numbers, flat.write(region, SPACES).numbers):
        assert ops_in(numbers)[0] == (flat._NAMED[cf.SwitchOp], 0, carried)
    assert not written.alike
    before, said = every_link(region), dict(switch.properties)
    rebuild.put(region, written, unchanged(written.numbers))
    assert every_link(region) == before and switch.properties == said
    switch.verify()

    # One that says other of what it hands on than its blocks take is not written.
    for name in (flat._CASE_SEGMENTS, flat._SEGMENTS):
        switch.properties[name] = DenseArrayBase.from_list(i32, [1, 0])
        assert "hands on other than its blocks take" in refusal(region)
        switch.properties[name] = said[name]
    # With no case at all it has no numbers.
    region, switch = chosen({}, Block([leave()], arg_types=[int_type(4)]))
    assert flat._CASES not in switch.properties
    carried = (1, flat.COUNTS, 1, 1, 2, flat.INTS, 0)
    assert ops_in(flat.write(region).numbers)[0][2] == carried


@pytest.mark.parametrize("cases", [(), (0xFFFFFFFF, 5)])
def test_a_switch_made_from_numbers_is_the_one_xdsl_makes(cases: tuple[int, ...]) -> None:
    takes, alone = Block([leave()], arg_types=[int_type(4)]), Block([leave()])
    region, switch = chosen(dict(zip(cases, (alone, takes), strict=False)), takes)
    made = Region()
    rebuild.build(made, flat.write(region, SPACES).numbers, SPACES)
    ours = made.blocks[0].first_op
    assert isinstance(ours, cf.SwitchOp) and ours is not switch
    assert list(ours.properties.items()) == list(switch.properties.items())
    ours.verify()


def test_a_wide_constant_an_answer_makes_is_put_with_every_word() -> None:
    region = a_block(func.ReturnOp())
    written = flat.write(region)
    answer = [
        *(0,),
        *(1, 256),  # one new type, 256 bits wide
        *(1, flat.CONST, 0, *carries(*WIDER_WORDS), 1, 0),  # operation 1, a constant of it
        *(1, 0, 1, 0),  # value 0 is its result
        *(0, 1, -1, 1),  # no new block, and one region of one block, held by no operation
        *(0, 0, 2, 1, 0),  # the block: no arguments, the constant and then the return
        *(0, 0),
        *(0, 0),
        *(0,),  # nobody reads the constant
        *(0,),
    ]
    assert rebuild.put(region, written, answer) is False
    made = region.blocks[0].first_op
    assert isinstance(made, ConstOp) and made.result.type == int_type(32)
    assert made.number == WIDER
    # Written again, it is the words the answer had.
    assert words_written(made.number, 32) == [*WIDER_WORDS]


def test_an_unchanged_answer_moves_no_link_of_a_small_function() -> None:
    module, region = small()
    well_linked(region)
    before = every_link(region)
    written = flat.write(region)
    assert rebuild.put(region, written, unchanged(written.numbers)) is False
    assert every_link(region) == before
    assert rebuild.put(region, written, unchanged(written.numbers, rested=True)) is True
    assert every_link(region) == before
    module.verify()


def test_a_changed_answer_leaves_what_the_same_change_made_through_xdsl_leaves() -> None:
    """New operations, types and an argument; other operands and another way to go;
    operations and a block gone."""
    module, region = small()
    entry, after, middle = region.blocks
    five, _, double, _ = entry.ops
    doubled = double._operand_uses
    left = middle.first_op
    assert left is not None
    written = flat.write(region)
    answer = [
        *(0,),
        *(2, 8, 128),  # new types 1 and 2: eight bits and 128
        # Operations 6 to 9: a 7, a narrow 9, a wide number, and a sum.
        *(4, flat.CONST, 0, *carries(7), 1, 0, flat.CONST, 0, *carries(9), 1, 1),
        *(flat.CONST, 0, *carries(*WIDE_HALVES), 1, 2, ADD, 0, 0, 1, 0),
        *(5, 0, 6, 0, 0, 7, 0, 0, 8, 0, 0, 9, 0),  # values 6 to 9 are theirs,
        *(1, 0),  # and value 10 is a new argument of type 0
        *(0, 1, -1, 2),  # no new block, and one region of two blocks
        *(0, 1, 0, 6, 6, 7, 8, 1, 9, 3),  # the first block: the constants, two sums, the branch
        *(1, 2, 10, 4, 1, 4),  # the second has the new argument before its own
        *(0, 0),
        *(0, 0),
        *(0, 0),
        *(2, 0, 6, 0),  # the old sum now reads the 7
        *(2, 0, 0, 0),  # the new one reads the first block's argument twice
        *(2, 2, 0, 1, 1),  # the branch hands the old sum and the argument to the second block
        *(1, 10, 0),  # the return reads the new argument
        *(4, 3, 1, 9, 1, 9, 0, 1, 0),  # value 0: by the branch, the new sum twice, the old sum
        *(1, 1, 1),
        *(0,),
        *(0,),
        *(1, 3, 0),  # the old sum: by the branch alone, now that the doubling is gone
        *(0,),
        *(1, 4, 0),
        *(0,),
        *(0,),
        *(1, 3, 0),  # one branch leads to the second block
    ]
    assert rebuild.put(region, written, answer) is False
    module.verify()
    # What is gone is left as xDSL leaves it: in no block, reading nothing and unread.
    assert five.parent is None and five.results[0].first_use is None
    assert double.parent is None and not double._operand_uses
    assert all(use._prev_use is None and use._next_use is None for use in doubled)
    assert middle.parent is None and middle.first_op is None and middle.first_use is None
    assert left.parent is None and not left._successors and not left._successor_uses
    assert middle.args[0].first_use is None

    other, other_region = small()
    entry, after, middle = other_region.blocks
    five, total, double, jump = entry.ops
    first = entry.args[0]
    entry.insert_ops_before([ConstOp.of(7, 4), ConstOp.of(9, 1), ConstOp.of(WIDE, 16)], five)
    seven = entry.first_op
    assert seven is not None
    total.operands[1] = seven.results[0]
    entry.erase_op(double)
    entry.erase_op(five)
    entry.insert_op_after(compute(ADD, (first, first), 4), total)
    extra = after.insert_arg(int_type(4), 0)
    jump.set_operands([total.results[0], first])
    jump.successors[0] = after
    returned = after.last_op
    assert returned is not None
    returned.operands[0] = extra
    other_region.erase_block(middle)
    other.verify()
    assert shape_of(module) == shape_of(other)


def refusal(region: Region) -> str:
    with pytest.raises(flat.NotWritten) as caught:
        flat.write(region)
    return str(caught.value)


def test_a_constant_is_written_when_512_bits_hold_its_number() -> None:
    # The widest register there is has 512 bits.
    longest = [1, 0, 0, 0, 0, 0, 0, -(1 << 63)]
    assert [words_written(1 << 511 | 1, size) for size in (64, 65, 640)] == [longest] * 3
    assert "512 bits do not hold" in refusal(a_block(ConstOp.of(-1, 65), func.ReturnOp()))


def test_a_value_with_a_name_is_written_as_any_other_and_keeps_it() -> None:
    plain, named = (a_block(ConstOp.of(5, 4), func.ReturnOp()) for _ in range(2))
    first = named.blocks[0].first_op
    assert first is not None
    first.results[0].name_hint = "five"
    written = flat.write(named)
    assert written.numbers == flat.write(plain).numbers
    rebuild.put(named, written, unchanged(written.numbers))
    assert first.results[0].name_hint == "five" and named.blocks[0].first_op is first


def test_what_the_twin_cannot_hold_is_not_written(monkeypatch: pytest.MonkeyPatch) -> None:
    inner = func.FuncOp("g", ((), ()), a_block(func.ReturnOp()))
    assert "a region of its own" in refusal(a_block(inner, func.ReturnOp()))

    outside = "something outside the region"
    assert outside in refusal(a_block(func.ReturnOp(ConstOp.of(5, 4).result)))
    inside = ConstOp.of(5, 4)
    func.ReturnOp(inside.result)
    assert outside in refusal(a_block(inside, func.ReturnOp()))

    # A place in a source is copied to what is made from a thing, which the twin does not do.
    here = FileLineColLoc(StringAttr("f.c"), IntAttr(1), IntAttr(1))
    placed = ConstOp.of(5, 4)
    placed.location = here
    assert "a place in a source" in refusal(a_block(placed, func.ReturnOp()))
    taking = Block([func.ReturnOp()], arg_types=[int_type(4)])
    taking.args[0].location = here
    assert "a place in a source" in refusal(Region([taking]))

    # A branch that hands a block other than the block takes: one way, and two ways.
    hands_on = "hands on other than its blocks take"
    target = Block([func.ReturnOp()], arg_types=[int_type(4)])
    assert hands_on in refusal(Region([Block([cf.BranchOp(target)]), target]))
    flag = BoolOp.create(operands=(ConstOp.of(1, 1).result,), result_types=(i1,))
    one = flag.operands[0]
    target = Block([func.ReturnOp()], arg_types=[int_type(4)])
    split = cf.ConditionalBranchOp(flag.result, target, [one, one], target, [])
    assert isinstance(one.owner, Operation)
    assert hands_on in refusal(Region([Block([one.owner, flag, split]), target]))

    # What a class settles is learned from its traits. A class whose traits settle too
    # little, or other than the twin takes for granted, is refused when it is first met.
    plain = a_block(ConstOp.of(5, 4), test.TestTermOp())
    for kind, facts, why in (
        (test.TestTermOp, (0, True, None), "settles too little"),
        (test.TestTermOp, (1, True, False), "settles too little"),
        (ConstOp, (0, False, False), "not what the twin takes it for"),
    ):
        with monkeypatch.context() as patched:
            patched.setattr(flat, "_KIND", {})
            patched.setattr(flat, "_OTHERS", [])
            patched.setitem(simplify_regions._FACTS, kind, facts)
            assert why in refusal(plain), (kind, facts)
    flat.write(plain)

    # The Python tells constants apart by the type their number has, and the twin by the
    # type of their result.
    odd = ConstOp.create(
        properties={"value": IntegerAttr(5, int_type(8))}, result_types=(int_type(4),)
    )
    assert "another type than its result" in refusal(a_block(odd, func.ReturnOp()))

    # The Python takes an operation of a class made from `pcode.const` for a constant,
    # and tells two operations apart by their names. The twin goes by the class.
    class Sub(ConstOp):
        name = "test.const"

    class Again(test.TestTermOp):
        pass

    with monkeypatch.context() as patched:
        patched.setattr(flat, "_KIND", {})
        patched.setattr(flat, "_OTHERS", [])
        patched.setattr(flat, "_NAMES", {})
        made = Sub.create(properties={"value": _number(5, 4)}, result_types=(int_type(4),))
        assert "made from a class the twin knows" in refusal(a_block(made, func.ReturnOp()))
        flat.write(plain)
        assert "two classes are named test.termop" in refusal(a_block(Again.create()))
    flat.write(plain)


def ops_in(numbers: Sequence[int]) -> list[tuple[int, int, tuple[int, ...]]]:
    """The operations of a written function: the class of each, the number for what it carries
    that is not written, and what is."""
    take = iter(numbers).__next__
    assert take() == flat.VERSION
    listed(take)
    for _ in range(take()):
        take(), take()
    found = []
    for _ in range(take()):
        listed(take)
        for _ in range(take()):
            found.append((take(), take(), tuple(carried_by(take))))
            listed(take), listed(take), listed(take)
    return found


def not_written(written: flat.Written) -> list[int]:
    """The number of each operation for what it carries that is not written."""
    return [rest for _, rest, _ in ops_in(written.numbers)]


def test_what_an_operation_carries_besides_has_a_number() -> None:
    def const(value: int, **attributes: Attribute) -> ConstOp:
        return ConstOp.create(
            properties={"value": _number(value, 4)},
            attributes=attributes,
            result_types=(int_type(4),),
        )

    a, b = StringAttr("a"), StringAttr("b")
    ops = [
        *(const(1), const(2)),  # nothing more than their numbers, which are written
        *(const(3, note=a), const(4, note=a)),  # the same more
        const(5, note=b),  # other
        *(const(6, note=a, more=b), const(7, more=b, note=a)),  # and in another order
        func.ReturnOp(),
    ]
    written = flat.write(a_block(*ops))
    assert not_written(written) == [0, 0, 1, 1, 2, 3, 4, 0]
    assert written.alike == [ops[2], *ops[4:7]]

    # What a branch with two ways hands on is written as well.
    one = ConstOp.of(1, 1)
    flag = BoolOp.create(operands=(one.result,), result_types=(i1,))
    target = Block([func.ReturnOp()])
    split = cf.ConditionalBranchOp(flag.result, target, [], target, [])
    written = flat.write(Region([Block([one, flag, split]), target]))
    assert not_written(written) == [0, 0, 0, 0] and not written.alike


def test_where_an_operation_came_from_is_written_in_any_case() -> None:
    def calls(target: int, at: Attribute) -> CallOp:
        properties = {"target": IntAttr(target)}
        call = CallOp.build(operands=[[]], properties=properties, result_types=[[]])
        call.attributes[AT] = at
        return call

    last = (1 << 64) - 1
    ops = [
        *(calls(1, IntAttr(0x10)), calls(1, IntAttr(last))),  # one call from two places
        calls(2, IntAttr(0x10)),  # and another
        # An address that 64 bits do not hold, and what is none, are for the Python to know.
        *(calls(1, IntAttr(last + 1)), calls(1, StringAttr("a"))),
        *noted(0x20, leave()),
    ]
    written = flat.write(a_block(*ops))
    assert [(rest, carried) for _, rest, carried in ops_in(written.numbers)] == [
        *((1, (*CAME_FROM, 0x10)), (1, (*CAME_FROM, -1)), (2, (*CAME_FROM, 0x10))),
        *((3, ()), (4, ()), (0, (*CAME_FROM, 0x20))),
    ]


def test_an_operation_made_like_another_carries_what_that_one_does() -> None:
    five = ConstOp.of(5, 4)
    five.attributes |= {"note": StringAttr("a"), AT: IntAttr(0x10)}
    region = a_block(five, func.ReturnOp())
    written = flat.write(region)
    answer = [
        *(0, 0),
        # Operation 2 is a constant like the first, but for its number and where it is from.
        *(1, flat.CONST, 1, 2, *CAME_FROM, 0x20, *carries(7)[1:], 1, 0),
        *(1, 0, 2, 0),
        *(0, 1, -1, 1),
        *(0, 0, 3, 0, 2, 1),  # the block: the two constants and the return
        *(0, 0, 0, 0, 0, 0),
        *(0, 0, 0),
    ]
    assert rebuild.put(region, written, answer) is False
    seven = five.next_op
    assert isinstance(seven, ConstOp) and seven.number == 7
    assert list(seven.attributes.items()) == [("note", StringAttr("a")), (AT, IntAttr(0x20))]
    assert five.number == 5 and five.attributes[AT] == IntAttr(0x10)


def a_new_op(op: Operation, kind: int) -> list[int]:
    """An operation an answer makes: its class, what it carries, and the type it gives."""
    return [flat._NAMED[type(op)], *flat._in_part(op, {}), 1, kind]


def describe(written: flat.Written, region: Region, rested: bool) -> list[int]:
    """The answer that says how `region` stands now, in the numbers it was written with.

    This is what the twin gives back, made here from the function itself after the
    Python has worked on it.
    """
    op_id = {op: at for at, op in enumerate(written.ops)}
    value_id = {value: at for at, value in enumerate(written.values)}
    block_id = {block: at for at, block in enumerate(written.blocks)}
    type_id = {kind: at for at, kind in enumerate(written.types)}
    new_types: list[int] = []
    new_ops: list[list[int]] = []
    new_values: list[list[int]] = []

    def type_of(kind: Any) -> int:
        if kind not in type_id:
            type_id[kind] = len(type_id)
            new_types.append(kind.width.data)
        return type_id[kind]

    blocks = list(region.blocks)
    for block in blocks:
        for argument in block.args:
            if argument not in value_id:
                value_id[argument] = len(value_id)
                new_values.append([1, type_of(argument.type)])
        for op in block.ops:
            if op in op_id:
                continue
            op_id[op] = len(op_id)
            (result,) = op.results
            new_ops.append(a_new_op(op, type_of(result.type)))
            value_id[result] = len(value_id)
            new_values.append([0, op_id[op], 0])

    def readers(read: Any) -> list[int]:
        found = [number for use in read.uses for number in (op_id[use.operation], use.index)]
        return [len(found) // 2, *found]

    answer = [int(rested), len(new_types), *new_types]
    for new in (new_ops, new_values):
        answer += [len(new), *(number for one in new for number in one)]
    answer += [0, 1, -1, len(blocks)]
    for block in blocks:
        ops = list(block.ops)
        answer += [block_id[block], len(block.args), *(value_id[a] for a in block.args)]
        answer += [len(ops), *(op_id[op] for op in ops)]
    for block in blocks:
        for op in block.ops:
            answer += [len(op.operands), *(value_id[value] for value in op.operands)]
            answer += [len(op.successors), *(block_id[led] for led in op.successors)]
    for block in blocks:
        for value in (*block.args, *(result for op in block.ops for result in op.results)):
            answer += readers(value)
    for block in blocks:
        answer += readers(block)
    return answer


def test_an_unchanged_answer_moves_no_link_of_real_functions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    met = {"put back": 0, "not written": 0}

    def round_trip(
        _: ModuleOp, region: Region, groups: tuple[str, ...], run: Callable[[], bool]
    ) -> bool:
        well_linked(region)
        before = every_link(region)
        try:
            written = flat.write(region)
        except flat.NotWritten:
            met["not written"] += 1
            return run()
        rebuild.put(region, written, unchanged(written.numbers))
        assert every_link(region) == before
        met["put back"] += 1
        return run()

    through_the_pipeline(tmp_path, monkeypatch, round_trip)
    assert met["put back"] >= 60 and not met["not written"], met


def test_what_simplify_made_of_a_function_is_put_onto_its_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy then has the function's shape: `put` can say all that `simplify` does."""
    met = {"changed": 0, "as it was": 0}

    def onto_a_copy(
        module: ModuleOp, region: Region, groups: tuple[str, ...], run: Callable[[], bool]
    ) -> bool:
        copy = module.clone()
        written = flat.write(region)
        twin = flat.write(body_of(copy))
        assert len(twin.numbers) == len(written.numbers)
        before = str(module)
        rested = run()
        assert rebuild.put(body_of(copy), twin, describe(written, region, rested)) is rested
        copy.verify()
        assert shape_of(copy) == shape_of(module)
        met["as it was" if str(module) == before else "changed"] += 1
        return rested

    through_the_pipeline(tmp_path, monkeypatch, onto_a_copy)
    assert met["changed"] >= 20 and met["as it was"] >= 20, met


def carried_in(numbers: Sequence[int]) -> list[tuple[int, ...]]:
    """What each operation of a function written whole carries, without how many it is."""
    ops = ops_in(numbers)
    assert not any(rest for _, rest, _ in ops)
    return [carried for _, _, carried in ops]


def anew(module: ModuleOp, region: Region) -> list[int]:
    """Write a function whole and build it from the numbers. Gives the numbers."""
    before = shape_of(module)
    numbers = flat.write(region, SPACES).numbers
    rebuild.build(region, numbers, SPACES)
    module.verify()
    assert shape_of(module) == before
    assert flat.write(region, SPACES).numbers == numbers
    return numbers


def test_a_decoded_function_is_written_whole_as_the_layout_says() -> None:
    """The crate's own tests read and write these same numbers (`WHOLE` in its `wire.rs`)."""
    held = ReadOp.of(REG, 8, 8)
    call = CallOp.build(operands=[[]], properties={"target": IntAttr(0x2000)}, result_types=[[]])
    ops = noted(0x1000, held, WriteOp.of(REG, 8, 8, held.result))
    ops += [*noted(0x1004, call), *noted(0x1009, leave())]
    old = Block(ops)
    region = Region([old])
    module = ModuleOp([func.FuncOp("f", ((), ()), region)])
    kinds = [flat._NAMED[type(op)] for op in ops]
    numbers = [
        *(8,),  # the version
        *(1, 64),  # one type, 64 bits wide
        *(0,),  # no class known only by its facts
        *(1,),  # one block
        *(0, 4),  # of no arguments and four operations
        # The read carries an address and a place, in space 2, at 8, 8 bytes. It makes value 0.
        *(kinds[0], 0, 2, *CAME_FROM, 0x1000, 1, flat.PLACE, 2, 8, 8, 0, 1, 0, 0),
        # The write carries the same, and reads value 0.
        *(kinds[1], 0, 2, *CAME_FROM, 0x1000, 1, flat.PLACE, 2, 8, 8, 1, 0, 0, 0),
        # The call carries where it goes.
        *(kinds[2], 0, 2, *CAME_FROM, 0x1004, 1, flat.ADDRESS, 0x2000, 0, 0, 0),
        *(kinds[3], 0, 1, *CAME_FROM, 0x1009, 0, 0, 0),
        *(1, 1, 0),  # the value is read by the write
        *(0,),  # nothing leads to the block
    ]
    assert flat.write(region, SPACES).numbers == numbers
    assert anew(module, region) == numbers
    # The block the region held has only left it: nothing of it was read or changed.
    assert region.blocks[0] is not old and old.parent is None
    assert list(old.ops) == ops and ops[1].operands[0] is held.result
    assert [use.operation for use in held.result.uses] == [ops[1]]


# What each operation of `every_form` carries: for each thing its place in the table and
# what it holds. The address of the instruction it came from has place 0.
CAME_FROM = (0, flat.ADDRESS)
REGISTER = (flat.PLACE, 2, 0, 8)
EVERY_FORM = [
    (*CAME_FROM, 0x1000, 1, flat.PLACE, 3, -8, 8),  # a place in space 3
    # A call in SSA form: where it goes, one register in and two out.
    (
        *(*CAME_FROM, 0x1000, 1, flat.ADDRESS, 0x2000),
        *(2, flat.LIST, 1, *REGISTER, 3, flat.LIST, 2, *REGISTER, flat.PLACE, 2, 64, 16),
    ),
    # A computed one, which no address was noted for.
    (1, flat.LIST, 1, *REGISTER, 2, flat.LIST, 0),
    (*CAME_FROM, 0x1008, 1, flat.TEXT, 7, *b"made_up"),
    # Two constants with an address and one without.
    (*CAME_FROM, 0x1008, *carries(7)[1:]),
    (*CAME_FROM, 0x1008, *carries(9)[1:]),
    carries(7)[1:],
    (1, flat.PLACE, 2, 8, 8),
    (*CAME_FROM, 0x100C, 1, flat.INTS, 2, 0x1010, 0x1020),
    (),
    # The branch two ways: the one flag, and nothing for either way.
    (*CAME_FROM, 0x1010, 1, flat.COUNTS, 3, 1, 0, 0),
    *((), (), ()),
    # A call cut down to its arguments: where it goes, and one register out.
    (*CAME_FROM, 0x1020, 1, flat.ADDRESS, 0x2000, 3, flat.LIST, 1, *REGISTER),
    (*CAME_FROM, 0x1020, 1, flat.TEXT, 7, *b"by_name"),  # a call by name
    (2, flat.LIST, 0),  # a computed call cut down, with no register out
    (1, flat.INT, -24, 2, flat.INT, 16),  # an object in the stack frame: start and size
    # Slots of the stack frame, below the stack pointer on entry and above it.
    (1, flat.PLACE, -1, -8, 8),
    (1, flat.PLACE, -1, 16, 8),
    # A string, in the bytes UTF-8 has for it, and an address inside a global.
    (
        *(1, flat.ADDRESS, 0x3000, 2, flat.TEXT, 8, *b"greeting"),
        *(3, flat.TEXT, 6, *b"na\xc3\xafve"),
    ),
    (1, flat.ADDRESS, -16, 2, flat.TEXT, 5, *b"table", 4, flat.INT, 8, 5, flat.INT, 64),
    # A field that is a floating-point number, whose reading has no name of its own.
    (
        *(1, flat.TEXT, 5, *b"angle", 2, flat.INT, 8),
        *(3, flat.TEXT, 0, 4, flat.TEXT, 5, *b"shape", 5, flat.UNIT),
    ),
    # Calls that take two such numbers and give one, and the return of one.
    (1, flat.ADDRESS, 0x2000, 3, flat.LIST, 0, 4, flat.COUNTS, 2, 1, 3, 5, flat.UNIT),
    (1, flat.TEXT, 3, *b"pow", 2, flat.COUNTS, 2, 1, 3, 3, flat.UNIT),
    (1, flat.UNIT),
]


def test_every_form_of_what_is_carried_is_written() -> None:
    numbers = anew(*every_form())
    assert numbers[:6] == [8, 3, 64, 128, 1, 0]
    assert carried_in(numbers) == EVERY_FORM


def test_every_form_of_what_is_carried_is_made_anew() -> None:
    module, region = every_form()
    anew(module, region)
    built = [op for block in region.blocks for op in block.ops]
    assert [op.attributes.get(AT) for op in built[:3]] == [IntAttr(0x1000), IntAttr(0x1000), None]
    assert list(built[1].properties) == ["target", "inputs", "outputs"]
    assert list(built[2].properties) == ["inputs", "outputs"]
    made: dict[str, list[dict[str, Any]]] = {}
    for op in region.blocks[2].ops:
        made.setdefault(op.name, []).append(op.properties)
    # A call cut down to its arguments, and one that says which of them are real numbers.
    assert [list(held) for held in made["pcode.call"]] == [
        ["target", "outputs"],
        ["target", "outputs", "reals", "returns_real"],
    ]
    assert [list(held) for held in made["pcode.callind"]] == [["outputs"]]
    by_name, power = made["high.call"]
    assert by_name == {"callee": StringAttr("by_name")}
    assert power["reals"] == ArrayAttr([IntAttr(1), IntAttr(3)])
    assert [list(held.items()) for held in made["high.var"]] == [
        [("offset", IntAttr(-24)), ("size", IntAttr(16))]
    ]
    assert [held["varnode"].key for held in made["pcode.read"]] == [("stack", -8, 8)]
    assert [held["varnode"].key for held in made["pcode.write"]] == [("stack", 16, 8)]
    string, inside = made["high.symbol"]
    assert string["text"] == StringAttr("na\u00efve")
    assert inside["address"] == IntAttr((1 << 64) - 16)
    assert [list(held)[-1] for held in made["high.member"]] == ["real"]
    assert made["pcode.return"] == [{"returns_real": UnitAttr()}]


def test_an_operation_made_bare_is_the_one_xdsl_makes() -> None:
    """Field for field, for every class a function is made anew of."""
    types = (int_type(8), int_type(1))
    properties: dict[str, Attribute] = {"value": IntAttr(7)}
    attributes: dict[str, Attribute] = {AT: IntAttr(0x1000)}
    assert len(flat._NAMED) > 70
    for made in map(flat.CLASS_OF.get, flat._NAMED.values()):
        assert made is not None
        for carried in ((types, properties, attributes), ((), {}, {})):
            ours = rebuild.bare(made, *carried)
            theirs = made.create(
                result_types=carried[0], properties=carried[1], attributes=carried[2]
            )
            assert type(ours) is type(theirs) is made
            mine, xdsls = vars(ours), vars(theirs)
            assert list(mine) != [] and set(mine) == set(xdsls), made.name
            for name in set(mine) - {"results"}:
                assert mine[name] == xdsls[name], (made.name, name)
                assert type(mine[name]) is type(xdsls[name]), (made.name, name)
            # What it carries is its own: another operation's is not changed with it.
            assert ours.properties is not carried[1] and ours.attributes is not carried[2]
            assert type(ours.results) is type(theirs.results)
            told = [[(vars(r) | {"op": None}) for r in op.results] for op in (ours, theirs)]
            assert told[0] == told[1] and len(told[0]) == len(carried[0]), made.name
            assert all(result.op is ours for result in ours.results)


def test_a_function_made_anew_goes_on_as_the_one_it_was_made_from(tmp_path: Path) -> None:
    """Decoded, and after every step to SSA form: the steps cannot tell the two apart."""
    lift = registry.get("frontends", "machine").lift
    met: Counter[str] = Counter()
    for analysis, entry in corpus_functions(tmp_path):
        spaces = [space.name for space in analysis.language.spaces]
        kept, module = lift(analysis, entry), lift(analysis, entry)
        region = body_of(module)
        steps = zip(ssa_steps(analysis, body_of(kept)), ssa_steps(analysis, region), strict=True)
        for step_kept, step in [(bool, bool), *steps]:
            assert step_kept() == step()
            numbers = flat.write(region, spaces).numbers
            rebuild.build(region, numbers, spaces)
            module.verify()
            assert shape_of(module) == shape_of(kept)
            met["made anew"] += 1
            met["carry something"] += sum(map(bool, carried_in(numbers)))
        for name in {type(op).name for op in region.walk()}:
            met[name] += 1
    assert met["made anew"] >= 80 and met["carry something"] >= 2000, met
    assert all(met[name] for name in ("cf.br", "cf.cond_br", "pcode.input", "pcode.call")), met


def refusal_whole(*ops: Operation) -> str:
    with pytest.raises(flat.NotWritten) as caught:
        flat.write(a_block(*ops, leave()), SPACES)
    return str(caught.value)


def test_a_call_may_say_only_which_registers_its_arguments_are_in() -> None:
    module, region = every_form()
    call, computed = (op for op in region.walk() if op.properties.get("inputs") is not None)
    for op in (call, computed):
        del op.properties["outputs"]
    call.properties.pop("reals", None)
    anew(module, region)
    built = [op for op in region.walk() if op.properties.get("inputs") is not None]
    assert [list(op.properties) for op in built] == [["target", "inputs"], ["inputs"]]


def test_what_cannot_be_made_anew_is_not_written_whole() -> None:
    def read(**attributes: Attribute) -> ReadOp:
        made = ReadOp.of(REG, 0, 8)
        made.attributes.update(attributes)
        return made

    def read_of(place: Attribute) -> ReadOp:
        return ReadOp.create(properties={"varnode": place}, result_types=(int_type(8),))

    def call(**properties: Attribute) -> CallOp:
        return CallOp.create(properties=properties)

    def reading(made: Any, **properties: Attribute) -> list[Operation]:
        """An operation of the class `made` that reads a constant, after the constant."""
        const = ConstOp.of(1, 8)
        return [const, made.create(operands=(const.result,), properties=properties)]

    none = ArrayAttr[VarnodeAttr]([])
    # What is refused below is written when it is as the dialect's own code makes it.
    assert flat.write(a_block(read(**{AT: IntAttr((1 << 64) - 1)}), leave()), SPACES)
    longest = VarnodeAttr.of(REG, (1 << 64) - 1, (1 << 31) - 1)
    assert flat.write(a_block(read_of(longest), leave()), SPACES)
    assert flat.write(a_block(call(target=IntAttr(1), inputs=none, outputs=none), leave()), SPACES)
    # A computed call as decoded carries nothing.
    assert flat.write(a_block(*reading(CallIndOp), leave()), SPACES)
    # A call cut down to its arguments says where its results come back, and no more.
    assert flat.write(a_block(call(target=IntAttr(1), outputs=none), leave()), SPACES)
    assert flat.write(a_block(*reading(CallIndOp, outputs=none), leave()), SPACES)

    def held(**properties: Attribute) -> high.VarOp:
        return high.VarOp.create(properties=properties, result_types=(int_type(8),))

    def named(**properties: Attribute) -> high.CallOp:
        return high.CallOp.create(properties=properties)

    # An object in the stack frame starts and ends where one signed word can say.
    lowest, highest = IntAttr(-(1 << 63)), IntAttr((1 << 63) - 1)
    assert flat.write(a_block(held(offset=lowest, size=highest), leave()), SPACES)
    assert flat.write(a_block(held(offset=highest, size=lowest), leave()), SPACES)
    assert flat.write(a_block(named(callee=StringAttr("f")), leave()), SPACES)

    # A class known only by its facts is written for a twin that works on the Python's
    # own objects, which stay. No object could be made for it from numbers.
    plain = a_block(ConstOp.of(5, 4), test.TestTermOp())
    flat.write(plain)
    with pytest.raises(flat.NotWritten, match="of a class that is not made anew"):
        flat.write(plain, SPACES)

    # Of an operation's attributes only the address it came from has a number.
    attributes = "has attributes the twin has no number for"
    assert attributes in refusal_whole(read(note=StringAttr("a")))
    assert attributes in refusal_whole(read(**{AT: StringAttr("a")}))
    assert attributes in refusal_whole(read(**{AT: IntAttr(1)}, note=StringAttr("a")))

    # An address and an offset are one word of 64 bits.
    beyond = "an address that 64 bits do not hold"
    assert beyond in refusal_whole(read(**{AT: IntAttr(1 << 64)}))
    assert beyond in refusal_whole(read(**{AT: IntAttr(-1)}))
    assert beyond in refusal_whole(read_of(VarnodeAttr.of(REG, 1 << 64, 8)))
    assert beyond in refusal_whole(call(target=IntAttr(1 << 64)))
    assert beyond in refusal_whole(call(target=IntAttr(1 << 64), inputs=none, outputs=none))
    assert beyond in refusal_whole(*reading(BranchIndOp, targets=ArrayAttr([IntAttr(1 << 64)])))
    assert beyond in refusal_whole(call(target=IntAttr(1 << 64), outputs=none))

    # A slot of the stack frame is counted from the stack pointer on entry, either way,
    # as far as one signed word counts. It is in no space of the language, and so is
    # written with no space's number.
    def slot(offset: int) -> list[int]:
        numbers = flat.write(a_block(read_of(VarnodeAttr.of("stack", offset, 8)), leave()), SPACES)
        return list(carried_in(numbers.numbers)[0])

    assert slot(-(1 << 63)) == [1, flat.PLACE, -1, -(1 << 63), 8]
    assert slot((1 << 63) - 1) == [1, flat.PLACE, -1, (1 << 63) - 1, 8]
    uncounted = "a slot of the stack frame that 64 bits do not count to"
    assert uncounted in refusal_whole(read_of(VarnodeAttr.of("stack", 1 << 63, 8)))
    assert uncounted in refusal_whole(read_of(VarnodeAttr.of("stack", -(1 << 63) - 1, 8)))
    # A language's own space of that name is a space like its others.
    own = (*SPACES, "stack")
    in_a_space = flat.write(a_block(read_of(VarnodeAttr.of("stack", 16, 8)), leave()), own)
    assert carried_in(in_a_space.numbers) == [(1, flat.PLACE, 4, 16, 8), ()]
    with pytest.raises(flat.NotWritten, match=beyond):
        flat.write(a_block(read_of(VarnodeAttr.of("stack", -8, 8)), leave()), own)

    # A place is in a space the language has, and is as long as 31 bits can say.
    place = "a place of {} bytes in {} has no number"
    assert place.format(8, "nowhere") in refusal_whole(read_of(VarnodeAttr.of("nowhere", 0, 8)))
    assert place.format(1 << 31, REG) in refusal_whole(read_of(VarnodeAttr.of(REG, 0, 1 << 31)))
    assert place.format(-1, REG) in refusal_whole(read_of(VarnodeAttr.of(REG, 0, -1)))
    assert "a place that is no varnode" in refusal_whole(read_of(IntAttr(5)))
    no_list = "the registers of a call are no list"
    assert no_list in refusal_whole(call(target=IntAttr(1), inputs=IntAttr(1), outputs=none))
    assert no_list in refusal_whole(call(target=IntAttr(1), inputs=none, outputs=IntAttr(1)))
    assert no_list in refusal_whole(call(target=IntAttr(1), outputs=IntAttr(1)))
    assert no_list in refusal_whole(*reading(CallIndOp, outputs=IntAttr(1)))
    wrong = ArrayAttr([IntAttr(1)])
    assert "a place that is no varnode" in refusal_whole(
        call(target=IntAttr(1), inputs=wrong, outputs=none)
    )

    # Properties have numbers as the dialect's own code gives them: those, of their
    # types, and in that order, which is part of what the Python compares.
    properties = "has properties the twin has no number for"
    a = StringAttr("a")
    for odd in (
        # An operation of these classes always carries something.
        [ReadOp.create(result_types=(int_type(8),))],
        [InputOp.create(result_types=(int_type(8),))],
        reading(WriteOp),
        [call()],
        [CallOtherOp.create()],
        reading(BranchIndOp),
        [call(inputs=none, outputs=none, target=IntAttr(1))],
        [call(target=IntAttr(1), outputs=none, inputs=none)],
        [call(target=a)],
        [call(target=a, inputs=none, outputs=none)],
        reading(CallIndOp, outputs=none, inputs=none),
        [CallOtherOp.create(properties={"userop": IntAttr(1)})],
        [CallOtherOp.create(properties={"userop": a, "note": a})],
        reading(BranchIndOp, targets=IntAttr(1)),
        reading(BranchIndOp, targets=ArrayAttr([IntAttr(1), a])),
        # A call cut down to its arguments, a call by name and an object in the frame.
        [call(outputs=none, target=IntAttr(1))],
        [call(target=a, outputs=none)],
        [call(outputs=none)],
        reading(CallIndOp, target=IntAttr(1), outputs=none),
        [named()],
        [named(callee=IntAttr(1))],
        [named(callee=a, note=a)],
        [held()],
        [held(offset=IntAttr(0))],
        [held(size=IntAttr(8), offset=IntAttr(0))],
        [held(offset=a, size=IntAttr(8))],
        [held(offset=IntAttr(0), size=a)],
        [held(offset=IntAttr(1 << 63), size=IntAttr(8))],
        [held(offset=IntAttr(-(1 << 63) - 1), size=IntAttr(8))],
        [held(offset=IntAttr(0), size=IntAttr(1 << 63))],
        [held(offset=IntAttr(0), size=IntAttr(-(1 << 63) - 1))],
        # These carry nothing, or only what the twin holds itself.
        [UndefOp.create(properties={"note": a}, result_types=(int_type(8),))],
        reading(LoadOp, note=a),
        [ConstOp.create(properties={"value": _number(5, 8), "note": a}, result_types=(i64,))],
        [ConstOp.create(properties={"note": a, "value": _number(5, 8)}, result_types=(i64,))],
    ):
        said = refusal_whole(*odd)
        assert properties in said, (odd[-1].name, said)

    # Every value is a plain integer of some width. Asked by the twin, another type is
    # written as one it knows nothing of, and here there is nothing to make it from.
    not_plain = "a value of a type that is no plain integer"
    for kind in (Float32Type(), IntegerType(8, Signedness.SIGNED)):
        taking = Region([Block([leave()], arg_types=[kind])])
        assert flat.write(taking).numbers[:3] == [flat.VERSION, 1, -1]
        with pytest.raises(flat.NotWritten, match=not_plain):
            flat.write(taking, SPACES)
