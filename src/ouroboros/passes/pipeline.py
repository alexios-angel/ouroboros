"""Runs the decompiler passes over one function at a time.

Which passes run, in what order and with what settings is data: a list of
pass names and a table of options, read from a TOML file or given directly.
A pass somebody else wrote is put to work by naming it in that list.

    passes = ["heritage", "mba", "my_devirtualizer", "structuring", "merge"]
    debug = true

    [options.mba]
    variables = 3

Functions are done callee first, so that a call can be read with the callee's
recovered signature. Each function's text goes to the project file and its IR
is dropped before the next one is lifted.
"""

from __future__ import annotations

import gc
import json
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import registry
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.lift import lift_function

DEFAULT_PASSES = (
    "heritage",
    "double_prec",
    "mba",
    "known_bits",
    "unflatten",
    "types",
    "structuring",
    "merge",
)


@dataclass(slots=True)
class PassPipeline:
    passes: tuple[str, ...] = DEFAULT_PASSES
    options: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Check the IR after every pass.
    debug: bool = False
    emitter: str = "c"

    @classmethod
    def from_file(cls, path: Path) -> PassPipeline:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
        unknown = data.keys() - {"passes", "options", "debug", "emitter"}
        if unknown:
            raise ValueError(f"{path}: unknown settings {sorted(unknown)}")
        return cls(
            tuple(data.get("passes", DEFAULT_PASSES)),
            dict(data.get("options", {})),
            bool(data.get("debug", False)),
            str(data.get("emitter", "c")),
        )

    def decompile(self, analysis: Analysis, entry: int) -> str:
        """Decompile the function at `entry`, store its text and signature, and return the text."""
        module = lift_function(analysis, entry)
        context = FunctionContext(analysis, entry, self.options)
        for name in self.passes:
            registry.get("passes", name).apply(module, context)
            if self.debug:
                module.verify()
        text = registry.get("emitters", self.emitter).emit(module, context)
        program = analysis.program
        program.store_output(entry, self.emitter, text)
        if "signature" in context.notes:
            program.set_function(entry, signature=json.dumps(context.notes["signature"]))
        del module, context
        gc.collect()
        return text

    def run(self, analysis: Analysis) -> Iterator[tuple[int, str | Exception]]:
        """Decompile every function, callee first. A function that fails yields its error."""
        program = analysis.program
        for entry in callee_first(analysis):
            function = program.function_at(entry)
            if function is None or function.thunk:
                continue
            try:
                yield entry, self.decompile(analysis, entry)
            except Exception as error:  # One bad function must not stop the rest.
                yield entry, error
            program.commit()


def callee_first(analysis: Analysis) -> list[int]:
    """Function addresses ordered so that a function comes after those it calls.

    Functions that call each other in a ring come in address order.
    """
    program = analysis.program
    calls: dict[int, list[int]] = {function.entry: [] for function in program.functions()}
    rows = program.execute(
        "SELECT DISTINCT blocks.function, xrefs.target FROM xrefs JOIN blocks"
        " ON xrefs.source >= blocks.start AND xrefs.source < blocks.stop"
        " WHERE xrefs.kind IN ('call', 'tailcall') ORDER BY 1, 2"
    )
    for caller, callee in rows:
        if caller in calls and callee in calls and caller != callee:
            calls[caller].append(callee)
    order: list[int] = []
    seen: set[int] = set()
    for root in calls:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(calls[root]))]
        while stack:
            entry, callees = stack[-1]
            for callee in callees:
                if callee not in seen:
                    seen.add(callee)
                    stack.append((callee, iter(calls[callee])))
                    break
            else:
                order.append(entry)
                stack.pop()
    return order
