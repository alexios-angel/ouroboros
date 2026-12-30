"""The classes of the operations. `tools/ir_stub.py` writes this file."""

from collections.abc import Sequence

from ouroboros._ouro import Place
from ouroboros.ir.handles import Block, Operation, Value

def class_name(name: str, variant: str) -> str: ...

__all__ = [
    "Add",
    "And",
    "ArithConstant",
    "ArithIndexCast",
    "ArithTruncI",
    "ArithXOrI",
    "Bool",
    "BoolAnd",
    "BoolNot",
    "BoolOr",
    "BoolXor",
    "Branch",
    "BranchInd",
    "CBranch",
    "CPoolRef",
    "Call",
    "CallInd",
    "CallOther",
    "Carry",
    "Cast",
    "Ceil",
    "CfBranch",
    "CfCondBranch",
    "CfSwitch",
    "Const",
    "Copy",
    "Div",
    "Equal",
    "FloatAbs",
    "FloatAdd",
    "FloatDiv",
    "FloatEqual",
    "FloatLess",
    "FloatLessEqual",
    "FloatMult",
    "FloatNan",
    "FloatNeg",
    "FloatNotEqual",
    "FloatSqrt",
    "FloatSub",
    "FloatToFloat",
    "Floor",
    "FuncReturn",
    "HighArrayIndex",
    "HighCall",
    "HighFieldAccess",
    "HighMember",
    "HighNamed",
    "HighPtrCast",
    "HighSymbol",
    "HighVar",
    "Input",
    "Insert",
    "IntToFloat",
    "Left",
    "Less",
    "LessEqual",
    "Load",
    "LzCount",
    "Mult",
    "Negative",
    "New",
    "Not",
    "NotEqual",
    "Or",
    "Piece",
    "PopCount",
    "PtrAdd",
    "PtrSub",
    "Read",
    "Rem",
    "Return",
    "Right",
    "Round",
    "SBorrow",
    "SCarry",
    "SDiv",
    "SExt",
    "SLess",
    "SLessEqual",
    "SPull",
    "SRem",
    "SRight",
    "ScfCondition",
    "ScfIf",
    "ScfIndexSwitch",
    "ScfWhile",
    "ScfYield",
    "SegmentOp",
    "Store",
    "Sub",
    "SubPiece",
    "Trunc",
    "UbPoison",
    "Undef",
    "Write",
    "Xor",
    "ZExt",
    "ZPull",
]

