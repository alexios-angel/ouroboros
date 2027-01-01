"""The public interface of well-known libraries, as data.

Each JSON file beside this one describes one library: what every exported
function takes and gives back, the named constants its parameters accept, and a
profile of each of its functions as one build compiled it. The files are
written by `tools/abi/harvest.py` from the library's own headers; nobody types
a prototype in by hand. Only `cxx.json` is typed in: what compilers of C++ call
by names that no header in C has, as the ABI of Itanium C++ and g++'s own headers
say it.

A call of a function named here can be printed with its real argument count
and with constants by name, and a function with no name whose code has a
listed fingerprint can be given its name back.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Any

from ouroboros.db.program import ProgramDB

# The headers of what C defines for numbers of any type, by how the names begin.
GENERIC = {"atomic_": "stdatomic.h", "stdc_": "stdbit.h"}
# How the names begin of what needs no declaration, and takes each argument as it is.
BUILT_IN = ("__builtin_", "__sync_", *GENERIC)


@dataclass(frozen=True, slots=True)
class Constants:
    """A group of named constants one kind of parameter accepts."""

    names: dict[int, str]
    # Whether each is a bit and a value is several of them joined with `|`.
    bits: bool = False

    def spell(self, value: int) -> str | None:
        """`value` by name, or None when the group has no name for it."""
        if value in self.names:
            return self.names[value]
        if not self.bits or value <= 0:
            return None
        parts, left = [], value
        for bit, name in sorted(self.names.items()):
            if bit > 0 and bit & (bit - 1) == 0 and left & bit:
                parts.append(name)
                left &= ~bit
        return " | ".join(parts) if parts and not left else None


@dataclass(frozen=True, slots=True)
class Function:
    library: str
    name: str
    returns: str
    # Each parameter's type and name; the name is "" where the header gives none.
    parameters: tuple[tuple[str, str], ...]
    variadic: bool
    # For a parameter position that takes named constants: which ones.
    constants: dict[int, Constants]
    # The headers to include for it, in the order they need, and what the compiler has to be
    # told for them to declare it: `gnu` for what only `_GNU_SOURCE` shows, `checked` for what
    # a header declares only to itself.
    headers: tuple[str, ...] = ()
    needs: str = ""
    # What each parameter is, and the result, as a letter and how many bytes wide: `i` for a
    # signed number, `u` for an unsigned one, `f` for a floating-point one, `p` for a
    # pointer, `s` for a structure. "" where no header said.
    takes: tuple[str, ...] = ()
    gives: str = ""

    @property
    def signature(self) -> dict[str, Any]:
        """The same, as the project file keeps what was found of a program's own function."""
        wide = {str(index): int(kind[1:]) for index, kind in enumerate(self.takes) if kind}
        found: dict[str, Any] = {
            "params": len(self.parameters),
            "returns": self.returns != "void",
            "param_sizes": wide,
        }
        if reals := [index for index, kind in enumerate(self.takes) if kind[:1] == "f"]:
            found["reals"] = reals
        if self.gives:
            found |= {"return_size": int(self.gives[1:]), "return_signed": self.gives[0] == "i"}
            found |= {"returns_real": True} if self.gives[0] == "f" else {}
        return found

    @property
    def declaration(self) -> str:
        """The function as its header declares it."""
        written = [
            # The name of a pointer to a function is inside its type.
            kind.replace("(*)", f"(*{name})", 1)
            if "(*)" in kind
            else f"{kind}{name}"
            if kind.endswith("*")
            else f"{kind} {name}".strip()
            for kind, name in self.parameters
        ]
        if self.variadic:
            written.append("...")
        return f"{self.returns} {self.name}({', '.join(written) or 'void'})"


@dataclass(frozen=True, slots=True)
class Variable:
    """A variable a library has for a program to read, such as `stdin`."""

    name: str
    # Its type, with the brackets of an array after it.
    type: str
    headers: tuple[str, ...]
    needs: str = ""


