"""Results that take two registers: which functions give one, and what is made of the calls."""

from __future__ import annotations

import pytest
from tests.unit.test_reals import LOW, RAX, RDI, XMM0, back, function, given
from xdsl.ir import Region, SSAValue

from ouroboros.dialects.pcode import CallOp, ReturnOp, StoreOp, UndefOp, size_of
from ouroboros.passes.pcode.pairs import (
    KEPT,
    NOTHING,
    ONE,
    PAIR,
    UNKNOWN,
    arithmetic_of,
    before_call,
    do_arithmetic,
    find_pairs,
    join_returns,
    settle,
)
from ouroboros.passes.pcode.rules import match, name_of
from ouroboros.sleigh.types import OPCODE_NUMBERS

RDX = ("register", 0x10, 8)
GIVEN = given("rdx", RDX[1], 8) + LOW


def made(name: str, operation: str, *inputs: str, size: int = 8, given: int = 8) -> str:
    """One computation on values of `given` bytes."""
    names = ", ".join(f"%{value}" for value in inputs)
    kinds = ", ".join([f"i{8 * given if given else 1}"] * len(inputs))
    return f'%{name} = "pcode.{operation}"({names}) : ({kinds}) -> i{8 * size if size else 1}\n'


PRODUCT = (
    made("a", "int_zext", "rdi", size=16) + made("b", "int_zext", "rsi", size=16)
    + made("wide", "int_mult", "a", "b", size=16, given=16)
    + '%hi = "pcode.subpiece"(%wide, %eight) : (i128, i64) -> i64\n'
    + made("lo", "int_mult", "rdi", "rsi") + made("other", "int_mult", "rdi", "rdi")
)  # fmt: skip


def with_carry(operation: str, flag: str) -> str:
    return (
        made("lo", operation, "rdi", "rsi") + made("over", flag, "rdi", "rsi", size=0)
        + made("one", "int_zext", "over", given=0) + made("hi", operation, "rdx", "one")
    )  # fmt: skip


# What a function leaves in the registers of a result, whether a caller reads the second, and
# what its signature then says.
RETURNED = {
    "the halves of a product": (PRODUCT + back("lo", "x", "hi"), False, {"pair": True}),
    "half of another product": (PRODUCT + back("other", "x", "hi"), False, {}),
    "the halves of a sum": (
        with_carry("int_add", "int_carry") + back("lo", "x", "hi"), False, {"pair": True}
    ),
    "the halves of a difference": (
        with_carry("int_sub", "int_less") + back("lo", "x", "hi"), False, {"pair": True}
    ),
    "a sum, and the borrow of a difference": (
        with_carry("int_add", "int_less") + back("lo", "x", "hi"), False, {}
    ),
    "something nobody reads": (back("rdi", "x", "rsi"), False, {}),
    "something a caller reads": (back("rdi", "x", "rsi"), True, {"pair": True}),
    "what the second held before": (back("rdi", "x", "rdx"), True, {"keeps": True}),
    "what it held before, on one way out": (
        '%t = "pcode.load"(%rdi) : (i64) -> i1\ncf.cond_br %t, ^one, ^two\n^one:\n'
        + back("rdi", "x", "rdx") + "^two:\n" + back("rdi", "x", "rsi"), True, {"pair": True},
    ),
}  # fmt: skip


@pytest.mark.parametrize("case", RETURNED)
def test_a_function_gives_two_registers_where_they_are_one_number(case: str) -> None:
    body, wanted, told = RETURNED[case]
    region = function(GIVEN + body)
    assert join_returns(region, RDX, wanted) == told
    for op in region.walk():
        if isinstance(op, ReturnOp):
            assert [size_of(value) for value in op.values] == ([16] if "pair" in told else [8, 8])


