"""Floating-point numbers: which registers carry them, what holds them, how they are written."""

from __future__ import annotations

import math
from fractions import Fraction
from types import SimpleNamespace
from typing import cast

import pytest
from xdsl.context import Context
from xdsl.dialects.builtin import Builtin
from xdsl.dialects.cf import Cf
from xdsl.dialects.func import Func, FuncOp
from xdsl.ir import Region
from xdsl.parser import Parser

from ouroboros.abi.printf import REAL, takes
from ouroboros.codegen.printer import decimal
from ouroboros.core.floating import encode, operate, read
from ouroboros.dialects.high import High
from ouroboros.dialects.pcode import CallOp, Pcode, ReturnOp, size_of
from ouroboros.passes.clike.evaluate import REAL as REAL_KIND
from ouroboros.passes.clike.evaluate import converted, real_operated
from ouroboros.passes.pcode.lanes import take_from_lanes
from ouroboros.passes.pcode.prototype import (
    AS_SET,
    EXACTLY,
    Called,
    Calls,
    recover_signature,
    trim_calls,
)
from ouroboros.passes.pcode.reals import Reals

RAX, RDI, RSI, RSP = (("register", at, 8) for at in (0x0, 0x38, 0x30, 0x20))
XMM0, XMM1 = (("register", at, 8) for at in (0x1200, 0x1220))
LINUX = Reals([XMM0, XMM1], XMM0, RSP, by_place=False)
WINDOWS = LINUX._replace(by_place=True)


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
LOW = '%x = "pcode.subpiece"(%xmm0, %zero) : (i128, i32) -> i64\n'
TWICE = '%r = "pcode.float_add"(%x, %x) : (i64, i64) -> i64\n'
LOAD = '%r = "pcode.load"(%rdi) : (i64) -> i64\n'
SUM = '%n = "pcode.int_add"(%rdi, %rsi) : (i64, i64) -> i64\n'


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


# What a function does, and what it is found to take and give back: the floating-point
# parameters, how many parameters there are, and the width of a floating-point result.
SHAPES = {
    "a number worked out": (LOW + TWICE + back("rax", "r"), [0], 1, 8),
    "a number loaded": (LOAD + back("rax", "r"), None, 1, 8),
    "a number, and an address left over": (
        '%p = "pcode.int_add"(%rdi, %eight) : (i64, i64) -> i64\n'
        '%r = "pcode.load"(%p) : (i64) -> i64\n' + back("p", "r"), None, 1, 8,
    ),
    "a number on its way through the other register": (LOW + TWICE + back("r", "r"), [0], 1, 8),
    "a number stored": (LOW + TWICE + store("rdi", "r") + back("rax", "r"), [0], 2, None),
    "a number kept in the frame": (
        LOW + TWICE + '%p = "pcode.int_add"(%rsp, %eight) : (i64, i64) -> i64\n'
        + store("p", "r") + back("rax", "r"), [0], 1, 8,
    ),
    "eight bytes copied": (LOAD + store("rsi", "r") + back("rax", "r"), None, 2, None),
    "a whole number": (SUM + back("n", "xmm"), None, 2, None),
    # Nothing reads the other number, so what it was made of is no parameter.
    "a whole number beside one worked out": (LOW + TWICE + SUM + back("n", "r"), None, 2, None),
    # The other register is where an address was worked out, and nothing reads the number.
    "a number, and an address used on the way": (
        '%r = "pcode.load"(%address) : (i64) -> i64\n' + back("address", "r"), None, 0, 8,
    ),
    "a number stored, and an address used on the way": (
        '%r = "pcode.load"(%address) : (i64) -> i64\n' + store("rdi", "r")
        + back("address", "r"), None, 1, None,
    ),
    "a number a call gave, and an address used on the way": (
        '%r = "pcode.load"(%address) : (i64) -> i64\n' + store("address", "eight")
        + '%c = "high.call"(%r) <{callee = "f", returns_real}> : (i64) -> i64\n'
        + back("address", "c"), None, 0, None,
    ),
    "a sum of a loop, and the address it stepped": (
        "cf.br ^turn(%address, %half : i64, i64)\n^turn(%p: i64, %s: i64):\n"
        '%v = "pcode.load"(%p) : (i64) -> i64\n'
        '%r = "pcode.float_add"(%s, %v) : (i64, i64) -> i64\n'
        '%n = "pcode.int_add"(%p, %eight) : (i64, i64) -> i64\n'
        '%t = "pcode.bool"(%rdi) : (i64) -> i1\n'
        "cf.cond_br %t, ^turn(%n, %r : i64, i64), ^end\n^end:\n" + back("n", "r"), None, 1, 8,
    ),
    "a sum of a loop tested first, and the address it stepped": (
        "cf.br ^turn(%address, %half : i64, i64)\n^turn(%p: i64, %s: i64):\n"
        '%t = "pcode.bool"(%rdi) : (i64) -> i1\ncf.cond_br %t, ^body, ^end\n^body:\n'
        '%v = "pcode.load"(%p) : (i64) -> i64\n'
        '%r = "pcode.float_add"(%s, %v) : (i64, i64) -> i64\n'
        '%n = "pcode.int_add"(%p, %eight) : (i64, i64) -> i64\n'
        "cf.br ^turn(%n, %r : i64, i64)\n^end:\n" + back("p", "s"), None, 1, 8,
    ),
    "a whole number made of one": (
        LOW + TWICE + '%n = "pcode.trunc"(%r) : (i64) -> i64\n' + back("n", "r"), [0], 1, None,
    ),
    "a constant": (back("rax", "half"), None, 0, 8),
    "a constant beside a whole number": (SUM + back("n", "half"), None, 2, None),
    "a constant stored": (store("rdi", "half") + back("rax", "half"), None, 1, None),
    "a whole vector kept": (
        '"pcode.store"(%rdi, %xmm0) : (i64, i128) -> ()\n' + back("rax", "xmm"), None, 1, None,
    ),
    "the upper half read": (
        '%u = "pcode.subpiece"(%xmm0, %eight) : (i128, i64) -> i64\n'
        + store("rdi", "u") + back("rax", "xmm"), None, 1, None,
    ),
    "the second register alone": (
        '%x = "pcode.subpiece"(%xmm1, %zero) : (i128, i32) -> i64\n' + TWICE + back("rax", "r"),
        [0, 1], 2, 8,
    ),
}  # fmt: skip


