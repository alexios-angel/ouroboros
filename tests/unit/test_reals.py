"""Floating-point numbers: how they are written, converted and worked out."""

from __future__ import annotations

import math
from fractions import Fraction
from typing import cast

import pytest
from xdsl.context import Context
from xdsl.dialects.builtin import Builtin
from xdsl.dialects.cf import Cf
from xdsl.dialects.func import Func, FuncOp
from xdsl.ir import Region
from xdsl.parser import Parser

from ouroboros.abi.printf import REAL, takes
from ouroboros.codegen.spelling import decimal
from ouroboros.core.floating import encode, operate, read
from ouroboros.dialects.high import High
from ouroboros.dialects.pcode import Pcode
from ouroboros.passes.clike.numbers import REAL as REAL_KIND
from ouroboros.passes.clike.numbers import converted, real_operated

RAX, RDI, RSI, RSP = (("register", at, 8) for at in (0x0, 0x38, 0x30, 0x20))
XMM0, XMM1 = (("register", at, 8) for at in (0x1200, 0x1220))


def given(name: str, at: int, size: int) -> str:
    """The value a register holds when the function is entered."""
    place = f'#pcode.varnode<"register", #builtin.int<{at}>, #builtin.int<{size}>>'
    return f'%{name} = "pcode.input"() <{{varnode = {place}}}> : () -> i{8 * size}\n'


def number(name: str, value: int, size: int) -> str:
    return f'%{name} = "pcode.const"() <{{value = {value} : i{8 * size}}}> : () -> i{8 * size}\n'


INPUTS = (
    given("rax", RAX[1], 8) + given("rdi", RDI[1], 8) + given("rsi", RSI[1], 8)
    + given("rsp", RSP[1], 8) + given("xmm0", XMM0[1], 16) + given("xmm1", XMM1[1], 16)
    + number("zero", 0, 4) + number("half", 0x3FE0000000000000, 8) + number("eight", 8, 8)
    + number("address", 0x101180, 8)
)  # fmt: skip


def function(body: str) -> Region:
    """A function of p-code, from its text after the registers it is given."""
    context = Context()
    for dialect in (Builtin, Func, Cf, Pcode, High):
        context.load_dialect(dialect)
    text = f"func.func @f() {{\n{INPUTS}{body}}}"
    parsed = Parser(context, text).parse_op()
    assert isinstance(parsed, FuncOp)
    parsed.verify()
    return parsed.body


def back(*values: str) -> str:
    names = ", ".join(f"%{value}" for value in values)
    return f'"pcode.return"({names}) : ({", ".join(["i64"] * len(values))}) -> ()\n'


def store(address: str, value: str) -> str:
    return f'"pcode.store"(%{address}, %{value}) : (i64, i64) -> ()\n'


