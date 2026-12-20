"""The values a lifted instruction is made of."""

from __future__ import annotations

from typing import NamedTuple

# Spelled as Ghidra prints them, which drops the FLOAT_ prefix from conversions.
OPCODES = {
    0: "UNIMPLEMENTED", 1: "COPY", 2: "LOAD", 3: "STORE", 4: "BRANCH", 5: "CBRANCH",
    6: "BRANCHIND", 7: "CALL", 8: "CALLIND", 9: "CALLOTHER", 10: "RETURN", 11: "INT_EQUAL",
    12: "INT_NOTEQUAL", 13: "INT_SLESS", 14: "INT_SLESSEQUAL", 15: "INT_LESS",
    16: "INT_LESSEQUAL", 17: "INT_ZEXT", 18: "INT_SEXT", 19: "INT_ADD", 20: "INT_SUB",
    21: "INT_CARRY", 22: "INT_SCARRY", 23: "INT_SBORROW", 24: "INT_2COMP", 25: "INT_NEGATE",
    26: "INT_XOR", 27: "INT_AND", 28: "INT_OR", 29: "INT_LEFT", 30: "INT_RIGHT",
    31: "INT_SRIGHT", 32: "INT_MULT", 33: "INT_DIV", 34: "INT_SDIV", 35: "INT_REM",
    36: "INT_SREM", 37: "BOOL_NEGATE", 38: "BOOL_XOR", 39: "BOOL_AND", 40: "BOOL_OR",
    41: "FLOAT_EQUAL", 42: "FLOAT_NOTEQUAL", 43: "FLOAT_LESS", 44: "FLOAT_LESSEQUAL",
    46: "FLOAT_NAN", 47: "FLOAT_ADD", 48: "FLOAT_DIV", 49: "FLOAT_MULT", 50: "FLOAT_SUB",
    51: "FLOAT_NEG", 52: "FLOAT_ABS", 53: "FLOAT_SQRT", 54: "INT2FLOAT",
    55: "FLOAT2FLOAT", 56: "TRUNC", 57: "CEIL", 58: "FLOOR",
    59: "ROUND", 60: "MULTIEQUAL", 61: "INDIRECT", 62: "PIECE", 63: "SUBPIECE",
    64: "CAST", 65: "PTRADD", 66: "PTRSUB", 67: "SEGMENTOP", 68: "CPOOLREF", 69: "NEW",
    70: "INSERT", 71: "ZPULL", 72: "POPCOUNT", 73: "LZCOUNT", 74: "SPULL",
}  # fmt: skip
OPCODE_NUMBERS = {name: number for number, name in OPCODES.items()}

UNIMPLEMENTED = 0
COPY = 1
LOAD = 2
STORE = 3
BRANCH = 4
CBRANCH = 5
BRANCHIND = 6
CALL = 7
CALLIND = 8
CALLOTHER = 9
RETURN = 10
INT_ZEXT = 17
INT_ADD = 19

# Inside a constructor template these four opcodes stand for directives.
TPL_BUILD = 60
TPL_DELAY_SLOT = 61
TPL_LABEL = 65
TPL_CROSSBUILD = 66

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
