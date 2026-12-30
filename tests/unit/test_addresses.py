"""Which object of the program an address is in, and how far into it."""

from __future__ import annotations

from collections.abc import Callable
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast

import pytest
from xdsl.dialects import cf, func
from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros._ouro import evaluate
from ouroboros.analysis.objects import Object, counted_from
from ouroboros.analysis.session import Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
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
    opcode_of,
    size_of,
)
from ouroboros.loaders.common import load_binary
from ouroboros.passes.context import ops_of
from ouroboros.passes.pcode.rules import match, name_of
from ouroboros.passes.pcode.simplify import simplify
from ouroboros.passes.pcode.statements import Statements
from ouroboros.passes.pcode.types import (
    Addresses,
    is_letter,
    name_addresses,
    name_bases,
    recover_types,
    split_accesses,
    width_reached,
)
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.sleigh.types import INT_ADD, OPCODE_NUMBERS, Varnode

type Order = Literal["little", "big"]


def said(op: high.SymbolOp) -> tuple[str, int | None, str | None]:
    """The object an address is in, how far into it, and the text that is there."""
    far = None if op.offset is None else op.offset.data
    return op.symbol.data, far, None if op.text is None else op.text.data


def test_an_address_of_data_says_how_far_into_which_object_it_is(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "data.ouro") as program:
        program.add_segment(".data", 0x2000, 0x40, 0, 0)
        program.add_function(0x2030, "f")
        whole = Object(0x2000, 0x40, "table")
        known = Addresses(program, lambda _: whole)
        read = known.symbol(ConstOp.of(0x2008, 8).result, with_text=False)
        assert read is not None and said(read) == ("table", 8, None)
        assert read.size == IntAttr(0x40) and read.address == IntAttr(0x2008)
        # A number that is handed on, and not read through, may be no address.
        assert known.symbol(ConstOp.of(0x2008, 8).result, with_text=True) is None
        # A function is no part of the data around it.
        called = known.symbol(ConstOp.of(0x2030, 8).result, with_text=True)
        assert called is not None and said(called) == ("f", None, None) and called.size is None
        # Past all the program has.
        assert known.symbol(ConstOp.of(0x2040, 8).result, with_text=False) is None
        read = Addresses(program).symbol(ConstOp.of(0x2008, 8).result, with_text=False)
        assert read is not None and said(read) == ("DAT_00002008", None, None)


def test_data_may_hold_an_address_it_has_the_bytes_of(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "data.ouro") as program:
        there = (0x402010).to_bytes(8, "little")
        code, data = b"\0" * 8 + (0x402018).to_bytes(4, "little"), b"\1" + there + bytes(64)
        program.add_segment(".text", 0x401000, 12, 0, 0, executable=True, data=code)
        program.add_segment(".rodata", 0x402000, 0x40, 0, 0, data=bytes(0x40))
        program.add_segment(".data", 0x403000, len(data), 0, 0, writable=True, data=data)
        assert program.data_may_hold(0x402010)
        # Only code has the bytes of this one, and none those of the next.
        assert not program.data_may_hold(0x402018)
        assert not program.data_may_hold(0x402020)
        # What memory holds is looked through again once it has changed.
        program.write(0x403020, (0x402020).to_bytes(4, "little"))
        assert program.data_may_hold(0x402020)


# An address an index is added to, the bytes the index counts in, the addresses the code
# makes, and what the address is counted from where that is not what holds it.
BASES = [
    # `nums[i - 1]` and `nums[i - 2]`, in the room after `count`.
    (0x200C, 4, set(), "nums"),
    (0x2008, 4, set(), "nums"),
    # Nearer to `count`, and to `nums`.
    (0x2005, 1, set(), None),
    (0x200B, 1, set(), "nums"),
    # `text[i - 1]`, whose byte is the last of `nums`, and `nums[i + 6]`, which is taken for it.
    (0x202F, 1, {0x2010, 0x2030}, "text"),
    (0x2028, 4, {0x2010}, "text"),
    # Further into `nums`: told by which of the two the code makes the address of.
    (0x2020, 4, {0x2020, 0x2030}, "text"),
    (0x2020, 4, {0x2010, 0x2030}, None),
    (0x2020, 4, {0x2010}, None),
    (0x2020, 4, set(), None),
    # Where an array begins it is that array, and where one item is there is no index into it.
    (0x2010, 4, {0x2030}, None),
    (0x202C, 4, set(), "text"),
    (0x2030, 1, set(), None),
    (0x2070, 1, set(), "last"),
    # Nothing begins after the last, and a small number below zero is no address.
    (0x2074, 1, set(), None),
    ((1 << 64) - 8, 1, set(), None),
]


