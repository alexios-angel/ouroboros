"""A function of the decompiler, for a pass written in Python.

The compiled passes hold a function in Rust. Here each of its operations is an object, of
one class for each operation there is, so a pass can be written with `match`:

    from ouroboros import ir

    for op in function.walk():
        match op:
            case ir.Xor(a, b) if a.same_as(b):
                op.replace_with(ir.Const(0, bits=op.bits))

`handles.py` says what such an object can do. The classes themselves are made from the
table of operations in `crates/ouro-ir`, and `operations.pyi` lists them.
"""

from ouroboros._ouro import IrError, Place, RemovedError
from ouroboros.ir.handles import Argument, Block, Function, Open, Operation, Result, Value
from ouroboros.ir.operations import *  # noqa: F403

__all__ = [
    "Argument",
    "Block",
    "Function",
    "IrError",
    "Open",
    "Operation",
    "Place",
    "RemovedError",
    "Result",
    "Value",
    *operations.__all__,  # noqa: F405
]
