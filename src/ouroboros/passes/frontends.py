"""The front ends: how one function of each kind of code becomes IR.

Machine code is decoded and lifted to p-code. Bytecode was decoded when it was
loaded, so its lifter only reads the project file. The two bytecode front ends
differ in their dialect and in the machine they describe, and in nothing else.
"""

from __future__ import annotations

from xdsl.dialects import func
from xdsl.dialects.builtin import IntAttr, ModuleOp
from xdsl.ir import Block, Region

from ouroboros.analysis.session import Analysis
from ouroboros.core.interfaces import MachineModel
from ouroboros.core.registry import register_frontend
from ouroboros.dialects import jsir
from ouroboros.dialects.bytecode import OPERATIONS
from ouroboros.dialects.pcode import AT
from ouroboros.loaders.javascript import parse
from ouroboros.passes.pcode.lift import lift_function
from ouroboros.passes.pipeline import DEFAULT_PASSES


@register_frontend
class Machine:
    name = "machine"
    model = MachineModel(
        values="registers, and a stack in memory",
        memory="bytes at addresses; the program lays its own data out",
        concurrency="threads of the operating system over one memory; processes apart",
    )
    gives = "high"
    passes = DEFAULT_PASSES
    emitter = "c"

    def lift(self, analysis: Analysis, entry: int) -> ModuleOp:
        return lift_function(analysis, entry)


def lift_bytecode(analysis: Analysis, entry: int) -> ModuleOp:
    """The function at `entry` of a bytecode program, one operation an instruction."""
    program = analysis.program
    instruction, flow = OPERATIONS[analysis.frontend]
    bounds = program.execute(
        "SELECT start, stop FROM blocks WHERE function = ? ORDER BY start", (entry,)
    ).fetchall()
    blocks = {start: Block() for start, _ in bounds}
    for index, (start, stop) in enumerate(bounds):
        rows = list(program.instructions(start, stop))
        following = bounds[index + 1][0] if index + 1 < len(bounds) else None
        # Where the block's last instruction may go: its targets, then the next block.
        last = rows[-1]
        ends = bool(last.flow) and last.flow != "c"
        targets = [x.target for x in program.xrefs_from(last.address) if x.kind == "jump"]
        if (last.fallthrough or not ends) and following is not None:
            targets.append(following)
        successors = tuple(blocks[target] for target in targets if target in blocks)
        body = rows[:-1] if ends else rows
        blocks[start].add_ops(instruction(row.text, row.address - entry) for row in body)
        blocks[start].add_op(
            flow(
                last.text if ends else "",
                last.address - entry if ends else stop - entry,
                successors,
            )
        )
    function = program.function_at(entry)
    name = function.name if function is not None else f"FUN_{entry:08x}"
    body = func.FuncOp(name, ((), ()), Region(list(blocks.values())))
    body.attributes[AT] = IntAttr(entry)
    return ModuleOp([body])


class Bytecode:
    """What the bytecode front ends share."""

    gives: str
    passes: tuple[str, ...] = ()
    emitter = "bytecode"

    def lift(self, analysis: Analysis, entry: int) -> ModuleOp:
        return lift_bytecode(analysis, entry)


@register_frontend
class Jvm(Bytecode):
    name = "jvm"
    gives = "jvm"
    model = MachineModel(
        values="an operand stack and numbered locals, one set a call",
        memory="typed objects on a collected heap, reached by reference; no addresses",
        concurrency="threads that share the heap; every object has a monitor to lock",
    )


@register_frontend
class Python(Bytecode):
    name = "python"
    gives = "pybc"
    model = MachineModel(
        values="an operand stack and named locals, one set a call",
        memory="objects reached by reference and counted; names looked up as it runs",
        concurrency="threads that take turns under one interpreter lock; coroutines and "
        "generators that give control back themselves; processes with objects of their own",
    )


@register_frontend
class JavaScript:
    """Source text, parsed to a tree and kept as an IR that lifts back to it."""

    name = "javascript"
    model = MachineModel(
        values="named bindings, and closures that keep them",
        memory="objects with prototypes, reached by reference and collected",
        concurrency="one thread that takes turns on an event loop; workers that share "
        "nothing but messages",
    )
    gives = "tree"
    passes = ("js_fold",)
    emitter = "javascript"

    def lift(self, analysis: Analysis, entry: int) -> ModuleOp:
        program = analysis.program
        ((start, stop),) = program.execute(
            "SELECT start, stop FROM blocks WHERE function = ?", (entry,)
        ).fetchall()
        return jsir.to_ir(parse(program.read(start, stop - start).decode("utf-8")))