@pytest.mark.parametrize(("address", "step", "made", "name"), BASES)
def test_an_address_before_an_array_is_counted_from_the_array(
    tmp_path: Path, address: int, step: int, made: set[int], name: str | None
) -> None:
    with ProgramDB(tmp_path / "data.ouro") as program:
        program.add_segment(".data", 0x2000, 0x100, 0, 0)
        for start, called, size in (
            (0x2000, "count", 4),
            (0x2010, "nums", 0x20),
            (0x2030, "text", 0x40),
            (0x2070, "one", 1),
            (0x2071, "last", 4),
        ):
            program.add_symbol(start, called, "object", size)
        analysis: Any = SimpleNamespace(program=program, frontend="p-code")
        found = counted_from(analysis, address, step, made)
        assert (found and found.name) == name


def test_a_character_is_counted_from_the_first_of_its_kind(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "data.ouro") as program:
        program.add_segment(".data", 0x2000, 0x400, 0, 0)
        program.add_symbol(0x2000, "big", "object", 0x200)
        program.add_symbol(0x2200, "digits", "object", 10)
        analysis: Any = SimpleNamespace(program=program, frontend="p-code", laid_out={})
        address, both = 0x2200 - ord("0"), {0x2000, 0x2200}
        found = counted_from(analysis, address, 1, {*both, address}, by_letter=True)
        assert found is not None and found.name == "digits"
        # By a number the code may as well be in the last of `big`, unless no instruction
        # makes that address: then the nearer of the two is what it is made of.
        assert counted_from(analysis, address, 1, {*both, address}) is None
        assert counted_from(analysis, address, 1, both) == found
        assert counted_from(analysis, 0x2010, 1, both, by_letter=True) is None


def test_what_has_no_symbol_begins_where_the_code_makes_its_address(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "data.ouro") as program:
        program.add_segment(".rodata", 0x2000, 0x40, 0, 0)
        program.add_symbol(0x2000, "count", "object", 4)
        analysis: Any = SimpleNamespace(program=program, frontend="p-code", laid_out={})
        analysis.pcode = lambda _: (None, [(1, None, [(0, 0x2008, 8), (0, 0x2009, 8)])])
        analysis.language = SimpleNamespace(default_space=SimpleNamespace(index=3))
        for text in (0x2008, 0x2009):
            program.add_xref(0x1000, text, "data")
        # `"text"[i - 1]`, and the nearer of two.
        assert counted_from(analysis, 0x2007, 1, {0x2009, 0x2008}) == (0x2008, 1, "DAT_00002008")
        # Too far before it, an address the code makes itself, and one in something else.
        assert counted_from(analysis, 0x2005, 1, {0x2008}) is None
        assert counted_from(analysis, 0x2010, 1, {0x2014}) is None
        assert counted_from(analysis, 0x2007, 1, {0x2007, 0x2008}) is None
        assert counted_from(analysis, 0x2002, 1, {0x2003}) is None
        # What has a symbol is no less near for that.
        program.add_symbol(0x2008, "text", "object", 1)
        assert counted_from(analysis, 0x2007, 1, {0x2009}) == (0x2008, 1, "text")


def test_a_character_is_one_byte_whichever_way_it_came() -> None:
    first, head = Block(), Block(arg_types=[int_type(8)])
    known, big = ConstOp.of(ord("0"), 8), ConstOp.of(1000, 8)
    byte = ConstOp.of(0x81, 1)
    wide = compute(OPCODE_NUMBERS["INT_SEXT"], [byte.result], 8)
    first.add_ops([known, big, byte, wide, cf.BranchOp(head, known.result)])
    head.add_op(cf.BranchOp(head, wide.result))
    region = Region([first, head])
    assert is_letter(head.args[0]) and is_letter(wide.result) and not is_letter(big.result)
    head.last_op.operands[0] = big.result  # type: ignore[union-attr]
    assert not is_letter(head.args[0]) and region.blocks


def test_no_address_is_counted_from_what_the_start_up_code_brings(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "data.ouro") as program:
        program.add_segment(".rodata", 0x2000, 0x20, 0, 0)
        program.add_symbol(0x2000, "_IO_stdin_used", "object", 4)
        analysis: Any = SimpleNamespace(program=program, frontend="p-code", laid_out={})
        # `"text"[c - '0']`, where the text has no name and lies behind the mark.
        assert counted_from(analysis, 0x2004 - 48, 1, set()) == (0x2004, 0x1C, "DAT_00002004")
        # The code takes the address of a second text, and shows it nowhere else.
        program.add_xref(0x1000, 0x200D, "data")
        analysis.laid_out.clear()
        analysis.pcode = lambda _: (None, [(1, None, [(0, 0x200D, 8)])])
        analysis.language = SimpleNamespace(default_space=SimpleNamespace(index=3))
        found = counted_from(analysis, 0x200D - 48, 1, {0x2004, 0x200D}, {0x200D})
        assert found is not None and found.address == 0x200D


def indexed(address: int, times: int, by_way_of: str = "INT_MULT") -> Block:
    """A block that adds `times` its argument, or it shifted by as much, to `address`, last
    of all."""
    block = Block(arg_types=[int_type(8)])
    base, by = ConstOp.of(address, 8), ConstOp.of(times % (1 << 64), 8)
    index: SSAValue = block.args[0]
    block.add_ops([base, by])
    if times != 1:
        inputs = [index] if times == -1 else [index, by.result]
        name = "INT_2COMP" if times == -1 else by_way_of
        block.add_op(scaled := compute(OPCODE_NUMBERS[name], inputs, 8))
        index = scaled.result
    block.add_op(compute(INT_ADD, [index, base.result], 8))
    return block


