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


def framed(body: str) -> list[tuple[int, int]]:
    """The objects of the frame of a function."""
    context: Any = SimpleNamespace(
        analysis=SimpleNamespace(language=LANGUAGE, conventions=POINTER), notes={}
    )
    recover_frame(function(body + back("rax")), context, lambda _: None)
    return context.notes["frame"]


def at(name: str, offset: int) -> str:
    """The address `offset` bytes from the stack pointer."""
    return number(f"to_{name}", offset, 8) + add(name, "rsp", f"to_{name}")


def called(name: str, *arguments: str) -> str:
    types = ", ".join(["i64"] * len(arguments))
    given = ", ".join(f"%{one}" for one in arguments)
    return f'"high.call"({given}) <{{callee = "{name}"}}> : ({types}) -> ()\n'


def test_a_call_that_says_how_much_it_writes_says_what_is_one_object() -> None:
    slots = at("line", -96) + at("other", -64) + at("saved", -16) + number("size", 40, 8)
    others = slots + store("saved", "rdi") + store("rdi", "other")
    apart, whole = [(-96, 32), (-64, 48)], [(-96, 80)]
    assert framed(others + called("fgets", "line", "size", "rax")) == whole
    assert framed(others + called("puts", "line", "size", "rax")) == apart
    assert framed(others + called("fgets", "line", "rax", "size")) == apart
    assert framed(others + called("read", "line", "rdi", "size")) == apart
    assert framed(others + called("read", "rdi", "line", "size")) == whole
    # What is kept for the caller is in no object.
    far = others + number("much", 4096, 8)
    assert framed(far + called("fgets", "line", "much", "rax")) == whole


def filling(times: int, zero: int = 0, down: int = -1) -> list[tuple[int, int]]:
    """The frame of a function that uses the addresses 96 and 48 bytes down, stores `zero` 88
    bytes down, and from 80 bytes down on fills `times` words in a loop."""
    slots = at("line", -96) + at("last", -88) + at("rest", -80) + at("other", -48)
    slots += at("saved", -16) + store("saved", "rdi") + called("puts", "line", "other")
    slots += number("z", zero, 8) + store("last", "z") + number("down", down, 8)
    slots += number("n", times, 8) + "cf.br ^head(%rest, %n : i64, i64)\n"
    loop = "^head(%p : i64, %c : i64):\n" + store("p", "rdi") + add("next", "p", "eight")
    loop += add("left", "c", "down") + '%flag = "pcode.trunc"(%left) : (i64) -> i1\n'
    loop += "cf.cond_br %flag, ^head(%next, %left : i64, i64), ^done\n^done:\n"
    return framed(slots + loop)


def test_a_loop_that_fills_so_many_words_says_what_is_one_object() -> None:
    # From after the zero on it clears the rest of what the zero is in.
    assert filling(4) == [(-96, 48), (-48, 32)]
    assert filling(4, zero=1) == [(-96, 16), (-80, 32), (-48, 32)]
    # It reaches into the next object, or as far as nothing says.
    assert filling(5) == [(-96, 80)]
    assert filling(5, zero=1) == [(-96, 16), (-80, 64)]
    assert filling(5, zero=1, down=-2) == filling(4, zero=1)


def is_pointer(op: Operation) -> bool:
    return isinstance(op, InputOp) and op.varnode.key == RSP


def test_a_sum_with_an_address_that_is_used_by_itself_stays() -> None:
    used = store("rdi", "base") + store("at", "rdi") + back("rax")
    assert not gathered(TABLE + used)[0]
    # What the caller left in a register is kept where the frame's own pointer points.
    kept = store("base", "rdi") + store("at", "rdi") + back("rax")
    assert gathered(TABLE + kept)[0]
