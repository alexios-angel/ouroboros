"""C's `printf` family: the template is a grammar, and each rule of it writes its part.

`render` gives the text a template makes of its arguments. Every kind of
conversion is a rule, and the method of that name takes the value and writes
it, so there is no second pass over what the grammar found. A template the
grammar does not know (a stray `%`) and a value nobody knows both give nothing,
so a model answers "nobody knows" and never a wrong string. `takes` gives what
each argument a template takes is, which the decompiler asks of a call.
ponytail: `render` writes no floating-point conversion; their values are not among
the whole-number arguments. Read the vector registers when a program needs one.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from typing import Any

from lark import Token, Transformer, Tree
from lark.exceptions import LarkError

from ouroboros.core.grammar import Grammar

GRAMMAR = r"""
    start: (PLAIN | percent | number | real | string | char | pointer)*
    percent: "%%"
    number: "%" layout SIZE? NUMBER
    real: "%" layout SIZE? REAL
    string: "%" layout SIZE? STRING
    char: "%" layout SIZE? CHAR
    pointer: "%" layout "p"

    // Flags, a width and a precision, kept as written. A zero before the width is a
    // flag, so a width starts with another digit. A `*` is the next argument.
    layout: (FLAG | ZERO)* (NONZERO DIGIT* | star)? (DOT (DIGIT* | star))?
    star: "*"

    FLAG: "-" | "+" | " " | "#"
    ZERO: "0"
    NONZERO: "1".."9"
    DOT: "."
    SIZE: "I64" | "I32" | "ll" | "hh" | "h" | "l" | "w" | "z" | "t" | "j"
    NUMBER: "d" | "i" | "u" | "x" | "X" | "o"
    REAL: "f" | "F" | "e" | "E" | "g" | "G" | "a" | "A"
    STRING: "s" | "S"
    CHAR: "c" | "C"
    // Everything up to the next conversion; lark has no built-in for "any character but".
    PLAIN: /[^%]+/
    %import common.DIGIT