@pytest.mark.parametrize(
    ("times", "step", "shifted"),
    [(1, 1, False), (4, 4, False), (-4, None, False), (-1, None, False), (4, 16, True)],
)
def test_only_what_an_index_is_added_to_is_counted_from_the_array_after_it(
    tmp_path: Path, times: int, step: int | None, shifted: bool
) -> None:
    whole, steps = Object(0x2010, 0x20, "nums"), []
    block = indexed(0x200C, times, "INT_LEFT" if shifted else "INT_MULT")
    with ProgramDB(tmp_path / "data.ouro") as program:
        known = Addresses(
            program, counted_from=lambda _, step, by_letter: steps.append(step) or whole
        )
        assert name_bases(Region(block), known, 8) == (step is not None)
    assert steps == ([] if step is None else [step])
    assert block.last_op is not None
    named = block.last_op.operands[1].owner
    if step is None:
        assert isinstance(named, ConstOp)
    else:
        assert isinstance(named, high.SymbolOp) and said(named) == ("nums", -4, None)


@pytest.mark.parametrize(
    ("name", "number", "cut"),
    [
        ("INT_SUB", 0x10_4830, False),
        ("INT_ADD", -0x10_4830, False),
        # The numbers at either end of those a byte holds, signed or not, and those past them.
        ("INT_ADD", 255, True),
        ("INT_ADD", 256, False),
        ("INT_ADD", -128, True),
        ("INT_ADD", -129, False),
        # No address is a mask.
        ("INT_AND", 0x10_4830, True),
    ],
)
def test_what_may_be_an_address_is_not_cut_before_it_has_a_name(
    name: str, number: int, cut: bool
) -> None:
    """`size = end - text` with a `char` on the left reads the low byte of the difference."""
    block = Block(arg_types=[int_type(8)])
    by, first = ConstOp.of(number, 8), ConstOp.of(0, 4)
    total = compute(OPCODE_NUMBERS[name], [block.args[0], by.result], 8)
    low = compute(OPCODE_NUMBERS["SUBPIECE"], [total.result, first.result], 1)
    end = func.ReturnOp(low.result)
    block.add_ops([by, first, total, low, end])
    simplify(Region(block))
    assert name_of(end.operands[0]) == (name if cut else "SUBPIECE")


def filled(start: int, before: int, width: int, first: str) -> Region:
    """`*(start + i) = v; *(before + i + n) = v;`, with `n` added `first`, `last` or not at
    all, and `width` bytes at each; the last 4 are read."""
    block = Block(arg_types=[int_type(8), int_type(8), int_type(width)])
    i, n, value = block.args

    def add(left: SSAValue, right: SSAValue | int) -> SSAValue:
        if isinstance(right, int):
            block.add_op(made := ConstOp.of(right, 8))
            right = made.result
        block.add_op(total := compute(INT_ADD, [left, right], 8))
        return total.result

    block.add_op(StoreOp.of(add(i, start), value))
    last = add(add(i, n), before) if first == "first" else add(i, before)
    last = add(last, n) if first == "last" else last
    block.add_op(LoadOp.of(last, width) if width == 4 else StoreOp.of(last, value))
    return Region(block)


@pytest.mark.parametrize(
    ("start", "before", "width", "first", "whole"),
    [
        # The last piece of what goes on for `n` from `i`, whichever is added first.
        (0x2010, 0x2008, 8, "last", ("text", -8, None)),
        (0x2010, 0x2008, 8, "first", ("text", -8, None)),
        (0x2010, 0x200C, 4, "last", ("text", -4, None)),
        # It ends elsewhere, nothing begins there, or `i` is never added to the start.
        (0x2010, 0x200C, 8, "last", None),
        (0x2018, 0x2010, 8, "last", None),
        (0x2000, 0x2008, 8, "last", None),
    ],
)
def test_the_last_piece_of_a_block_is_in_the_object_the_first_is_in(
    known: Addresses, start: int, before: int, width: int, first: str, whole: Any
) -> None:
    region = filled(start, before, width, first)
    name_bases(region, known, 8)
    assert named(region) == ([] if whole is None else [whole])


def test_the_byte_before_an_array_is_no_object_for_a_block_to_end_at(known: Addresses) -> None:
    # `text[i - 1]` is set as well as `text[i + n - 2]`, which ends where that begins.
    region = filled(0x200F, 0x200E, 1, "last")
    known.object_at = lambda at: Object(at, 1, "gap") if at < 0x2010 else TWO[1]
    known.counted_from = lambda address, step, by_letter: TWO[1]
    name_bases(region, known, 8)
    assert named(region) == [("text", -1, None), ("text", -2, None)]


