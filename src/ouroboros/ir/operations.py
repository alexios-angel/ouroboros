"""A class for each operation there is, made from the table in `crates/ouro-ir`.

`operations.pyi` beside this file says what comes of it, for people and type checkers.
"""

from __future__ import annotations

from itertools import starmap
from operator import attrgetter
from typing import Any, NamedTuple

from ouroboros import _ouro
from ouroboros.ir.handles import CLASS_OF, Operation

__all__: list[str] = []


class _Entry(NamedTuple):
    """What the table says of one operation, as `_ouro.pyi` explains it."""

    name: str
    variant: str
    operands: list[str]
    results: list[str]
    carried: list[tuple[str, str, bool]]
    width: str
    about: str


def class_name(name: str, variant: str) -> str:
    """What the class of an operation is called.

    `pcode.int_xor` is `Xor` and `pcode.load` is `Load`. Those of the other dialects have
    the dialect before their name: `CfSwitch`.
    """
    dialect = name.partition(".")[0]
    if dialect != "pcode":
        return dialect.title() + variant
    return variant if variant == "IntToFloat" else variant.removeprefix("Int")


def _operand(index: int, name: str) -> property:
    if name.startswith("*"):
        return property(lambda self: self.operands[index:])
    return property(lambda self: self.operands[index])


def _carried(name: str, holds: str) -> property:
    missing = False if holds == "flag" else None
    return property(lambda self: self.properties.get(name, missing))


def _make(entry: _Entry) -> type[Operation]:
    # The other names are of MLIR's own, and are found in `properties` alone.
    carried = [one for one in entry.carried if one[0].islower()]
    read = [one.removeprefix("*") for one in entry.operands]
    held: dict[str, Any] = {
        "__slots__": (),
        "__module__": __name__,
        "__doc__": entry.about.strip().replace("\n ", "\n"),
        "__match_args__": (*read, *(one[0] for one in carried)),
        "NAME": entry.name,
        "OPERANDS": tuple(entry.operands),
        "RESULTS": tuple(entry.results),
        "OPTIONAL": frozenset(one for one, _holds, optional in carried if optional),
        "WIDTH": entry.width,
    }
    held |= {one: _operand(at, entry.operands[at]) for at, one in enumerate(read)}
    held |= {one: _carried(one, holds) for one, holds, _optional in carried}
    return type(class_name(entry.name, entry.variant), (Operation,), held)


for _class in map(_make, starmap(_Entry, _ouro.CLASSES)):
    CLASS_OF[_class.NAME] = _class
    globals()[_class.__name__] = _class
__all__ += sorted(map(attrgetter("__name__"), CLASS_OF.values()))
