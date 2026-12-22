"""Which object of the program an address is in, and how far into it."""

from __future__ import annotations

from itertools import product
from pathlib import Path
from typing import Literal

import pytest
from xdsl.dialects.builtin import IntAttr
from xdsl.ir import Block, Region, SSAValue

from ouroboros.analysis.objects import Object
from ouroboros.analysis.session import Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    Compute,
    ConstOp,
    LoadOp,
    StoreOp,
    compute,
    constant,
    int_type,
    opcode_of,
    size_of,
)
from ouroboros.emulation.vm import evaluate
from ouroboros.loaders.common import load_binary
from ouroboros.passes.context import ops_of
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.rules import match
from ouroboros.passes.statements import Statements
from ouroboros.passes.types import Addresses, split_accesses
from ouroboros.sleigh.types import INT_ADD, OPCODE_NUMBERS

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
