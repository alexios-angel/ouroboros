"""Decides, for a structured function, which values are written where they are read.

A value read once is written in place, as are leaves (constants, inputs,
variables of the frame, named things) and operations that only say how a
truth is read. A value read more than once, a call, or a load whose reading
cannot be moved past a store or a call, gets a variable of its own. Values a
loop carries and values a branch hands back are variables too; the `merge`
pass has already said which of them are the same.

The printer asks this, and so does the raising to the `clike` dialect, as
rev.ng's `SwitchToStatements` decides it before its C dialect is made: one
set of rules, so that both say the same.

Which variables are signed is decided here too, from how they are compared,
divided and widened, and from the cases of a `switch` on one: a variable read
as signed and never as unsigned is. So is which hold floating-point numbers:
those worked out or read by an operation on such numbers, and every variable
one of them is copied to or from.
"""

from __future__ import annotations

from collections.abc import Container, Iterable, Iterator, Sequence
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
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.graph.cfg_to_scf import successor_edges
from ouroboros.passes.pcode.reals import MAKES_REAL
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
    {"INT_SLESS", "INT_SLESSEQUAL", "INT_SDIV", "INT_SREM", "INT_SRIGHT", "INT_SEXT", "INT2FLOAT"}
)
UNSIGNED_READS = frozenset({"INT_LESS", "INT_LESSEQUAL", "INT_DIV", "INT_REM", "INT_RIGHT"})
# Operations that read their inputs as floating-point numbers.
REAL_READS = frozenset(
    {name for name in OPCODES.values() if name.startswith("FLOAT")}
    | {"TRUNC", "CEIL", "FLOOR", "ROUND"}
)
CASTS = frozenset({"INT_ZEXT", "INT_SEXT", "SUBPIECE", "COPY"})
# How many bytes long an object is that is one number and not bytes kept together.
SCALARS = (1, 2, 4, 8)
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


def numbered(op: cf.SwitchOp | scf.IndexSwitchOp) -> tuple[SSAValue, bool | None, list[int]]:
    """What a `switch` goes by, whether it is a signed number, and the number of each case read
    the same way. What was meant is the reading that has the cases closer together, or nearer
    to zero; None says that both readings are the same."""
    flag = op.operands[0]
    if isinstance(flag.owner, IndexCastUIOp):
        flag = flag.owner.operands[0]
    held = op.case_values if isinstance(op, cf.SwitchOp) else op.cases
    signed = [int(number) for number in held.get_values()] if held is not None else []
    plain = [number % (1 << bits_of(flag)) for number in signed]
    if signed == plain:
        return flag, None, plain
    keeps = max(signed) < 0 or max(signed) - min(signed) < max(plain) - min(plain)
    return flag, keeps, signed if keeps else plain


def read_as(op: Operation) -> tuple[Sequence[SSAValue], bool | None]:
    """The values that `op` reads as signed numbers, or as unsigned ones where this says False."""
    if isinstance(op, cf.SwitchOp | scf.IndexSwitchOp):
        flag, keeps, _ = numbered(op)
        return (flag,), keeps
    name = OPCODES[opcode_of(op) or 0] if _COMPUTES(type(op)) else ""
    if name not in SIGNED_READS and name not in UNSIGNED_READS:
        return (), None
    inputs = cast(Compute, op).inputs
    return inputs[:1] if name in ("INT_SRIGHT", "INT_RIGHT") else inputs, name in SIGNED_READS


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


