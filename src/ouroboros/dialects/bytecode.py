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

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Block, Dialect
from xdsl.irdl import IRDLOperation, irdl_op_definition, prop_def, traits_def, var_successor_def
from xdsl.traits import IsTerminator


class StackInstruction(IRDLOperation):
    """One instruction of a stack machine: its name, its operand as written, and where it sat."""

    mnemonic = prop_def(StringAttr)
    argument = prop_def(StringAttr)
    # The offset from the start of the function.
    offset = prop_def(IntAttr)

    def __init__(self, text: str, offset: int, successors: tuple[Block, ...] = ()) -> None:
        mnemonic, _, argument = text.partition(" ")
        super().__init__(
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
class PythonInstruction(StackInstruction):
    name = "pybc.instruction"


@irdl_op_definition
class PythonFlow(StackFlow):
    name = "pybc.flow"


Jvm = Dialect("jvm", [JvmInstruction, JvmFlow])
Pybc = Dialect("pybc", [PythonInstruction, PythonFlow])

# Per front end: the operation for an instruction and the one for the end of a block.
OPERATIONS: dict[str, tuple[type[StackInstruction], type[StackFlow]]] = {
    "jvm": (JvmInstruction, JvmFlow),
    "python": (PythonInstruction, PythonFlow),
}
