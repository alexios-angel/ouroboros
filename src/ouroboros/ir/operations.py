"""A class for each operation there is, made from the table in `crates/ouro-ir`.

`operations.pyi` beside this file says what comes of it, for people and type checkers.
"""

from __future__ import annotations

from operator import attrgetter
from typing import Any

from ouroboros import _ouro
from ouroboros.ir.handles import CLASS_OF, Operation

__all__: list[str] = []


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


def _make(
    name: str,
    variant: str,
    operands: list[str],
    results: list[str],
    carried: list[tuple[str, str, bool]],
    width: str,
    about: str,
) -> type[Operation]:
    # The other names are of MLIR's own, and are found in `properties` alone.
    carried = [one for one in carried if one[0].islower()]
    held: dict[str, Any] = {
        "__slots__": (),
        "__module__": __name__,
        "__doc__": about.strip().replace("\n ", "\n"),
        "__match_args__": (*(one.removeprefix("*") for one in operands), *(c[0] for c in carried)),
        "NAME": name,
        "OPERANDS": tuple(operands),
        "RESULTS": tuple(results),
        "OPTIONAL": frozenset(one for one, _holds, optional in carried if optional),
        "WIDTH": width,
    }
    for index, one in enumerate(operands):
        held[one.removeprefix("*")] = _operand(index, one)
    for one, holds, _optional in carried:
        held[one] = _carried(one, holds)
    return type(class_name(name, variant), (Operation,), held)


for _entry in _ouro.CLASSES:
    _class = _make(*_entry)
    CLASS_OF[_class.NAME] = _class
    globals()[_class.__name__] = _class
__all__ += sorted(map(attrgetter("__name__"), CLASS_OF.values()))