"""

_parse: Callable[[str], Tree[Token]] = lru_cache(maxsize=512)(Grammar(GRAMMAR).parse)

# A template glibc's checked printf (`__printf_chk`, which `_FORTIFY_SOURCE` puts in
# printf's place) passes as printf does. It checks two things printf does not: a `%n`,
# and conversions that take their argument by its number (`%1$d`), so neither is here.
# A conversion ends in any letter after its flags, width, precision and size; glibc's
# `'` and `I` are flags.
UNCHECKED = r"""
    start: (PLAIN | "%%" | conversion)*
    conversion: "%" MODIFIER* LETTER
    MODIFIER: /[-+ #'I0-9.*hlLqjzt]/
    LETTER: /[^-+ #'I0-9.*hlLqjzt%$n]/
    PLAIN: /[^%]+/
"""

_unchecked = Grammar(UNCHECKED)


def unchecked(template: str) -> bool:
    """Whether glibc's checked printf does with `template` what printf does."""
    try:
        _unchecked.parse(template)
    except LarkError:
        return False
    return True


def number_bits(size: str, word: int, windows: bool) -> int:
    """How many bits a whole number of this size is read at, on a machine whose word
    is `word` bytes: an `int` unless the size says a `long`, which Windows keeps at 32
    bits, or a 64-bit type."""
    long = size in ("z", "t", "j") or (size == "l" and not windows)
    return 64 if size in ("ll", "I64") or (long and word == 8) else 32


# What stands for a floating-point number among the widths of a template's arguments: it is
# a `double`, whatever the conversion.
REAL = 0


class _Unknown(Exception):
    """A value the template needs is one nobody knows."""


class _Writer(Transformer[Token, str]):
    """Writes each conversion as the grammar reaches it, left to right, taking its values."""

    def __init__(
        self,
        argument: Callable[[], int | None],
        text: Callable[[int, int], bytes | None],
        word: int,
        windows: bool,
        wide: bool,
    ) -> None:
        super().__init__()
        self.argument, self.text = argument, text
        self.word, self.windows, self.wide = word, windows, wide

    def take(self, bits: int = 32) -> int:
        """The next argument; a 64-bit one is two of them on a 32-bit machine."""
        parts = [self.argument() for _ in range(2 if bits > 8 * self.word else 1)]
        if None in parts:
            raise _Unknown
        return sum((part or 0) << 32 * place for place, part in enumerate(parts)) & (1 << bits) - 1

    def other(self, size: str, kind: str) -> bool:
        """Whether text is of the other width than the function's own: `S`, `C`, `l`, `w`, `h`."""
        return size in ("l", "w") or (self.wide and size != "h") != kind.isupper()

    def star(self, _: list[Token]) -> str:
        return str(self.take())

    def layout(self, parts: list[str]) -> str:
        return "%" + "".join(parts)

    def percent(self, _: list[Token]) -> str:
        return "%"

    def number(self, parts: list[str]) -> str:
        layout, *size, kind = parts
        bits = number_bits("".join(size), self.word, self.windows)
        value = self.take(bits)
        if kind in "di" and value >> (bits - 1):
            value -= 1 << bits
        return (layout + ("d" if kind in "diu" else kind)) % value

    def real(self, _: list[str]) -> str:
        raise _Unknown

    def string(self, parts: list[str]) -> str:
        layout, *size, kind = parts
        other = self.other("".join(size), kind)
        data = self.text(self.take(8 * self.word), 2 if other else 1)
        if data is None:
            raise _Unknown
        return (layout + "s") % data.decode("utf-16-le" if other else "cp1252", "replace")

    def char(self, parts: list[str]) -> str:
        layout, *size, kind = parts
        mask = 0xFFFF if self.other("".join(size), kind) else 0xFF
        return (layout + "s") % chr(self.take() & mask)

    def pointer(self, _: list[str]) -> str:
        value = self.take(8 * self.word)
        return f"{value:0{2 * self.word}X}" if self.windows else hex(value)

    def start(self, parts: list[str]) -> str:
        return "".join(parts)


class _Widths(Transformer[Token, list[int]]):
    """How wide each argument a template takes is read, in the order they are taken."""

    def __init__(self, word: int, windows: bool) -> None:
        super().__init__()
        self.word, self.windows = word, windows

    def taken(self, bits: int) -> list[int]:
        """A number wider than a word is two arguments, as `take` takes it."""
        word = 8 * self.word
        return [bits] if bits <= word else [word, word]

    def layout(self, parts: list[Any]) -> list[int]:
        return [bits for part in parts if isinstance(part, list) for bits in part]

    start = layout

    def star(self, _: list[Token]) -> list[int]:
        return [32]

    def number(self, parts: list[Any]) -> list[int]:
        layout, *size, _ = parts
        return layout + self.taken(number_bits("".join(size), self.word, self.windows))

    def real(self, parts: list[Any]) -> list[int]:
        # An `l` changes nothing, and no other size is one of these conversions'. That of a
        # `long double`, which is passed in memory, is not in the grammar.
        layout, *size, _ = parts
        if size not in ([], ["l"]):
            raise _Unknown
        return [*layout, REAL]

    def char(self, parts: list[Any]) -> list[int]:
        return parts[0] + [32]

    def string(self, parts: list[Any]) -> list[int]:
        return parts[0] + [8 * self.word]

    pointer = string


def takes(template: str, *, word: int, windows: bool) -> list[int] | None:
    """How many bits each argument `template` takes is read at, in order, with `REAL` for
    a floating-point number; nothing for a template the grammar does not know."""
    try:
        return _Widths(word, windows).transform(_parse(template))
    except LarkError:
        return None


def widths(template: str, *, word: int, windows: bool) -> list[int] | None:
    """What `takes` gives of a template that takes whole numbers only, and nothing for
    any other."""
    read = takes(template, word=word, windows=windows)
    return None if read is None or REAL in read else read


def render(
    template: str,
    argument: Callable[[], int | None],
    text: Callable[[int, int], bytes | None],
    *,
    word: int,
    windows: bool,
    wide: bool,
) -> str | None:
    """What `template` makes of its arguments, or nothing when that cannot be known.

    `argument` gives the next argument each time it is asked; `text` gives the
    bytes of the string at an address, in units of one or two bytes. `wide` says
    the function is a wide one, whose `%s` is wide text.
    """
    try:
        return _Writer(argument, text, word, windows, wide).transform(_parse(template))
    except (LarkError, _Unknown):
        return None
