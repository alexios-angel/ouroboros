"""Prints a bytecode function as a listing: its blocks, and where each one goes.

It serves every bytecode front end, because it reads only what their dialects
share. This is a disassembly a person can follow, not the source language;
printing Java or Python needs the operand stack turned into values first.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ModuleOp

from ouroboros.core.interfaces import CodeEmitter
from ouroboros.core.registry import register_emitter, registry
from ouroboros.dialects.bytecode import StackFlow, StackInstruction
from ouroboros.passes.context import FunctionContext, body_of


@register_emitter
class BytecodePrinter(CodeEmitter):
    name = "bytecode"
    reads = ("jvm", "pybc")

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        program = context.analysis.program
        function = program.function_at(context.entry)
        assert function is not None
        model = registry.get("frontends", context.analysis.frontend).model
        lines = [f"{function.name}:  ; {context.analysis.frontend}: {model.values}"]
        # What the loader saw this function do with threads, processes or locks.
        told = program.execute(
            "SELECT DISTINCT detail FROM findings WHERE function = ? AND kind = 'concurrency'"
            " ORDER BY address, detail",
            (context.entry,),
        ).fetchall()
        lines += [f"  ; {detail}" for (detail,) in told]
        blocks = list(body_of(module).blocks)
        label = {block: f"L{index}" for index, block in enumerate(blocks)}
        for block in blocks:
            lines.append(f"  {label[block]}:")
            for op in block.ops:
                assert isinstance(op, StackInstruction)
                goes = ", ".join(label[dest] for dest in op.successors)
                if op.mnemonic.data:
                    arrow = f"  ; -> {goes}" if goes and isinstance(op, StackFlow) else ""
                    lines.append(f"    {op.offset.data:4}  {op.text}{arrow}")
                elif goes:
                    lines.append(f"          ; falls into {goes}")
        return "\n".join(lines) + "\n"
