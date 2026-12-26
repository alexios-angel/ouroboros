"""The writer that the languages of C's family share, and what a language adds to it."""

from __future__ import annotations

import pytest
from tests.unit.test_clike_passes import U32, Built
from xdsl.ir import Attribute

from ouroboros.codegen.c_writer import CWriter
from ouroboros.codegen.tree_writer import TreeWriter
from ouroboros.core.registry import PluginError
from ouroboros.dialects import clike
from ouroboros.dialects.clike import CLike
from ouroboros.dialects.cs import CS


def test_c_has_a_method_for_every_operation_of_the_tree() -> None:
    """An operation without one, and a method named after no operation, are found here and
    not in somebody's listing."""
    names = {op.name.partition(".")[2] for op in (*CLike.operations, *CS.operations)}
    methods = {name[2:] for name in dir(CWriter) if name[:2] in ("e_", "p_", "s_")}
    # A function is written whole and the end of an expression not at all, and `choose` is
    # only between C source and the values made of it. C has no block with a name to leave.
    assert names - methods == {"func", "yield", "choose", "labelled", "throw", "new"}
    assert not methods - names


class Plain(TreeWriter):
    """A language of the family with nothing of its own."""

    speaks = "java"
    fixed = "final"

    def heading(self) -> list[str]:
        return ["f() {"]

    def declared(self, kind: Attribute, name: str) -> str:
        return f"var {name}"

    def constant(self, op: clike.ConstOp) -> str:
        return str(op.value.data)

    def identifier(self, name: str) -> str:
        return name


class Worded(Plain):
    """A language that writes an operator in letters."""

    def symbol(self, op: clike.BinaryOp) -> str:
        return {"^": "xor"}.get(op.op.data, op.op.data)


def test_an_operator_written_otherwise_binds_as_the_trees_own() -> None:
    f = Built(U32)
    x = f.local("x", U32)
    either = f.binary("^", f.read(x), f.const(1, U32))
    f.returning(f.binary("*", either, f.const(2, U32)))
    assert "return (x xor 1) * 2;" in Worded(f.function).text()


def test_a_language_is_a_heading_its_types_and_its_constants() -> None:
    """What the languages write alike needs nothing more, and what one lacks is refused by
    the name of the operation."""
    f = Built(U32)
    x = f.local("x", U32)
    f.statement(f.assign(x, f.const(5, U32)))
    f.returning(f.binary("+", f.read(x), f.const(1, U32)))
    assert Plain(f.function).text() == "f() {\n    var x;\n\n    x = 5;\n    return x + 1;\n}\n"
    pointer = clike.AddrOp(operands=[x], result_types=[clike.PointerType(U32)])
    with pytest.raises(PluginError, match=r"cannot write clike\.addr"):
        Plain(f.function).expression(pointer.result)