def reals_of(op: Operation, parameters: Container[tuple[str, int]]) -> list[SSAValue]:
    """The values an operation shows to be floating-point numbers: what it reads or works
    out as one. A constant is whatever reads it, so it is never among them."""
    found: list[SSAValue] = []
    if _COMPUTES(type(op)):
        name = OPCODES[opcode_of(op) or 0]
        found += cast(Compute, op).inputs if name in REAL_READS else ()
        found += op.results if name in MAKES_REAL else ()
    elif isinstance(op, InputOp):
        found += [op.result] if op.varnode.key[:2] in parameters else []
    elif isinstance(op, CallOp | CallIndOp | high.CallOp):
        found += [op.arguments[index.data] for index in op.reals or ()]
        found += op.results if op.returns_real is not None else ()
    elif isinstance(op, ReturnOp) and op.returns_real is not None:
        found += op.values
    elif isinstance(op, LoadOp | StoreOp):
        value = op.result if isinstance(op, LoadOp) else op.value
        found += [value] if real_field(op.address, bits_of(value)) else []
    return [value for value in found if constant(value) is None]


def real_field(address: SSAValue, bits: int) -> bool | None:
    """Whether the structure's field at `address`, read or written whole, is declared a
    floating-point number; None for what is no such field."""
    owner = address.owner
    if isinstance(owner, high.MemberOp) and 8 * owner.size.data == bits:
        return owner.real is not None
    return None


def real_places(context: FunctionContext) -> set[tuple[str, int]]:
    """Where the function's floating-point parameters come in."""
    keys = context.notes.get("parameters", [])
    reals = context.notes.get("signature", {}).get("reals", ())
    return {keys[index][:2] for index in reals}


def handed_on(op: Operation) -> list[tuple[SSAValue, SSAValue]]:
    """What takes what from where control goes on from `op`: a branch's results from its
    arms, a loop's variables from what goes in and from each turn, a block's arguments."""
    pairs: list[tuple[SSAValue, SSAValue]] = []
    if isinstance(op, cf.BranchOp | cf.ConditionalBranchOp | cf.SwitchOp):
        assert op.parent is not None
        for edge in successor_edges(op.parent):
            pairs += zip(edge.successor.args, edge.operands, strict=True)
    elif isinstance(op, scf.IfOp | scf.IndexSwitchOp):
        lasts = [region.block.last_op for region in op.regions if region.blocks]
        for last in (last for last in lasts if isinstance(last, scf.YieldOp)):
            pairs += zip(op.results, last.operands, strict=True)
    elif isinstance(op, scf.WhileOp):
        before, after = op.before_region.block, op.after_region.block
        handed = cast(scf.ConditionOp, before.last_op).args
        pairs += zip(before.args, op.arguments, strict=True)
        pairs += zip(after.args, handed, strict=True)
        pairs += zip(op.results, handed, strict=True)
        pairs += zip(before.args, cast(scf.YieldOp, after.last_op).operands, strict=True)
    return pairs


def is_held(value: SSAValue) -> bool:
    """Whether a value is what some variable holds. A number is not, and what nothing sets
    is not either: many variables that have nothing to do with each other are handed it."""
    return constant(value) is None and not isinstance(value.owner, UndefOp | ub.PoisonOp)


class Joined:
    """Sets of variables that hold the same kind of number."""

    def __init__(self) -> None:
        self.parent: dict[object, object] = {}

    def find(self, key: object) -> object:
        self.parent.setdefault(key, key)
        while self.parent[key] != key:
            self.parent[key] = self.parent[self.parent[key]]
            key = self.parent[key]
        return key

    def join(self, a: object, b: object) -> None:
        self.parent[self.find(a)] = self.find(b)

    def spread(self, keys: Iterable[object]) -> set[object]:
        """`keys` and all that is in one set with any of them."""
        roots = {self.find(key) for key in keys}
        return {key for key in self.parent if self.find(key) in roots}


