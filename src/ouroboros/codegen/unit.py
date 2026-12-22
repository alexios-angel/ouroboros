"""Puts the functions of a program together as one file of C that a compiler takes.

A function's text says what the function does and takes everything around it for granted.
This writes what has to come before the functions: the headers of the library functions they
call, the operations C has no sign for, the structures, and a declaration of each function
named before it is defined. What is written depends on what the texts mention, and on nothing
else.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

from ouroboros.abi.libraries import Function, interfaces
from ouroboros.codegen.helpers import helpers, is_defined
from ouroboros.codegen.names import RESERVED, defined_name, tokens
from ouroboros.core.languages import Target

# The headers of what C defines for numbers of any type, by how the names begin.
GENERIC = {"atomic_": "stdatomic.h", "stdc_": "stdbit.h"}
# The headers of what the listing calls of C++'s own library, by its name after `std::`.
STANDARD = {
    "min": "algorithm", "max": "algorithm", "clamp": "algorithm", "swap": "utility",
    "gcd": "numeric", "abs": "cstdlib", "strlen": "cstring", "popcount": "bit", "rotl": "bit",
    "rotr": "bit", "countl_zero": "bit", "countr_zero": "bit", "byteswap": "bit",
}  # fmt: skip
# How the names begin of what needs no declaration.
BUILT_IN = ("__builtin_", *GENERIC)

Piece = tuple[str, str]


@dataclass(slots=True)
class Unit:
    """One program's functions, and what is known of what they mention."""

    # Each function's text by its entry, without the structures it declares.
    texts: dict[int, str]
    # The language, C or C++, and its version.
    target: Target
    structures: list[str] = field(default_factory=list)
    # The functions the texts define, by name.
    own: dict[str, int] = field(default_factory=dict)
    # Every name the texts mention, and the functions among them in the order they come, each
    # with how many arguments the calls of it pass.
    mentioned: set[str] = field(default_factory=set)
    called: dict[str, set[int]] = field(default_factory=dict)
    # What they name of C++'s own library.
    standard: set[str] = field(default_factory=set)

    def write(self) -> tuple[list[str], dict[int, str]]:
        """What comes before the functions, part by part, and the functions' texts."""
        self.lift_structures()
        pieces = {entry: tokens(text) for entry, text in self.texts.items()}
        for listed in pieces.values():
            self.mention(listed)
        called = self.called.keys() - self.own.keys()
        parts = [self.headers(), *helpers(called, self.mentioned), *self.structures]
        parts.append("\n".join(self.declarations(pieces)))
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
            if kind != "IDENT" or piece in RESERVED:
                continue
            if at > 1 and pieces[at - 1][1] == pieces[at - 2][1] == ":":
                self.standard.add(piece)
                continue
            self.mentioned.add(piece)
            if at + 1 < len(pieces) and pieces[at + 1][1] == "(":
                self.called.setdefault(piece, set()).add(_arguments(pieces, at + 1))
            elif at and pieces[at - 1][1] == ")":
                # A cast is how the address of a function is written.
                self.called.setdefault(piece, set())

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

    def declarations(self, pieces: dict[int, list[Piece]]) -> Iterator[str]:
        """A declaration of each function that no header shows, of each that nothing is known
        of but how it is called, and of each that is named before it is defined."""
        known = interfaces().functions
        outside = 'extern "C"' if self.target.language == "c++" else "extern"
        for described in self.library():
            if described.needs == "checked":
                yield f"{outside} {described.declaration};"
        for name in sorted(self.called.keys() - self.own.keys() - known.keys()):
            counts = self.called[name]
            if not counts or is_defined(name) or name.startswith(BUILT_IN):
                continue
            # What is passed at some calls only is left open.
            taken = ["uint64_t"] * min(counts) + ["..."] * (len(counts) > 1)
            yield f"{outside} uint64_t {name}({', '.join(taken) or 'void'});"
        early = {
            self.own[piece]
            for entry, listed in pieces.items()
            for kind, piece in listed
            if kind == "IDENT" and self.own.get(piece, -1) > entry
        }
        for entry in sorted(early):
            yield f"{_heading(pieces[entry])};"


def _structures(text: str) -> tuple[list[str], str]:
    """The structures a function's text declares before the function, and the rest of it."""
    found = []
    while text.startswith("struct "):
        block, _, text = text.partition("};\n\n")
        found.append(f"{block}}};\n")
    return found, text


def _arguments(pieces: list[Piece], at: int) -> int:
    """How many arguments are between the bracket at `at` and the one that closes it."""
    depth, commas = 0, 0
    filled = False
    for kind, piece in pieces[at:]:
        depth += (piece in ("(", "{", "[")) - (piece in (")", "}", "]"))
        if not depth:
            break
        commas += piece == "," and depth == 1
        filled |= depth > 1 or (kind != "SPACE" and piece != "(")
    return commas + filled


def _heading(pieces: list[Piece]) -> str:
    """The line that says what a function takes and gives: all before its body."""
    out = []
    for kind, piece in pieces:
        if piece == "{":
            break
        out.append("" if kind == "COMMENT" else piece)
    return "".join(out).strip()
