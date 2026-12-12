"""The C-level operations the decompiler raises p-code to.

They stand for things a C programmer would write down: a local variable, a
named global, a call by name, a pointer with a field offset or an index.
Like p-code values, their results are plain integers; the printer gives them
their C spelling.
"""

from __future__ import annotations

from xdsl.dialects.builtin import IntAttr, IntegerType, StringAttr
from xdsl.ir import Dialect
from xdsl.irdl import (
    IRDLOperation,
    irdl_op_definition,
    operand_def,
    opt_prop_def,
    prop_def,
    result_def,
    traits_def,
    var_operand_def,
    var_result_def,
)
from xdsl.traits import Pure


@irdl_op_definition
class VarOp(IRDLOperation):
    """The address of a local variable that lives in the stack frame.

    `offset` is where it sits, counted from the stack pointer on entry.
    """

    name = "high.var"

    offset = prop_def(IntAttr)
    size = prop_def(IntAttr)
    result = result_def(IntegerType)

    traits = traits_def(Pure())


@irdl_op_definition
class SymbolOp(IRDLOperation):
    """The address of something in the program: a global, a function, a string."""

    name = "high.symbol"

    address = prop_def(IntAttr)
    symbol = prop_def(StringAttr)
    # The text, when the address is that of a string constant.
    text = opt_prop_def(StringAttr)
    result = result_def(IntegerType)

    traits = traits_def(Pure())


@irdl_op_definition
class CallOp(IRDLOperation):
    """A call of a function known by name, with the arguments it really takes."""

    name = "high.call"

    callee = prop_def(StringAttr)
    arguments = var_operand_def(IntegerType)
    res = var_result_def(IntegerType)


@irdl_op_definition
class PtrCastOp(IRDLOperation):
    """A value used as a pointer to things `pointee` bytes wide."""

    name = "high.ptr_cast"

    pointee = prop_def(IntAttr)
    input = operand_def(IntegerType)
    result = result_def(IntegerType)

    traits = traits_def(Pure())


@irdl_op_definition
class FieldAccessOp(IRDLOperation):
    """The address `offset` bytes into what `base` points at."""

    name = "high.field_access"

    offset = prop_def(IntAttr)
    base = operand_def(IntegerType)
    result = result_def(IntegerType)

    traits = traits_def(Pure())


@irdl_op_definition
class ArrayIndexOp(IRDLOperation):
    """The address of element `index` of an array of `scale` byte elements."""

    name = "high.array_index"

    scale = prop_def(IntAttr)
    base = operand_def(IntegerType)
    index = operand_def(IntegerType)
    result = result_def(IntegerType)

    traits = traits_def(Pure())


High = Dialect("high", [VarOp, SymbolOp, CallOp, PtrCastOp, FieldAccessOp, ArrayIndexOp], [])
