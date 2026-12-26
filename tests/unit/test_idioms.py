"""Compiler idioms read back: division and remainder by a constant.

Each rule is proved by the solver on one-byte values, where the search
written here answers. The fact the rules rest on does not depend on the
width, and is checked for wider values by trying numbers: every 16-bit one,
and the edges and a fixed sample of the 32-bit and 64-bit ones.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from itertools import product
from pathlib import Path
from typing import cast

import pytest
from tests.support import CORPUS, analysed
from xdsl.dialects import cf
from xdsl.dialects.builtin import i1
from xdsl.ir import Block, Region, SSAValue

from ouroboros.core.registry import registry
from ouroboros.dialects.pcode import (
    BoolOp,
    Compute,
    ConstOp,
    LoadOp,
    compute,
    constant,
    int_type,
    opcode_of,
)
from ouroboros.dialects.pcode import size_of as bytes_of
from ouroboros.passes.pcode import idioms
from ouroboros.passes.pcode.rules import Builder, match, rules_in
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.roads import DEFAULT_PASSES, HIGH_PASSES
from ouroboros.sleigh.types import OPCODE_NUMBERS
from ouroboros.solver import expr as E
from ouroboros.solver.solve import SAT, UNSAT, same
from ouroboros.symbolic import semantics

WIDTHS = (1, 2, 4, 8)
DIVISORS = (3, 5, 7, 10, 25, 100)


def unknown(size: int) -> SSAValue:
    """A value nothing is known about."""
    return LoadOp.build(operands=[ConstOp.of(0, 8).result], result_types=[int_type(size)]).result


def op(name: str, *inputs: SSAValue, size: int) -> SSAValue:
    return compute(OPCODE_NUMBERS[name], inputs, size).result


def const(value: int, size: int) -> SSAValue:
    return ConstOp.of(value, size).result


def meaning(value: SSAValue, names: dict[SSAValue, str]) -> E.Expr:
    """What a value computes, as the solver's expression over its unknowns."""
    owner = value.owner
    bits = 8 * bytes_of(value)
    if isinstance(owner, ConstOp):
        return E.const(owner.number, bits)
    if isinstance(owner, Compute):
        number = opcode_of(owner)
        assert number is not None
        found = semantics.compute(number, [meaning(v, names) for v in owner.inputs], bits)
        assert found is not None
        return found
    return E.var(names.setdefault(value, f"x{len(names)}"), bits)


def rewritten(rule: Callable[[Compute, Builder], SSAValue | None], value: SSAValue) -> SSAValue:
    owner = value.owner
    assert isinstance(owner, Compute)
    answer = rule(owner, Builder(bytes_of(value)))
    assert answer is not None, "the rule did not fit"
    return answer


def tried_values(bits: int, count: int) -> list[tuple[int, ...]]:
    """What `agree` tries for `count` unknowns of `bits` bits: every value where there
    are few, and elsewhere the edges and a fixed sample."""
    if bits == 8 or (bits == 16 and count == 1):
        return list(product(range(1 << bits), repeat=count))
    rng = random.Random(bits)
    top = (1 << bits) - 1
    edges = [0, 1, 2, top, top - 1, top >> 1, (top >> 1) + 1, (top >> 1) + 2]
    if count == 1:
        return [(x,) for x in edges + [rng.getrandbits(bits) for _ in range(500)]]
    tried = list(product(edges, repeat=count))
    return tried + [tuple(rng.getrandbits(bits) for _ in range(count)) for _ in range(500)]


def agree(before: SSAValue, after: SSAValue) -> None:
    """The two values are equal: proved where the solver can, tried on numbers elsewhere."""
    names: dict[SSAValue, str] = {}
    old, new = meaning(before, names), meaning(after, names)
    bits = 8 * bytes_of(next(iter(names)))
    if bits == 8:
        status = same(old, new, solver="python").status
        assert status != SAT
        if status == UNSAT:
            return
    # Where the search gives up, as on a division of two bytes, every value is tried.
    for values in tried_values(bits, len(names)):
        got, want = E.evaluate([old, new], dict(zip(names.values(), values, strict=True)))
        assert got == want, ([hex(x) for x in values], got, want)