def test_an_address_kept_or_reached_in_two_widths_has_none() -> None:
    block = Block(arg_types=[int_type(8), int_type(4), int_type(8)])
    address, value, pointer = block.args
    assert width_reached(address) == 0
    block.add_op(StoreOp.of(address, pointer))
    assert (width_reached(address), width_reached(pointer)) == (8, 0)
    block.erase_op(cast(Operation, block.last_op))
    block.add_op(StoreOp.of(address, value))
    assert width_reached(address) == 4
    block.add_op(LoadOp.of(address, 4))
    assert width_reached(address) == 4
    block.add_op(StoreOp.of(address, address))
    assert width_reached(address) == 0


def test_an_address_inside_the_frame_is_written_out_wherever_it_is_used() -> None:
    whole = {"offset": IntAttr(-40), "size": IntAttr(40)}
    frame = high.VarOp.build(properties=whole, result_types=[int_type(8)])
    far = ConstOp.of(16, 8)
    block = Block([frame, far], arg_types=[int_type(8)])
    given = block.args[0]
    # Only the first is known to be in the frame, and where in it.
    sides = [(frame.result, far.result), (given, far.result), (frame.result, given)]
    sums = [compute(INT_ADD, [*pair], 8) for pair in sides]
    for into in sums:
        load = LoadOp.of(into.result, 8)
        block.add_ops([into, load, StoreOp.of(into.result, load.result)])
    statements = Statements()
    statements.classify(ops_of(Region(block)))
    assert [into.result in statements.inline for into in sums] == [True, False, False]


def run(region: Region, memory: bytearray, order: Order) -> None:
    """Do to `memory`, which begins at address 0, what the operations of a block do."""
    values: dict[SSAValue, int] = {}
    for op in ops_of(region):
        if isinstance(op, StoreOp):
            start, width = values[op.address], size_of(op.value)
            memory[start : start + width] = values[op.value].to_bytes(width, order)
        elif isinstance(op, LoadOp):
            start, width = values[op.address], size_of(op.result)
            values[op.result] = int.from_bytes(memory[start : start + width], order)
        elif isinstance(op, ConstOp):
            values[op.result] = op.number
        else:
            assert isinstance(op, Compute)
            given = [values[value] for value in op.inputs]
            sizes = [size_of(value) for value in op.inputs]
            found = evaluate(opcode_of(op) or 0, given, sizes, size_of(op.result))
            assert isinstance(found, int)
            values[op.result] = found


def turned_over(address: int, width: int) -> Region:
    """`*p = ~*p` for a `p` of so many bytes."""
    place = ConstOp.of(address, 8)
    load = LoadOp.of(place.result, width)
    turned = compute(OPCODE_NUMBERS["INT_NEGATE"], [load.result], width)
    return Region(Block([place, load, turned, StoreOp.of(place.result, turned.result)]))


# Objects of 1 to 24 bytes, one after another.
EACH = [Object(*one, "it") for one in ((0, 1), (1, 3), (4, 4), (8, 8), (16, 3), (19, 24))]


def holder(address: int) -> Object:
    return next(whole for whole in EACH if whole.address <= address < whole.stop)


def accesses(region: Region) -> list[tuple[int, int]]:
    """Where a block reads and writes, and how many bytes."""
    return [
        (constant(op.address) or 0, size_of(op.result if isinstance(op, LoadOp) else op.value))
        for op in ops_of(region)
        if isinstance(op, LoadOp | StoreOp)
    ]


@pytest.mark.parametrize("order", ["little", "big"])
def test_what_several_objects_hold_is_read_and_written_one_object_at_a_time(
    order: Order, tmp_path: Path
) -> None:
    with ProgramDB(tmp_path / "p.ouro") as program:
        known = Addresses(program, holder)
        # From the last address there, even the widest number lies in one object.
        for address, width in product(range(20), (1, 2, 4, 8, 16)):
            region = turned_over(address, width)
            wanted, found = bytearray(range(43)), bytearray(range(43))
            run(region, wanted, order)
            across = address + width > holder(address).stop
            assert split_accesses(region, known, bigendian=order == "big") is across
            run(region, found, order)
            assert found == wanted
            assert all(start + size <= holder(start).stop for start, size in accesses(region))


@pytest.mark.parametrize(
    ("order", "joined"),
    [("LE", "(uint32_t)second << 16 | first"), ("BE", "(uint32_t)first << 16 | second")],
)
def test_the_halves_are_joined_in_the_order_of_the_program(
    order: str, joined: str, tmp_path: Path
) -> None:
    binary = tmp_path / "halves.bin"
    # `adr x1, 0x1000c`, `ldr w0, [x1]` and `ret`, and the four bytes that are read.
    binary.write_bytes(bytes.fromhex("61000010 200040b9 c0035fd6 11223344"))
    options: dict[str, str | int] = {"language": f"AARCH64:{order}:64:v8A", "base": 0x10000}
    with load_binary(binary, tmp_path / "halves.ouro", "raw", options) as program:
        program.add_function(0x10000)
        program.execute("INSERT INTO blocks VALUES (?, ?, ?)", (0x10000, 0x1000C, 0x10000))
        for address, name in ((0x1000C, "first"), (0x1000E, "second")):
            program.add_symbol(address, name, "object", 2)
        text = PassPipeline().decompile(Analysis(program), 0x10000)
    assert f"return {joined};" in text


