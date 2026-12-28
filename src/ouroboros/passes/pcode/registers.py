"""Registers by their names, as the passes find them in a function."""

from __future__ import annotations

from xdsl.ir import Region

from ouroboros.abi.profiles import Prototype
from ouroboros.dialects.pcode import InputOp
from ouroboros.sleigh.language import Language

# The name of a space, where in it something is, and how many bytes that is.
Key = tuple[str, int, int]


def register_key(language: Language, name: str) -> Key | None:
    found = language.register(name)
    return None if found is None else (language.spaces[found[0]].name, found[1], found[2])


def integer_registers(language: Language, prototype: Prototype) -> tuple[list[Key], Key | None]:
    """The registers whole numbers and addresses are passed in, in their order, and the
    one such a result comes back in."""
    integers = [
        key
        for name in prototype.integer_arguments
        if (key := register_key(language, name)) is not None
    ]
    result = register_key(language, prototype.integer_result) if prototype.integer_result else None
    return integers, result


def registers_read(region: Region, registers: list[Key]) -> int:
    """How many of `registers`, in their order, there are up to the last one the function
    reads as its caller left it."""
    read = [op.varnode.key for op in region.walk() if isinstance(op, InputOp) and op.result.uses]
    held = (
        index + 1
        for index, (space, start, size) in enumerate(registers)
        for key in read
        if space == key[0] and start <= key[1] and key[1] + key[2] <= start + size
    )
    return max(held, default=0)