class Statements:
    """What is written in place (`inline`) and which variables are signed, for one function."""

    def __init__(self) -> None:
        self.inline: set[SSAValue] = set()
        # Variables and parameters read as signed numbers and never as unsigned ones.
        self.signed_keys: set[object] = set()
        # Variables, parameters and places in memory that hold floating-point numbers.
        self.real_keys: set[object] = set()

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
            read, keeps = read_as(op)
            if keeps is not None:
                (signed if keeps else unsigned).update(map(self.sign_key, read))
        webs = self.webs(ops)
        self.signed_keys = webs.spread(signed) - webs.spread(unsigned)

    def webs(self, ops: Sequence[Operation]) -> Joined:
        """Which values are one variable without having one key. Here there are none, as
        `merge` gives those one name."""
        return Joined()

    def is_signed(self, value: SSAValue) -> bool:
        """Whether a value is printed as a variable of a signed type."""
        named = value not in self.inline or isinstance(value.owner, InputOp)
        return named and self.sign_key(value) in self.signed_keys

    def place_key(self, address: SSAValue, bits: int) -> object | None:
        """What stands for a variable of the frame or a global that is read or written whole."""
        owner = address.owner
        if isinstance(owner, high.VarOp) and 8 * owner.size.data == bits:
            return ("frame", owner.offset.data)
        if isinstance(owner, high.SymbolOp) and owner.text is None:
            return ("global", owner.address.data, bits)
        return None

    def hold_the_same(self, op: Operation) -> Iterator[tuple[object, object]]:
        """The pairs of variables that `op` makes hold the same number: one takes it from the
        other, or is a place in memory it is read from or written to."""
        for target, source in handed_on(op):
            if is_held(source):
                yield self.sign_key(target), self.sign_key(source)
        if isinstance(op, LoadOp | StoreOp):
            value = op.result if isinstance(op, LoadOp) else op.value
            key = self.place_key(op.address, bits_of(value))
            if key is not None and constant(value) is None:
                yield key, self.sign_key(value)

    def find_reals(self, ops: Sequence[Operation], parameters: Container[tuple[str, int]]) -> None:
        """Decide which variables hold floating-point numbers. `parameters` are the places
        such parameters come in."""
        group = Joined()
        real: set[object] = set()
        for op in ops:
            real.update(self.sign_key(value) for value in reals_of(op, parameters))
            for one, other in self.hold_the_same(op):
                group.join(one, other)
        self.real_keys = group.spread(real)
        self.signed_keys -= self.real_keys

    def is_real(self, value: SSAValue) -> bool:
        """Whether what is written for a value is a floating-point number: the variable it
        lives in, or what works it out where that is written in place."""
        if value in self.inline and isinstance(value.owner, Operation):
            return self.gives_real(value.owner)
        return self.sign_key(value) in self.real_keys

    def gives_real(self, op: Operation) -> bool:
        """Whether what `op` is written as is a floating-point number."""
        if isinstance(op, Compute):
            name = OPCODES[opcode_of(op) or 0]
            return self.is_real(op.inputs[0]) if name == "COPY" else name in MAKES_REAL
        if isinstance(op, CallOp | CallIndOp | high.CallOp):
            return op.returns_real is not None
        if isinstance(op, InputOp | LoadOp):
            field = real_field(op.address, bits_of(op.result)) if isinstance(op, LoadOp) else None
            return self.sign_key(op.result) in self.real_keys if field is None else field
        return False

    def stores_real(self, op: StoreOp) -> bool:
        """Whether what is written to memory is a floating-point number."""
        field = real_field(op.address, bits_of(op.value))
        if field is not None:
            return field
        key = self.place_key(op.address, bits_of(op.value))
        return key in self.real_keys if key is not None else self.is_real(op.value)

    def is_statement(self, op: Operation) -> bool:
        return _IS_STATEMENT(type(op))

    def cheap(self, value: SSAValue) -> bool:
        """Whether writing a value out again wherever it is read costs nothing."""
        owner = value.owner
        if isinstance(owner, LEAVES) or isinstance(value, BlockArgument):
            return True
        if isinstance(owner, BoolOp | arith.TruncIOp | IndexCastUIOp):
            return self.cheap(owner.operands[0])
        if not isinstance(owner, Compute):
            return False
        name, inner = OPCODES[opcode_of(owner) or 0], owner.inputs[0]
        if name == "INT_ADD":
            # An address inside an object of the frame.
            return isinstance(inner.owner, high.VarOp) and constant(owner.inputs[1]) is not None
        if name in CASTS:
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