class Copy(Operation):
    """The input itself."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class Equal(Operation):
    """Whether two numbers are the same."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class NotEqual(Operation):
    """Whether two numbers differ."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class SLess(Operation):
    """Whether the first is less, both taken with a sign."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class SLessEqual(Operation):
    """Whether the first is no greater, both taken with a sign."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class Less(Operation):
    """Whether the first is less, neither taken with a sign."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class LessEqual(Operation):
    """Whether the first is no greater, neither taken with a sign."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class ZExt(Operation):
    """Made wider with zeros."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class SExt(Operation):
    """Made wider with copies of the sign."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class Add(Operation):
    """The sum."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class Sub(Operation):
    """The difference."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class Carry(Operation):
    """Whether a sum is too large without a sign."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class SCarry(Operation):
    """Whether a sum is out of range with a sign."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class SBorrow(Operation):
    """Whether a difference is out of range with a sign."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class Negative(Operation):
    """The number with its sign changed."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class Not(Operation):
    """Every bit turned over."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class Xor(Operation):
    """The bits that only one of the two has."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class And(Operation):
    """The bits that both have."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class Or(Operation):
    """The bits that either has."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class Left(Operation):
    """Shifted up."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class Right(Operation):
    """Shifted down, with zeros coming in."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class SRight(Operation):
    """Shifted down, with copies of the sign coming in."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class Mult(Operation):
    """The product."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class Div(Operation):
    """The quotient, neither taken with a sign."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class SDiv(Operation):
    """The quotient, both taken with a sign."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class Rem(Operation):
    """What a division leaves, neither taken with a sign."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class SRem(Operation):
    """What a division leaves, both taken with a sign."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class BoolNot(Operation):
    """The other truth value."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class BoolXor(Operation):
    """Whether one of two flags is set, and not both."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class BoolAnd(Operation):
    """Whether both flags are set."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class BoolOr(Operation):
    """Whether either flag is set."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class FloatEqual(Operation):
    """Whether two floating-point numbers are the same."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class FloatNotEqual(Operation):
    """Whether two floating-point numbers differ."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class FloatLess(Operation):
    """Whether the first floating-point number is less."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class FloatLessEqual(Operation):
    """Whether the first floating-point number is no greater."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class FloatNan(Operation):
    """Whether it is no number."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class FloatAdd(Operation):
    """The floating-point sum."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class FloatDiv(Operation):
    """The floating-point quotient."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class FloatMult(Operation):
    """The floating-point product."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class FloatSub(Operation):
    """The floating-point difference."""

    __match_args__ = (
        "left",
        "right",
    )
    def __init__(
        self,
        left: Value,
        right: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def left(self) -> Value: ...
    @property
    def right(self) -> Value: ...

class FloatNeg(Operation):
    """The floating-point number with its sign changed."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class FloatAbs(Operation):
    """The floating-point number without its sign."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class FloatSqrt(Operation):
    """The square root."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class IntToFloat(Operation):
    """A whole number as a floating-point one."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class FloatToFloat(Operation):
    """A floating-point number of another width."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class Trunc(Operation):
    """A floating-point number as a whole one, cut towards zero."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class Ceil(Operation):
    """Rounded up."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class Floor(Operation):
    """Rounded down."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class Round(Operation):
    """Rounded to the nearest."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class Piece(Operation):
    """Two numbers side by side: the high part first."""

    __match_args__ = (
        "high",
        "low",
    )
    def __init__(
        self,
        high: Value,
        low: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def high(self) -> Value: ...
    @property
    def low(self) -> Value: ...

class SubPiece(Operation):
    """Some bytes of a number, from a given one up."""

    __match_args__ = (
        "input",
        "skipped",
    )
    def __init__(
        self,
        input: Value,
        skipped: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...
    @property
    def skipped(self) -> Value: ...

class Cast(Operation):
    """The same bits as another type."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class PtrAdd(Operation):
    """A pointer some elements further on."""

    __match_args__ = ("inputs",)
    def __init__(
        self,
        inputs: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def inputs(self) -> tuple[Value, ...]: ...

class PtrSub(Operation):
    """A pointer to a field."""

    __match_args__ = ("inputs",)
    def __init__(
        self,
        inputs: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def inputs(self) -> tuple[Value, ...]: ...

class SegmentOp(Operation):
    """An address from a segment and an offset."""

    __match_args__ = ("inputs",)
    def __init__(
        self,
        inputs: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def inputs(self) -> tuple[Value, ...]: ...

class CPoolRef(Operation):
    """Something in the constant pool."""

    __match_args__ = ("inputs",)
    def __init__(
        self,
        inputs: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def inputs(self) -> tuple[Value, ...]: ...

class New(Operation):
    """Memory for a new object."""

    __match_args__ = ("inputs",)
    def __init__(
        self,
        inputs: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def inputs(self) -> tuple[Value, ...]: ...

class Insert(Operation):
    """Some bits put into a number."""

    __match_args__ = ("inputs",)
    def __init__(
        self,
        inputs: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def inputs(self) -> tuple[Value, ...]: ...

class ZPull(Operation):
    """Some bits taken out of a number, made wider with zeros."""

    __match_args__ = ("inputs",)
    def __init__(
        self,
        inputs: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def inputs(self) -> tuple[Value, ...]: ...

class PopCount(Operation):
    """How many bits are set."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class LzCount(Operation):
    """How many zeros there are above the highest bit that is set."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class SPull(Operation):
    """Some bits taken out of a number, made wider with copies of the sign."""

    __match_args__ = ("inputs",)
    def __init__(
        self,
        inputs: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def inputs(self) -> tuple[Value, ...]: ...

class Const(Operation):
    """A number."""

    __match_args__ = ("value",)
    def __init__(
        self,
        value: int,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def value(self) -> int: ...

class Bool(Operation):
    """Whether a flag is set, as the one bit a branch wants."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class Load(Operation):
    """Memory read through a pointer."""

    __match_args__ = ("address",)
    def __init__(
        self,
        address: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def address(self) -> Value: ...

class Store(Operation):
    """Memory written through a pointer."""

    __match_args__ = (
        "address",
        "value",
    )
    def __init__(
        self,
        address: Value,
        value: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def address(self) -> Value: ...
    @property
    def value(self) -> Value: ...

class Read(Operation):
    """What a register or a temporary holds now."""

    __match_args__ = ("varnode",)
    def __init__(
        self,
        varnode: Place,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def varnode(self) -> Place: ...

class Write(Operation):
    """A value put into a register or a temporary."""

    __match_args__ = (
        "value",
        "varnode",
    )
    def __init__(
        self,
        value: Value,
        varnode: Place,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def value(self) -> Value: ...
    @property
    def varnode(self) -> Place: ...

class Input(Operation):
    """What a register or a stack slot held when the function was entered."""

    __match_args__ = ("varnode",)
    def __init__(
        self,
        varnode: Place,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def varnode(self) -> Place: ...

class Undef(Operation):
    """A value nothing is known about, such as a register after a call that overwrote it."""

    __match_args__ = ()
    def __init__(
        self,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...

class Call(Operation):
    """A call of a known address.

    As decoded it reads and makes nothing. In SSA form `inputs` and
    `outputs` name the registers its arguments arrive in and those its
    results come back in. Once it is cut down to the arguments its
    callee takes, `inputs` is gone.
    """

    __match_args__ = (
        "arguments",
        "target",
        "inputs",
        "outputs",
        "reals",
        "returns_real",
    )
    def __init__(
        self,
        arguments: Sequence[Value] = (),
        target: int | None = None,
        inputs: Sequence[Place] | None = None,
        outputs: Sequence[Place] | None = None,
        reals: Sequence[int] | None = None,
        returns_real: bool = False,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def arguments(self) -> tuple[Value, ...]: ...
    @property
    def target(self) -> int: ...
    @property
    def inputs(self) -> tuple[Place, ...] | None: ...
    @property
    def outputs(self) -> tuple[Place, ...] | None: ...
    @property
    def reals(self) -> tuple[int, ...] | None: ...
    @property
    def returns_real(self) -> bool: ...

class CallInd(Operation):
    """A call of an address that was worked out: the first operand."""

    __match_args__ = (
        "callee",
        "arguments",
        "inputs",
        "outputs",
        "reals",
        "returns_real",
    )
    def __init__(
        self,
        callee: Value,
        arguments: Sequence[Value] = (),
        inputs: Sequence[Place] | None = None,
        outputs: Sequence[Place] | None = None,
        reals: Sequence[int] | None = None,
        returns_real: bool = False,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def callee(self) -> Value: ...
    @property
    def arguments(self) -> tuple[Value, ...]: ...
    @property
    def inputs(self) -> tuple[Place, ...] | None: ...
    @property
    def outputs(self) -> tuple[Place, ...] | None: ...
    @property
    def reals(self) -> tuple[int, ...] | None: ...
    @property
    def returns_real(self) -> bool: ...

class CallOther(Operation):
    """Something the processor does that p-code has no operation for."""

    __match_args__ = (
        "inputs",
        "userop",
    )
    def __init__(
        self,
        inputs: Sequence[Value] = (),
        userop: str | None = None,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def inputs(self) -> tuple[Value, ...]: ...
    @property
    def userop(self) -> str: ...

class Branch(Operation):
    """Go to one block, as decoded. It hands nothing on."""

    __match_args__ = ()
    def __init__(
        self,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...

class CBranch(Operation):
    """Go to one of two blocks by a flag, as decoded."""

    __match_args__ = ("cond",)
    def __init__(
        self,
        cond: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def cond(self) -> Value: ...

class BranchInd(Operation):
    """A computed jump. `targets` holds the address each successor stands for."""

    __match_args__ = (
        "target",
        "targets",
    )
    def __init__(
        self,
        target: Value,
        targets: Sequence[int],
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def target(self) -> Value: ...
    @property
    def targets(self) -> tuple[int, ...]: ...

class Return(Operation):
    """Leave the function. In SSA form it reads the values handed back."""

    __match_args__ = (
        "values",
        "returns_real",
    )
    def __init__(
        self,
        values: Sequence[Value] = (),
        returns_real: bool = False,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def values(self) -> tuple[Value, ...]: ...
    @property
    def returns_real(self) -> bool: ...

class HighVar(Operation):
    """The address of an object that lives in the stack frame. `offset`
    is counted from the stack pointer on entry.
    """

    __match_args__ = (
        "offset",
        "size",
    )
    def __init__(
        self,
        offset: int,
        size: int,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def offset(self) -> int: ...
    @property
    def size(self) -> int: ...

class HighSymbol(Operation):
    """The address of something in the program: a global, a function, a
    string. `text` is that of a string. `offset` and `size` are of a
    global object: how far past its start the address is, and how
    long it is.
    """

    __match_args__ = (
        "address",
        "symbol",
        "text",
        "offset",
        "size",
    )
    def __init__(
        self,
        address: int,
        symbol: str,
        text: str | None = None,
        offset: int | None = None,
        size: int | None = None,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def address(self) -> int: ...
    @property
    def symbol(self) -> str: ...
    @property
    def text(self) -> str | None: ...
    @property
    def offset(self) -> int | None: ...
    @property
    def size(self) -> int | None: ...

class HighCall(Operation):
    """A call of a function known by name, with the arguments it really
    takes. `reals` says which of them are floating-point numbers.
    """

    __match_args__ = (
        "arguments",
        "callee",
        "reals",
        "returns_real",
    )
    def __init__(
        self,
        arguments: Sequence[Value] = (),
        callee: str | None = None,
        reals: Sequence[int] | None = None,
        returns_real: bool = False,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def arguments(self) -> tuple[Value, ...]: ...
    @property
    def callee(self) -> str: ...
    @property
    def reals(self) -> tuple[int, ...] | None: ...
    @property
    def returns_real(self) -> bool: ...

class HighPtrCast(Operation):
    """A value used as a pointer to things `pointee` bytes wide."""

    __match_args__ = (
        "input",
        "pointee",
    )
    def __init__(
        self,
        input: Value,
        pointee: int,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...
    @property
    def pointee(self) -> int: ...

class HighFieldAccess(Operation):
    """The address `offset` bytes into what `base` points at."""

    __match_args__ = (
        "base",
        "offset",
    )
    def __init__(
        self,
        base: Value,
        offset: int,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def base(self) -> Value: ...
    @property
    def offset(self) -> int: ...

class HighArrayIndex(Operation):
    """The address of an element of an array of elements `scale` bytes wide."""

    __match_args__ = (
        "base",
        "index",
        "scale",
    )
    def __init__(
        self,
        base: Value,
        index: Value,
        scale: int,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def base(self) -> Value: ...
    @property
    def index(self) -> Value: ...
    @property
    def scale(self) -> int: ...

class HighNamed(Operation):
    """A value the operating system gives a name to, such as the thread's
    block. `text` is how C writes it, and `structure` what it points at.
    """

    __match_args__ = (
        "text",
        "structure",
    )
    def __init__(
        self,
        text: str,
        structure: str,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def text(self) -> str: ...
    @property
    def structure(self) -> str: ...

class HighMember(Operation):
    """The address of a named field of the structure `base` points at.
    `alias` is how C writes the reading of it, when it has a name for
    just that, and `target` the structure the field points at.
    """

    __match_args__ = (
        "base",
        "field",
        "size",
        "alias",
        "target",
        "real",
    )
    def __init__(
        self,
        base: Value,
        field: str,
        size: int,
        alias: str,
        target: str,
        real: bool = False,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def base(self) -> Value: ...
    @property
    def field(self) -> str: ...
    @property
    def size(self) -> int: ...
    @property
    def alias(self) -> str: ...
    @property
    def target(self) -> str: ...
    @property
    def real(self) -> bool: ...

class CfBranch(Operation):
    """Go to one block, handing it its arguments."""

    __match_args__ = ("handed",)
    def __init__(
        self,
        handed: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def handed(self) -> tuple[Value, ...]: ...

class CfCondBranch(Operation):
    """Go to one of two blocks by a condition. `handed` is how many
    values each gets.
    """

    __match_args__ = (
        "cond",
        "handed",
    )
    def __init__(
        self,
        cond: Value,
        handed: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def cond(self) -> Value: ...
    @property
    def handed(self) -> tuple[Value, ...]: ...

class CfSwitch(Operation):
    """Go to one of several blocks by a number, or to a default, the
    first. `cases` are the numbers of the others, read with their
    sign, and `handed` is how many values each block gets, the
    default too. Structuring makes every branch of its own one of
    these.
    """

    __match_args__ = (
        "flag",
        "handed",
        "case_operand_segments",
        "case_values",
    )
    def __init__(
        self,
        flag: Value,
        handed: Sequence[Value] = (),
        case_operand_segments: Sequence[int] | None = None,
        case_values: Sequence[int] | None = None,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def flag(self) -> Value: ...
    @property
    def handed(self) -> tuple[Value, ...]: ...
    @property
    def case_operand_segments(self) -> tuple[int, ...]: ...
    @property
    def case_values(self) -> tuple[int, ...]: ...

class ScfIf(Operation):
    """One of two regions is run, by a condition."""

    __match_args__ = ("cond",)
    def __init__(
        self,
        cond: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def cond(self) -> Value: ...

class ScfWhile(Operation):
    """A loop. Its first region says whether to go round again, and its
    second is run before each further round.
    """

    __match_args__ = ("begin",)
    def __init__(
        self,
        begin: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def begin(self) -> tuple[Value, ...]: ...

class ScfIndexSwitch(Operation):
    """One of several regions is run, by a number. The first is the default."""

    __match_args__ = (
        "arg",
        "cases",
    )
    def __init__(
        self,
        arg: Value,
        cases: Sequence[int],
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def arg(self) -> Value: ...
    @property
    def cases(self) -> tuple[int, ...]: ...

class ScfYield(Operation):
    """The end of a region, giving the values the region makes."""

    __match_args__ = ("values",)
    def __init__(
        self,
        values: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def values(self) -> tuple[Value, ...]: ...

class ScfCondition(Operation):
    """The end of a loop's first region, saying whether it goes round
    again and with what.
    """

    __match_args__ = (
        "cond",
        "values",
    )
    def __init__(
        self,
        cond: Value,
        values: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def cond(self) -> Value: ...
    @property
    def values(self) -> tuple[Value, ...]: ...

class ArithConstant(Operation):
    """A number that structuring made for itself."""

    __match_args__ = ("value",)
    def __init__(
        self,
        value: int,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def value(self) -> int: ...

class ArithTruncI(Operation):
    """The low bits of a number."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class ArithXOrI(Operation):
    """Exclusive or."""

    __match_args__ = (
        "lhs",
        "rhs",
    )
    def __init__(
        self,
        lhs: Value,
        rhs: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def lhs(self) -> Value: ...
    @property
    def rhs(self) -> Value: ...

class ArithIndexCast(Operation):
    """A number as an index, for `scf.index_switch`."""

    __match_args__ = ("input",)
    def __init__(
        self,
        input: Value,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def input(self) -> Value: ...

class UbPoison(Operation):
    """A value of a way that is never taken."""

    __match_args__ = ()
    def __init__(
        self,
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...

class FuncReturn(Operation):
    """The end of a block nothing can reach, after a loop that nothing leaves."""

    __match_args__ = ("values",)
    def __init__(
        self,
        values: Sequence[Value] = (),
        *,
        bits: int | Sequence[int] | None = None,
        at: int | None = None,
        to: Sequence[Block] = (),
    ) -> None: ...
    @property
    def values(self) -> tuple[Value, ...]: ...
