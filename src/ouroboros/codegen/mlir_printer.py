"""Prints a function's IR as xDSL writes it, for debugging and research."""

from __future__ import annotations

import io

from xdsl.dialects.builtin import ModuleOp
from xdsl.printer import Printer

from ouroboros.core.interfaces import CodeEmitter
from ouroboros.core.registry import register_emitter


@register_emitter
class MlirPrinter(CodeEmitter):
    name = "mlir"
    reads = ("high", "jvm", "java", "pybc", "tree")

    def emit(self, module: ModuleOp, context: object) -> str:
        out = io.StringIO()
        Printer(out).print_op(module)
        return out.getvalue() + "\n"
