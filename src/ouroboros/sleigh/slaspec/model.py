"""What a SLEIGH specification defines: symbols, operands and constructors."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from lark import Token, Tree

from ouroboros.sleigh.slaspec.errors import SleighError
from ouroboros.sleigh.slaspec.patterns import Pattern

FIELD_KINDS = ("value", "context", "valuemap", "name", "varlist")
# Symbols an operand can stand for without reading the instruction.
FIXED_KINDS = ("varnode", "start", "end", "next2")
# A context field with something attached keeps "context" in front of its kind.
ATTACHED = ("contextvarlist", "contextvaluemap", "contextname")


def number(token: Any) -> int:
    return int(str(token), 0)


# A pattern expression: ("int", value), ("field", Symbol), ("operand", Operand),
# ("start",), ("end",), ("next2",), or (operator, expression[, expression]).
Expression = tuple[Any, ...]


@dataclass(slots=True, eq=False)
class Symbol:
    """A name every constructor can see."""

    kind: str
    name: str
    ident: int = -1
    # Where it comes in the order everything was created, which numbers the output.
    born: int = 0
    # Where it was defined, as "file:line".
    where: str = ""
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
    # A context field's bits as the source wrote them; `low` and `high` are packed.
    declared: tuple[int, int] = (0, 0)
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
    # Where it comes in the order everything was created, which numbers the output.
    born: int = 0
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
    # (context field, expression) pairs, applied in order. The expression ("commit", place)
    # hands the field as it is then to the code at that place, a symbol or an operand.
    changes: list[tuple[Symbol, Expression]] = field(default_factory=list)
    # The semantic section as parsed; None for `unimpl`.
    body: Any = None
    template: Any = None
    # The pattern as written, until every table it names has been read.
    equation: Any = None


@dataclass(slots=True)
class Specification:
    """Everything a specification defines."""

    big_endian: bool = False
    alignment: int = 1
    # (name, kind, address size, word size), in index order; the first three are built in.
    spaces: list[tuple[str, str, int, int]] = field(default_factory=list)
    default_space: str = ""
    symbols: dict[str, Symbol] = field(default_factory=dict)
    macros: dict[str, Tree[Token]] = field(default_factory=dict)
    # A bit range of a register: name to (register, low bit, bit count).
    bit_ranges: dict[str, tuple[Symbol, int, int]] = field(default_factory=dict)
    source_files: list[str] = field(default_factory=list)
    # Where each constructor whose semantics do nothing is, as "file:line", in order.
    nops: list[str] = field(default_factory=list)
    userops: int = 0
    # The first offset in the unique space that no template uses.
    unique_base: int = 0
    # How many symbols and operands have been created.
    born: int = 0

    def space_index(self, name: str) -> int:
        for index, space in enumerate(self.spaces):
            if space[0] == name:
                return index
        raise SleighError(f"no address space named {name}")

    def tables(self) -> list[Symbol]:
        return [symbol for symbol in self.symbols.values() if symbol.kind == "subtable"]
