"""The values a lifted instruction is made of."""

from __future__ import annotations

from typing import NamedTuple

from ouroboros import _ouro

# Spelled as Ghidra prints them, which drops the FLOAT_ prefix from conversions.
OPCODE_NUMBERS: dict[str, int] = dict(_ouro.OPCODES)
OPCODES = {number: name for name, number in OPCODE_NUMBERS.items()}

UNIMPLEMENTED = OPCODE_NUMBERS["UNIMPLEMENTED"]
COPY = OPCODE_NUMBERS["COPY"]
LOAD = OPCODE_NUMBERS["LOAD"]
STORE = OPCODE_NUMBERS["STORE"]
BRANCH = OPCODE_NUMBERS["BRANCH"]
CBRANCH = OPCODE_NUMBERS["CBRANCH"]
BRANCHIND = OPCODE_NUMBERS["BRANCHIND"]
CALL = OPCODE_NUMBERS["CALL"]
CALLIND = OPCODE_NUMBERS["CALLIND"]
CALLOTHER = OPCODE_NUMBERS["CALLOTHER"]
RETURN = OPCODE_NUMBERS["RETURN"]
INT_ZEXT = OPCODE_NUMBERS["INT_ZEXT"]
INT_ADD = OPCODE_NUMBERS["INT_ADD"]

# Inside a constructor template these four opcodes stand for directives.
TPL_BUILD = 60
TPL_LABEL = 65

# The constant space always has index zero; the others come from the language.
CONST_SPACE = 0


class Varnode(NamedTuple):
    """A run of bytes in an address space, or a constant when the space is zero."""

    space: int
    offset: int
    size: int


class RawPcodeOp(NamedTuple):
    """One p-code operation exactly as the instruction's specification wrote it."""

    opcode: int
    output: Varnode | None
    inputs: tuple[Varnode, ...]
