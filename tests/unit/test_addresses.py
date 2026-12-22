"""Which object of the program an address is in, and how far into it."""

from __future__ import annotations

from pathlib import Path

from xdsl.dialects.builtin import IntAttr
from xdsl.ir import Block, Region

from ouroboros.analysis.objects import Object
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import ConstOp, LoadOp, StoreOp, compute, int_type
from ouroboros.passes.context import ops_of
from ouroboros.passes.statements import Statements
from ouroboros.passes.types import Addresses
from ouroboros.sleigh.types import INT_ADD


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
