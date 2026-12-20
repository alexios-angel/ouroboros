"""Compiler idioms read back: division and remainder by a constant.

Each rule is proved by the solver on one-byte values, where the search
written here answers. The fact the rules rest on does not depend on the
width, and is checked for wider values by trying numbers: every 16-bit one,
and the edges and a fixed sample of the 32-bit and 64-bit ones.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from pathlib import Path

import pytest
from tests.support import CORPUS, analysed
from xdsl.ir import SSAValue

from ouroboros.core.registry import registry
from ouroboros.dialects.pcode import (
    Compute,
    ConstOp,
    LoadOp,
    compute,
    constant,
    int_type,
    opcode_of,
)
from ouroboros.dialects.pcode import size_of as bytes_of
from ouroboros.passes import idioms
from ouroboros.passes.pipeline import DEFAULT_PASSES, HIGH_PASSES, PassPipeline
from ouroboros.passes.rules import Builder, match, rules_in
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


def agree(before: SSAValue, after: SSAValue) -> None:
    """The two values are equal: proved where the solver can, tried on numbers elsewhere."""
    names: dict[SSAValue, str] = {}
    old, new = meaning(before, names), meaning(after, names)
    (name,) = names.values()
    bits = 8 * bytes_of(next(iter(names)))
    if bits == 8:
        assert same(old, new, solver="python").status == UNSAT
        return
    rng = random.Random(bits)
    top = (1 << bits) - 1
    edges = [0, 1, 2, top, top - 1, top >> 1, (top >> 1) + 1, (top >> 1) + 2]
    tried = range(1 << bits) if bits == 16 else edges + [rng.getrandbits(bits) for _ in range(500)]
    for x in tried:
        got, want = E.evaluate([old, new], {name: x})
        assert got == want, (hex(x), got, want)


def magic(bits: int, d: int, signed: bool) -> tuple[int, int]:
    """The multiplier and shift a compiler picks to divide a `bits` wide value by `d`."""
    for shift in range(bits, 2 * bits + 1):
        multiplier = -(-(1 << shift) // d)
        error = multiplier * d - (1 << shift)
        if signed and error > 0 and error << (bits - 1) <= 1 << shift:
            return multiplier, shift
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


def is_division(answer: SSAValue, name: str, x: SSAValue, d: int) -> bool:
    sides = match(answer, name)
    mask = (1 << (8 * bytes_of(x))) - 1
    return sides is not None and sides[0] is x and constant(sides[1]) == d & mask


def test_the_rules_are_registered_and_the_pass_is_opt_in() -> None:
    assert rules_in(idioms.GROUP) == ["remainder", "signed_division", "unsigned_division"]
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


def test_the_proof_refuses_a_wrong_answer() -> None:
    # The check the other tests lean on must be able to fail.
    x = unknown(1)
    names: dict[SSAValue, str] = {}
    by_three = meaning(unsigned_quotient(x, 3), names)
    by_five = meaning(op("INT_DIV", x, const(5, 1), size=1), names)
    assert same(by_three, by_five, solver="python").status == SAT


@pytest.mark.parametrize("signed", [False, True])
def test_a_divisor_is_given_only_when_it_is_right_for_every_value(signed: bool) -> None:
    # Every multiplier and shift a one-byte value could meet, against every value.
    x = unknown(1)
    values = range(-128, 128) if signed else range(256)
    given = 0
    for shift in range(8, 18):
        for multiplier in range(2, 1 << 10):
            d = idioms.divisor(idioms.Scaled(x, signed, multiplier, shift, 8))
            if d is None:
                continue
            given += 1
            for value in values:
                down = (value * multiplier) >> shift
                want = abs(value) // d * (-1 if value < 0 else 1)
                assert down + (value < 0) == want, (multiplier, shift, d, value)
    assert given > 100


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
