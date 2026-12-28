"""What a decoded instruction shows of its operands: the objects each is made of, as Ghidra
gives them to a script, and their text.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from ouroboros._ouro import Decoded, Operand
from ouroboros.sleigh.language import Language
from ouroboros.sleigh.types import CONST_SPACE, Varnode


@dataclass(slots=True, frozen=True)
class Scalar:
    """A number an operand shows, as Ghidra's `Scalar` holds it: `bits` wide, and read
    signed or not as it was made. `value` is the number read that way."""

    bits: int
    value: int
    signed: bool

    @property
    def unsigned(self) -> int:
        return self.value & ((1 << self.bits) - 1)


def scalar(value: int, size: int) -> Scalar:
    """`value`, `size` bytes wide, as Ghidra makes a `Scalar` of it: it holds the value in 64
    bits, and calls it signed when that reads negative."""
    bits, signed = 8 * size, bool(value >> 63 & 1)
    held = value % (1 << 64) - (signed << 64)
    kept = held & ((1 << bits) - 1)
    if signed and kept >> (bits - 1):
        kept -= 1 << bits
    return Scalar(bits, kept, signed)


def operands_of(decoded: Decoded) -> list[Operand]:
    """The operands of `decoded`, in the order they print."""
    return [piece for piece in decoded.printed() if not isinstance(piece, str)]


def operand_objects(language: Language, decoded: Decoded) -> list[list[Scalar | int | str]]:
    """What each operand of `decoded` shows, in the order the operands print, as
    Ghidra's `Instruction.getOpObjects` gives them: a register by its name, an address,
    a scalar, or text for a register the language has no name for."""
    operands = []
    for operand in operands_of(decoded):
        shown = (_object(language, one) for one in operand.shown if not isinstance(one, str))
        operands.append([thing for thing in shown if thing is not None])
    return operands


def operand_texts(language: Language, decoded: Decoded, address: Callable[[int], str]) -> list[str]:
    """What each operand of `decoded` prints, in the order the operands print, as Ghidra's
    `getDefaultOperandRepresentation` writes it, with each address written by `address`."""
    return [_operand_text(language, operand, address) for operand in operands_of(decoded)]


def _operand_text(language: Language, operand: Operand, address: Callable[[int], str]) -> str:
    return "".join(
        one if isinstance(one, str) else _text(language, one, address) for one in operand.shown
    )


def _text(language: Language, shown: Varnode, address: Callable[[int], str]) -> str:
    thing = _object(language, shown)
    if isinstance(thing, Scalar):
        return f"{thing.value:#x}"
    if isinstance(thing, int):
        return address(thing)
    return thing or ""


def instruction_text(language: Language, decoded: Decoded, address: Callable[[int], str]) -> str:
    """`decoded` as Ghidra's `Instruction.toString` writes it: the mnemonic, then each
    operand as `operand_texts` writes it with the text around it, where a comma and the
    blanks after it are a comma alone."""
    printed = [
        re.sub(r",\s+", ",", piece)
        if isinstance(piece, str)
        else _operand_text(language, piece, address)
        for piece in decoded.printed()
    ]
    return " ".join([decoded.mnemonic(), "".join(printed)] if printed else [decoded.mnemonic()])


def _object(language: Language, shown: Varnode) -> Scalar | int | str | None:
    space = language.spaces[shown.space]
    if space.name == "register":
        name = language.register_name(*shown)
        return name or f"<BAD_register_{shown.offset}:{shown.size}>"
    if shown.space == CONST_SPACE:
        return scalar(shown.offset, shown.size)
    # ponytail: a register mapped into memory is shown as its address; no language `ouro`
    # reads maps one.
    return shown.offset if space.kind == "ram" else None