def test_what_has_no_halves_is_left_as_it_is(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "p.ouro") as program:
        # Ten bytes across two objects, as x86's widest number is, and one past them all.
        for address, width in ((2, 10), (43, 1)):
            region = turned_over(address, width)
            known = Addresses(program, lambda _: EACH[0])
            assert not split_accesses(region, known, bigendian=False)
            assert accesses(region) == [(address, width)] * 2


def wide_store() -> tuple[Region, LoadOp]:
    """`*(uint128_t *)(frame + 16) = n`, which is read again from the address it wrote to."""
    whole = {"offset": IntAttr(-40), "size": IntAttr(40)}
    frame = high.VarOp.build(properties=whole, result_types=[int_type(8)])
    far, number = ConstOp.of(16, 8), ConstOp.of(5 << 64 | 7, 16)
    into = compute(INT_ADD, [frame.result, far.result], 8)
    store, load = StoreOp.of(into.result, number.result), LoadOp.of(into.result, 8)
    return Region(Block([frame, far, number, into, store, load])), load


def test_a_wide_store_into_the_frame_is_two_at_addresses_written_where_they_are_used(
    tmp_path: Path,
) -> None:
    region, load = wide_store()
    frame, into = region.block.first_op, load.address
    assert frame is not None
    with ProgramDB(tmp_path / "frame.ouro") as program:
        assert split_accesses(region, Addresses(program), bigendian=False)
    stores = [op for op in region.walk() if isinstance(op, StoreOp)]
    places = [match(op.address, "INT_ADD") for op in stores]
    # Each is counted from the frame, and not from the address the first is at.
    assert [side and (side[0], constant(side[1])) for side in places] == [
        (frame.results[0], 16),
        (frame.results[0], 24),
    ]
    assert [constant(op.value) for op in stores] == [7, 5]
    statements = Statements()
    statements.classify(ops_of(region))
    assert {op.address for op in stores} <= statements.inline and load.address is into


# How a loop comes from one address to the next, given where it is and the number 4.
STEPS: dict[str, Callable[[SSAValue, SSAValue], Operation]] = {
    "a sum": lambda at, by: compute(INT_ADD, [at, by], 8),
    "a difference": lambda at, by: compute(OPCODE_NUMBERS["INT_SUB"], [at, by], 8),
    "a copy": lambda at, by: compute(OPCODE_NUMBERS["COPY"], [at], 8),
    "an element": lambda at, by: high.ArrayIndexOp.build(
        operands=[at, by], properties={"scale": IntAttr(4)}, result_types=[at.type]
    ),
    "a field": lambda at, by: high.FieldAccessOp.build(
        operands=[at], properties={"offset": IntAttr(4)}, result_types=[at.type]
    ),
}


def walk(start: int, stop: int, step: str) -> Region:
    """A loop that goes on from one address by a step until it comes to another."""
    first, by, last = ConstOp.of(start, 8), ConstOp.of(4, 8), ConstOp.of(stop, 8)
    loop, out = Block(arg_types=[int_type(8)]), Block([ReturnOp.build(operands=[[]])])
    moved = STEPS[step](loop.args[0], by.result)
    test = compute(OPCODE_NUMBERS["INT_NOTEQUAL"], [moved.results[0], last.result], 1)
    more = BoolOp.build(operands=[test.result], result_types=[1])
    back = cf.ConditionalBranchOp(more.results[0], loop, [moved.results[0]], out, [])
    loop.add_ops([by, moved, last, test, more, back])
    return Region([Block([first, cf.BranchOp(loop, first.result)]), loop, out])


# The objects of the programs below, the second with text in it.
TWO = (Object(0x2000, 0x10, "table"), Object(0x2010, 0x30, "text"))


@pytest.fixture
def known(tmp_path: Path) -> Any:
    """What is known of the addresses of a program with those objects, none made by code."""
    with ProgramDB(tmp_path / "p.ouro") as program:
        program.add_segment(".rodata", 0x2000, 0x40, 0, 0, data=b"\1\2\3\4" * 4 + b"text\0" * 8)
        yield Addresses(
            program, lambda at: next((o for o in TWO if o.address <= at < o.stop), None)
        )


def named(region: Region) -> list[tuple[str, int | None, str | None]]:
    """What is said of each address in a function."""
    return [said(op) for op in ops_of(region) if isinstance(op, high.SymbolOp)]


@pytest.mark.parametrize("step", STEPS)
def test_what_a_walk_ends_at_is_the_end_of_what_it_walks(step: str, known: Addresses) -> None:
    """Another object may lie there, and has nothing to do with it."""
    known.made |= {0x2000, 0x2010, 0x2014}
    region = walk(0x2000, 0x2010, step)
    assert name_addresses(region, known, 8)
    assert named(region) == [("table", 0, None), ("table", 0x10, None)]
    # What is walked is no text of its own, even where it reads as some.
    region = walk(0x2010, 0x2014, step)
    assert name_addresses(region, known, 8)
    assert named(region) == [("text", 0, None), ("text", 4, None)]


