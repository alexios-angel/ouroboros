"""Puts the functions of a program together as one file of C that a compiler takes.

A function's text says what the function does and takes everything around it for granted.
This writes what has to come before the functions: the headers of the library functions they
call, the operations C has no sign for, and the structures. What is written depends on what
the texts mention, and on nothing else.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ouroboros.abi.libraries import Function, interfaces
from ouroboros.codegen.helpers import helpers
from ouroboros.codegen.names import defined_name, tokens

# The headers of what C defines for numbers of any type, by how the names begin.
GENERIC = {"atomic_": "stdatomic.h", "stdc_": "stdbit.h"}
# The headers of what the listing calls of C++'s own library, by its name after `std::`.
STANDARD = {
    "min": "algorithm", "max": "algorithm", "clamp": "algorithm", "swap": "utility",
    "gcd": "numeric", "abs": "cstdlib", "strlen": "cstring", "popcount": "bit", "rotl": "bit",
    "rotr": "bit", "countl_zero": "bit", "countr_zero": "bit", "byteswap": "bit",
}  # fmt: skip

Piece = tuple[str, str]


@dataclass(slots=True)
class Unit:
    """One program's functions, and what is known of what they mention."""

    # Each function's text by its entry, without the structures it declares.
    texts: dict[int, str]
    structures: list[str] = field(default_factory=list)
    # The functions the texts define, by name.
    own: dict[str, int] = field(default_factory=dict)
    # Every name the texts mention, and the functions among them in the order they come.
    mentioned: set[str] = field(default_factory=set)
    called: dict[str, None] = field(default_factory=dict)
    # What they name of C++'s own library.
    standard: set[str] = field(default_factory=set)

    def write(self) -> tuple[list[str], dict[int, str]]:
        """What comes before the functions, part by part, and the functions' texts."""
        self.lift_structures()
        for text in self.texts.values():
            self.mention(tokens(text))
        called = self.called.keys() - self.own.keys()
        parts = [self.headers(), *helpers(called, self.mentioned), *self.structures]
        return [f"{part.rstrip()}\n" for part in parts if part], self.texts

    # What the texts mention

    def lift_structures(self) -> None:
        """Take the structures the texts declare out of them, each once."""
        for entry, text in self.texts.items():
            declared, rest = _structures(text)
            self.structures += [whole for whole in declared if whole not in self.structures]
            self.texts[entry] = rest
            if (name := defined_name(rest)) is not None:
                self.own[name] = entry

    def mention(self, pieces: list[Piece]) -> None:
        for at, (kind, piece) in enumerate(pieces):
            if kind != "IDENT":
                continue
            if at > 1 and pieces[at - 1][1] == pieces[at - 2][1] == ":":
                self.standard.add(piece)
                continue
            self.mentioned.add(piece)
            # A cast is how the address of a function is written.
            if (at + 1 < len(pieces) and pieces[at + 1][1] == "(") or (
                at and pieces[at - 1][1] == ")"
            ):
                self.called[piece] = None

    # What else the texts take for granted

    def library(self) -> list[Function]:
        """The library functions the program calls or points at."""
        known = interfaces().functions
        return [known[name] for name in self.called if name in known and name not in self.own]

    def included(self) -> list[str]:
        """The headers that say what the library functions the program uses take and give:
        C's own by name, then each other library's in the order it needs them."""
        named = {"stdint.h", "stdbool.h"}
        named |= {STANDARD[name] for name in self.standard if name in STANDARD}
        named |= {
            header
            for name in self.called
            for start, header in GENERIC.items()
            if name.startswith(start)
        }
        others: dict[str, None] = {}
        for described in self.library():
            if described.library != "libc":
                others |= dict.fromkeys(described.headers)
            elif described.needs != "checked":
                named |= set(described.headers)
        return [*sorted(named - others.keys()), *others]

    def headers(self) -> str:
        lines = [f"#include <{name}>" for name in self.included()]
        if any(one.needs == "gnu" for one in self.library()):
            lines.insert(0, "#define _GNU_SOURCE")
        return "\n".join(lines)


def _structures(text: str) -> tuple[list[str], str]:
    """The structures a function's text declares before the function, and the rest of it."""
    found = []
    while text.startswith("struct "):
        block, _, text = text.partition("};\n\n")
        found.append(f"{block}}};\n")
    return found, text
