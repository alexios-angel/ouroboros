"""The layout rules of structure recovery, on small pieces of IR."""

from __future__ import annotations

from xdsl.dialects.builtin import IntAttr

from ouroboros.dialects import high
from ouroboros.dialects.pcode import InputOp, LoadOp, VarnodeAttr, int_type
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.structures import layout_of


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
    types = {"structures": True, "standard_main": True}
    high = {"types": types, "heritage": {"stack_arguments": True, "whole_objects": True}}
    assert PassPipeline(emitter="c-high").given() == high
    types = {"structures": False, "standard_main": False}
    told = {"types": types, "heritage": {"stack_arguments": False, "whole_objects": False}}
    assert PassPipeline(options=told, emitter="c++-high").given() == told


def test_fields_that_overlap_or_change_width_are_refused() -> None:
    p = _pointer()
    near = _field(p.result, 2)
    _read(p.result, 4), _read(near.result, 4)
    assert layout_of(p.result) is None
    q = _pointer()
    far = _field(q.result, 8)
    _read(q.result, 4), _read(far.result, 4), _read(far.result, 8)
    assert layout_of(q.result) is None
