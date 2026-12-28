"""What the program knows of the functions a call goes to.

SSA construction hands every call all the argument registers of the calling
convention. `heritage` then cuts each call down to the arguments the callee
takes: from the callee's own recovered signature, from the table of library
functions, or, when neither knows it, from which registers the caller set.
That is compiled, and asks `Calls` for what it has to know of a callee.
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple

import ouroboros.abi.printf as printf
from ouroboros.abi import mangled, prototypes
from ouroboros.abi.libraries import Function, interfaces
from ouroboros.db.program import ProgramDB

LONGEST_FORMAT = 1 << 14
# What the libraries' interfaces call a `long double` and a complex number of them.
WIDE_REALS = ("f12", "f16", "f32")
# The ways the number of arguments a call passes is found. The compiled steps know them
# by these numbers.
#
#   EXACTLY    the callee's own signature, or what is known of a library function, says
#              how many
#   FORMATTED  a library function that takes a format: so many always, and one more for
#              each conversion in the format's text
#   AT_LEAST   a library's header says how many, and that more may follow
#   MANGLED    a C++ name states its parameters, but not whether an object comes first
#   AS_SET     nothing is known: as many as the caller set
EXACTLY, FORMATTED, AT_LEAST, MANGLED, AS_SET = range(5)
# What is known of the registers a callee gives something back in. The compiled steps
# know these by their numbers.
#
#   NOTHING  a library's header says that it gives nothing
#   ONE      a library's header names a type that fits one register
#   PAIR     both registers hold the one result
#   KEPT     the second register still holds what it did before the call
#   UNKNOWN  one register holds the result, unless the caller reads the second
NOTHING, ONE, PAIR, KEPT, UNKNOWN = range(5)


def c_string(program: ProgramDB, address: int) -> str | None:
    """The NUL-terminated text at `address`, if that is what is there. An empty one that can
    be written over is a buffer, whose text the program has yet to write."""
    data = program.read(address, LONGEST_FORMAT)
    end = data.find(b"\0")
    if end < 0 or (end == 0 and (home := program.segment_at(address)) and home.writable):
        return None
    try:
        return data[:end].decode("ascii")
    except UnicodeDecodeError:
        return None


class Called(NamedTuple):
    """What the program knows of where a call goes."""

    # The name the callee is written under. A call of one that has no name stays a call
    # of an address or of a value.
    name: str | None
    # How the number of its arguments is found: one of the ways above, the count that
    # way goes by and, for a function that takes a format, which argument the format is.
    way: int
    count: int
    format: int
    # Which arguments are floating-point numbers, each with how many bytes wide it is, and
    # how wide such a result is: 0 when the result is none.
    reals: tuple[tuple[int, int], ...] = ()
    real_result: int = 0
    # Which registers the callee gives something back in: one of the ways above.
    gives: int = UNKNOWN


def by_header(name: str | None) -> Function | None:
    """The library function `name` as its header declares it. None for one of numbers wider
    than a `double`, which no register of the usual kind is passed or given in."""
    described = interfaces().functions.get(name or "")
    if described is None or any(kind in WIDE_REALS for kind in (*described.takes, described.gives)):
        return None
    return described


def counted_by(
    program: ProgramDB, name: str | None, signature: dict[str, Any] | None
) -> tuple[int, int, int]:
    """How the arguments of a call of `name` are counted: the way, its count, its format."""
    if signature is not None:
        return EXACTLY, int(signature["params"]), 0
    known = prototypes.known(name)
    if known is not None:
        if known.format is None:
            return EXACTLY, known.arguments, 0
        return FORMATTED, known.arguments, known.format
    described = by_header(name)
    if described is not None:
        # A library's header says how many arguments there are; more may
        # follow the fixed ones of a variadic function.
        return (AT_LEAST if described.variadic else EXACTLY), len(described.parameters), 0
    written = mangled.read(program.meta(f"mangled.{name}") or name or "")
    if written is not None and written.parameters is not None:
        # A C++ name states its parameters. It does not say whether an object
        # comes first, so one more is kept when the caller set one more.
        return MANGLED, len(written.parameters), 0
    return AS_SET, 0, 0


def reals_by(
    program: ProgramDB, name: str | None, signature: dict[str, Any] | None
) -> tuple[tuple[tuple[int, int], ...], int]:
    """Which arguments of `name` are floating-point numbers, with the width of each, and
    the width of such a result, where the program or a table says."""
    described = by_header(name) if signature is None else None
    if described is not None:
        signature = described.signature
    if signature is not None:
        sizes = signature.get("param_sizes", {})
        reals = tuple((index, sizes.get(str(index), 8)) for index in signature.get("reals", ()))
        return reals, signature.get("return_size", 8) if signature.get("returns_real") else 0
    written = mangled.read(program.meta(f"mangled.{name}") or name or "")
    stated = written.parameters if written is not None else None
    widths = {"float": 4, "double": 8}
    return tuple((i, widths[text]) for i, text in enumerate(stated or ()) if text in widths), 0


def registers_given(described: Function | None, signature: dict[str, Any]) -> int:
    """Which registers a callee gives something back in, by a library's header or by its
    own signature."""
    if described is None:
        return PAIR if signature.get("pair") else KEPT if signature.get("keeps") else UNKNOWN
    if described.returns == "void":
        return NOTHING
    # ponytail: a structure of any other size, and a header of the older tables, which hold
    # no sizes, count as one register.
    return PAIR if described.gives[1:] == "16" else ONE


class Calls:
    """What `heritage` asks of the program: where each call goes, and a format's text."""

    __slots__ = ("program",)

    def __init__(self, program: ProgramDB) -> None:
        self.program = program

    def at(self, target: int) -> Called:
        """The function at `target`, for a call of a known address."""
        function = self.program.function_at(target)
        if function is None:
            return self._called(None, None)
        signature = json.loads(function.signature) if function.signature else None
        return self._called(function.name, signature)

    def through(self, slot: int) -> Called:
        """What is imported at `slot`, for a call through a pointer loaded from there."""
        return self._called(self.program.import_at(slot), None)

    def nobody(self) -> Called:
        """A callee nothing is known of, for any other computed call."""
        return self._called(None, None)

    def overwrites(self, target: int) -> list[tuple[int, int]] | None:
        """Which registers a call of the function at `target` may leave changed. None where
        that is not known."""
        function = self.program.function_at(target)
        if function is None or not function.signature:
            return None
        runs = json.loads(function.signature).get("overwrites")
        return None if runs is None else [(start, stop) for start, stop in runs]

    def conversions(self, address: int) -> int | None:
        """How many values the format text at `address` asks for. None when no text is there."""
        text = c_string(self.program, address)
        return None if text is None else prototypes.conversions(text)

    def takes(self, name: str, address: int, word: int, windows: bool) -> list[int] | None:
        """How many bits each value is read at that the format text at `address` asks for in a
        call of `name`, with `printf.REAL` for a floating-point number; None when that takes
        no format, or the text does not say. The scanf family has conversions of its own,
        each a pointer."""
        known = prototypes.known(name)
        text = c_string(self.program, address)
        # A star says here that what is read goes nowhere, and not that a number is passed.
        if known is None or text is None or (known.scans and "*" in text):
            return None
        read = printf.takes(text, word=word, windows=windows)
        return [8 * word] * len(read) if read and known.scans else read

    def _called(self, name: str | None, signature: dict[str, Any] | None) -> Called:
        program = self.program
        # A mangled import is written under the identifier chosen for it.
        written = None if name is None else program.meta(f"cname.{name}", name)
        counted = counted_by(program, name, signature)
        gives = registers_given(by_header(name) if signature is None else None, signature or {})
        return Called(written, *counted, *reals_by(program, name, signature), gives)