def test_an_address_compared_with_what_was_counted_from_nothing_is_its_own(
    known: Addresses,
) -> None:
    for stop, start, wanted in (
        (0x2004, 0x9000, []),
        (0x2010, 0x9000, [("s_00002010", None, "text")]),
        # A number that is an address with text as well, which no code makes.
        (0x2015, 0x9000, []),
        # A walk that ends before it begins is of one object as well, and one that ends past
        # the end is of something else.
        (0x2010, 0x2014, [("text", 4, None), ("text", 0, None)]),
        (0x2014, 0x2000, [("table", 0, None), ("text", 4, None)]),
    ):
        known.made = {0x2000, 0x2010, 0x2014}
        region = walk(start, stop, "a sum")
        name_addresses(region, known, 8)
        assert named(region) == wanted


@pytest.mark.parametrize(
    ("start", "stop", "step", "wanted"),
    [
        # `while (p != text - 1)`: what lies there has nothing to do with it.
        (0x2014, 0x200C, "a sum", ("text", -4, None)),
        # Too far before the object to be where a walk over it ends.
        (0x2064, 0x200C, "a sum", ("table", 0xC, None)),
        # Where the step may be the address, what is walked may be anything.
        (0x2014, 0x200C, "an element", ("table", 0xC, None)),
    ],
)
def test_what_a_walk_down_ends_at_is_counted_from_what_it_walks(
    start: int, stop: int, step: str, wanted: tuple[str, int, None], known: Addresses
) -> None:
    objects = (*TWO, Object(0x2060, 0x10, "far"))
    known.program.add_segment(".data", 0x2060, 0x10, 0, 0)
    known.object_at = lambda at: next((o for o in objects if o.address <= at < o.stop), None)
    known.made |= {start, stop}
    region = walk(start, stop, step)
    # The loop asks before it takes the step.
    compared = next(
        op
        for op in region.walk()
        if isinstance(op, Compute) and name_of(op.result) == "INT_NOTEQUAL"
    )
    compared.operands[0] = region.blocks[1].args[0]
    # What lies there is named elsewhere in the function, for a use of its own.
    first = region.blocks[0].first_op
    assert first is not None
    other = ConstOp.of(stop, 8)
    stored = StoreOp.of(first.results[0], other.result)
    region.blocks[0].insert_ops_after([other, stored], first)
    assert name_addresses(region, known, 8)
    assert named(region)[-1] == wanted


@pytest.mark.parametrize(
    ("made", "stores", "wanted"),
    [
        # `for (p = table + 3; ...) *p = 0;` with `table` named in the function.
        (0x2000, True, [("table", 0xC, None)]),
        # A number that nothing is read or written through may be any.
        (0x2000, False, []),
        # The function has nothing to do with `table`.
        (0x2010, True, []),
    ],
)
def test_a_walk_begins_at_an_address_in_an_object_the_code_names(
    made: int, stores: bool, wanted: list[tuple[str, int, None]], known: Addresses
) -> None:
    known.made = {made}
    first, by = ConstOp.of(0x200C, 8), ConstOp.of(4, 8)
    outer, inner = Block(arg_types=[int_type(8)] * 2), Block(arg_types=[int_type(8)])
    moved = STEPS["a sum"](inner.args[0], by.result)
    kept = StoreOp.of(inner.args[0] if stores else by.result, by.result)
    outer.add_op(cf.BranchOp(inner, outer.args[0]))
    inner.add_ops([by, kept, moved, cf.BranchOp(outer, moved.results[0], moved.results[0])])
    # What is handed on twice has one name.
    begun = cf.BranchOp(outer, first.result, first.result)
    region = Region([Block([first, begun]), outer, inner])
    assert name_addresses(region, known, 8) == bool(wanted)
    assert named(region) == wanted
    assert begun.operands[0] is begun.operands[1]


# What may be done with an address beside reading and writing through it, given another
# number and the address.
KEPT: dict[str, Callable[[SSAValue, SSAValue], Operation]] = {
    "stored": StoreOp.of,
    "added to": lambda other, at: compute(INT_ADD, [other, at], 8),
    "given back": lambda other, at: ReturnOp.build(operands=[[at]]),
}


def used(how: str, address: int, width: int = 8) -> Region:
    """An address, as a number so many bytes wide, and what is done with it."""
    other, at = ConstOp.of(0x9000, 8), ConstOp.of(address, width)
    return Region(Block([other, at, KEPT[how](other.result, at.result)]))


