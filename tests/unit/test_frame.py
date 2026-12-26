"""Which bytes of the stack frame are one object."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from tests.unit.test_addresses import program_of
from tests.unit.test_reals import RSP, back, function, number, store
from xdsl.ir import Operation, Region

from ouroboros.analysis.session import Analysis
from ouroboros.dialects.high import VarOp
from ouroboros.dialects.pcode import InputOp, StoreOp, constant
from ouroboros.passes.pcode import frame
from ouroboros.passes.pcode.frame import joined, recover_frame, steps_from, weights, whole_objects
from ouroboros.passes.pcode.rules import match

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


def test_a_long_array_begins_at_a_boundary_of_the_calling_convention() -> None:
    def objects(first: int, second: int, stop: int, *steps: int) -> list[tuple[int, int]]:
        spans = {first: second, second: stop}
        return joined(whole_objects(spans, {second: {*steps}}, 8, boundary=16))

    # `row[2]` on, of a row that begins at a boundary, as the return address does.
    assert objects(-88, -80, -40, 4) == [(-88, 48)]
    assert objects(-104, -88, -40, 4) == [(-104, 16), (-88, 48)]
    # A short array may begin beside one, and so may what no index is added to.
    assert objects(-40, -32, -8, 4) == [(-40, 8), (-32, 24)]
    assert objects(-88, -80, -40) == [(-88, 8), (-80, 40)]


def test_only_a_convention_with_the_return_address_on_the_stack_has_the_boundary() -> None:
    rows = at("row", -88) + at("later", -80) + add("item", "later", "rdi") + store("item", "rdi")
    rows += called("puts", "row")
    assert framed(rows) == [(-88, 8), (-80, 80)]
    assert framed(rows, extra_pop=8) == [(-88, 88)]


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
POINTER = SimpleNamespace(stack_pointer="RSP", default=SimpleNamespace(extra_pop=0))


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


def framed(body: str, extra_pop: int = 0) -> list[tuple[int, int]]:
    """The objects of the frame of a function."""
    return recovered(body, extra_pop)[1]


def recovered(body: str, extra_pop: int = 0) -> tuple[Region, list[tuple[int, int]]]:
    """A function once its frame is recovered, and the objects of that."""
    given = SimpleNamespace(stack_pointer="RSP", default=SimpleNamespace(extra_pop=extra_pop))
    context: Any = SimpleNamespace(
        analysis=SimpleNamespace(language=LANGUAGE, conventions=given), notes={}, entry=0
    )
    region = function(body + back("rax"))
    recover_frame(region, context, lambda _: None)
    return region, context.notes["frame"]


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


def test_an_index_that_begins_past_the_next_address_is_of_one_object_with_it() -> None:
    def indexed(past: int, by: str = "one", how: str = "add(%low, %past)") -> list[tuple[int, int]]:
        slots = at("line", -96) + at("other", -64) + at("saved", -16) + store("saved", "rdi")
        slots += called("puts", "line", "other") + number("past", past, 4) + number("one", 1, 8)
        index = '%low = "pcode.trunc"(%rdi) : (i64) -> i32\n'
        name, given = how.split("(")
        index += f'%sum = "pcode.int_{name}"({given} : (i32, i32) -> i32\n'
        index += '%long = "pcode.int_sext"(%sum) : (i32) -> i64\n'
        index += f'%n = "pcode.int_mult"(%long, %{by}) : (i64, i64) -> i64\n'
        return framed(slots + index + add("item", "line", "n") + store("item", "rdi"))

    apart, whole = [(-96, 32), (-64, 48)], [(-96, 80)]
    assert indexed(31) == indexed(-32) == indexed(3, "eight") == apart
    assert indexed(32) == indexed(4, "eight") == whole
    # It may count down from there, but not up from as far below.
    assert indexed(4, "eight", "sub(%past, %low)") == whole
    assert indexed(4, "eight", "sub(%low, %past)") == apart
    # What is kept for the caller is in no object.
    assert indexed(4096) == whole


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


def walking(
    begin: str = "line", end: str = "end", step: str = "eight", test: str = "int_notequal"
) -> str:
    """A loop that stores from `begin` on until its pointer is `end`, in a frame with
    addresses 96, 80 and 64 bytes down."""
    slots = at("line", -96) + at("inner", -80) + at("end", -64) + at("saved", -16)
    slots += store("saved", "rdi") + f"cf.br ^head(%{begin} : i64)\n^head(%p : i64):\n"
    loop = store("p", "rdi") + add("next", "p", step)
    loop += f'%more = "pcode.{test}"(%next, %{end}) : (i64, i64) -> i1\n'
    return slots + loop + "cf.cond_br %more, ^head(%next : i64), ^done\n^done:\n"


def test_what_a_loop_goes_on_to_is_the_end_of_the_object_it_began_in() -> None:
    region, frame_of = recovered(walking())
    assert frame_of == [(-96, 32)]
    [compared] = [op for op in region.walk() if op.name == "pcode.int_notequal"]
    past = match(compared.operands[1], "INT_ADD")
    assert past is not None and constant(past[1]) == 32
    assert isinstance(past[0].owner, VarOp) and past[0].owner.offset.data == -96
    assert framed(walking(test="int_less")) == [(-96, 32)]
    # What it goes over is of the same object, and what is past its end is not.
    assert framed(walking() + called("puts", "inner")) == [(-96, 32)]
    assert framed(walking() + called("puts", "end")) == [(-96, 32), (-64, 48)]


def test_an_address_no_loop_goes_on_to_is_an_object() -> None:
    apart = [(-96, 32), (-64, 48)]
    # A pointer from outside the frame, one that is moved on by nobody knows how much, one
    # read for more than whether two are the same, and one that began after the address.
    assert framed(walking(begin="rdi") + called("puts", "line")) == apart
    assert framed(walking(step="rsi")) == apart
    assert framed(walking(step="rsi").replace("(%next, %end)", "(%p, %end)")) == apart
    assert framed(walking(test="int_sub")) == apart
    assert framed(walking(begin="end", end="line")) == apart
    # One that may have begun in either of two objects.
    fork = "cf.cond_br %more, ^head(%next : i64), ^done"
    either = walking().replace(fork, fork.replace("^done", "^head(%inner : i64)"))
    assert framed(either) == [(-96, 16), (-80, 16), (-64, 48)]


def test_an_address_right_before_an_object_is_counted_from_it() -> None:
    """`p = line - 1` lies in the number before `line`, which is no part of that array."""
    slots = at("count", -84) + at("before", -81) + at("line", -80)
    read = '%n = "pcode.load"(%count) : (i64) -> i32\n'
    kept = called("puts", "before") + called("scanf", "count")
    region, frame_of = recovered(slots + read + kept + called("puts", "line"))
    assert frame_of == [(-84, 4), (-80, 80)]
    [first, *_] = [op for op in region.walk() if op.name == "high.call"]
    sides = match(first.operands[0], "INT_ADD")
    assert sides is not None and constant(sides[1]) == (1 << 64) - 1
    assert isinstance(sides[0].owner, VarOp) and sides[0].owner.offset.data == -80
    # Bytes no number is read from may be an array of their own, and where no object begins
    # right after it, it is an address in the one it is in.
    assert framed(slots + kept + called("puts", "line")) == [(-84, 3), (-81, 1), (-80, 80)]
    assert framed(slots + read + kept) == [(-84, 84)]
    assert framed(slots + read + called("puts", "before")) == [(-84, 84)]


def filled_down(step: int, first: str = "", down: int = -40) -> list[tuple[int, int]]:
    """The frame of a function that stores at an address `down` bytes and then on from there,
    a `step` at a time, with what it does `first`."""
    slots = at("end", down) + at("saved", -32) + store("saved", "rdi") + first
    loop = f"cf.br ^head(%end : i64)\n^head(%p : i64):\n{number('by', step, 8)}"
    loop += add("next", "p", "by") + store("next", "rdi")
    loop += '%more = "pcode.trunc"(%rdi) : (i64) -> i1\n'
    return framed(slots + loop + "cf.cond_br %more, ^head(%next : i64), ^done\n^done:\n")


def test_what_a_loop_fills_from_its_end_begins_where_there_is_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`for (p = text + 80; n; n /= 10) *--p = n % 10 + '0';`"""
    # A number is kept 128 bytes down, which ends 8 bytes on.
    count = at("count", -128) + store("count", "rdi")
    assert filled_down(-1, count) == [(-120, 88)]
    # A loop that goes on begins where the object does.
    assert filled_down(1, count) == [(-40, 8)]
    # Another object ends there.
    used = at("line", -80) + called("puts", "line")
    assert filled_down(-1, count + used) == [(-80, 48)]
    # With nothing below it, it begins where the frame does. The stack pointer of a function
    # that calls nothing may stay above what is stored.
    monkeypatch.setattr(frame, "depth", lambda *_: -136)
    assert filled_down(-1) == [(-136, 104)]
    monkeypatch.setattr(frame, "depth", lambda *_: 0)
    assert filled_down(-1) == [(-40, 8)]


def test_the_depth_of_a_frame_is_what_the_first_block_takes_from_the_stack_pointer(
    tmp_path: Path,
) -> None:
    code = [("55", "push rbp"), ("4889e5", "mov rbp, rsp"), ("4883ec60", "sub rsp, 0x60")]
    code += [("4883c408", "add rsp, 8"), ("4801cc", "add rsp, rcx"), ("4883e810", "sub rax, 16")]
    with program_of(tmp_path, *((held, text, 0) for held, text in code)) as program:
        program.set_meta("language", "x86:LE:64:default")
        program.set_meta("pointer_size", 8)
        analysis = Analysis(program)
        try:
            assert frame.depth(analysis, 0x1000) == -8 - 0x60 + 8
        finally:
            analysis.close()


def is_pointer(op: Operation) -> bool:
    return isinstance(op, InputOp) and op.varnode.key == RSP


def test_a_sum_with_an_address_that_is_used_by_itself_stays() -> None:
    used = store("rdi", "base") + store("at", "rdi") + back("rax")
    assert not gathered(TABLE + used)[0]
    # What the caller left in a register is kept where the frame's own pointer points.
    kept = store("base", "rdi") + store("at", "rdi") + back("rax")
    assert gathered(TABLE + kept)[0]
