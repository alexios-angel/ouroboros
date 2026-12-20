"""Decides, for a structured function, which values are written where they are read.

A value read once is written in place, as are leaves (constants, inputs,
variables of the frame, named things) and operations that only say how a
truth is read. A value read more than once, a call, or a load whose reading
cannot be moved past a store or a call, gets a variable of its own. Values a
loop carries and values a branch hands back are variables too; the `merge`
pass has already said which of them are the same.

The printer asks this, and so does the raising to the `c` dialect, as
rev.ng's `SwitchToStatements` decides it before its C dialect is made: one
set of rules, so that both say the same.

Which variables are signed is decided here too, from how they are compared,
divided and widened: a variable read as signed and never as unsigned is.
"""

from __future__ import annotations

from collections.abc import Container, Sequence
from typing import cast

from xdsl.dialects import arith, cf, func, scf, ub
from xdsl.dialects.builtin import IntegerType
from xdsl.ir import BlockArgument, Operation, SSAValue

from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    BoolOp,
    BranchIndOp,
    CallIndOp,
    CallOp,
    CallOtherOp,
    Compute,
    ConstOp,
    InputOp,
    LoadOp,
    ReturnOp,
    StoreOp,
    UndefOp,
    constant,
    fits,
    opcode_of,
)
from ouroboros.dialects.upstream import IndexCastUIOp
from ouroboros.sleigh.types import OPCODES

# Per two-input operation: how C spells it, and whether its inputs are read as signed numbers.
OPERATORS: dict[str, tuple[str, bool]] = {
    "INT_ADD": ("+", False), "INT_SUB": ("-", False), "INT_MULT": ("*", False),
    "INT_DIV": ("/", False), "INT_REM": ("%", False), "INT_SDIV": ("/", True),
    "INT_SREM": ("%", True), "INT_AND": ("&", False), "INT_OR": ("|", False),
    "INT_XOR": ("^", False), "INT_LEFT": ("<<", False), "INT_RIGHT": (">>", False),
    "INT_SRIGHT": (">>", True), "INT_EQUAL": ("==", False), "INT_NOTEQUAL": ("!=", False),
    "INT_LESS": ("<", False), "INT_LESSEQUAL": ("<=", False), "INT_SLESS": ("<", True),
    "INT_SLESSEQUAL": ("<=", True), "BOOL_AND": ("&&", False), "BOOL_OR": ("||", False),
    "BOOL_XOR": ("!=", False), "FLOAT_ADD": ("+", False), "FLOAT_SUB": ("-", False),
    "FLOAT_MULT": ("*", False), "FLOAT_DIV": ("/", False), "FLOAT_EQUAL": ("==", False),
    "FLOAT_NOTEQUAL": ("!=", False), "FLOAT_LESS": ("<", False),
    "FLOAT_LESSEQUAL": ("<=", False),
}  # fmt: skip
# The comparison that is true exactly when another is false.
OPPOSITE = {"==": "!=", "!=": "==", "<": ">=", "<=": ">", ">": "<=", ">=": "<"}
# Operations that read their inputs as signed numbers, and their unsigned twins.
SIGNED_READS = frozenset(
    {"INT_SLESS", "INT_SLESSEQUAL", "INT_SDIV", "INT_SREM", "INT_SRIGHT", "INT_SEXT"}
)
UNSIGNED_READS = frozenset({"INT_LESS", "INT_LESSEQUAL", "INT_DIV", "INT_REM", "INT_RIGHT"})
CASTS = frozenset({"INT_ZEXT", "INT_SEXT", "SUBPIECE", "COPY"})
CALLS = (CallOp, CallIndOp, CallOtherOp, high.CallOp)
STATEMENTS = (
    StoreOp, ReturnOp, BranchIndOp, scf.IfOp, scf.WhileOp, scf.IndexSwitchOp, scf.YieldOp,
    scf.ConditionOp, cf.BranchOp, cf.ConditionalBranchOp, cf.SwitchOp, func.ReturnOp,
)  # fmt: skip
# Operations that only say how a truth value is to be read.
TRANSPARENT = (BoolOp, arith.TruncIOp, arith.XOrIOp, IndexCastUIOp)
LEAVES = (
    ConstOp, arith.ConstantOp, ub.PoisonOp, UndefOp, InputOp,
    high.VarOp, high.SymbolOp, high.NamedOp,
)  # fmt: skip
# What is asked of every operation, answered by its class (see `fits`).
_IS_STATEMENT = fits(*STATEMENTS, *CALLS)
_IS_TRANSPARENT = fits(*TRANSPARENT)
_IS_WRITTEN_IN_PLACE = fits(*LEAVES, *TRANSPARENT)
_COMPUTES = fits(Compute)


def bits_of(value: SSAValue) -> int:
    kind = value.type
    return kind.width.data if isinstance(kind, IntegerType) else 64


