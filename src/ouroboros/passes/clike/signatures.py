"""What the program knows of a function that the syntax tree calls, by its name or address."""

from __future__ import annotations

import json
from typing import Any

from xdsl.dialects.builtin import ArrayAttr
from xdsl.ir import Attribute

from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike


def callee_named(program: ProgramDB, target: int) -> str | int:
    """What a call to `target` is of: the function of the program it reaches past any
    trampolines, by the name its C is written under (a stub's is not what it stands for
    where that is a mangled name), or else the address."""
    function = program.function_at(target)
    if function is None or function.entry != target:
        return target
    final = program.function_at(program.call_target(target))
    return (final or function).name


def stored(program: ProgramDB, name: str | int) -> dict[str, Any] | None:
    """The signature stored for a function of the program that is no trampoline."""
    function = program.function_named(name) if isinstance(name, str) else None
    if function is None or function.thunk is not None or not function.signature:
        return None
    return json.loads(function.signature)


def takes(program: ProgramDB, name: str | int) -> int | None:
    """How many values a function of the program takes, by the signature stored for it."""
    found = stored(program, name)
    return None if found is None else int(found["params"])


def typed(program: ProgramDB, name: str | int) -> clike.FunctionType | None:
    """A function's type by the signature stored for it, where that gives the size of each
    value it takes and of the one it gives back: numbers of those sizes, the whole ones
    unsigned but for a value given back that was found signed."""
    found = stored(program, name)
    if found is None or "return_size" not in found:
        return None
    sizes = found.get("param_sizes", {})
    if set(sizes) != {str(index) for index in range(found["params"])}:
        return None
    # ponytail: sizes alone; a parameter's own C type (signed, a pointer) is not stored.
    reals = found.get("reals", ())
    params: list[Attribute] = [
        (clike.FloatType if index in reals else clike.IntType).of(8 * sizes[str(index)])
        for index in range(found["params"])
    ]
    returned: Attribute = clike.IntType.of(
        8 * found["return_size"], bool(found.get("return_signed"))
    )
    if found.get("returns_real"):
        returned = clike.FloatType.of(8 * found["return_size"])
    return clike.FunctionType(returned, ArrayAttr(params))
