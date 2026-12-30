#!/usr/bin/env -S uv run
"""Write `src/ouroboros/ir/operations.pyi`: the classes of `ouroboros.ir`, for reading.

The classes are made when the module is loaded, from the table of operations in the
compiled module. Run this after that table has changed.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

from ouroboros import _ouro
from ouroboros.ir.operations import class_name

STUB = Path(__file__).resolve().parents[1] / "src/ouroboros/ir/operations.pyi"
# What each kind of property is in Python.
HELD = {
    "number": "int",
    "address": "int",
    "int": "int",
    "text": "str",
    "flag": "bool",
    "place": "Place",
    "places": "tuple[Place, ...]",
    "addresses": "tuple[int, ...]",
    "ints": "tuple[int, ...]",
    "counts": "tuple[int, ...]",
}
HEAD = '''"""The classes of the operations. `tools/ir_stub.py` writes this file."""

from collections.abc import Sequence

from ouroboros._ouro import Place
from ouroboros.ir.handles import Block, Operation, Value

def class_name(name: str, variant: str) -> str: ...

'''


def class_lines(
    name: str,
    variant: str,
    operands: list[str],
    carried: list[tuple[str, str, bool]],
    about: str,
) -> Iterator[str]:
    """The class of one operation, a line at a time."""
    carried = [one for one in carried if one[0].islower()]
    words = about.strip().replace("\n ", "\n    ")
    names = [*(one.removeprefix("*") for one in operands), *(one[0] for one in carried)]
    yield f"class {class_name(name, variant)}(Operation):"
    yield f'    """{words}"""' if "\n" not in words else f'    """{words}\n    """'
    yield f"    __match_args__ = ({''.join(f'{one!r}, ' for one in names)})"
    yield "    def __init__(self,"
    for one in operands:
        kind = "Sequence[Value] = ()" if one.startswith("*") else "Value"
        yield f"        {one.removeprefix('*')}: {kind},"
    after_default = any(one.startswith("*") for one in operands)
    for one, holds, optional in carried:
        kind = HELD[holds].replace("tuple[", "Sequence[").replace(", ...]", "]")
        if holds == "flag":
            kind += " = False"
        elif optional or after_default:
            kind += " | None = None"
        yield f"        {one}: {kind},"
    yield "        *, bits: int | Sequence[int] | None = None, at: int | None = None,"
    yield "        to: Sequence[Block] = ()) -> None: ..."
    for one in operands:
        kind = "tuple[Value, ...]" if one.startswith("*") else "Value"
        yield f"    @property\n    def {one.removeprefix('*')}(self) -> {kind}: ..."
    for one, holds, optional in carried:
        kind = HELD[holds] + (" | None" if optional and holds != "flag" else "")
        yield f"    @property\n    def {one}(self) -> {kind}: ..."


def stub() -> str:
    """The whole file, laid out as `ruff format` has it."""
    names = sorted(class_name(name, variant) for name, variant, *_ in _ouro.CLASSES)
    listed = "".join(f"    {name!r},\n" for name in names)
    classes = (
        "\n".join(class_lines(name, variant, operands, carried, about))
        for name, variant, operands, _results, carried, _width, about in _ouro.CLASSES
    )
    text = f"{HEAD}__all__ = [\n{listed}]\n\n" + "\n\n".join(classes) + "\n"
    command = [sys.executable, "-m", "ruff", "format", "--stdin-filename", STUB.name, "-"]
    return subprocess.run(command, input=text, capture_output=True, text=True, check=True).stdout


def main() -> None:
    """Write the file."""
    argparse.ArgumentParser(description=__doc__).parse_args()
    STUB.write_text(stub(), encoding="utf-8")


if __name__ == "__main__":
    main()
