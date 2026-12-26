"""One floating point comparison read back from the flags a processor gives it in."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from itertools import product

import pytest
from xdsl.dialects import cf
from xdsl.dialects.builtin import i1
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.core.floating import encode, operate
from ouroboros.dialects.pcode import (
    BoolOp,
    Compute,
    ConstOp,
    LoadOp,
    ReturnOp,
    StoreOp,
    compute,
    constant,
    int_type,
    size_of,
)
from ouroboros.passes.pcode import idioms
from ouroboros.passes.pcode.rules import Builder, name_of
from ouroboros.sleigh.types import OPCODE_NUMBERS

NUMBERS = (0.0, -0.0, 1.0, 50.0, -3.5, math.inf, -math.inf, math.nan)


def unknown(size: int = 4) -> SSAValue:
    return LoadOp.build(operands=[ConstOp.of(0, 8).result], result_types=[int_type(size)]).result


def number(value: float) -> SSAValue:
    bits = encode(value, 4)
    assert bits is not None
    return ConstOp.of(bits, 4).result


def op(name: str, *inputs: SSAValue) -> SSAValue:
    return compute(OPCODE_NUMBERS[name], inputs, 1).result


def value_of(value: SSAValue, known: dict[SSAValue, float]) -> int:
    """What a value is when the unknowns are the numbers given."""
    if value in known:
        bits = encode(known[value], size_of(value))
        assert bits is not None
        return bits
    if isinstance(value.owner, ConstOp):
        return value.owner.number
    assert isinstance(value.owner, Compute)
    parts = [value_of(each, known) for each in value.owner.inputs]
    name = name_of(value)
    assert name is not None
    if name.startswith("FLOAT_"):
        answer = operate(name, parts, [size_of(each) for each in value.owner.inputs], 1)
        assert answer is not None
        return answer
    if name == "BOOL_NEGATE":
        return parts[0] ^ 1
    return parts[0] | parts[1] if name.endswith("_OR") else parts[0] & parts[1]


def read(value: SSAValue) -> SSAValue | None:
    assert isinstance(value.owner, Compute)
    return idioms.one_comparison(value.owner, Builder(1))


def shape(value: SSAValue | None) -> object:
    """A value as nested names, with the values it starts from as they are."""
    if value is None or not isinstance(value.owner, Compute):
        return value
    return (name_of(value), *(shape(each) for each in value.owner.inputs))


def assert_equal_everywhere(was: SSAValue, now: SSAValue, unknowns: list[SSAValue]) -> None:
    for numbers in product(NUMBERS, repeat=len(unknowns)):
        known = dict(zip(unknowns, numbers, strict=True))
        assert value_of(was, known) == value_of(now, known), numbers


def test_flags_of_one_comparison_are_that_comparison() -> None:
    x, y = unknown(), unknown()
    unordered = op("BOOL_OR", op("FLOAT_NAN", y), op("FLOAT_NAN", x))
    less, equal = op("FLOAT_LESS", x, y), op("FLOAT_EQUAL", x, y)
    below = op("INT_OR", unordered, less)
    for was, wanted in (
        (below, ("BOOL_NEGATE", ("FLOAT_LESSEQUAL", y, x))),
        (
            op("BOOL_OR", below, op("INT_OR", unordered, equal)),
            ("BOOL_NEGATE", ("FLOAT_LESS", y, x)),
        ),
        (op("BOOL_OR", less, equal), ("FLOAT_LESSEQUAL", x, y)),
        (op("BOOL_AND", equal, op("BOOL_NEGATE", unordered)), ("FLOAT_EQUAL", x, y)),
    ):
        now = read(was)
        assert now is not None and shape(now) == wanted
        assert_equal_everywhere(was, now, [x, y])


def test_a_constant_needs_no_question_whether_it_is_a_number() -> None:
    x = unknown()
    was = op("BOOL_OR", op("FLOAT_NAN", x), op("FLOAT_LESS", x, number(50.0)))
    now = read(was)
    assert now is not None and name_of(now) == "BOOL_NEGATE"
    assert_equal_everywhere(was, now, [x])
    was = op("BOOL_OR", op("FLOAT_NAN", x), op("FLOAT_LESS", number(50.0), x))
    now = read(was)
    assert now is not None and name_of(now) == "BOOL_NEGATE"
    assert_equal_everywhere(was, now, [x])


@pytest.mark.parametrize(("value", "answer"), [(0.0, 0), (math.inf, 0), (math.nan, None)])
def test_a_constant_that_is_a_number_is_no_nan(value: float, answer: int | None) -> None:
    asked = op("FLOAT_NAN", number(value))
    assert isinstance(asked.owner, Compute)
    found = idioms.nan_of_number(asked.owner, Builder(1))
    assert (None if found is None else constant(found)) == answer


def test_what_is_not_one_comparison_is_left_alone() -> None:
    x, y, z = unknown(), unknown(), unknown()
    less = op("FLOAT_LESS", x, y)
    for was in (
        op("BOOL_OR", less, op("FLOAT_NAN", x)),  # Not true when only `y` is no number.
        op("BOOL_OR", less, op("FLOAT_NAN", z)),
        op("BOOL_OR", less, op("FLOAT_EQUAL", x, z)),
        op("BOOL_OR", less, unknown(1)),
        op("BOOL_OR", op("FLOAT_NAN", x), op("FLOAT_NAN", y)),
        op("BOOL_OR", less, op("FLOAT_LESS", y, x)),
        op("BOOL_OR", op("FLOAT_NAN", x), op("FLOAT_LESS", x, number(math.nan))),
    ):
        assert read(was) is None


def mixture(rng: random.Random, pair: list[SSAValue]) -> SSAValue:
    """A value made of a few flags that say how two numbers stand to each other."""
    made = [op("FLOAT_NAN", each) for each in pair]
    for name in ("FLOAT_LESS", "FLOAT_LESSEQUAL", "FLOAT_EQUAL", "FLOAT_NOTEQUAL"):
        made += [op(name, *pair), op(name, *reversed(pair))]
    for _ in range(3):
        made.append(op("BOOL_NEGATE", rng.choice(made)))
        joined = rng.choice(("BOOL_OR", "INT_OR", "BOOL_AND", "INT_AND"))
        made.append(op(joined, *rng.sample(made, 2)))
    return made[-1]


def test_any_mixture_of_flags_keeps_its_value() -> None:
    rng = random.Random(7)
    x, y = unknown(), unknown()
    sides = (x, y, number(50.0), number(math.nan))
    answered = 0
    for _ in range(1500):
        was = mixture(rng, rng.sample(sides, 2))
        now = read(was)
        if now is not None:
            answered += 1
            assert_equal_everywhere(was, now, [x, y])
    assert answered > 300


def two_jumps(first: SSAValue, second: SSAValue, between: Sequence[Operation] = ()) -> Region:
    """`if (first) goto away; between; if (second) goto away; goto on;`, returning 1 or 2."""
    away, on = (
        Block([one := ConstOp.of(n, 4), ReturnOp.create(operands=[one.result])]) for n in (1, 2)
    )
    later, sooner = (BoolOp.build(operands=[flag], result_types=[i1]) for flag in (second, first))
    then = Block([*between, later, cf.ConditionalBranchOp(later.result, away, [], on, [])])
    start = Block([sooner, cf.ConditionalBranchOp(sooner.result, away, [], then, [])])
    return Region([start, then, away, on])


def unordered(x: SSAValue, y: SSAValue) -> SSAValue:
    return op("BOOL_OR", op("FLOAT_NAN", x), op("FLOAT_NAN", y))


def assert_joined(region: Region, wanted: SSAValue, unknowns: list[SSAValue]) -> None:
    """Join the two jumps, which then leave together where `wanted` is true."""
    start, then, away, on = region.blocks
    assert idioms.join_test(then)
    assert tuple(region.blocks) == (start, away, on)
    last = start.last_op
    assert isinstance(last, cf.ConditionalBranchOp) and isinstance(last.cond.owner, BoolOp)
    assert (last.then_block, last.else_block) == (away, on)
    assert_equal_everywhere(wanted, last.cond.owner.input, unknowns)


def test_two_jumps_of_one_comparison_are_one() -> None:
    x, y = unknown(), unknown()
    differs = op("BOOL_NEGATE", op("BOOL_OR", unordered(x, y), op("FLOAT_EQUAL", x, y)))
    wanted = op("FLOAT_NOTEQUAL", x, y)
    assert_joined(two_jumps(unordered(x, y), differs), wanted, [x, y])
    # The first may leave where its flag is clear.
    region = two_jumps(op("BOOL_NEGATE", unordered(x, y)), wanted)
    turned = region.blocks[0].last_op
    assert turned is not None
    turned.successors[0], turned.successors[1] = turned.successors[1], turned.successors[0]
    assert_joined(region, wanted, [x, y])


def test_other_jumps_stay_two() -> None:
    x, y = unknown(), unknown()
    differs = op("FLOAT_NOTEQUAL", x, y)
    # Of two comparisons each keeps its jump, and so does one with a store before it.
    other = op("FLOAT_EQUAL", x, unknown())
    region = two_jumps(unordered(x, y), other)
    assert not idioms.join_test(region.blocks[1])
    # Nothing that was made to find that out reads the flag any more.
    assert [use.operation.parent for use in other.uses] == [region.blocks[1]]
    store = StoreOp.build(operands=[ConstOp.of(0, 8).result, x])
    assert not idioms.join_test(two_jumps(unordered(x, y), differs, [store]).blocks[1])


def test_jumps_to_or_from_elsewhere_stay_two() -> None:
    x, y = unknown(), unknown()
    differs = op("FLOAT_NOTEQUAL", x, y)
    region = two_jumps(unordered(x, y), differs)
    start, then, away, _ = region.blocks
    flag = BoolOp.build(operands=[unordered(x, y)], result_types=[i1])
    region.add_block(Block([flag, cf.ConditionalBranchOp(flag.result, away, [], then, [])]))
    assert not idioms.join_test(then)
    region = two_jumps(unordered(x, y), differs)
    start, then, *_ = region.blocks
    assert then.last_op is not None
    then.last_op.successors[0] = start
    assert not idioms.join_test(then)