@pytest.mark.parametrize("case", SHAPES)
def test_what_a_function_does_with_a_register_says_whether_it_carries_a_number(case: str) -> None:
    body, reals, params, width = SHAPES[case]
    if "%xmm)" in body or "%xmm," in body:
        body = body.replace("%xmm)", "%low)").replace("%xmm,", "%low,")
        body = '%low = "pcode.subpiece"(%xmm0, %zero) : (i128, i32) -> i64\n' + body
    region = function(body)
    signature, keys = recover_signature(region, [RDI, RSI], RAX, LINUX)
    assert signature.get("reals") == reals
    assert signature["params"] == params
    assert (signature["return_size"] if "returns_real" in signature else None) == width
    # The registers of the numbers come first, and those of the others after them.
    assert keys == [*LINUX.arguments[: len(reals or ())], RDI, RSI]
    returned = [op for op in region.walk() if isinstance(op, ReturnOp)]
    assert all((op.returns_real is not None) == (width is not None) for op in returned)
    assert all(size_of(value) == (width or 8) for op in returned for value in op.values)


def test_where_a_place_decides_the_register_the_second_parameter_is_in_the_second() -> None:
    second = LOW.replace("%xmm0", "%xmm1")
    region = function(second + TWICE + LOAD.replace("%r ", "%y ") + back("rax", "r"))
    signature, keys = recover_signature(region, [RDI, RSI], RAX, WINDOWS)
    assert (signature["params"], signature["reals"], keys) == (2, [1], [RDI, XMM1])


def call(*registers: str) -> str:
    """A call before its arguments are found: it is given every register."""
    places = {"rdi": RDI, "rsi": RSI, "xmm0": XMM0, "xmm1": XMM1}
    order = list(places.values())
    inputs = ", ".join(
        f'#pcode.varnode<"register", #builtin.int<{at}>, #builtin.int<{size}>>'
        for _, at, size in order
    )
    names = ", ".join(f"%{name}" for name in registers)
    return (
        f'%a, %b = "pcode.call"({names}) <{{target = #builtin.int<4096>, inputs = [{inputs}]}}>'
        " : (i64, i64, i64, i64) -> (i64, i64)\n"
    )


