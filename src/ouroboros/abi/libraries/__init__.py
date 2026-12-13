"""The public interface of well-known libraries, as data (CLAUDE.md section 22).

Each JSON file beside this one describes one library: what every exported
function takes and gives back, the named constants its parameters accept, and a
profile of each of its functions as one build compiled it. The files are
written by `tools/abi/harvest.py` from the library's own headers; nobody types
a prototype in by hand.

A call of a function named here can be printed with its real argument count
and with constants by name, and a function with no name whose code has a
listed fingerprint can be given its name back.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from importlib.resources import files


@dataclass(frozen=True, slots=True)
class Function:
    library: str
    name: str
    returns: str
    # Each parameter's type and name; the name is "" where the header gives none.
    parameters: tuple[tuple[str, str], ...]
    variadic: bool
    # For a parameter position that takes named constants: value to name.
    constants: dict[int, dict[int, str]]

    @property
    def declaration(self) -> str:
        """The function as its header declares it."""
        written = [
            f"{kind}{name}" if kind.endswith("*") else f"{kind} {name}".strip()
            for kind, name in self.parameters
        ]
        if self.variadic:
            written.append("...")
        return f"{self.returns} {self.name}({', '.join(written) or 'void'})"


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


@cache
def interfaces() -> Interfaces:
    """Every library described beside this module, read once."""
    functions: dict[str, Function] = {}
    profiles: dict[str, Profile] = {}
    for entry in sorted(files(__package__).iterdir(), key=lambda entry: entry.name):
        if not entry.name.endswith(".json"):
            continue
        data = json.loads(entry.read_text(encoding="utf-8"))
        library = data["library"]
        groups = {
            group: {int(value): name for value, name in values.items()}
            for group, values in data["constants"].items()
        }
        for name, described in data["functions"].items():
            parameters = tuple((kind, called) for kind, called in described["parameters"])
            constants = {
                index: groups[data["parameters"][called]]
                for index, (_, called) in enumerate(parameters)
                if called in data["parameters"]
            }
            functions.setdefault(
                name,
                Function(
                    library,
                    name,
                    described["returns"],
                    parameters,
                    described["variadic"],
                    constants,
                ),
            )
        for name, seen in data["profiles"].items():
            profiles.setdefault(
                name,
                Profile(
                    library,
                    name,
                    seen["shape"],
                    seen["size"],
                    {int(op): count for op, count in seen["operations"].items()},
                    frozenset(seen["constants"]),
                    tuple(seen["calls"]),
                ),
            )
    return Interfaces(functions, profiles)
