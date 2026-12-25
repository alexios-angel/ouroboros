"""Which bytes of the stack frame are one object."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from tests.unit.test_reals import RSP, back, function, number, store
from xdsl.ir import Operation, Region

from ouroboros.dialects.pcode import InputOp, StoreOp, constant
from ouroboros.passes import frame
from ouroboros.passes.frame import joined, recover_frame, steps_from, weights, whole_objects
from ouroboros.passes.rules import match

APART: dict[int, set[int]] = {}


def test_a_long_object_that_starts_at_no_word_is_the_inside_of_the_one_before() -> None:
    assert joined(whole_objects({-40: -39, -39: -8}, APART, 8)) == [(-40, 32)]
    # One at a word's start, one too short to be placed at one, and one after no object.
    for apart in ({-40: -32, -32: -8}, {-24: -23, -23: -8}, {-39: -8}):
        assert whole_objects(apart, APART, 8) == [
            (start, stop - start) for start, stop in apart.items()
        ]
    # One too short by itself, before one that is the inside as well.
    assert joined(whole_objects({-56: -46, -46: -37, -37: -8}, APART, 8)) == [(-56, 48)]
    # What starts where none may reach is one byte.
    assert whole_objects({16: 16}, APART, 8) == [(16, 1)]


def test_an_object_an_index_is_added_to_holds_two_steps_of_it() -> None:
    rows = {-88: -80, -80: -40, -40: 0}
    assert joined(whole_objects(rows, {-88: {54, 1}}, 8)) == [(-88, 88)]
    assert joined(whole_objects(rows, {-88: {24}}, 8)) == [(-88, 48), (-40, 40)]
    assert joined(whole_objects(rows, {-88: {25}}, 8)) == [(-88, 88)]
    assert joined(whole_objects(rows, {-88: {4}}, 8)) == [(-88, 8), (-80, 40), (-40, 40)]
    # No array begins at -15, however short what does would be.
    assert joined(whole_objects({-20: -15, -15: -8}, {-20: {1}}, 8)) == [(-20, 12)]
    # What is counted down from is the end of the one before.
    assert joined(whole_objects({-64: -60, -60: -56}, {-60: {-1}}, 8)) == [(-64, 8)]


def add(name: str, *of: str) -> str:
    return f'%{name} = "pcode.int_add"(%{of[0]}, %{of[1]}) : (i64, i64) -> i64\n'


BASE = number("down", -16, 8) + number("back", -104, 8) + add("base", "rsp", "down")
TIMES = '%times = "pcode.int_mult"(%rsi, %eight) : (i64, i64) -> i64\n' + add("n", "times", "rsi")
TABLE = BASE + TIMES + add("row", "base", "n") + add("at", "row", "back")


LANGUAGE = SimpleNamespace(
    register=lambda _: (0, 32, 8),
    spaces=[SimpleNamespace(name="register")],
    default_space=SimpleNamespace(bigendian=False),
)
POINTER = SimpleNamespace(stack_pointer="RSP")


def gathered(body: str) -> tuple[bool, Region]:
    region = function(body)
    analysis = cast(Any, SimpleNamespace(language=LANGUAGE, conventions=POINTER))
    return frame.gather_constants(region, analysis), region


def test_what_is_constant_in_an_address_is_added_to_the_stack_pointer() -> None:
    changed, region = gathered(TABLE + store("at", "rdi") + back("rax"))
    address = next(op.address for op in region.walk() if isinstance(op, StoreOp))
    assert changed
    # The three terms of the sum are added one by one, the pointer and its constant first.
    start = address
    for _ in range(2):
        start = cast(Any, match(start, "INT_ADD"))[0]
    assert constant(cast(Any, match(start, "INT_ADD"))[1]) == -120 % (1 << 64)
    # One more of the index is nine bytes, however that was worked out.
    assert list(weights(address, start).values()) == [9]


def test_a_loop_moves_an_address_on() -> None:
    nine = number("nine", 9, 8) + '%flag = "pcode.trunc"(%rdi) : (i64) -> i1\n'
    loop = "cf.br ^head(%rsp : i64)\n^head(%p : i64):\n" + add("next", "p", "nine")
    onward = "cf.cond_br %flag, ^head(%next : i64), ^done\n^done:\n"
    region = function(nine + loop + store("p", "rdi") + onward + back("rax"))
    entry = next(op.results[0] for op in region.walk() if is_pointer(op))
    assert steps_from(entry) == {9}


def test_an_address_put_by_in_a_slot_is_worked_out_whole() -> None:
    kept = number("far", -200, 8) + add("slot", "rsp", "far") + store("slot", "row")
    again = '%again = "pcode.load"(%slot) : (i64) -> i64\n' + add("at", "again", "back")
    body = BASE + TIMES + add("row", "base", "n") + kept + again + store("at", "rdi")
    region = function(body + back("rax"))
    analysis = SimpleNamespace(language=LANGUAGE, conventions=POINTER)
    context: Any = SimpleNamespace(analysis=analysis, notes={})
    recover_frame(region, context, lambda _: None)
    assert context.notes["frame"] == [(-120, 120)]


def is_pointer(op: Operation) -> bool:
    return isinstance(op, InputOp) and op.varnode.key == RSP


def test_a_sum_with_an_address_that_is_used_by_itself_stays() -> None:
    used = store("rdi", "base") + store("at", "rdi") + back("rax")
    assert not gathered(TABLE + used)[0]
    # What the caller left in a register is kept where the frame's own pointer points.
    kept = store("base", "rdi") + store("at", "rdi") + back("rax")
    assert gathered(TABLE + kept)[0]