@pytest.mark.parametrize("how", KEPT)
def test_an_address_the_code_makes_is_named_where_it_is_kept(how: str, known: Addresses) -> None:
    known.made = {0x2004, 0x2010}
    region = used(how, 0x2004)
    assert name_addresses(region, known, 8) and named(region) == [("table", 4, None)]
    # Any other number that is an address as well may be no more than a number, and one of
    # four bytes is no address here.
    for region in (used(how, 0x2002), used(how, 0x2004, 4)):
        assert not name_addresses(region, known, 8) and not named(region)
    # One added to an index may be the sum of an address the code makes and how far a field is
    # into what lies there.
    region = used(how, 0x2008)
    moved = [("table", 8, None)] if how == "added to" else []
    assert name_addresses(region, known, 8) == bool(moved) and named(region) == moved
    # One taken away is held as its negative, and so is any number.
    assert not name_addresses(used(how, -0x2002 % (1 << 64)), known, 8)
    region = used(how, -0x2004 % (1 << 64))
    assert name_addresses(region, known, 8) == (how == "added to")
    if how == "added to":
        assert named(region) == [("table", 4, None)]
        assert [name_of(op.result) for op in region.walk() if isinstance(op, Compute)] == [
            "INT_SUB"
        ]
    # What a number is added to is no text, but memory that is read further on.
    region = used(how, 0x2010)
    recover_types(region, known)
    name_addresses(region, known, 8)
    text = ("text", 0, None) if how == "added to" else ("s_00002010", None, "text")
    assert named(region) == [text]


def less(places: int, text: int, width: int = 8, skipped: int = 0) -> Region:
    """What a call gives for a text, less an address, or the low bytes of the difference as
    the simplifier leaves them: the sum of the low bytes and the address's negative. The bytes
    are the lowest but for those `skipped`."""
    handed = ConstOp.of(text, 8)
    found = high.CallOp.build(
        operands=[[handed.result]],
        properties={"callee": StringAttr("strchr")},
        result_types=[[int_type(8)]],
    )
    zero, step = ConstOp.of(skipped, 4), ConstOp.of(-places % (1 << 8 * width), width)
    low = compute(OPCODE_NUMBERS["SUBPIECE"], [found.results[0], zero.result], width)
    cut = [zero, low] if width < 8 else []
    total = compute(INT_ADD, [(cut or [found])[-1].results[0], step.result], width)
    return Region(
        Block([handed, found, *cut, step, total, ReturnOp.build(operands=[[total.result]])])
    )


@pytest.mark.parametrize("width", (8, 4))
def test_a_text_another_address_is_taken_from_is_one_object(width: int, known: Addresses) -> None:
    known.made = {0x2010, 0x2015}
    # The place of what was found in a text: both are of the one object.
    region = less(0x2010, 0x2010, width)
    recover_types(region, known)
    assert name_addresses(region, known, 8)
    assert named(region) == [("text", 0, None)] * 2
    # The whole addresses are taken from each other, and what is read of that is cut from it.
    made = {name_of(op.result): op for op in region.walk() if isinstance(op, Compute)}
    assert size_of(made["INT_SUB"].result) == 8 and "INT_ADD" not in made
    [ended] = [op for op in region.walk() if isinstance(op, ReturnOp)]
    assert name_of(ended.values[0]) == ("INT_SUB" if width == 8 else "SUBPIECE")
    assert size_of(ended.values[0]) == width
    # The high half is no address, whatever is taken from it.
    assert not name_addresses(less(0x2010, 0x9000, 4, skipped=4), known, 8)
    # A text of another object stays one, and so does a text nothing is taken from.
    known.object_at = lambda at: Object(at, 5, f"at_{at:x}")
    region = less(0x2010, 0x2015, width)
    recover_types(region, known)
    name_addresses(region, known, 8)
    assert named(region) == [("s_00002015", None, "text"), ("at_2010", 0, None)]


def far(known: Addresses, *starts: int) -> tuple[list[tuple[str, int | None, str | None]], int]:
    """What is said of each address once 0x200F is taken from the sum of some others, and the
    last number of the function."""
    known.made = {0x200F, *starts}
    block = Block([ConstOp.of(0x9000, 8)])
    total = block.ops.last.results[0]
    for number in (*starts, -0x200F % (1 << 64)):
        step = ConstOp.of(number, 8)
        added = compute(INT_ADD, [total, step.result], 8)
        block.add_ops([step, added])
        total = added.result
    block.add_op(ReturnOp.build(operands=[[total]]))
    region = Region(block)
    name_addresses(region, known, 8)
    numbers = [constant(op.result) for op in region.walk() if isinstance(op, ConstOp)]
    return named(region), numbers[-1] or 0


def test_what_is_counted_from_an_object_is_measured_from_its_start(known: Addresses) -> None:
    # The byte before the text is of the table, which has nothing to do with it.
    names, last = far(known, 0x2010)
    assert names == [("text", 0, None)] * 2 and last == 1
    assert far(known, 0x2000)[0] == [("table", 0, None), ("table", 15, None)]
    # Nor can it be said which object two addresses count from.
    known.object_at = lambda at: Object(at & ~0xF, 16, f"at_{at & ~0xF:x}")
    assert far(known, 0x2010, 0x2020)[0][-1] == ("at_2000", 15, None)


