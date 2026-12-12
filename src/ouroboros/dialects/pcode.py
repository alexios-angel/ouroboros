"""P-code as an xDSL dialect.

A function is lifted in two forms. As decoded, every operation reads its
inputs from varnodes with `pcode.read` and puts its output back with
`pcode.write`, and control moves with `pcode.branch`, `pcode.cbranch` and
`pcode.branchind`. Once in SSA form the reads and writes of registers and
temporaries are gone, values flow directly from operation to operation, and
control moves with the `cf` dialect's branches, which carry block arguments.

Every value is an integer as wide as its varnode, so a one-byte flag is an `i8`.
"""

from __future__ import annotations

from collections.abc import Sequence

from xdsl.dialects.builtin import ArrayAttr, IntAttr, IntegerAttr, IntegerType, StringAttr, i1
from xdsl.ir import Block, Dialect, Operation, ParametrizedAttribute, SSAValue
from xdsl.irdl import (
    IRDLOperation,
    irdl_attr_definition,
    irdl_op_definition,
    operand_def,
    opt_prop_def,
    prop_def,
    result_def,
    successor_def,
    traits_def,
    var_operand_def,
    var_result_def,
    var_successor_def,
)
from xdsl.traits import IsTerminator, Pure

from ouroboros.sleigh.types import OPCODES

# The attribute that holds the address of the instruction an operation came from.
AT = "at"


def int_type(size: int) -> IntegerType:
    """The type of a value `size` bytes wide."""
    return IntegerType(8 * size)


def size_of(value: SSAValue) -> int:
    """How many bytes wide a value is."""
    kind = value.type
    assert isinstance(kind, IntegerType)
    return (kind.width.data + 7) // 8


@irdl_attr_definition
class VarnodeAttr(ParametrizedAttribute):
    """A run of bytes in a named address space."""

    name = "pcode.varnode"

    space: StringAttr
    offset: IntAttr
    size: IntAttr

    @staticmethod
    def of(space: str, offset: int, size: int) -> VarnodeAttr:
        return VarnodeAttr(StringAttr(space), IntAttr(offset), IntAttr(size))

    @property
    def key(self) -> tuple[str, int, int]:
        return self.space.data, self.offset.data, self.size.data


class Compute(IRDLOperation):
    """An operation that works a value out of its inputs and does nothing else."""

    inputs = var_operand_def(IntegerType)
    result = result_def(IntegerType)

    traits = traits_def(Pure())


_CONTROL = {"LOAD", "STORE", "BRANCH", "CBRANCH", "BRANCHIND", "CALL", "CALLIND", "CALLOTHER"}
_UNUSED = {"UNIMPLEMENTED", "RETURN", "MULTIEQUAL", "INDIRECT"}

# One op class per p-code computation, by opcode number.
COMPUTE: dict[int, type[Compute]] = {
    number: irdl_op_definition(
        type(
            "".join(part.capitalize() for part in name.split("_")) + "Op",
            (Compute,),
            {"name": f"pcode.{name.lower()}", "__module__": __name__},
        )
    )
    for number, name in OPCODES.items()
    if name not in _CONTROL | _UNUSED
}


_NUMBER: dict[type[Operation], int] = {made: number for number, made in COMPUTE.items()}


def compute(opcode: int, inputs: Sequence[SSAValue], size: int) -> Compute:
    """Make the computation with number `opcode` and a result `size` bytes wide."""
    return COMPUTE[opcode].build(operands=[list(inputs)], result_types=[int_type(size)])


def opcode_of(op: Operation) -> int | None:
    """The p-code number of a computation, as `sleigh.types.OPCODES` has it."""
    return _NUMBER.get(type(op))


@irdl_op_definition
class ConstOp(IRDLOperation):
    name = "pcode.const"

    value = prop_def(IntegerAttr)
    result = result_def(IntegerType)

    traits = traits_def(Pure())

    @staticmethod
    def of(value: int, size: int) -> ConstOp:
        kind = int_type(size)
        value &= (1 << (8 * size)) - 1
        # The attribute is kept unsigned whatever the width.
        return ConstOp.build(
            properties={"value": IntegerAttr(value, kind, truncate_bits=True)},
            result_types=[kind],
        )

    @property
    def number(self) -> int:
        """The value as an unsigned number."""
        return self.value.value.data & ((1 << (8 * size_of(self.result))) - 1)


def constant(value: SSAValue) -> int | None:
    """The number a value is known to be, when a `pcode.const` made it."""
    owner = value.owner
    return owner.number if isinstance(owner, ConstOp) else None


