"""The layout rules of structure recovery, on small pieces of IR."""

from __future__ import annotations

from pathlib import Path

from xdsl.dialects.builtin import IntAttr
from xdsl.ir import Block, Region

from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    CallOp,
    ConstOp,
    InputOp,
    LoadOp,
    StoreOp,
    VarnodeAttr,
    int_type,
)
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.structures import layout_of
from ouroboros.passes.types import readable, recover_types

ABSTRACT = {"abstractions": True}


def _pointer() -> InputOp:
    return InputOp.build(
        properties={"varnode": VarnodeAttr.of("register", 0x38, 8)}, result_types=[int_type(8)]
    )


def _read(address, width: int) -> LoadOp:
    return LoadOp.build(operands=[address], result_types=[int_type(width)])


def _field(base, offset: int) -> high.FieldAccessOp:
    return high.FieldAccessOp.build(
        operands=[base], properties={"offset": IntAttr(offset)}, result_types=[base.type]
    )


def test_two_fields_make_a_structure() -> None:
    p = _pointer()
    far = _field(p.result, 8)
    _read(p.result, 4), _read(far.result, 8)
    fields = layout_of(p.result)
    assert fields is not None
    assert {offset: width for offset, (width, _, _) in fields.items()} == {0: 4, 8: 8}


def test_one_field_is_not_a_structure() -> None:
    p = _pointer()
    _read(p.result, 4)
    assert layout_of(p.result) is None


def test_the_high_output_asks_for_structures_unless_told_not_to() -> None:
    assert PassPipeline().given() == {}
    types = {"structures": True, "standard_main": True, "text_lines": True}
    high = {"types": types, "heritage": {"stack_arguments": True, "whole_objects": True}}
    assert PassPipeline(emitter="c-high").given() == high
    assert PassPipeline(emitter="c-abstract").given() == {**high, "c_outline": ABSTRACT}
    types = {"structures": False, "standard_main": False, "text_lines": False}
    told = {"types": types, "heritage": {"stack_arguments": False, "whole_objects": False}}
    assert PassPipeline(options=told, emitter="c++-high").given() == told


def test_text_of_several_lines_reads_as_text_only_where_the_output_allows_it() -> None:
    assert readable("%d\n", lines=True) and readable("a\tb", lines=True)
    assert readable("%d", lines=False) and not readable("%d\n", lines=False)
    assert not readable("a\x01b", lines=True) and not readable("\r", lines=True)


def test_unnamed_text_of_several_lines_is_a_string_where_the_output_asks(tmp_path: Path) -> None:
    """A pointer to read-only text that breaks a line, stored and handed to a call."""
    with ProgramDB(tmp_path / "text.ouro") as program:
        program.add_segment(".rodata", 0x2000, 8, 0, 0, data=b"a\nb\0")
        for lines in (False, True):
            text, place = ConstOp.of(0x2000, 8), ConstOp.of(0x3000, 8)
            passed = ConstOp.of(0x2000, 8)
            store = StoreOp.of(place.result, text.result)
            target = {"target": IntAttr(0x1000)}
            call = CallOp(properties=target, operands=[[passed.result]], result_types=[[]])
            region = Region(Block([text, place, store, passed, call]))
            recover_types(region, program, lines)
            found = [op.text for op in region.walk() if isinstance(op, high.SymbolOp)]
            assert [text.data for text in found if text] == (["a\nb"] * 2 if lines else [])


def test_fields_that_overlap_or_change_width_are_refused() -> None:
    p = _pointer()
    near = _field(p.result, 2)
    _read(p.result, 4), _read(near.result, 4)
    assert layout_of(p.result) is None
    q = _pointer()
    far = _field(q.result, 8)
    _read(q.result, 4), _read(far.result, 4), _read(far.result, 8)
    assert layout_of(q.result) is None