@pytest.mark.parametrize(
    ("value", "bits", "digits"),
    [
        (0x3F000000, 32, "0.5"), (0x3DCCCCCD, 32, "0.1"), (0x42C80000, 32, "100.0"),
        (0x3FF8000000000000, 64, "1.5"), (0x3FB999999999999A, 64, "0.1"), (0, 64, "0.0"),
        (1 << 63, 64, "-0.0"), (0x4341C37937E08000, 64, "1e+16"), (0x7FF0000000000000, 64, None),
        (0x7FC00000, 32, None), (0x3FFF8000000000000000, 80, "1.0"),
        (0xBFFBCCCCCCCCCCCCCCCD, 80, "-0.1"),
        (0x3FFBCCCCCCCCCCCCCCCC, 80, "0.099999999999999999995"),
        (0x400FFFFFFFFFFFFFFFFF, 80, "131071.99999999999999"), (0x7FFF8000000000000000, 80, None),
        (0x4005C800000000000000, 80, "100.0"),
        (0x73E6D1BA8323FE558C61, 80, "1E+4000"), (1, 80, "4E-4951"), (1 << 79, 80, "-0.0"),
    ],
)  # fmt: skip
def test_a_constant_is_the_fewest_digits_that_read_back(
    value: int, bits: int, digits: str | None
) -> None:
    assert decimal(value, bits) == digits
    if digits is not None:
        assert encode(told(digits), bits // 8) == value


def told(digits: str) -> float | Fraction:
    """The number that digits say; a zero has a sign only as a float."""
    return float(digits) if digits == "-0.0" else read(digits)


@pytest.mark.parametrize(
    ("name", "values", "found"),
    [
        ("FLOAT_ADD", ["0.1", "0.2"], "0.3"),
        # The last bit of a sum is one a double has no room for.
        ("FLOAT_ADD", ["1", "1e-19"], "1.0000000000000000001084"),
        ("FLOAT_DIV", ["1", "3"], "0.33333333333333333334"),
        ("FLOAT_SUB", ["2", "1e-30"], "2"),
        ("FLOAT_MULT", ["1e4000", "1e4000"], "inf"),
        ("FLOAT_SUB", ["0.1", "0.0"], "0.1"),
        ("FLOAT_MULT", ["-1e4000", "0.0"], "-0.0"),
        ("FLOAT_DIV", ["-1e4000", "0.0"], "-inf"),
        ("FLOAT_ADD", ["1e4000", "-inf"], "-inf"),
        ("FLOAT_SQRT", ["1e4000"], "inf"),
        ("FLOOR", ["-9223372036854775807.5"], "-9223372036854775808"),
        ("ROUND", ["4611686018427387904.5"], "4611686018427387905"),
    ],
)
def test_numbers_of_ten_bytes_keep_every_digit(name: str, values: list[str], found: str) -> None:
    held = [extended(value) for value in values]
    assert operate(name, held, [10] * len(held), 10) == extended(found)


def extended(digits: str) -> int:
    """The bits of a number of ten bytes."""
    bits = encode(told(digits), 10)
    assert bits is not None
    return bits


def test_a_number_of_ten_bytes_becomes_a_shorter_one() -> None:
    huge, whole = extended("1e4000"), extended("9223372036854775807")
    assert operate("FLOAT2FLOAT", [huge], [10], 8) == encode(math.inf, 8)
    assert operate("TRUNC", [whole], [10], 8) == (1 << 63) - 1
    assert operate("INT2FLOAT", [(1 << 63) - 1], [8], 10) == whole
    assert operate("FLOAT_LESS", [whole, huge], [10, 10], 1) == 1
    assert operate("FLOAT_NAN", [huge], [10], 1) == 0


def test_a_format_says_which_values_are_floating_point_numbers() -> None:
    assert takes("%d %5.2f %s %lg%%", word=8, windows=False) == [32, REAL, 64, REAL]
    assert takes("%*.*e", word=8, windows=False) == [32, 32, REAL]
    assert takes("%Lf", word=8, windows=False) is None
    assert takes("%hf", word=8, windows=False) is None


def test_numbers_are_converted_and_worked_out_as_c_does() -> None:
    whole, unsigned = (32, True, 0), (64, False, 0)
    single, double = (32, False, REAL_KIND), (64, False, REAL_KIND)
    half, two = 0x3F000000, 0x4000000000000000
    assert converted(-2, whole, double) == two | 1 << 63
    assert converted((1 << 64) - 1, unsigned, double) == encode(2.0**64, 8)
    assert converted(half, single, double) == encode(0.5, 8)
    assert converted(cast(int, encode(-2.75, 8)), double, whole) == -2
    truths = [converted(cast(int, encode(one, 8)), double, (1, False, 0)) for one in (0.25, -0.0)]
    assert truths == [1, 0]
    assert real_operated("+", half, single, two, double) == encode(2.5, 8)
    assert real_operated(">", two, double, 1, whole) == 1
    nan = 0x7FF8000000000000
    assert [real_operated(s, nan, double, two, double) for s in ("<", ">=", "!=")] == [0, 0, 1]
