"""The types of C as clang writes them, and how Linux on x86-64 lays them out in memory.

Clang's syntax tree gives a type as text: `char *(*)[8]`, `struct node *`. This reads that
text, with the names the program gave to types, and says how many bytes a value takes and
where each member of a structure lies, by the rules of the System V ABI.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from lark import Token, Transformer
from lark.exceptions import LarkError

from ouroboros.core.grammar import Grammar

POINTER = 8


@dataclass(frozen=True, slots=True)
class Number:
    """A number `size` bytes wide: a whole one, or with `real` a floating-point one. `truth`
    marks C's `bool`. The number of no bytes is `void`."""

    size: int
    signed: bool = False
    real: bool = False
    truth: bool = False


@dataclass(frozen=True, slots=True)
class Pointer:
    to: Type


@dataclass(frozen=True, slots=True)
class Array:
    of: Type
    # None for an array whose length the type does not say.
    count: int | None


@dataclass(frozen=True, slots=True)
class Record:
    """A structure or a union, by the text clang names it by: `struct node`."""

    name: str


@dataclass(frozen=True, slots=True)
class Function:
    returns: Type
    params: tuple[Type, ...]
    # Whether a call may pass more: `...`, or a declaration that says nothing of what it takes.
    more: bool = False


Type = Number | Pointer | Array | Record | Function

VOID = Number(0)
INT = Number(4, signed=True)
# What clang calls the numbers of C. The x87's `long double` is ten bytes, kept in sixteen.
NUMBERS: dict[str, Type] = {
    "void": VOID,
    "bool": Number(1, truth=True),
    "_Bool": Number(1, truth=True),
    "char": Number(1, signed=True),
    "signed char": Number(1, signed=True),
    "unsigned char": Number(1),
    "short": Number(2, signed=True),
    "unsigned short": Number(2),
    "int": INT,
    "unsigned int": Number(4),
    "long": Number(8, signed=True),
    "unsigned long": Number(8),
    "long long": Number(8, signed=True),
    "unsigned long long": Number(8),
    "__int128": Number(16, signed=True),
    "unsigned __int128": Number(16),
    # What clang calls the types its own functions take and give.
    "__size_t": Number(8),
    "__signed_size_t": Number(8, signed=True),
    "__ptrdiff_t": Number(8, signed=True),
    "float": Number(4, real=True),
    "double": Number(8, real=True),
    "long double": Number(10, real=True),
}


class CTypeError(ValueError):
    """A type this does not read, or one that has no size."""


@dataclass(frozen=True, slots=True)
class Field:
    """A member of a structure: `offset` bytes from its start. A bit-field is the `width`
    bits from bit `start` on of the number of its type that lies there."""

    type: Type
    offset: int
    start: int = 0
    width: int = 0


@dataclass(frozen=True, slots=True)
class Layout:
    size: int
    align: int
    fields: dict[str, Field]


_TYPE = Grammar(
    """
    type: base outer
    base: NAME+ | TAG

    outer: "*" outer                     -> pointer
         | direct
    direct: "(" "*" outer ")" suffix*    -> nested
          | suffix*                      -> plain
    suffix: "[" [INT] "]"                -> array
          | "(" [taken] ")" ATTRIBUTE*   -> function
    taken: type ("," type)* [MORE]

    MORE: "," " "* "..."
    // `struct node`, or an unnamed one by where it is: `union P::(anonymous at x.c:3:36)`.
    TAG.2: ("struct" | "union" | "enum") " " ((NAME | UNNAMED) "::")* (NAME | UNNAMED)
    UNNAMED: "(" ("anonymous" | "unnamed") /[^)]*/ ")"
    QUALIFIER.3: ("const" | "volatile" | "restrict" | "__restrict" | "_Nonnull") /\\b/
    // What is said of a function; one before a type changes the type, as for a vector.
    ATTRIBUTE.3: "__attribute__((" /[^()]*/ "))"

    %import ouro (NAME, INT, BLANK)
    %ignore BLANK
    %ignore QUALIFIER
    """,
    start="type",
)

# A declarator, as what it makes of the type it is written around.
Around = Callable[[Type], Type]