@irdl_op_definition
class ReadOp(IRDLOperation):
    """The present contents of a register or temporary."""

    name = "pcode.read"

    varnode = prop_def(VarnodeAttr)
    result = result_def(IntegerType)


@irdl_op_definition
class WriteOp(IRDLOperation):
    name = "pcode.write"

    varnode = prop_def(VarnodeAttr)
    value = operand_def(IntegerType)


@irdl_op_definition
class InputOp(IRDLOperation):
    """What a register or stack slot held when the function was entered."""

    name = "pcode.input"

    varnode = prop_def(VarnodeAttr)
    result = result_def(IntegerType)

    traits = traits_def(Pure())


@irdl_op_definition
class UndefOp(IRDLOperation):
    """A value nothing is known about, such as a register after a call that overwrote it."""

    name = "pcode.undef"

    result = result_def(IntegerType)

    traits = traits_def(Pure())


@irdl_op_definition
class BoolOp(IRDLOperation):
    """Whether a flag is set, as the one-bit value a `cf` branch wants."""

    name = "pcode.bool"

    input = operand_def(IntegerType)
    result = result_def(i1)

    traits = traits_def(Pure())


@irdl_op_definition
class LoadOp(IRDLOperation):
    name = "pcode.load"

    address = operand_def(IntegerType)
    result = result_def(IntegerType)


@irdl_op_definition
class StoreOp(IRDLOperation):
    name = "pcode.store"

    address = operand_def(IntegerType)
    value = operand_def(IntegerType)


@irdl_op_definition
class CallOp(IRDLOperation):
    """A call to a known address.

    As decoded it has no operands and no results. In SSA form `inputs` and
    `outputs` name the registers its operands arrive in and its results come
    back in.
    """

    name = "pcode.call"

    target = prop_def(IntAttr)
    inputs = opt_prop_def(ArrayAttr[VarnodeAttr])
    outputs = opt_prop_def(ArrayAttr[VarnodeAttr])
    arguments = var_operand_def(IntegerType)
    res = var_result_def(IntegerType)


@irdl_op_definition
class CallIndOp(IRDLOperation):
    """A call to a computed address, which is the first operand."""

    name = "pcode.callind"

    inputs = opt_prop_def(ArrayAttr[VarnodeAttr])
    outputs = opt_prop_def(ArrayAttr[VarnodeAttr])
    callee = operand_def(IntegerType)
    arguments = var_operand_def(IntegerType)
    res = var_result_def(IntegerType)


@irdl_op_definition
class CallOtherOp(IRDLOperation):
    """Something the processor does that p-code has no operation for."""

    name = "pcode.callother"

    userop = prop_def(StringAttr)
    inputs = var_operand_def(IntegerType)
    res = var_result_def(IntegerType)


@irdl_op_definition
class BranchOp(IRDLOperation):
    name = "pcode.branch"

    dest = successor_def()

    traits = traits_def(IsTerminator())


@irdl_op_definition
class CBranchOp(IRDLOperation):
    name = "pcode.cbranch"

    cond = operand_def(IntegerType)
    then = successor_def()
    otherwise = successor_def()

    traits = traits_def(IsTerminator())


@irdl_op_definition
class BranchIndOp(IRDLOperation):
    """A computed jump. `targets` holds the address each successor stands for."""

    name = "pcode.branchind"

    targets = prop_def(ArrayAttr[IntAttr])
    target = operand_def(IntegerType)
    dests = var_successor_def()

    traits = traits_def(IsTerminator())


@irdl_op_definition
class ReturnOp(IRDLOperation):
    """Leaves the function. In SSA form the operands are the values handed back."""

    name = "pcode.return"

    values = var_operand_def(IntegerType)

    traits = traits_def(IsTerminator())


def branch(dest: Block) -> BranchOp:
    return BranchOp.build(successors=[dest])


def address_of(op: Operation) -> int | None:
    """The address of the instruction `op` came from, when it was noted."""
    noted = op.attributes.get(AT)
    return noted.data if isinstance(noted, IntAttr) else None


Pcode = Dialect(
    "pcode",
    [
        *COMPUTE.values(),
        ConstOp,
        ReadOp,
        WriteOp,
        InputOp,
        UndefOp,
        BoolOp,
        LoadOp,
        StoreOp,
        CallOp,
        CallIndOp,
        CallOtherOp,
        BranchOp,
        CBranchOp,
        BranchIndOp,
        ReturnOp,
    ],
    [VarnodeAttr],
)
