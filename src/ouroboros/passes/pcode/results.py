"""Takes a result away that is none on some way out of a function.

A function written with no `return` on one of its ways leaves the result register there
as its caller had it, and so gives nothing: what the other ways leave in that register is
what a call or a sum happened to put there. So does one that sets only the low byte of the
register, for a test of its own. Heritage takes a function to give a result where any way
sets one. Here it gives none, as long as nobody is seen to read it: a caller that does says
so (`read.<entry>` in the project), and the function is done again.
"""

from __future__ import annotations

import json

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import BlockArgument, Operation, Region, SSAValue

from ouroboros.core.registry import register_pass
from ouroboros.db.program import Function, ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import CallOp, InputOp, ReturnOp
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.graph.cfg_to_scf import predecessors
from ouroboros.passes.pcode.prototype import integer_registers
from ouroboros.passes.pcode.rules import match
from ouroboros.passes.pcode.simplify import simplify
from ouroboros.passes.pcode.ssa import Key


def callee(program: ProgramDB, op: Operation) -> Function | None:
    """The function of the program a call goes to."""
    if isinstance(op, high.CallOp):
        return program.function_named(op.callee.data)
    return program.function_at(op.target.data) if isinstance(op, CallOp) else None


def read_results(region: Region, program: ProgramDB) -> list[Function]:
    """The program's functions whose result is read where they are called."""
    calls = [op for op in region.walk() if op.results and op.results[0].uses]
    return [found for op in calls if (found := callee(program, op)) is not None]


def partly_set(value: SSAValue) -> bool:
    """Whether a value is the upper part of another with a new low part, as setting a byte
    of a register leaves it."""
    halves = match(value, "PIECE")
    return halves is not None and match(halves[0], "SUBPIECE") is not None


def left_over(value: SSAValue, register: Key) -> bool:
    """Whether on some way `value` is what `register` held as the function was called, or
    has a part of what else it held."""
    seen, left = {value}, [value]
    while left:
        at = left.pop()
        if isinstance(at.owner, InputOp) and at.owner.varnode.key == register:
            return True
        if partly_set(at):
            return True
        if not isinstance(at, BlockArgument):
            continue
        coming = [edge.operands[at.index] for edge in predecessors(at.block)]
        left += [other for other in coming if other not in seen]
        seen.update(coming)
    return False


def only_called(program: ProgramDB, entry: int, word: int) -> bool:
    """Whether the function at `entry` is reached by calls and jumps alone, with its address
    taken by no code and held in no data, so that each caller is one that can be seen."""
    if any(ref.kind not in ("call", "jump", "tailcall") for ref in program.xrefs_to(entry)):
        return False
    # ponytail: a caller outside the program is not seen; ask the exports of a library.
    address = entry.to_bytes(word, "little")
    held = (s for s in program.segments() if not s.executable)
    return not any(address in program.read(s.start, s.file_size) for s in held)


def gives_nothing(region: Region, context: FunctionContext) -> bool:
    """Whether what the function gives back is no result: one its signature has, that on
    some way is left over from before, and that no caller is seen to read."""
    analysis, program = context.analysis, context.analysis.program
    signature = context.notes.get("signature", {})
    if not signature.get("returns") or signature.get("returns_real") or signature.get("pair"):
        return False
    integers, register = integer_registers(analysis.language, analysis.conventions.default)
    # Where the first argument comes in the result register, giving it back is a result.
    if register is None or register in integers:
        return False
    given = [op.values[0] for op in region.walk() if isinstance(op, ReturnOp) and op.values]
    if not any(left_over(value, register) for value in given):
        return False
    function = program.function_at(context.entry)
    if function is None or function.name == "main" or program.result_read(context.entry):
        return False
    if any(found.entry == context.entry for found in read_results(region, program)):
        return False
    return only_called(program, context.entry, analysis.pointer_size)


@register_pass
class Results:
    name = "results"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        region, program = body_of(module), context.analysis.program
        if context.analysis.frontend == "c":
            return  # Its functions say what they give.
        if gives_nothing(region, context):
            for op in [op for op in region.walk() if isinstance(op, ReturnOp)]:
                op.set_operands([])
            context.notes["signature"] |= {"returns": False, "gives_nothing": True}
            simplify(region)
        context.notes["read"] = sorted(
            {
                found.entry
                for found in read_results(region, program)
                if found.signature and json.loads(found.signature).get("gives_nothing")
            }
        )
