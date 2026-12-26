"""The `jvm` and `pybc` dialects: Java and Python bytecode as xDSL operations.

Both are stack machines, and at this level they have the same two shapes: an
instruction that takes from and puts on the operand stack, and an instruction
that ends a block by saying where control goes. So both dialects are made
from one pair of base classes, and everything that walks them (the lifter,
the listing printer, later the construction of SSA values from the stack)
is written once against the base.

The operand stack is not yet modelled as SSA values: an operation says which
instruction it is, not what it consumes and produces. That is the next step
up, and is where the two dialects will start to differ.
"""

from __future__ import annotations

from collections.abc import Sequence

from xdsl.dialects.builtin import IntAttr, IntegerType, StringAttr
from xdsl.ir import Block, Dialect, ParametrizedAttribute, SSAValue, TypeAttribute
from xdsl.irdl import (
    IRDLOperation,
    irdl_attr_definition,
    irdl_op_definition,
    param_def,
    prop_def,
    result_def,
    traits_def,
    var_operand_def,
    var_result_def,
    var_successor_def,
)
from xdsl.traits import IsTerminator


@irdl_attr_definition
class ValueType(ParametrizedAttribute, TypeAttribute):
    """The type of a value on the operand stack, written as its own format writes types."""

    name = "bytecode.value"

    descriptor: StringAttr = param_def()


class StackInstruction(IRDLOperation):
    """One instruction of a stack machine: its name, its operand as written, and where it sat.

    As lifted it says only which instruction it is. Once the operand stack
    has been followed (`passes/bytecode/stack_values.py`), `args` are the values it
    takes off the stack and `outs` the ones it puts there.
    """

    mnemonic = prop_def(StringAttr)
    argument = prop_def(StringAttr)
    # The offset from the start of the function.
    offset = prop_def(IntAttr)
    args = var_operand_def()
    outs = var_result_def()

    def __init__(
        self,
        text: str,
        offset: int,
        successors: Sequence[Block] = (),
        args: Sequence[SSAValue] = (),
        gives: str | Sequence[str] | None = None,
    ) -> None:
        # `wide` says that the number of a local takes two bytes, and no more than that.
        mnemonic, _, argument = text.removeprefix("wide ").partition(" ")
        kinds = [gives] if isinstance(gives, str) else list(gives or ())
        super().__init__(
            operands=[list(args)],
            result_types=[[ValueType(StringAttr(kind)) for kind in kinds]],
            properties={
                "mnemonic": StringAttr(mnemonic),
                "argument": StringAttr(argument),
                "offset": IntAttr(offset),
            },
            successors=[list(successors)] if isinstance(self, StackFlow) else (),
        )

    @property
    def text(self) -> str:
        return f"{self.mnemonic.data} {self.argument.data}".strip()


class StackFlow(StackInstruction):
    """The instruction that ends a block.

    Its successors are where control may go, the places it jumps to first and
    the instruction after it last. One with no mnemonic stands for a block
    that simply runs into the next.
    """

    dests = var_successor_def()

    traits = traits_def(IsTerminator())


@irdl_op_definition
class JvmInstruction(StackInstruction):
    name = "jvm.instruction"


@irdl_op_definition
class JvmFlow(StackFlow):
    name = "jvm.flow"


@irdl_op_definition
class JvmAskOp(IRDLOperation):
    """What a branch goes by, named as the branch is: whether what an `if` asks of `args`
    holds, or the number a `switch` picks a case by."""

    name = "jvm.ask"

    mnemonic = prop_def(StringAttr)
    args = var_operand_def()
    result = result_def(IntegerType)


@irdl_op_definition
class PythonInstruction(StackInstruction):
    name = "pybc.instruction"


@irdl_op_definition
class PythonFlow(StackFlow):
    name = "pybc.flow"


Jvm = Dialect("jvm", [JvmInstruction, JvmFlow, JvmAskOp], [ValueType])
Pybc = Dialect("pybc", [PythonInstruction, PythonFlow], [ValueType])

# Per front end: the operation for an instruction and the one for the end of a block.
OPERATIONS: dict[str, tuple[type[StackInstruction], type[StackFlow]]] = {
    "jvm": (JvmInstruction, JvmFlow),
    "python": (PythonInstruction, PythonFlow),
}
