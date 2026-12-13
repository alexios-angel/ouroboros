"""Finds the places where a program asks about its surroundings.

The tables of what counts are the ABI profile's. This analyzer looks for
calls, instructions and strings; fields of system structures are met by the
`system` pass, which knows them by name only once a function is lifted.
"""

from __future__ import annotations

from ouroboros.abi.environment import Indicator
from ouroboros.abi.profiles import Profile
from ouroboros.analysis.flow import function_containing
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_analyzer
from ouroboros.symbolic.call import deciders

ENVIRONMENT = "environment check"
DECIDED = "decided by the environment"


def detail(indicator: Indicator, what: str) -> str:
    return f"{indicator.category}: {what} ({indicator.tells})"


@register_analyzer
class Environment:
    name = "environment"
    priority = 60

    def seed(self, analysis: Analysis) -> None:
        analysis.schedule(self.name, 0)

    def run(self, analysis: Analysis, address: int) -> None:
        abi = analysis.abi
        program = analysis.program
        if not isinstance(abi, Profile):
            return
        calls = abi.environment_calls
        instructions = abi.environment_instructions
        strings = abi.environment_strings

        asking: dict[int, set[str]] = {}

        def note(site: int, indicator: Indicator, what: str) -> None:
            inside = function_containing(analysis, site)
            if inside is not None and what.startswith("calls "):
                asking.setdefault(inside, set()).add(what.removeprefix("calls "))
            # Stored without its function: a function's own findings are
            # replaced each time it is decompiled.
            program.add_finding(site, ENVIRONMENT, detail(indicator, what))

        # A call reaches an import through a thunk or straight through its slot.
        for function in program.functions():
            known = calls.get(function.thunk or "")
            if known is not None:
                for xref in program.xrefs_to(function.entry):
                    if xref.kind in ("call", "tailcall"):
                        note(xref.source, known, f"calls {function.thunk}")
        rows = program.execute(
            "SELECT x.source, m.name FROM xrefs x JOIN imports m ON m.slot = x.target"
            " JOIN instructions i ON i.address = x.source WHERE i.flow LIKE '%c%'"
        ).fetchall()
        for source, name in rows:
            if name in calls:
                note(source, calls[name], f"calls {name}")
        for mnemonic, indicator in instructions.items():
            rows = program.execute(
                "SELECT address FROM instructions WHERE text = ? OR text LIKE ?",
                (mnemonic, mnemonic + " %"),
            ).fetchall()
            for (site,) in rows:
                note(site, indicator, f"runs {mnemonic}")
        # What the program does differently on an answer: the functions whose
        # path rests on what a check gave back.
        for inside, names in sorted(asking.items()):
            decided = deciders(analysis, inside, names)
            if decided:
                text = "the path taken depends on " + ", ".join(decided)
                program.add_finding(inside, DECIDED, text)
        for place, _, value in program.strings():
            lowered = value.lower()
            for marker, indicator in strings.items():
                if marker in lowered:
                    program.add_finding(place, ENVIRONMENT, detail(indicator, f"holds {value!r}"))
                    break