@dataclass(frozen=True, slots=True)
class Profile:
    """One function's code as one build compiled it (see `analysis/fingerprints.py`)."""

    library: str
    name: str
    shape: str
    size: int
    operations: dict[int, int]
    constants: frozenset[int]
    # The names of the functions it calls.
    calls: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Interfaces:
    functions: dict[str, Function]
    profiles: dict[str, Profile]
    variables: dict[str, Variable]


def _symbols_of(name: str, described: dict[str, Any]) -> list[str]:
    """The other names the linker knows a function by."""
    # A header may send calls of one function to another; only a name that is the function's
    # own with something before it says which was called.
    return [
        symbol
        for symbol in described.get("symbols", ())
        if symbol.endswith(f"_{name}") or symbol.removesuffix("_chk").lstrip("_") == name
    ]


def _functions_of(data: dict[str, Any], kinds: dict[str, str]) -> Iterator[Function]:
    """The functions one library's file describes; `kinds` says what the machine takes each
    type for."""

    def told(kind: str) -> str:
        return "p8" if "*" in kind else kinds.get(kind, "")

    groups = {
        group: Constants({int(value): name for value, name in kept["values"].items()}, kept["bits"])
        for group, kept in data["constants"].items()
    }
    for name, described in data["functions"].items():
        parameters = tuple((kind, called) for kind, called in described["parameters"])
        # A parameter takes a group by its type where the header has a type for it, else by
        # its name.
        taken = [
            data["types"].get(kind) or data["parameters"].get(called) for kind, called in parameters
        ]
        yield Function(
            data["library"],
            name,
            described["returns"],
            parameters,
            described["variadic"],
            {index: groups[group] for index, group in enumerate(taken) if group is not None},
            (described["header"],) if "header" in described else tuple(data["headers"]),
            described.get("needs", ""),
            tuple(told(kind) for kind, _ in parameters),
            told(described["returns"]),
        )


def _variables_of(data: dict[str, Any]) -> Iterable[tuple[str, Variable]]:
    for name, said in data.get("variables", {}).items():
        yield name, Variable(name, said["type"], (said["header"],), said.get("needs", ""))


def _profile_of(library: str, name: str, seen: dict[str, Any]) -> Profile:
    return Profile(
        library,
        name,
        seen["shape"],
        seen["size"],
        {int(op): count for op, count in seen["operations"].items()},
        frozenset(seen["constants"]),
        tuple(seen["calls"]),
    )


def _add[T](into: dict[str, T], more: Iterable[tuple[str, T]]) -> None:
    """Adds what has a name nothing there has."""
    for name, one in more:
        into.setdefault(name, one)


@cache
def interfaces() -> Interfaces:
    """Every library described beside this module, read once."""
    read = [
        json.loads(entry.read_text(encoding="utf-8"))
        for entry in sorted(files(__package__).iterdir(), key=lambda entry: entry.name)
        if entry.name.endswith(".json")
    ]
    kinds = {kind: said for data in read for kind, said in data.get("kinds", {}).items()}
    functions: dict[str, Function] = {}
    others: dict[str, Function] = {}
    profiles: dict[str, Profile] = {}
    variables: dict[str, Variable] = {}
    for data in read:
        library, described = data["library"], data["functions"]
        made = list(_functions_of(data, kinds))
        _add(functions, ((one.name, one) for one in made))
        _add(others, ((s, one) for one in made for s in _symbols_of(one.name, described[one.name])))
        _add(profiles, ((n, _profile_of(library, n, seen)) for n, seen in data["profiles"].items()))
        _add(variables, _variables_of(data))
    return Interfaces(others | functions, profiles, variables)


def library_function(program: ProgramDB, name: str) -> Function | None:
    """The library function a call of `name` goes to. None where that is one of the
    program's own."""
    function = program.function_named(name)
    own = function is not None and not function.thunk
    return None if own else interfaces().functions.get(name)
