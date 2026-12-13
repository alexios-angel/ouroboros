"""Finds which languages a program was written in, and gives its functions readable names.

C++ and Rust compilers leave their mark in symbol names. Each name a scheme
reads is evidence of its language, and is replaced by an identifier C can
print (`Square_area` for `_ZNK6Square4areaEv`); the name as the compiler wrote
it is kept, so the full readable form can be shown beside the function.
"""

from __future__ import annotations

from collections import Counter

from ouroboros.abi import mangled
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_analyzer

SOURCE_LANGUAGE = "source language"
# Runtime support a program imports only when it was written in that language.
RUNTIMES = {
    "__gxx_personality_v0": "C++",
    "__cxa_begin_catch": "C++",
    "__cxa_throw": "C++",
    "__CxxFrameHandler3": "C++",
    "__CxxFrameHandler4": "C++",
    "rust_eh_personality": "Rust",
}


def unique(wanted: str, taken: set[str]) -> str:
    """`wanted`, or `wanted_2`, `wanted_3`, ... when it is already someone's name."""
    name, count = wanted, 1
    while name in taken:
        count += 1
        name = f"{wanted}_{count}"
    taken.add(name)
    return name


@register_analyzer
class Languages:
    """Reads mangled names: records the languages found and renames what it can read."""

    name = "languages"
    # After the symbols' functions exist, before any of them is analysed.
    priority = 12

    def seed(self, analysis: Analysis) -> None:
        analysis.schedule(self.name, 0)

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        functions = list(program.functions())
        imports = sorted({name for _, name, _ in program.imports()})
        seen: Counter[str] = Counter()
        taken = {function.name for function in functions} | set(imports)
        for function in functions:
            found = mangled.read(function.name)
            if found is None:
                continue
            seen[mangled.LANGUAGES[found.language]] += 1
            name = unique(mangled.identifier(found), taken)
            program.set_meta(f"mangled.{name}", function.name)
            program.rename_function(function.entry, name)
        for written in imports:
            if written in RUNTIMES:
                seen[RUNTIMES[written]] += 1
            found = mangled.read(written)
            if found is None:
                continue
            seen[mangled.LANGUAGES[found.language]] += 1
            name = unique(mangled.identifier(found), taken)
            program.set_meta(f"mangled.{name}", written)
            program.set_meta(f"cname.{written}", name)
        if not seen:
            return
        program.set_meta("source_language", ", ".join(sorted(seen)))
        for language, count in sorted(seen.items()):
            program.add_finding(
                program.meta("entry") or 0,
                SOURCE_LANGUAGE,
                f"{language}: {count} names and runtime imports say so",
            )
