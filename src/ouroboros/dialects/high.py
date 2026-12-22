"""The C-level operations the decompiler raises p-code to.

They stand for things a C programmer would write down: a local variable, a
named global, a call by name, a pointer with a field offset or an index.
Like p-code values, their results are plain integers; the printer gives them
their C spelling.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ArrayAttr, IntAttr, IntegerType, StringAttr, UnitAttr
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
    # Of a global object, how many bytes past its start the address is, and how long it is.
    offset = opt_prop_def(IntAttr)
    size = opt_prop_def(IntAttr)
    result = result_def(IntegerType)

    traits = traits_def(Pure())


@irdl_op_definition
class CallOp(IRDLOperation):
    """A call of a function known by name, with the arguments it really takes."""

    name = "high.call"

    callee = prop_def(StringAttr)
    # Which arguments are floating-point numbers, and whether the result is one.
    reals = opt_prop_def(ArrayAttr[IntAttr])
    returns_real = opt_prop_def(UnitAttr)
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


@irdl_op_definition
class NamedOp(IRDLOperation):
    """A value the operating system gives a name to, such as the thread's block.

    `text` is how C writes it. `structure` names what it points at, if known.
    """

    name = "high.named"

    text = prop_def(StringAttr)
    structure = prop_def(StringAttr)
    result = result_def(IntegerType)

    traits = traits_def(Pure())


@irdl_op_definition
class MemberOp(IRDLOperation):
    """The address of a named field of the structure `base` points at.

    `alias` is what reading the field is written as, when C has a name for just
    that, and `target` the structure the field points at; both may be empty.
    `real` marks a field that holds a floating-point number.
    """

    name = "high.member"

    field = prop_def(StringAttr)
    size = prop_def(IntAttr)
    alias = prop_def(StringAttr)
    target = prop_def(StringAttr)
    real = opt_prop_def(UnitAttr)
    base = operand_def(IntegerType)
    result = result_def(IntegerType)

    traits = traits_def(Pure())


High = Dialect(
    "high",
    [VarOp, SymbolOp, CallOp, PtrCastOp, FieldAccessOp, ArrayIndexOp, NamedOp, MemberOp],
    [],
)
