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

from collections.abc import Callable, Sequence
from functools import cache, lru_cache
from types import UnionType
from typing import Any

from xdsl.dialects.builtin import (
    ArrayAttr,
    IntAttr,
    IntegerAttr,
    IntegerType,
    StringAttr,
    UnitAttr,
    i1,
)
from xdsl.ir import Block, Dialect, Operation, ParametrizedAttribute, SSAValue
from xdsl.irdl import (
    IRDLOperation,
    OptionalDef,
    VariadicDef,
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


# A type or an attribute is a value that never changes, and making one costs as much as
# making an operation (xDSL checks each as it is made). So the ones made over and over
# are kept, and an operation is made by `create`, which takes its parts as they are,
# where `build` would first work out again what the class's definition already says.


@lru_cache(maxsize=64)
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
    @lru_cache(maxsize=4096)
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


# The p-code number of each computation's class. Anything else has none, a block too.
NUMBER_OF: dict[type, int] = {made: number for number, made in COMPUTE.items()}


def compute(opcode: int, inputs: Sequence[SSAValue], size: int) -> Compute:
    """Make the computation with number `opcode` and a result `size` bytes wide."""
    return COMPUTE[opcode].create(operands=inputs, result_types=(int_type(size),))


def opcode_of(op: Operation) -> int | None:
    """The p-code number of a computation, as `sleigh.types.OPCODES` has it."""
    return NUMBER_OF.get(type(op))


def fits(*classes: type | UnionType) -> Callable[[type], bool]:
    """A function saying whether a class is one of `classes`, or under one of them.

    `fits(A, B)(type(op))` is `isinstance(op, (A, B))`. The class of an operation is an
    abstract base class, and one of those is asked whether it has an instance by
    Python code, anew every time the answer is no. The answer depends on the class
    alone, so it is kept by class for whoever asks the same of every operation.
    """

    @cache
    def of(made: type) -> bool:
        return issubclass(made, classes)

    return of


@irdl_op_definition
class ConstOp(IRDLOperation):
    name = "pcode.const"

    value = prop_def(IntegerAttr)
    result = result_def(IntegerType)

    traits = traits_def(Pure())

    @staticmethod
    def of(value: int, size: int) -> ConstOp:
        return ConstOp.create(
            properties={"value": _number(value & ((1 << (8 * size)) - 1), size)},
            result_types=(int_type(size),),
        )

    @property
    def number(self) -> int:
        """The value as an unsigned number."""
        held = self.properties["value"]
        assert isinstance(held, IntegerAttr)
        return held.value.data & ((1 << (8 * size_of(_item(self.results, 0)))) - 1)


@lru_cache(maxsize=4096)
def _number(value: int, size: int) -> IntegerAttr[IntegerType]:
    """The attribute for an unsigned `value` that is `size` bytes wide."""
    # The attribute is kept unsigned whatever the width.
    return IntegerAttr(value, int_type(size), truncate_bits=True)


# Whether what made a value is a `pcode.const`, by its class. Most values are made by
# something else, and asking the class says so at a fifth of what asking the maker costs.
_IS_CONST: dict[type, bool] = {}


def constant(value: SSAValue) -> int | None:
    """The number a value is known to be, when a `pcode.const` made it."""
    owner: Any = value.owner
    kind = type(owner)
    held = _IS_CONST.get(kind)
    if held is None:
        held = isinstance(owner, ConstOp)
        _IS_CONST[kind] = held
    return owner.number if held else None


@irdl_op_definition
class ReadOp(IRDLOperation):
    """The present contents of a register or temporary."""

    name = "pcode.read"

    varnode = prop_def(VarnodeAttr)
    result = result_def(IntegerType)

    @staticmethod
    def of(space: str, offset: int, size: int) -> ReadOp:
        return ReadOp.create(
            properties={"varnode": VarnodeAttr.of(space, offset, size)},
            result_types=(int_type(size),),
        )


@irdl_op_definition
class WriteOp(IRDLOperation):
    name = "pcode.write"

    varnode = prop_def(VarnodeAttr)
    value = operand_def(IntegerType)

    @staticmethod
    def of(space: str, offset: int, size: int, value: SSAValue) -> WriteOp:
        return WriteOp.create(
            operands=(value,), properties={"varnode": VarnodeAttr.of(space, offset, size)}
        )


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

    @staticmethod
    def of(address: SSAValue, size: int) -> LoadOp:
        return LoadOp.create(operands=(address,), result_types=(int_type(size),))


@irdl_op_definition
class StoreOp(IRDLOperation):
    name = "pcode.store"

    address = operand_def(IntegerType)
    value = operand_def(IntegerType)

    @staticmethod
    def of(address: SSAValue, value: SSAValue) -> StoreOp:
        return StoreOp.create(operands=(address, value))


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
    # Which arguments are floating-point numbers, and whether the result is one.
    reals = opt_prop_def(ArrayAttr[IntAttr])
    returns_real = opt_prop_def(UnitAttr)
    arguments = var_operand_def(IntegerType)
    res = var_result_def(IntegerType)


@irdl_op_definition
class CallIndOp(IRDLOperation):
    """A call to a computed address, which is the first operand."""

    name = "pcode.callind"

    inputs = opt_prop_def(ArrayAttr[VarnodeAttr])
    outputs = opt_prop_def(ArrayAttr[VarnodeAttr])
    reals = opt_prop_def(ArrayAttr[IntAttr])
    returns_real = opt_prop_def(UnitAttr)
    callee = operand_def(IntegerType)
    arguments = var_operand_def(IntegerType)
    res = var_result_def(IntegerType)


# The name `CallOtherOp` has for an instruction the language gives no p-code.
NO_PCODE = "unimplemented"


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

    # Whether the value handed back is a floating-point number.
    returns_real = opt_prop_def(UnitAttr)
    values = var_operand_def(IntegerType)

    traits = traits_def(IsTerminator())


def branch(dest: Block) -> BranchOp:
    return BranchOp.build(successors=[dest])


def address_of(op: Operation) -> int | None:
    """The address of the instruction `op` came from, when it was noted."""
    noted = op.attributes.get(AT)
    return noted.data if isinstance(noted, IntAttr) else None


_item = tuple.__getitem__


def _operand(index: int) -> Callable[[Operation], SSAValue]:
    return lambda op: _item(op._operands, index)


def _result(index: int) -> Callable[[Operation], SSAValue]:
    return lambda op: _item(op.results, index)


def quick(made: type[IRDLOperation]) -> None:
    """Give an operation's class plain properties for its operands and results.

    xDSL's own accessors work out on every read where each named part lies among the
    operation's operands or results. Where that can never move (no part is variadic,
    or one variadic part is all there is), a property that reads the place gives the
    same answer at a tenth of the cost, and these are read all day long.
    """
    definition = made.get_irdl_definition()
    readers: dict[str, Callable[[Operation], object]] = {}
    for parts, one, every in (
        (definition.operands, _operand, lambda op: op._operands),
        (definition.results, _result, lambda op: op.results),
    ):
        if not any(isinstance(part, VariadicDef) for _, part in parts):
            readers.update((name, one(index)) for index, (name, _) in enumerate(parts))
        elif len(parts) == 1 and not isinstance(parts[0][1], OptionalDef):
            # One variadic part, which is then every operand or every result there is.
            readers[parts[0][0]] = every
    for name, reader in readers.items():
        setattr(made, name, property(reader))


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

for _made in Pcode.operations:
    assert issubclass(_made, IRDLOperation)
    quick(_made)