def fork_sides(cond: SSAValue, forks: Container[str]) -> tuple[str, str] | None:
    """Which process each side of a test on the result of `fork` runs in, `forks` being
    the names of the calls that split a process in two."""
    flipped = False
    value = cond
    while isinstance(value.owner, TRANSPARENT):
        flipped ^= isinstance(value.owner, arith.XOrIOp)
        value = value.owner.operands[0]
    owner = value.owner
    name = OPCODES.get(opcode_of(owner) or 0) if isinstance(owner, Compute) else None
    if not isinstance(owner, Compute) or name not in ("INT_EQUAL", "INT_NOTEQUAL"):
        return None
    tested, other = owner.inputs
    if constant(tested) == 0:
        tested, other = other, tested
    if constant(other) != 0:
        return None
    while isinstance(tested.owner, Compute) and OPCODES[opcode_of(tested.owner) or 0] in (
        "SUBPIECE", "INT_ZEXT", "INT_SEXT",
    ):  # fmt: skip
        tested = tested.owner.inputs[0]
    if not isinstance(tested.owner, high.CallOp) or tested.owner.callee.data not in forks:
        return None
    zero_is_true = (name == "INT_EQUAL") != flipped
    return ("child", "parent") if zero_is_true else ("parent", "child")


class Statements:
    """What is written in place (`inline`) and which variables are signed, for one function."""

    def __init__(self) -> None:
        self.inline: set[SSAValue] = set()
        # Variables and parameters read as signed numbers and never as unsigned ones.
        self.signed_keys: set[object] = set()

    def sign_key(self, value: SSAValue) -> object:
        """What stands for the variable a value lives in, when signs are counted."""
        owner = value.owner
        if isinstance(owner, InputOp):
            return ("input", *owner.varnode.key[:2])
        hint = value.name_hint
        return hint if hint and hint[:1] == "m" and hint[1:].isdigit() else value

    def find_signs(self, ops: Sequence[Operation]) -> None:
        """Decide which variables are signed from how they are compared, divided and widened."""
        signed: set[object] = set()
        unsigned: set[object] = set()
        for op in ops:
            if not _COMPUTES(type(op)):
                continue
            name = OPCODES[opcode_of(op) or 0]
            if name in SIGNED_READS or name in UNSIGNED_READS:
                inputs = cast(Compute, op).inputs
                read = inputs[:1] if name in ("INT_SRIGHT", "INT_RIGHT") else inputs
                into = signed if name in SIGNED_READS else unsigned
                into.update(self.sign_key(value) for value in read)
        self.signed_keys = signed - unsigned

    def is_signed(self, value: SSAValue) -> bool:
        """Whether a value is printed as a variable of a signed type."""
        named = value not in self.inline or isinstance(value.owner, InputOp)
        return named and self.sign_key(value) in self.signed_keys

    def is_statement(self, op: Operation) -> bool:
        return _IS_STATEMENT(type(op))

    def cheap(self, value: SSAValue) -> bool:
        """Whether writing a value out again wherever it is read costs nothing."""
        owner = value.owner
        if isinstance(owner, LEAVES) or isinstance(value, BlockArgument):
            return True
        if isinstance(owner, BoolOp | arith.TruncIOp | IndexCastUIOp):
            return self.cheap(owner.operands[0])
        if isinstance(owner, Compute) and OPCODES[opcode_of(owner) or 0] in CASTS:
            inner = owner.inputs[0]
            return isinstance(inner.owner, LEAVES) or isinstance(inner, BlockArgument) or (
                inner not in self.inline
            )  # fmt: skip
        return False

    def readings(self, value: SSAValue) -> int:
        """How many times a value would be written out if it were written in place."""
        count = 0
        for use in value.uses:
            user = use.operation
            if _IS_TRANSPARENT(type(user)):
                count += self.readings(user.results[0])
            else:
                count += 1
        return count

    def classify(self, ops: Sequence[Operation]) -> None:
        """Choose, last operation first, which values are written where they are read."""
        for op in reversed(ops):
            if not _IS_STATEMENT(type(op)) and op.results and self.in_place(op):
                self.inline.add(op.results[0])

    def in_place(self, op: Operation) -> bool:
        """Whether what `op` works out is written where it is read."""
        value = op.results[0]
        if _IS_WRITTEN_IN_PLACE(type(op)):
            return True
        if value.name_hint and value.name_hint[:1] == "m":
            return False
        if isinstance(op, LoadOp):
            return self.readings(value) == 1 and self.movable(op)
        return self.readings(value) == 1 or self.cheap(value)

    def movable(self, load: LoadOp) -> bool:
        """Whether a load can be read where its value is used: nothing that might
        change memory may lie between."""
        value: SSAValue = load.result
        while True:
            uses = list(value.uses)
            if len(uses) != 1:
                return False
            user = uses[0].operation
            if self.is_statement(user) or user.results[0] not in self.inline:
                break
            value = user.results[0]
        if user.parent is not load.parent:
            return False
        between = load.next_op
        while between is not None and between is not user:
            if isinstance(between, (StoreOp | scf.IfOp | scf.WhileOp | scf.IndexSwitchOp, CALLS)):
                return False
            between = between.next_op
        return True
