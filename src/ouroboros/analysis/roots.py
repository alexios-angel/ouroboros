"""Finds where threads, child processes and handlers start.

A function handed to a call that starts something, such as `pthread_create`
or `signal`, is where that something begins to run. Which calls do so, and
which argument carries the function, is the target profile's knowledge.
"""

from __future__ import annotations

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_analyzer
from ouroboros.emulation.vm import STOPPED, VM


def argument_at(analysis: Analysis, site: int, index: int) -> int | None:
    """The value of argument `index` at the call at `site`, when its block alone settles it."""
    registers = analysis.conventions.default.integer_arguments
    row = analysis.program.execute(
        "SELECT start FROM blocks WHERE start <= ? AND ? < stop ORDER BY start DESC LIMIT 1",
        (site, site),
    ).fetchone()
    if row is None or index >= len(registers):
        return None
    vm = VM(analysis)
    vm.budget = 512
    # ponytail: only the block the call is in is run; an argument set in an
    # earlier block, or passed on the stack, is not found.
    if row[0] != site and (vm.run(row[0], {site}) != STOPPED or vm.pc != site):
        return None
    return vm.get_register(registers[index])


@register_analyzer
class Roots:
    name = "roots"
    priority = 55

    def seed(self, analysis: Analysis) -> None:
        analysis.schedule(self.name, 0)

    def run(self, analysis: Analysis, address: int) -> None:
        abi = analysis.abi
        program = analysis.program
        if abi is None:
            return
        program.execute("DELETE FROM roots")
        for function in tuple(program.functions()):
            made = abi.creators.get(function.thunk or function.name)
            if made is None:
                continue
            index, kind = made
            for xref in tuple(program.xrefs_to(function.entry)):
                if xref.kind != "call":
                    continue
                target = argument_at(analysis, xref.source, index)
                if target is not None and program.function_at(target) is not None:
                    program.execute(
                        "INSERT OR REPLACE INTO roots VALUES (?, ?, ?)", (xref.source, target, kind)
                    )