def magic(bits: int, d: int, signed: bool) -> tuple[int, int]:
    """The multiplier and shift a compiler picks to divide a `bits` wide value by `d`.

    For a negative `d` the multiplier is negative too.
    """
    for shift in range(bits, 2 * bits + 1):
        multiplier = -(-(1 << shift) // abs(d))
        error = multiplier * abs(d) - (1 << shift)
        # `-x` reaches one further than `x` does.
        reach = (error << (bits - 1)) + (d < 0)
        if signed and error > 0 and reach <= 1 << shift:
            return (multiplier if d > 0 else -multiplier), shift
        if not signed and error * ((1 << bits) - 1) < 1 << shift:
            return multiplier, shift
    raise AssertionError((bits, d))


def unsigned_quotient(x: SSAValue, d: int) -> SSAValue:
    """`x / d` the way gcc and clang write it for an unsigned `x`."""
    size = bytes_of(x)
    bits = 8 * size
    multiplier, shift = magic(bits, d, False)
    wide = op("INT_ZEXT", x, size=2 * size)
    if multiplier < 1 << bits:
        product = op("INT_MULT", wide, const(multiplier, 2 * size), size=2 * size)
        shifted = op("INT_RIGHT", product, const(shift, 4), size=2 * size)
        return op("SUBPIECE", shifted, const(0, 4), size=size)
    # The multiplier needs one bit more than the register has.
    product = op("INT_MULT", wide, const(multiplier - (1 << bits), 2 * size), size=2 * size)
    top = op("SUBPIECE", product, const(size, 4), size=size)
    half = op("INT_RIGHT", op("INT_SUB", x, top, size=size), const(1, 4), size=size)
    total = op("INT_ADD", half, top, size=size)
    return op("INT_RIGHT", total, const(shift - bits - 1, 4), size=size)


def rounded_down(x: SSAValue, d: int) -> tuple[SSAValue, SSAValue]:
    """The signed product for `x / d` and its quotient rounded down, before the sign is added."""
    size = bytes_of(x)
    bits = 8 * size
    multiplier, shift = magic(bits, d, True)
    wide = op("INT_SEXT", x, size=2 * size)
    if multiplier < 1 << (bits - 1):
        product = op("INT_MULT", wide, const(multiplier, 2 * size), size=2 * size)
        shifted = op("INT_SRIGHT", product, const(shift, 4), size=2 * size)
        return product, op("SUBPIECE", shifted, const(0, 4), size=size)
    # The multiplier is negative as a register's worth, so `x` is added back.
    product = op("INT_MULT", wide, const(multiplier - (1 << bits), 2 * size), size=2 * size)
    top = op("SUBPIECE", product, const(size, 4), size=size)
    total = op("INT_ADD", top, x, size=size)
    return product, op("INT_SRIGHT", total, const(shift - bits, 4), size=size)


def signed_quotient(x: SSAValue, d: int, form: str) -> SSAValue:
    size = bytes_of(x)
    last = const(8 * size - 1, 4)
    _, down = rounded_down(x, d)
    if form == "add":
        return op("INT_ADD", down, op("INT_RIGHT", x, last, size=size), size=size)
    spread = op("INT_SRIGHT", x, last, size=size)
    if form == "negated":
        return op("INT_SUB", spread, down, size=size)
    return op("INT_SUB", down, spread, size=size)


def quotient_signed_by_itself(x: SSAValue, d: int) -> SSAValue:
    """`x / d` the way LLVM writes it: the one it adds back is the quotient's own sign."""
    size = bytes_of(x)
    bits = 8 * size
    multiplier, shift = magic(bits, d, True)
    # What a register holds of the multiplier; the rest is `x` added to or taken from the top.
    held = (multiplier + (1 << (bits - 1))) % (1 << bits) - (1 << (bits - 1))
    wide = op("INT_SEXT", x, size=2 * size)
    product = op("INT_MULT", wide, const(held, 2 * size), size=2 * size)
    top = op("SUBPIECE", product, const(size, 4), size=size)
    if multiplier != held:
        top = op("INT_ADD" if multiplier > held else "INT_SUB", top, x, size=size)
    if shift > bits:
        top = op("INT_SRIGHT", top, const(shift - bits, 4), size=size)
    return op("INT_ADD", top, op("INT_RIGHT", top, const(bits - 1, 4), size=size), size=size)


def shifted_out(x: SSAValue) -> SSAValue:
    """The sign of `x` in each bit, by a shift."""
    size = bytes_of(x)
    return op("INT_SRIGHT", x, const(8 * size - 1, 4), size=size)


def top_half(x: SSAValue) -> SSAValue:
    """The sign of `x` in each bit, as `cdq` leaves it: the top half of `x` made wider."""
    size = bytes_of(x)
    return op("SUBPIECE", op("INT_SEXT", x, size=2 * size), const(size, 4), size=size)


def shifted_down(x: SSAValue) -> SSAValue:
    """The same half, shifted down and cut."""
    size = bytes_of(x)
    wide = op("INT_SEXT", x, size=2 * size)
    down = op("INT_SRIGHT", wide, const(8 * size, 4), size=2 * size)
    return op("SUBPIECE", down, const(0, 4), size=size)


SPREADS = (shifted_out, top_half, shifted_down)


def bias(x: SSAValue, k: int, spread: Callable[[SSAValue], SSAValue] = shifted_out) -> SSAValue:
    """`2**k - 1` for a negative `x` and zero otherwise, as gcc makes it."""
    size = bytes_of(x)
    return op("INT_RIGHT", spread(x), const(8 * size - k, 4), size=size)


def is_division(answer: SSAValue, name: str, x: SSAValue, d: int) -> bool:
    sides = match(answer, name)
    mask = (1 << (8 * bytes_of(x))) - 1
    return sides is not None and sides[0] is x and constant(sides[1]) == d & mask


def test_the_rules_are_registered_and_the_pass_is_opt_in() -> None:
    assert rules_in(idioms.GROUP) == [
        "chosen_division",
        "exact_quotient",
        "joined_sign",
        "masked_quotient",
        "nan_of_number",
        "narrow_division",
        "one_comparison",
        "power_division",
        "power_remainder",
        "remainder",
        "signed_division",
        "spread_division",
        "unsigned_division",
        "whole_product",
    ]
    assert registry.get("passes", "idioms").name == "idioms"
    assert "idioms" not in DEFAULT_PASSES
    assert PassPipeline().steps() == DEFAULT_PASSES
    # Output printed from C's syntax tree has it, right after `known_bits`, and no pass
    # runs twice, even in a pipeline that names them already.
    high = PassPipeline(emitter="c-high").steps()
    assert high[high.index("known_bits") + 1] == "idioms" and high[-1] == HIGH_PASSES[-1]
    named = (*DEFAULT_PASSES, "idioms", *HIGH_PASSES)
    for steps in (high, PassPipeline(passes=named, emitter="c++-high").steps()):
        assert len(set(steps)) == len(steps)


@pytest.mark.parametrize("size", WIDTHS)
@pytest.mark.parametrize("d", DIVISORS)
def test_unsigned_division(size: int, d: int) -> None:
    x = unknown(size)
    before = unsigned_quotient(x, d)
    after = rewritten(idioms.unsigned_division, before)
    assert is_division(after, "INT_DIV", x, d)
    agree(before, after)


@pytest.mark.parametrize("size", WIDTHS)
@pytest.mark.parametrize("d", DIVISORS)
@pytest.mark.parametrize("form", ["subtract", "add", "negated"])
def test_signed_division(size: int, d: int, form: str) -> None:
    x = unknown(size)
    before = signed_quotient(x, d, form)
    after = rewritten(idioms.signed_division, before)
    assert is_division(after, "INT_SDIV", x, -d if form == "negated" else d)
    agree(before, after)


def spread(whole: SSAValue, y: SSAValue, times: int, other: int) -> SSAValue:
    """`y` and so many times each of the two halves of a quotient, one after the other."""
    size, halves = bytes_of(whole), cast(Compute, whole.owner)
    name = "INT_SUB" if match(whole, "INT_SUB") else "INT_ADD"
    first, second = halves.inputs
    total = op("INT_ADD", y, op("INT_MULT", first, const(times, size), size=size), size=size)
    return op(name, total, op("INT_MULT", second, const(other, size), size=size), size=size)


@pytest.mark.parametrize("size", WIDTHS)
@pytest.mark.parametrize("times", (7, -7, 4))
@pytest.mark.parametrize("form", ["subtract", "add", "negated"])
def test_a_quotient_whose_halves_are_apart_in_a_sum(size: int, times: int, form: str) -> None:
    x, y = unknown(size), unknown(size)
    whole = signed_quotient(x, 7, form)
    before = spread(whole, y, times, times)
    after = rewritten(idioms.spread_division, before)
    down = times < 0 if form != "negated" else times > 0
    sides = match(after, "INT_SUB" if down else "INT_ADD")
    assert sides is not None and sides[0] is y
    many = match(sides[1], "INT_MULT")
    assert many is not None and constant(many[1]) == abs(times)
    assert is_division(many[0], "INT_SDIV", x, 7)
    agree(before, after)
    # Not so many times the one half as the other.
    other = spread(whole, y, times, times + 1)
    assert idioms.spread_division(cast(Compute, other.owner), Builder(size)) is None


@pytest.mark.parametrize("size", (1, 2, 4))
def test_signed_division_with_the_sign_taken_from_the_product(size: int) -> None:
    # What gcc writes for AArch64: the sum is made wide and cut down after.
    x = unknown(size)
    product, _ = rounded_down(x, 3)
    _, shift = magic(8 * size, 3, True)
    top = op("INT_RIGHT", product, const(shift, 4), size=2 * size)
    sign = op("INT_RIGHT", product, const(16 * size - 1, 4), size=2 * size)
    before = op("SUBPIECE", op("INT_ADD", top, sign, size=2 * size), const(0, 4), size=size)
    after = rewritten(idioms.signed_division, before)
    assert is_division(after, "INT_SDIV", x, 3)
    agree(before, after)


@pytest.mark.parametrize("size", WIDTHS)
@pytest.mark.parametrize("d", [*DIVISORS, *(-d for d in DIVISORS)])
def test_signed_division_with_the_sign_taken_from_the_quotient(size: int, d: int) -> None:
    x = unknown(size)
    before = quotient_signed_by_itself(x, d)
    after = rewritten(idioms.signed_division, before)
    assert is_division(after, "INT_SDIV", x, d)
    agree(before, after)


def test_the_sign_is_all_that_is_left_only_above_the_number_itself() -> None:
    x, other = unknown(4), unknown(4)
    wide = op("INT_SEXT", x, size=8)
    itself, turned = (idioms.Scaled(x, True, by, 0, 32) for by in (1, -1))
    cut = [op("SUBPIECE", wide, const(at, 4), size=4) for at in (3, 4)]
    down = [op("INT_SRIGHT", wide, const(by, 4), size=8) for by in (30, 31)]
    assert [idioms.sign_of(value, itself) for value in (*cut, *down)] == [0, -1, 0, -1]
    # The sign of `x` is not that of its product with a negative number, nor of another's.
    assert [idioms.sign_of(value, turned) for value in (*cut, *down)] == [0] * 4
    assert idioms.sign_of(cut[1], idioms.Scaled(other, True, 1, 0, 32)) == 0


@pytest.mark.parametrize("spread", SPREADS)
@pytest.mark.parametrize("size", (1, 2, 4))
def test_signed_division_and_remainder_by_a_power_of_two(
    size: int, spread: Callable[[SSAValue], SSAValue]
) -> None:
    x = unknown(size)
    for k in (1, 3, 8 * size - 2):
        raised = bias(x, k, spread)
        # Each order of the operands of the sum is met.
        total = op("INT_ADD", *((x, raised) if k % 2 else (raised, x)), size=size)
        before = op("INT_SRIGHT", total, const(k, 4), size=size)
        after = rewritten(idioms.power_division, before)
        assert is_division(after, "INT_SDIV", x, 1 << k)
        agree(before, after)
        masked = op("INT_AND", total, const((1 << k) - 1, size), size=size)
        before = op("INT_SUB", masked, raised, size=size)
        after = rewritten(idioms.power_remainder, before)
        assert is_division(after, "INT_SREM", x, 1 << k)
        agree(before, after)


def fits_not(rule: Callable[[Compute, Builder], SSAValue | None], value: SSAValue) -> bool:
    return rule(cast("Compute", value.owner), Builder(bytes_of(value))) is None


@pytest.mark.parametrize("size", (1, 2, 4))
def test_a_half_is_rounded_by_the_sign_bit_itself(size: int) -> None:
    x, down = unknown(size), const(8 * size - 1, 4)
    sign = op("INT_RIGHT", x, down, size=size)
    for sides in ((x, sign), (sign, x)):
        total = op("INT_ADD", *sides, size=size)
        half = op("INT_SRIGHT", total, const(1, 4), size=size)
        after = rewritten(idioms.power_division, half)
        assert is_division(after, "INT_SDIV", x, 2)
        agree(half, after)
        rest = op("INT_SUB", op("INT_AND", total, const(1, size), size=size), sign, size=size)
        after = rewritten(idioms.power_remainder, rest)
        assert is_division(after, "INT_SREM", x, 2)
        agree(rest, after)
        # One is too little to round a quarter by.
        assert fits_not(idioms.power_division, op("INT_SRIGHT", total, const(2, 4), size=size))


def rest_of(whole: SSAValue, sign: SSAValue, k: int, cut: int | None = None) -> SSAValue:
    """`((whole + b) & (2**k - 1)) - b`, with `b` made of `sign`, and with `cut` the sum kept
    in the half of its bytes that begins there."""
    size = bytes_of(whole)
    source = sign if k == 1 else shifted_out(sign)
    raised = op("INT_RIGHT", source, const(8 * size - k, 4), size=size)
    total = op("INT_ADD", whole, raised, size=size)
    if cut is None:
        kept = op("INT_AND", total, const((1 << k) - 1, size), size=size)
    else:
        half = op("SUBPIECE", total, const(cut, 4), size=size // 2)
        low = op("INT_AND", half, const((1 << k) - 1, size // 2), size=size // 2)
        kept = op("INT_ZEXT", low, size=size)
    return op("INT_SUB", kept, raised, size=size)


@pytest.mark.parametrize("k", (1, 3))
def test_the_rest_of_a_quotient_takes_the_sign_of_what_was_shifted(k: int) -> None:
    x, y = unknown(2), unknown(2)
    for by in (1, 2):
        raised = op("INT_ADD", x, bias(x, by), size=2)
        whole = op("INT_SDIV", x, const(1 << by, 2), size=2)
        before = rest_of(whole, raised, k)
        after = rewritten(idioms.power_remainder, before)
        assert is_division(after, "INT_SREM", whole, 1 << k)
        agree(before, after)
        # That of another number, or of one raised for another division, says nothing.
        for number, divisor in ((y, 1 << by), (x, 8)):
            other = op("INT_SDIV", number, const(divisor, 2), size=2)
            assert fits_not(idioms.power_remainder, rest_of(other, raised, k))


def test_the_sign_of_a_quotient_is_that_of_the_number_chosen_for_it() -> None:
    x = unknown(4)
    shift, held = chosen(BELOW[0], x, op("INT_ADD", x, const(3, 4), size=4))
    number = cast("Compute", shift.owner).inputs[0]
    whole = op("INT_SDIV", x, const(4, 4), size=4)
    after = rewritten(idioms.power_remainder, rest_of(whole, number, 1))
    assert is_division(after, "INT_SREM", whole, 2), held


def test_a_remainder_may_be_kept_in_half_of_its_bytes() -> None:
    x = unknown(2)
    before = rest_of(x, x, 3, cut=0)
    after = rewritten(idioms.power_remainder, before)
    assert is_division(after, "INT_SREM", x, 8)
    agree(before, after)
    assert fits_not(idioms.power_remainder, rest_of(x, x, 3, cut=1))


# How `x < 0` is asked: the test, its sides, whether it is turned over, and whether what it
# leads to where it holds is the raised number. `None` stands for `x`.
Asked = tuple[str, int | None, int | None, bool, bool]
BELOW: tuple[Asked, ...] = (
    ("INT_SLESS", None, 0, False, True),
    ("INT_SLESS", -1, None, False, False),
    ("INT_SLESSEQUAL", 0, None, False, False),
    ("INT_SLESSEQUAL", None, -1, False, True),
    ("INT_SLESS", None, 0, True, False),
)
NOT_BELOW: tuple[Asked, ...] = (
    ("INT_SLESS", None, 0, False, False),
    ("INT_SLESS", None, 0, True, True),
    ("INT_SLESS", None, 1, False, True),
    ("INT_SLESS", 0, None, False, False),
    ("INT_SLESSEQUAL", None, 0, False, True),
    ("INT_LESS", None, 0, False, True),
)


def flag_of(asked: Asked, x: SSAValue) -> BoolOp:
    """The flag of a test of `x`."""
    name, *sides, turned, _ = asked
    test = op(name, *(x if side is None else const(side, 4) for side in sides), size=1)
    test = op("BOOL_NEGATE", test, size=1) if turned else test
    return BoolOp.build(operands=[test], result_types=[i1])


def chosen(
    asked: Asked, x: SSAValue, raised: SSAValue, k: int = 2, tested: SSAValue | None = None
) -> tuple[SSAValue, Region]:
    """`(x < 0 ? raised : x) >> k`, chosen by a jump past one block, or between two for a
    test turned over."""
    flag, end = flag_of(asked, tested or x), Block(arg_types=[int_type(4)])
    where_it_holds, other = (raised, x) if asked[-1] else (x, raised)
    middle = Block([cf.BranchOp(end, other)])
    second = [Block([cf.BranchOp(end, where_it_holds)])] if asked[-2] else []
    first = (second[0], []) if second else (end, [where_it_holds])
    start = Block([flag, cf.ConditionalBranchOp(flag.result, *first, middle, [])])
    region = Region([start, middle, *second, end])
    return op("INT_SRIGHT", end.args[0], const(k, 4), size=4), region


def fits(value: SSAValue) -> SSAValue | None:
    return idioms.chosen_division(cast("Compute", value.owner), Builder(4))


@pytest.mark.parametrize("asked", BELOW)
def test_a_shift_of_a_number_raised_below_0_is_a_division(asked: Asked) -> None:
    x, y = unknown(4), unknown(4)
    for k in (1, 2, 30):
        value, held = chosen(asked, x, op("INT_ADD", x, const((1 << k) - 1, 4), size=4), k)
        assert is_division(rewritten(idioms.chosen_division, value), "INT_SDIV", x, 1 << k), held
    # What is added is folded into what `x` is made of.
    less = op("INT_ADD", y, const(-1, 4), size=4)
    value, held = chosen(asked, less, op("INT_ADD", y, const(2, 4), size=4))
    assert is_division(rewritten(idioms.chosen_division, value), "INT_SDIV", less, 4), held


@pytest.mark.parametrize("asked", NOT_BELOW)
def test_a_shift_after_another_test_is_no_division(asked: Asked) -> None:
    x = unknown(4)
    value, held = chosen(asked, x, op("INT_ADD", x, const(3, 4), size=4))
    assert fits(value) is None, held


def test_a_shift_of_what_is_raised_otherwise_is_no_division() -> None:
    x, y = unknown(4), unknown(4)
    three = op("INT_ADD", x, const(3, 4), size=4)
    for raised, k, tested in (
        (op("INT_ADD", x, const(1, 4), size=4), 2, x),
        (op("INT_ADD", y, const(3, 4), size=4), 2, x),
        (three, 2, y),
        # Two to the 31 is negative.
        (op("INT_ADD", x, const((1 << 31) - 1, 4), size=4), 31, x),
    ):
        value, held = chosen(BELOW[0], x, raised, k, tested)
        assert fits(value) is None, held


def unsigned_top(x: SSAValue, d: int, k: int) -> SSAValue:
    """The top of `x` times the unsigned multiplier for `d`, with `k` bits more than `x / d`."""
    size = bytes_of(x)
    multiplier, shift = magic(8 * size, d, False)
    product = op(
        "INT_MULT", op("INT_ZEXT", x, size=2 * size), const(multiplier, 2 * size), size=2 * size
    )
    shifted = op("INT_RIGHT", product, const(shift - k, 4), size=2 * size)
    return op("SUBPIECE", shifted, const(0, 4), size=size)


@pytest.mark.parametrize("size", WIDTHS)
@pytest.mark.parametrize("d", [3, 5])
def test_a_remainder_through_a_quotient_with_its_low_bits_cleared(size: int, d: int) -> None:
    # gcc's `x % d` for a `d` one more than `2**k`: `d` times the quotient is the top
    # half the quotient is shifted from, with its low `k` bits cleared, plus the quotient.
    x = unknown(size)
    k = (d - 1).bit_length() - 1
    cleared = op("INT_AND", unsigned_top(x, d, k), const(-(1 << k), size), size=size)
    after = rewritten(idioms.masked_quotient, cleared)
    inner = match(after, "INT_LEFT")
    assert inner is not None and constant(inner[1]) == k and is_division(inner[0], "INT_DIV", x, d)
    agree(cleared, after)
    times = op("INT_ADD", after, inner[0], size=size)
    answer = rewritten(idioms.remainder, op("INT_SUB", x, times, size=size))
    assert is_division(answer, "INT_REM", x, d)


def joined_sum(pairs: tuple[tuple[SSAValue, SSAValue], ...], offset: int) -> SSAValue:
    """The piece at `offset` of the sum of each pair's two words joined."""
    size = bytes_of(pairs[0][0])
    joined = [op("PIECE", *pair, size=2 * size) for pair in pairs]
    return op("SUBPIECE", op("INT_ADD", *joined, size=2 * size), const(offset, 4), size=size)


def end_around(first: SSAValue, second: SSAValue, offset: int) -> SSAValue:
    """The piece at `offset` of `first:first + second:second`."""
    return joined_sum(((first, first), (second, second)), offset)


def inverted(
    word: SSAValue, s: SSAValue, d: int, inverse: int, taken: str = "INT_SUB", rest: str = "INT_REM"
) -> SSAValue:
    """`(word - s % d) * inverse`, with the remainder `rest` and the difference `taken`."""
    size = bytes_of(word)
    left = op(taken, word, op(rest, s, const(d, size), size=size), size=size)
    return op("INT_MULT", left, const(inverse, size), size=size)


@pytest.mark.parametrize("size", WIDTHS)
@pytest.mark.parametrize("d", [3, 5, 17, 255])
def test_a_quotient_of_two_words_by_a_divisor_of_a_word_less_one(size: int, d: int) -> None:
    # gcc's low half of `high:low / d`, for a `d` that divides a word's largest number:
    # what is left once the remainder is taken away, times the inverse of `d`.
    low, high = unknown(size), unknown(size)
    # The sum is added either way round.
    for words in ((low, high), (high, low)):
        before = inverted(low, end_around(*words, size), d, pow(d, -1, 1 << (8 * size)))
        after = rewritten(idioms.exact_quotient, before)
        cut = match(after, "SUBPIECE")
        division = match(cut[0], "INT_DIV") if cut is not None else None
        assert cut is not None and constant(cut[1]) == 0
        assert division is not None and constant(division[1]) == d
        assert list(match(division[0], "PIECE") or []) == [high, low]
        agree(before, after)


def test_what_is_not_a_quotient_of_two_words_is_left_alone() -> None:
    low, high = unknown(4), unknown(4)
    s = end_around(low, high, 4)
    three = pow(3, -1, 1 << 32)
    for others in (
        # Seven does not divide 2**32 - 1, another number is not the inverse, and a
        # remainder by nothing is no division.
        inverted(low, s, 7, pow(7, -1, 1 << 32)),
        inverted(low, s, 3, three + 2),
        inverted(low, s, 0, three),
        # A signed remainder, and the remainder added instead of taken away.
        inverted(low, s, 3, three, rest="INT_SREM"),
        inverted(low, s, 3, three, taken="INT_ADD"),
        # The low half of the sum, and sums of which one half is not one word twice:
        # the low word once, the low word as the top word only, and the other word mixed.
        inverted(low, end_around(low, high, 0), 3, three),
        inverted(low, joined_sum(((low, high), (high, high)), 4), 3, three),
        inverted(low, joined_sum(((high, low), (high, high)), 4), 3, three),
        inverted(low, joined_sum(((low, low), (high, low)), 4), 3, three),
    ):
        assert idioms.exact_quotient(others.owner, Builder(4)) is None  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize("size", [1, 4])
@pytest.mark.parametrize("widen", ["INT_ZEXT", "INT_SEXT"])
def test_the_top_of_a_product_joined_to_the_product_of_its_low_halves_is_the_product(
    size: int, widen: str
) -> None:
    a, b = unknown(size), unknown(size)
    big = (1 << (8 * size)) * 3 + 7
    for wide, narrow in ((op(widen, b, size=2 * size), b), (const(big, 2 * size), const(7, size))):
        whole = op("INT_MULT", op(widen, a, size=2 * size), wide, size=2 * size)
        top = op("SUBPIECE", whole, const(size, 4), size=size)
        joined = op("PIECE", top, op("INT_MULT", narrow, a, size=size), size=2 * size)
        assert rewritten(idioms.whole_product, joined) is whole
        agree(joined, whole)


def test_halves_of_other_products_are_left_apart() -> None:
    a, b = unknown(4), unknown(4)
    whole = op("INT_MULT", op("INT_ZEXT", a, size=8), op("INT_ZEXT", b, size=8), size=8)
    wider = op("INT_MULT", op("INT_ZEXT", a, size=16), op("INT_ZEXT", b, size=16), size=16)
    for top, low in (
        # The low half of another product, and the product's own low half in its top's place.
        (op("SUBPIECE", whole, const(4, 4), size=4), op("INT_MULT", a, a, size=4)),
        (op("SUBPIECE", whole, const(0, 4), size=4), op("INT_MULT", a, b, size=4)),
        # A middle piece of a wider product, and a constant whose low half is another.
        (op("SUBPIECE", wider, const(4, 4), size=4), op("INT_MULT", a, b, size=4)),
        (
            op(
                "SUBPIECE",
                op("INT_MULT", op("INT_ZEXT", a, size=8), const(0x1_0000_0007, 8), size=8),
                const(4, 4),
                size=4,
            ),
            op("INT_MULT", a, const(5, 4), size=4),
        ),
    ):
        joined = op("PIECE", top, low, size=8)
        assert idioms.whole_product(joined.owner, Builder(8)) is None  # ty: ignore[invalid-argument-type]


def sign_joined(
    x: SSAValue, offset: int = -1, shift: int = -1, widen: str = "INT_SEXT", sizes: str = ""
) -> SSAValue:
    """`zext(widen(x)[offset:]) << shift | zext(x)`, which is the number of two words
    x86's `cdq` makes of `x` where the piece is the top half and the shift its width.
    `sizes` makes one of the sizes another: `piece` a piece one byte short, `wide` the
    widened number one and a half times `x`, and `whole` all three times `x`."""
    n = bytes_of(x)
    total = 3 * n if sizes == "whole" else 2 * n
    widened = op(widen, x, size=3 * n // 2 if sizes == "wide" else 2 * n)
    at = const(n if offset < 0 else offset, 4)
    piece = op("SUBPIECE", widened, at, size=n - 1 if sizes == "piece" else n)
    moved = const(8 * n if shift < 0 else shift, 4)
    high = op("INT_LEFT", op("INT_ZEXT", piece, size=total), moved, size=total)
    return op("INT_OR", high, op("INT_ZEXT", x, size=total), size=total)


@pytest.mark.parametrize("size", [1, 2, 4])
def test_a_number_joined_to_the_top_of_its_sign_extension_is_that_extension(size: int) -> None:
    x = unknown(size)
    joined = sign_joined(x)
    sides = match(joined, "INT_OR")
    assert sides is not None
    for whole in (joined, op("INT_OR", sides[1], sides[0], size=2 * size)):
        answer = rewritten(idioms.joined_sign, whole)
        inner = match(answer, "INT_SEXT")
        assert inner is not None
        assert inner[0] is x
        agree(whole, answer)


def test_other_joins_of_halves_are_no_sign_extension() -> None:
    x, y = unknown(4), unknown(4)
    other = match(sign_joined(y), "INT_OR")
    assert other is not None
    for joined in (
        # The top half moved one bit short, the low half in its place, the top of a zero
        # extension, and the top of another number's extension.
        sign_joined(x, shift=31),
        sign_joined(x, offset=0),
        sign_joined(x, widen="INT_ZEXT"),
        op("INT_OR", other[0], op("INT_ZEXT", x, size=8), size=8),
        # A piece one byte short, of a number widened too little, and a join wider than
        # the two halves.
        sign_joined(x, sizes="piece"),
        sign_joined(x, sizes="wide"),
        sign_joined(x, sizes="whole"),
    ):
        made = joined.owner
        assert isinstance(made, Compute)
        assert idioms.joined_sign(made, Builder(bytes_of(joined))) is None


def narrowed(name: str, x: SSAValue, d: SSAValue, widen: str = "INT_SEXT", at: int = 0) -> SSAValue:
    """`(narrow)(widen(x) name d)`: the low part, or the part at `at`, of a quotient or a
    remainder of `x` widened to eight bytes."""
    whole = op(name, op(widen, x, size=8), d, size=8)
    return op("SUBPIECE", whole, const(at, 4), size=4)


@pytest.mark.parametrize("name", ["INT_SDIV", "INT_SREM"])
def test_a_signed_division_of_widened_numbers_narrowed_is_the_division_of_the_numbers(
    name: str,
) -> None:
    for size in (1, 2, 4):
        x, y = unknown(size), unknown(size)
        for d in (
            op("INT_SEXT", y, size=2 * size),
            const(8, 2 * size),
            const(-3 % 256 ** (2 * size), 2 * size),
            # The least number `size` bytes hold, the last one narrowed.
            const(-(1 << (8 * size - 1)) % 256 ** (2 * size), 2 * size),
        ):
            whole = op(name, op("INT_SEXT", x, size=2 * size), d, size=2 * size)
            low = op("SUBPIECE", whole, const(0, 4), size=size)
            answer = rewritten(idioms.narrow_division, low)
            sides = match(answer, name)
            assert sides is not None
            assert sides[0] is x
            agree(low, answer)


def test_other_parts_and_divisions_of_widened_numbers_stay_wide() -> None:
    x, y, z = unknown(4), unknown(4), unknown(2)
    for low in (
        # The top half, a number widened without its sign, and an unsigned division.
        narrowed("INT_SREM", x, const(8, 8), at=4),
        narrowed("INT_SREM", x, const(8, 8), widen="INT_ZEXT"),
        narrowed("INT_REM", x, const(3, 8)),
        # A divisor widened without its sign, or from a narrower number, and one that four
        # bytes do not hold with its sign.
        narrowed("INT_SDIV", x, op("INT_ZEXT", y, size=8)),
        narrowed("INT_SDIV", x, op("INT_SEXT", z, size=8)),
        narrowed("INT_SDIV", x, const(1 << 31, 8)),
        # A dividend widened from a narrower number.
        narrowed("INT_SDIV", z, const(8, 8)),
    ):
        made = low.owner
        assert isinstance(made, Compute)
        assert idioms.narrow_division(made, Builder(4)) is None


def test_a_quotient_kept_wide_is_extended() -> None:
    x = unknown(4)
    product = op("INT_MULT", op("INT_ZEXT", x, size=8), const(0xCCCCCCCD, 8), size=8)
    before = op("INT_RIGHT", product, const(34, 4), size=8)
    after = rewritten(idioms.unsigned_division, before)
    inner = match(after, "INT_ZEXT")
    assert inner is not None and is_division(inner[0], "INT_DIV", x, 5)
    agree(before, after)


@pytest.mark.parametrize("size", WIDTHS)
@pytest.mark.parametrize(("name", "answer"), [("INT_DIV", "INT_REM"), ("INT_SDIV", "INT_SREM")])
def test_remainder(size: int, name: str, answer: str) -> None:
    x = unknown(size)
    quotient = op(name, x, const(7, size), size=size)
    # Seven times the quotient, as a product and as a shift and a subtraction.
    for times in (
        op("INT_MULT", quotient, const(7, size), size=size),
        op("INT_SUB", op("INT_LEFT", quotient, const(3, 4), size=size), quotient, size=size),
    ):
        before = op("INT_SUB", x, times, size=size)
        after = rewritten(idioms.remainder, before)
        assert is_division(after, answer, x, 7)
        agree(before, after)


def test_what_is_not_a_division_is_left_alone() -> None:
    x = unknown(4)
    wide = op("INT_ZEXT", x, size=8)

    def top(multiplier: int, shift: int) -> SSAValue:
        product = op("INT_MULT", wide, const(multiplier, 8), size=8)
        return op(
            "SUBPIECE", op("INT_RIGHT", product, const(shift, 4), size=8), const(0, 4), size=4
        )

    plain = [
        # A shift alone, and a product by a power of two.
        op("INT_RIGHT", x, const(3, 4), size=4),
        top(1 << 20, 23),
        # One less than the multiplier for five: wrong for x = 5.
        top(0xCCCCCCCC, 34),
        # A multiplier too rough for the whole width: wrong for big x.
        top(0xCCCD, 18),
    ]
    for value in plain:
        owner = value.owner
        assert isinstance(owner, Compute)
        assert idioms.unsigned_division(owner, Builder(4)) is None
    # The rounded-down quotient with the sign added the wrong way round.
    _, down = rounded_down(x, 3)
    wrong = op("INT_ADD", down, op("INT_SRIGHT", x, const(31, 4), size=4), size=4)
    assert idioms.signed_division(wrong.owner, Builder(4)) is None  # ty: ignore[invalid-argument-type]
    # A remainder needs the same number on both sides.
    quotient = op("INT_DIV", x, const(7, 4), size=4)
    other = op("INT_SUB", x, op("INT_MULT", quotient, const(5, 4), size=4), size=4)
    assert idioms.remainder(other.owner, Builder(4)) is None  # ty: ignore[invalid-argument-type]


def top_bit(value: SSAValue) -> SSAValue:
    return op("INT_RIGHT", value, const(8 * bytes_of(value) - 1, 4), size=bytes_of(value))


def by_five(x: SSAValue, multiplier: int) -> SSAValue:
    """The top half of a signed product, shifted right by one more."""
    product = op("INT_MULT", op("INT_SEXT", x, size=8), const(multiplier, 8), size=8)
    return op("INT_SRIGHT", op("SUBPIECE", product, const(4, 4), size=4), const(1, 4), size=4)


def test_a_sign_that_is_not_the_products_is_left_alone() -> None:
    # Each sum is a quotient by five or minus five, rounded down, and a one that is not
    # where `x * m` is negative.
    x = unknown(4)
    down = by_five(x, 0x66666667)
    unsigned = op("INT_MULT", op("INT_ZEXT", x, size=8), const(0x66666667, 8), size=8)
    signed = op("INT_MULT", op("INT_SEXT", x, size=8), const(0x66666667, 8), size=8)
    too_big = op("INT_MULT", op("INT_SEXT", x, size=8), const(1 << 62, 8), size=8)
    by_zero = op("INT_MULT", op("INT_SEXT", x, size=8), const(0, 8), size=8)
    for top, sign in (
        # The sign of `x` for a negative multiplier: one too many for every positive `x`.
        (by_five(x, magic(32, -5, True)[0]), top_bit(x)),
        # The sign of another number's quotient.
        (down, top_bit(by_five(unknown(4), 0x66666667))),
        # The top bit of an unsigned product, and of one too big for its width.
        (down, op("SUBPIECE", top_bit(unsigned), const(0, 4), size=4)),
        (down, op("SUBPIECE", top_bit(too_big), const(0, 4), size=4)),
        # The top bit of a product by zero, and the top half of a product's top bit.
        (down, op("SUBPIECE", top_bit(by_zero), const(0, 4), size=4)),
        (down, op("SUBPIECE", top_bit(signed), const(4, 4), size=4)),
        # The quotient's top bit once a logical shift has cleared it.
        (down, top_bit(op("INT_RIGHT", down, const(1, 4), size=4))),
    ):
        total = op("INT_ADD", top, sign, size=4)
        assert idioms.signed_division(total.owner, Builder(4)) is None  # ty: ignore[invalid-argument-type]


def piece_of_product(x: SSAValue, held: int, offset: int, widen: str = "INT_SEXT") -> SSAValue:
    """The four bytes at `offset` of `x`, widened to eight by `widen`, times `held`."""
    product = op("INT_MULT", op(widen, x, size=8), const(held, 8), size=8)
    return op("SUBPIECE", product, const(offset, 4), size=4)


def test_only_x_added_back_to_the_top_half_of_its_own_signed_product_is_read() -> None:
    # LLVM's `x / 7` adds `x` back to the top half of `x` times its multiplier less
    # 2**32, and its `x / -7` takes `x` away from that of the multiplier plus 2**32.
    x, y = unknown(4), unknown(4)
    seven = magic(32, 7, True)[0] - (1 << 32)
    top = piece_of_product(x, seven, 4)
    for why, name, half, added in (
        ("another value added back", "INT_ADD", top, y),
        (
            "x taken from the top half of an unsigned product",
            "INT_SUB",
            piece_of_product(x, magic(32, -7, True)[0] + (1 << 32), 4, "INT_ZEXT"),
            x,
        ),
        (
            "x added to a top half shifted already",
            "INT_ADD",
            op("INT_SRIGHT", top, const(1, 4), size=4),
            x,
        ),
        (
            "x added to a top half whose top bits a logical shift cleared",
            "INT_ADD",
            op("INT_RIGHT", piece_of_product(x, seven, 3), const(8, 4), size=4),
            x,
        ),
    ):
        down = op("INT_SRIGHT", op(name, half, added, size=4), const(2, 4), size=4)
        total = op("INT_ADD", down, top_bit(down), size=4)
        assert idioms.signed_division(total.owner, Builder(4)) is None, why  # ty: ignore[invalid-argument-type]


def test_what_is_not_a_division_by_a_power_of_two_is_left_alone() -> None:
    x = unknown(4)
    raised = bias(x, 3)
    # A sum with the wrong power, a bias that is not the sign spread, and two to the
    # width less one, which no positive number of the width is.
    # The sign as one, shifted as the bias would be, is no bias either.
    for added, k in (
        (raised, 2),
        (op("INT_RIGHT", x, const(29, 4), size=4), 3),
        (bias(x, 31), 31),
        (op("INT_RIGHT", top_bit(x), const(29, 4), size=4), 3),
    ):
        shifted = op("INT_SRIGHT", op("INT_ADD", x, added, size=4), const(k, 4), size=4)
        assert idioms.power_division(shifted.owner, Builder(4)) is None  # ty: ignore[invalid-argument-type]
    # A mask that is not the bias's, one that is no power of two less one, and a sum
    # that is not with the bias.
    for total, mask in (
        (op("INT_ADD", x, raised, size=4), 15),
        (op("INT_ADD", x, raised, size=4), 6),
        (op("INT_ADD", x, const(7, 4), size=4), 7),
    ):
        masked = op("INT_AND", total, const(mask, 4), size=4)
        other = op("INT_SUB", masked, raised, size=4)
        assert idioms.power_remainder(other.owner, Builder(4)) is None  # ty: ignore[invalid-argument-type]


def test_low_bits_cleared_of_what_is_no_whole_quotient_are_left() -> None:
    x = unknown(4)
    top = op(
        "SUBPIECE",
        op("INT_MULT", op("INT_ZEXT", x, size=8), const(0xAAAAAAAB, 8), size=8),
        const(4, 4),
        size=4,
    )
    signed = op(
        "SUBPIECE",
        op("INT_MULT", op("INT_SEXT", x, size=8), const(0xCCCCCCCD, 8), size=8),
        const(4, 4),
        size=4,
    )
    wide = op("INT_MULT", op("INT_ZEXT", x, size=16), const(0xAAAAAAAB, 16), size=16)
    for value, mask, size in (
        # A mask that is not of the high bits.
        (top, 0xFFFFFFFD, 4),
        # A signed top half, and one whose top bit an arithmetic shift made up.
        (signed, 0xFFFFFFFC, 4),
        (op("INT_SRIGHT", top, const(1, 4), size=4), 0xFFFFFFFE, 4),
        # The quotient of a narrower number.
        (op("SUBPIECE", op("INT_RIGHT", wide, const(32, 4), size=16), const(0, 4), size=8), -2, 8),
    ):
        cleared = op("INT_AND", value, const(mask, size), size=size)
        assert idioms.masked_quotient(cleared.owner, Builder(size)) is None  # ty: ignore[invalid-argument-type]


def test_the_proof_refuses_a_wrong_answer() -> None:
    # The check the other tests lean on must be able to fail.
    x = unknown(1)
    names: dict[SSAValue, str] = {}
    by_three = meaning(unsigned_quotient(x, 3), names)
    by_five = meaning(op("INT_DIV", x, const(5, 1), size=1), names)
    assert same(by_three, by_five, solver="python").status == SAT


@pytest.mark.parametrize("signed", [False, True])
def test_a_divisor_is_given_only_when_it_is_right_for_every_value(signed: bool) -> None:
    # Every multiplier and shift a one-byte value could meet, against every value. A
    # negative multiplier divides a signed value by a negative number.
    x = unknown(1)
    values = range(-128, 128) if signed else range(256)
    multipliers = range(-(1 << 10), 1 << 10) if signed else range(1 << 10)
    given = {False: 0, True: 0}
    for shift in range(8, 18):
        for multiplier in multipliers:
            d = idioms.divisor(idioms.Scaled(x, signed, multiplier, shift, 8))
            if d is None:
                continue
            given[d < 0] += 1
            # A divisor is a number of the width, read with its sign.
            assert abs(d) < (1 << 7 if signed else 1 << 8), (multiplier, shift, d)
            for value in values:
                down = (value * multiplier) >> shift
                want = abs(value) // abs(d) * (-1 if (value < 0) != (d < 0) else 1)
                assert down + (value * multiplier < 0) == want, (multiplier, shift, d, value)
    assert given[False] > 100 and (given[True] > 100) == signed


def test_the_corpus_reads_as_divisions(tmp_path: Path) -> None:
    at = DEFAULT_PASSES.index("known_bits") + 1
    passes = (*DEFAULT_PASSES[:at], "idioms", *DEFAULT_PASSES[at:])
    with analysed(tmp_path, CORPUS / "sym-elf-x86_64" / "table.O1") as analysis:
        function = analysis.program.function_named("masked")
        assert function is not None
        plain = PassPipeline(debug=True).compute(analysis, function.entry).text
        folded = PassPipeline(passes=passes, debug=True).compute(analysis, function.entry).text
    assert "param_1 / 5" in folded and "param_1 % 7" in folded
    assert " / " not in plain and " % " not in plain and "0xcccccccd" in plain
    assert "0xcccccccd" not in folded and "0x24924925" not in folded