class _Read(Transformer[Token, Any]):
    """Makes a type of the tree of its text. `named` says what a name stands for."""

    def __init__(self, named: Callable[[str], Type]) -> None:
        super().__init__()
        self.named = named

    def base(self, words: list[Token]) -> Type:
        return self.named(" ".join(words))

    def type(self, parts: list[Any]) -> Type:
        return parts[1](parts[0])

    def outer(self, parts: list[Around]) -> Around:
        return parts[0]

    def pointer(self, parts: list[Around]) -> Around:
        return lambda held: parts[0](Pointer(held))

    def plain(self, suffixes: list[Around]) -> Around:
        def around(held: Type) -> Type:
            for suffix in reversed(suffixes):
                held = suffix(held)
            return held

        return around

    def nested(self, parts: list[Around]) -> Around:
        rest = self.plain(parts[1:])
        return lambda held: parts[0](Pointer(rest(held)))

    def array(self, parts: list[Token | None]) -> Around:
        count = None if parts[0] is None else int(parts[0])
        return lambda held: Array(held, count)

    def taken(self, parts: list[Any]) -> tuple[tuple[Type, ...], bool]:
        *params, more = parts
        return tuple(params), more is not None

    def function(self, parts: list[tuple[tuple[Type, ...], bool] | None]) -> Around:
        # `int ()` says nothing of what it takes; `int (void)` says it takes nothing.
        params, more = parts[0] or ((), True)
        params = () if params == (VOID,) else params
        return lambda held: Function(held, params, more)


@dataclass(slots=True)
class Types:
    """The types of one program: the names it gives them, and its structures' members."""

    # What each name stands for, as text; an enumeration's is the number it is kept as.
    names: dict[str, str] = field(default_factory=dict)
    # Each structure's members in their order: name, type and, for a bit-field, its bits.
    records: dict[str, list[tuple[str, str, int | None]]] = field(default_factory=dict)
    _known: dict[str, Type] = field(default_factory=lambda: dict(NUMBERS))
    _layouts: dict[str, Layout] = field(default_factory=dict)

    def read(self, text: str) -> Type:
        """The type clang writes as `text`."""
        known = self._known.get(text)
        if known is None:
            try:
                known = _Read(self.named).transform(_TYPE.parse(text))
            except LarkError as error:
                raise CTypeError(f"the type `{text}` is not read") from error
            self._known[text] = known
        return known

    def named(self, name: str) -> Type:
        """What a name stands for: a number, a name the program gave, or a structure."""
        known = self._known.get(name)
        if known is not None:
            return known
        tag, _, place = name.partition(" ")
        if "(" in place:
            # One with no name of its own goes by where it is, whatever it is inside of.
            name = f"{tag} at {place.rpartition(' at ')[2].removesuffix(')')}"
        if name in self.names:
            return self.read(self.names[name])
        if tag in ("struct", "union"):
            return Record(name)
        raise CTypeError(f"nothing says what the type `{name}` is")

    def size(self, kind: Type) -> int:
        if isinstance(kind, Number):
            return 16 if kind.size == 10 else kind.size
        if isinstance(kind, Pointer):
            return POINTER
        if isinstance(kind, Array):
            return self.size(kind.of) * (kind.count or 0)
        return self.layout(kind).size if isinstance(kind, Record) else 0

    def width(self, kind: Type) -> int:
        """How many bytes of a register a value of a type takes: an x87 number ten."""
        return kind.size if isinstance(kind, Number) else self.size(kind)

    def passed(self, kind: Function) -> Function:
        """A function as machine code calls it here: a structure is passed as the address of
        a copy, and one it gives back is written where its first argument says."""
        returns, params = kind.returns, kind.params
        if isinstance(returns, Record):
            returns, params = VOID, (returns, *params)
        taken = tuple(Pointer(one) if isinstance(one, Record) else one for one in params)
        return Function(returns, taken, kind.more)

    def step(self, kind: Type) -> int:
        """How far apart the elements lie that a pointer to `kind` walks over: a byte where
        that has no size, as for `void` and for a function."""
        return self.size(kind) or 1

    def align(self, kind: Type) -> int:
        if isinstance(kind, Array):
            return self.align(kind.of)
        return self.layout(kind).align if isinstance(kind, Record) else max(1, self.size(kind))

    def layout(self, record: Record) -> Layout:
        """Where the members of a structure or a union lie."""
        if record.name not in self._layouts:
            if record.name not in self.records:
                raise CTypeError(f"where the members of `{record.name}` lie is not known")
            self._layouts[record.name] = self._laid_out(record.name)
        return self._layouts[record.name]

    def _laid_out(self, name: str) -> Layout:
        fields: dict[str, Field] = {}
        # Where the next member may begin and where the longest ends, in bits.
        at, end, align = 0, 0, 1
        for member, text, width in self.records[name]:
            kind = self.read(text)
            unit, needed = 8 * self.size(kind), 8 * self.align(kind)
            at = 0 if name.startswith("union ") else at
            if width is None or not width or at % unit + width > unit:
                at = _up(at, needed)
            if width is None:
                fields[member] = Field(kind, at // 8)
            elif member:
                fields[member] = Field(kind, at // unit * unit // 8, at % unit, width)
            align = max(align, needed // 8 if member else 1)
            at += unit if width is None else width
            end = max(end, at)
        return Layout(_up(end, 8 * align) // 8, align, fields)


def _up(number: int, multiple: int) -> int:
    """The least multiple of `multiple` that is not under `number`."""
    return -(-number // multiple) * multiple
