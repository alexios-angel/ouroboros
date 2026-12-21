"""The layout rules of structure recovery, on small pieces of IR."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from xdsl.dialects.builtin import IntAttr
from xdsl.ir import Block, Region, SSAValue

from ouroboros.codegen.c_printer import structure_lines
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    CallOp,
    ConstOp,
    InputOp,
    LoadOp,
    StoreOp,
    VarnodeAttr,
    compute,
    int_type,
)
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.structures import elements_of, layout_of, recover_structures
from ouroboros.passes.types import readable, recover_types
from ouroboros.sleigh.types import OPCODE_NUMBERS

ABSTRACT = {"abstractions": True}


def _pointer(register: int = 0x38) -> InputOp:
    return InputOp.build(
        properties={"varnode": VarnodeAttr.of("register", register, 8)},
        result_types=[int_type(8)],
    )


def _element(base: SSAValue, index: SSAValue, shift: int) -> SSAValue:
    """`base + (index << shift)`, as p-code."""
    by = ConstOp.of(shift, 4)
    shifted = compute(OPCODE_NUMBERS["INT_LEFT"], [index, by.result], 8)
    return compute(OPCODE_NUMBERS["INT_ADD"], [base, shifted.result], 8).results[0]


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


def test_an_array_of_structures_is_read_element_by_element() -> None:
    p, i = _pointer(), _pointer(0x30)
    _read(_field(_element(p.result, i.result, 4), 8).result, 8)
    _read(_element(p.result, i.result, 4), 2)
    found = elements_of(p.result)
    assert found is not None
    size, fields, sums = found
    assert size == 16 and {offset: width for offset, (width, _, _) in fields.items()} == {
        0: 2,
        8: 8,
    }
    assert [index for _, index in sums] == [i.result, i.result]
    # The structure ends where an element does, so that it is as long as one.
    assert structure_lines({"structures": {"s": [(8, 8), (16, 0)]}}) == [
        "struct s {",
        "    uint8_t pad_0[8];",
        "    uint64_t field_8;",
        "};",
        "",
    ]


def test_a_field_used_as_a_floating_point_number_is_declared_one() -> None:
    p = _pointer()
    far = _field(p.result, 8)
    whole, real = _read(p.result, 8), _read(far.result, 8)
    twice = compute(OPCODE_NUMBERS["FLOAT_ADD"], [real.result, real.result], 8)
    region = Region(Block([p, far, whole, real, twice]))
    context = cast(Any, SimpleNamespace(notes={"parameters": [p.varnode.key]}))
    assert recover_structures(region, context)
    assert structure_lines(context.notes)[1:-2] == [
        "    uint64_t field_0;",
        "    double field_8;",
    ]
    fields = [read.address.owner for read in (whole, real)]
    assert [isinstance(at, high.MemberOp) and at.real is not None for at in fields] == [False, True]


def test_an_array_of_structures_is_refused_where_its_elements_do_not_fit() -> None:
    # Elements of two sizes, a field past the end of its element, an element's address
    # used as a value, and the base read where no index is added.
    p, i = _pointer(), _pointer(0x30)
    _read(_element(p.result, i.result, 4), 8), _read(_element(p.result, i.result, 3), 8)
    q = _pointer()
    _read(_field(_element(q.result, i.result, 3), 8).result, 8)
    r = _pointer()
    taken = _element(r.result, i.result, 4)
    _read(taken, 8), StoreOp.of(i.result, taken)
    s = _pointer()
    _read(_field(_element(s.result, i.result, 4), 8).result, 8), _read(s.result, 8)
    assert [elements_of(base.result) for base in (p, q, r, s)] == [None] * 4


def test_a_parameter_walked_as_an_array_of_structures_points_at_one() -> None:
    p, i, by = _pointer(), _pointer(0x30), ConstOp.of(4, 4)
    shifted = compute(OPCODE_NUMBERS["INT_LEFT"], [i.result, by.result], 8)
    element = compute(OPCODE_NUMBERS["INT_ADD"], [shifted.result, p.result], 8)
    read = _read(element.results[0], 4)
    region = Region(Block([p, i, by, shifted, element, read]))
    context = cast(Any, SimpleNamespace(notes={"parameters": [p.varnode.key]}))
    assert not recover_structures(region, context)
    assert recover_structures(region, context, arrays=True)
    (name,) = context.notes["structures"]
    assert context.notes["structures"][name] == [(0, 4), (16, 0)]
    assert context.notes["parameter_structures"] == {0: name}
    member = read.address.owner
    assert isinstance(member, high.MemberOp) and isinstance(member.base.owner, high.ArrayIndexOp)
    assert member.base.owner.index is i.result


def test_the_high_output_asks_for_structures_unless_told_not_to() -> None:
    assert PassPipeline().given() == {}
    types = {"structures": True, "structure_arrays": True, "standard_main": True}
    types["text_lines"] = True
    high = {"types": types, "heritage": {"stack_arguments": True, "whole_objects": True}}
    assert PassPipeline(emitter="c-high").given() == high
    assert PassPipeline(emitter="c-abstract").given() == {**high, "c_outline": ABSTRACT}
    types = {"structures": False, "standard_main": False, "text_lines": False}
    types["structure_arrays"] = False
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