def called(stored: str = "high") -> tuple[Region, CallOp, StoreOp]:
    """A call that has the three registers of a result, one of which is stored after it."""

    def places(*keys: tuple[str, int, int]) -> str:
        held = (
            f'#pcode.varnode<"register", #builtin.int<{at}>, #builtin.int<{size}>>'
            for _, at, size in keys
        )
        return f"[{', '.join(held)}]"

    region = function(
        GIVEN + '%low, %real, %high = "pcode.call"(%rdi, %rdx) <{target = #builtin.int<4096>,'
        f" inputs = {places(RDI, RDX)}, outputs = {places(RAX, XMM0, RDX)}}}>"
        " : (i64, i64) -> (i64, i64, i64)\n"
        f'"pcode.store"(%rsi, %{stored}) : (i64, i64) -> ()\n' + back("low", "real", "rdx")
    )
    (call,) = [op for op in region.walk() if isinstance(op, CallOp)]
    (store,) = [op for op in region.walk() if isinstance(op, StoreOp)]
    return region, call, store


def half(value: SSAValue) -> tuple[SSAValue, int]:
    """The number a value is a half of, and how many bytes into it that half begins."""
    sides = match(value, "SUBPIECE")
    assert sides is not None
    return sides[0], sides[1].owner.value.value.data  # type: ignore[union-attr]


def test_a_call_whose_second_register_is_read_gives_one_number() -> None:
    region, call, store = called()
    assert find_pairs(region, {call: 4096}) == [4096]
    (call,) = [op for op in region.walk() if isinstance(op, CallOp)]
    assert [size_of(result) for result in call.results] == [16]
    assert half(store.value) == (call.results[0], 8)
    (leave,) = [op for op in region.walk() if isinstance(op, ReturnOp)]
    assert half(leave.values[0]) == (call.results[0], 0)
    # Nobody knows what is in the floating-point register then.
    assert isinstance(leave.values[1].owner, UndefOp)
    region, call, _ = called("low")
    assert find_pairs(region, {call: 4096}) == [] and len(call.results) == 3


@pytest.mark.parametrize("gives", [NOTHING, ONE, PAIR, KEPT, UNKNOWN])
def test_what_is_known_of_a_callee_settles_the_second_register(gives: int) -> None:
    region, call, store = called()
    before = before_call(call)
    assert before is call.arguments[1]
    low = call.results[0]
    settle(call, gives, before)
    held = store.value
    (leave,) = [op for op in region.walk() if isinstance(op, ReturnOp)]
    if gives == PAIR:
        assert name_of(held) == "SUBPIECE"
    elif gives == KEPT:
        assert held is before
    elif gives == UNKNOWN:
        assert held is call.results[2]
    else:
        assert isinstance(held.owner, UndefOp)
    assert isinstance(leave.values[0].owner, UndefOp) == (gives == NOTHING)
    assert (leave.values[0] is low) == (gives in (ONE, KEPT, UNKNOWN))


def test_a_call_of_the_compilers_own_arithmetic_is_that_arithmetic() -> None:
    region, call, store = called()
    rdi, rdx = call.arguments
    do_arithmetic(call, OPCODE_NUMBERS["INT_DIV"], [rdi, rdx, rdx, rdi])
    assert not [op for op in region.walk() if isinstance(op, CallOp)]
    quotient, at = half(store.value)
    sides = match(quotient, "INT_DIV")
    assert at == 8 and sides is not None
    assert [match(side, "PIECE") for side in sides] == [(rdx, rdi), (rdi, rdx)]


@pytest.mark.parametrize(
    ("name", "word", "operation"),
    [
        ("__udivti3", 8, "INT_DIV"), ("__modti3", 8, "INT_SREM"), ("__muldi3", 4, "INT_MULT"),
        ("compiler_rt.udivmodti4.__umodti3", 8, "INT_REM"), ("__udivdi3", 8, None),
        ("__udivti3", 4, None), ("divti3", 8, None), ("__udivmodti4", 8, None), (None, 8, None),
    ],
)  # fmt: skip
def test_the_name_of_the_arithmetic_says_how_wide_it_is(
    name: str | None, word: int, operation: str | None
) -> None:
    wanted = None if operation is None else OPCODE_NUMBERS[operation]
    assert arithmetic_of(name, word) == wanted
