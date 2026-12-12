"""What a SLEIGH specification defines: symbols, operands and constructors."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ouroboros.sleigh.slaspec.patterns import Pattern

# A pattern expression: ("int", value), ("field", Symbol), ("operand", Operand),
# ("start",), ("end",), ("next2",), or (operator, expression[, expression]).
Expression = tuple[Any, ...]


@dataclass(slots=True, eq=False)
class Symbol:
    """A name every constructor can see."""

    kind: str
    name: str
    ident: int = -1
    # A varnode's place, and the place a context field lives in.
    space: int = 0
    offset: int = 0
    size: int = 0
    # A token or context field: the bits, and the token they are cut from.
    low: int = 0
    high: int = 0
    signed: bool = False
    big: bool = False
    token_size: int = 0
    token: str = ""
    flow: bool = True
    register: Symbol | None = None
    # What `attach` hung on a field: symbols, integers or names, with None for `_`.
    attached: list[Any] = field(default_factory=list)
    # A subtable's constructors, and what every one of them demands.
    constructors: list[Constructor] = field(default_factory=list)
    pattern: Pattern | None = None
    # A user-defined operation's number.
    index: int = 0

    @property
    def on_context(self) -> bool:
        return self.register is not None


@dataclass(slots=True, eq=False)
class Operand:
    """One operand of one constructor."""

    name: str
    ident: int = -1
    index: int = -1
    # The symbol that defines it, or the expression that does.
    symbol: Symbol | None = None
    defined_by: Expression | None = None
    offset: int = 0
    base: int = -1
    min_length: int = 0
    is_code: bool = False
    # Where it sits does not matter when it reads no instruction bytes.
    placed: bool = False


@dataclass(slots=True, eq=False)
class Constructor:
    table: Symbol
    index: int = 0
    source: int = 0
    line: int = 0
    operands: list[Operand] = field(default_factory=list)
    # Text pieces and operands, in print order.
    pieces: list[str | Operand] = field(default_factory=list)
    first_space: int = 0
    pattern: Pattern = field(default_factory=Pattern)
    # (context field, expression) pairs, applied in order.
    changes: list[tuple[Symbol, Expression]] = field(default_factory=list)
    # The semantic section as parsed; None for `unimpl`.
    body: Any = None
    template: Any = None
    # The pattern as written, until every table it names has been read.
    equation: Any = None
