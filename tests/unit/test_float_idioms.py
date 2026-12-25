"""One floating point comparison read back from the flags a processor gives it in."""

from __future__ import annotations

import math
import random
from itertools import product

import pytest
from xdsl.ir import SSAValue

from ouroboros.core.floating import encode, operate
from ouroboros.dialects.pcode import (
    Compute,
    ConstOp,
    LoadOp,
    compute,
    constant,
    int_type,
    size_of,
)
from ouroboros.passes import idioms
from ouroboros.passes.rules import Builder, name_of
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