# A callee, what is in the registers of the call, and what of it is passed: each argument's
# name, and which are floating-point numbers.
PASSED = {
    "a signature": (Called(None, EXACTLY, 2, 0, ((0, 8),)), ("n", "rsi", "r", "x"), "r n", [0]),
    "a signature, the number last": (
        Called(None, EXACTLY, 2, 0, ((1, 8),)), ("n", "rsi", "r", "x"), "n r", [1],
    ),
    "a signature of whole numbers": (Called(None, EXACTLY, 1, 0), ("n", "rsi", "r", "x"), "n", []),
    "nothing known": (Called(None, AS_SET, 0, 0), ("n", "rsi", "r", "undefined"), "r n", [0]),
    "nothing known, and no number": (
        Called(None, AS_SET, 0, 0), ("n", "rsi", "undefined", "undefined"), "n", [],
    ),
    "nothing known, and a constant": (
        Called(None, AS_SET, 0, 0), ("n", "rsi", "half", "undefined"), "half n", [0],
    ),
    # Compilers move two pointers at once through the register.
    "nothing known, and an address": (
        Called(None, AS_SET, 0, 0), ("n", "rsi", "address", "undefined"), "n", [],
    ),
}  # fmt: skip


@pytest.mark.parametrize("case", PASSED)
def test_a_call_is_passed_the_numbers_its_callee_takes(case: str) -> None:
    called, registers, wanted, reals = PASSED[case]
    region = function(
        LOW + TWICE + SUM + '%undefined = "pcode.undef"() : () -> i64\n' + call(*registers)
        + back("a", "b")
    )  # fmt: skip
    named = {op.results[0].name_hint: op.results[0] for op in region.walk() if op.results}
    trim_calls(region, answering(called), [RDI, RSI], how=LINUX)
    (made,) = [op for op in region.walk() if isinstance(op, CallOp)]
    assert list(made.arguments) == [named[name] for name in wanted.split()]
    assert [index.data for index in made.reals or ()] == reals


def test_a_number_used_otherwise_is_not_passed_to_a_callee_nothing_is_known_of() -> None:
    region = function(
        LOW + TWICE + store("rdi", "r") + call("rdi", "rsi", "r", "x") + back("a", "b")
    )
    trim_calls(region, answering(Called(None, AS_SET, 0, 0)), [RDI, RSI], how=LINUX)
    (made,) = [op for op in region.walk() if isinstance(op, CallOp)]
    assert made.reals is None and not made.arguments


def answering(called: Called) -> Calls:
    return cast(Calls, SimpleNamespace(at=lambda target: called, conversions=lambda at: None))


def test_a_number_carried_in_a_wide_register_is_taken_out_of_it() -> None:
    """`do { x += x; } while (p);`, the upper half of the register carried along."""
    region = function(
        "cf.br ^loop(%xmm0 : i128)\n^loop(%w: i128):\n"
        '%x = "pcode.subpiece"(%w, %zero) : (i128, i32) -> i64\n' + TWICE
        + '%u = "pcode.subpiece"(%w, %eight) : (i128, i64) -> i64\n'
        '%next = "pcode.piece"(%u, %r) : (i64, i64) -> i128\n'
        '%t = "pcode.load"(%rdi) : (i64) -> i1\n'
        "cf.cond_br %t, ^loop(%next : i128), ^end\n^end:\n" + back("rax", "r")
    )  # fmt: skip
    assert take_from_lanes(region, bigendian=False)
    assert [size_of(arg) for block in region.blocks for arg in block.args] == [8]


def test_a_register_whose_upper_half_is_read_stays_wide() -> None:
    region = function(
        LOW.replace("%x ", "%x0 ") + "cf.br ^next(%xmm0 : i128)\n^next(%w: i128):\n"
        '%x = "pcode.subpiece"(%w, %zero) : (i128, i32) -> i64\n' + TWICE
        + '%u = "pcode.subpiece"(%w, %eight) : (i128, i64) -> i64\n'
        + store("rdi", "u") + back("rax", "r")
    )  # fmt: skip
    assert not take_from_lanes(region, bigendian=False)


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
