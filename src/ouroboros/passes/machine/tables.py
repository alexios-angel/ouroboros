"""Arrays and tables declared with what they hold: a local array with the values statements
give it first, a table of the program's functions with their names, and one of numbers in the
program's data with what the program has there.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ModuleOp

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.copies import tidied
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.machine.arrays import arrays_started
from ouroboros.passes.machine.constant_tables import tables
from ouroboros.passes.machine.function_tables import lists_named, table_call_cut, tables_typed


@register_pass
class Tables:
    """Declares a local array given its first values by stores with them, and a table of
    numbers in data nothing writes that is read at indices the function bounds as a constant
    array of what the program holds there. A call through an array of the program's functions
    is given only as many values as they take, and such an array that is only called through
    is typed as an array of pointers to the type they have."""

    name = "tables"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        # A function built by hand, with no program, is taken to be little-endian.
        bigendian = context is not None and context.analysis.language.bigendian
        program = None if context is None else context.analysis.program
        functions = [op for op in module.ops if isinstance(op, clike.FuncOp)]
        for function in functions:
            arrays_started(function, bigendian)
            lists_named(function, context)
            tables(function, program, bigendian)
        if program is None:
            return
        calls = [op for op in module.walk() if isinstance(op, clike.CallOp)]
        tidied(module, {table_call_cut(op, program) for op in calls})
        for function in functions:
            tables_typed(function, program)