def test_a_number_worked_out_from_an_address_is_measured_from_that(known: Addresses) -> None:
    # `p + 4 - table`, as `p` less an address before the table that no instruction makes.
    known.made = {0x9000}
    region = less(0x1FFC, 0x9000)
    assert not name_addresses(region, known, 8)
    known.merged = {0x2000, 0x2010, 0x1F00}
    assert name_addresses(region, known, 8)
    assert named(region)[-1] == ("table", 0, None)
    [ended] = [op for op in region.walk() if isinstance(op, ReturnOp)]
    sides = match(ended.values[0], "INT_ADD")
    assert sides is not None and constant(sides[1]) == 4
    # One too far from any the code makes is a number.
    known.merged = {0x203F}
    assert not name_addresses(less(0x1FFC, 0x9000), known, 8)


def test_texts_of_one_object_nothing_is_measured_from_stay_texts(known: Addresses) -> None:
    known.made = {0x2010}
    region = Region([less(0, 0x2010).detach_block(0) for _ in range(2)])
    recover_types(region, known)
    name_addresses(region, known, 8)
    assert named(region) == [("s_00002010", None, "text")] * 2


# The ways to go through an address, given it and a number.
THROUGH: dict[str, Callable[[SSAValue, SSAValue], Operation]] = {
    "read": lambda at, by: LoadOp.of(at, 4),
    "written": StoreOp.of,
    "an element": STEPS["an element"],
}


@pytest.mark.parametrize("how", THROUGH)
def test_what_is_gone_through_is_an_address_whether_the_code_makes_it_or_not(
    how: str, known: Addresses
) -> None:
    at, by = ConstOp.of(0x2010, 8), ConstOp.of(0x2004, 8)
    region = Region(Block([at, by, THROUGH[how](at.result, by.result)]))
    assert name_addresses(region, known, 8) and named(region) == [("text", 0, None)]


def program_of(folder: Path, *instructions: tuple[str, str, int]) -> ProgramDB:
    """A program of one function at 0x1000: of each instruction its bytes, its text and the
    address of data it refers to."""
    program = ProgramDB(folder / "p.ouro")
    code = b"".join(bytes.fromhex(held) for held, *_ in instructions)
    program.add_segment(".text", 0x1000, len(code), 0, 0, data=code)
    program.execute("INSERT INTO blocks VALUES (?, ?, ?)", (0x1000, 0x1000 + len(code), 0x1000))
    at = 0x1000
    for held, text, target in instructions:
        program.add_instruction(at, len(held) // 2, text, "", True)
        program.add_xref(at, target, "data")
        at += len(held) // 2
    return program


def test_a_number_written_out_is_no_address_where_the_program_may_be_put_anywhere(
    tmp_path: Path,
) -> None:
    lea, mov = ("488d3d09100000", "lea rdi, [rip + 0x1009]"), ("bf20200000", "mov edi, 0x2020")
    with program_of(tmp_path, (*lea, 0x2010), (*mov, 0x2020)) as program:
        analysis: Any = SimpleNamespace(program=program, frontend="machine", laid_out={})
        # What is called is reached by the call itself, and by no number.
        program.add_xref(0x1000, 0x1007, "call")
        for form, base, made in (
            ("elf", 0x1000, {0x2010}),
            ("elf", 0, {0x2010, 0x2020}),
            ("pe", 0x1000, {0x2010, 0x2020}),
        ):
            program.set_meta("format", form)
            program.set_meta("base", base)
            assert Addresses.of(analysis, 0x1000).made == made
        assert not any(Addresses.of(analysis, at).made for at in (0xFFF, 0x1007)), "another's"


def test_a_number_written_out_is_no_address_a_million_bytes_into_an_object(tmp_path: Path) -> None:
    near, far = 0x400010, 0x400000 + (1 << 20)
    mov = [("bf" + at.to_bytes(4, "little").hex(), "mov", at) for at in (near, far - 1, far)]
    # What a register is moved on by says no number itself.
    lea = ("488d3d00000000", "lea", far + 1)
    with program_of(tmp_path, *mov, lea) as program:
        program.add_segment(".bss", 0x400000, 1 << 21, 0, 0)
        program.add_symbol(0x400000, "big", "object", 1 << 21)
        analysis: Any = SimpleNamespace(program=program, frontend="machine", laid_out={})
        assert Addresses.of(analysis, 0x1000).made == {near, far - 1, far + 1}


def test_an_address_made_in_two_steps_is_in_the_page_the_first_names(tmp_path: Path) -> None:
    with program_of(tmp_path, ("000000b0", "adrp x0,0x2000", 0x2000)) as program:
        page = [(1, None, (Varnode(0, 0x2000, 8),))]
        analysis: Any = SimpleNamespace(
            program=program, frontend="machine", laid_out={}, pcode=lambda _: (4, page)
        )
        known = Addresses.of(analysis, 0x1000)
        assert [known.is_made(at) for at in (0x1FFF, 0x2001, 0x2FFF, 0x3000)] == [
            False, True, True, False,
        ]  # fmt: skip
