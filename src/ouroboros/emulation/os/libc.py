"""The functions of the C library, for every system: memory, strings, numbers read from text,
and what a program's start and end call.

Each is a row of `process.LIBRARY`. A system that answers one in a way of its own has it in
its folder and in its own table, which is asked first.
ponytail: these are the ones programs were seen to call. A function that is not here makes
the call unknown, and the report names it; add it as a row.
"""

from __future__ import annotations

import ouroboros.abi.printf as printf
from ouroboros.emulation.memory import READ
from ouroboros.emulation.os.descriptors import ENOTTY, Terminal, number_of
from ouroboros.emulation.os.machine import NAME
from ouroboros.emulation.os.process import LIBRARY, Process, Service, library
from ouroboros.emulation.vm import Value


@library("__cxa_finalize", 1)
@library("__gmon_start__", 0)
@library("__cxa_atexit", 3)
@library("atexit", 1)
def _nothing(_os: Process, _args: list[Value]) -> Value:
    return 0


# ponytail: output is not kept back and no signal comes, so there is nothing to do; a
# program that raises a signal in itself would need its handler kept.
library("fflush", 1)(_nothing)
library("setvbuf", 4)(_nothing)
library("signal", 2)(_nothing)


@library("exit", 1)
@library("_exit", 1)
@library("abort", 0)
def _leave(os: Process, args: list[Value]) -> Value:
    os.engine.stop(f"the program exited with {os.show(args[0]) if args else 'abort'}")
    return 0


@library("puts", 1)
def _puts(os: Process, _args: list[Value]) -> Value:
    return 1


@library("strlen", 1)
def _strlen(os: Process, args: list[Value]) -> Value:
    text = None if args[0] is None else os.engine.text_at(args[0])
    return None if text is None else len(text)


# The C++ operators that make and free memory, by the names Microsoft's and the
# Itanium scheme give them (plain and array forms, 32-bit and 64-bit).
@library("??2@YAPAXI@Z", 1)
@library("??2@YAPEAX_K@Z", 1)
@library("??_U@YAPAXI@Z", 1)
@library("??_U@YAPEAX_K@Z", 1)
@library("_Znwm", 1)
@library("_Znam", 1)
@library("_Znwj", 1)
@library("_Znaj", 1)
@library("malloc", 1)
def _malloc(os: Process, args: list[Value]) -> Value:
    return os.allocate(args[0])


@library("calloc", 2)
def _calloc(os: Process, args: list[Value]) -> Value:
    return os.allocate(None if None in args else (args[0] or 0) * (args[1] or 0))


@library("??3@YAXPAX@Z", 1)
@library("??3@YAXPEAX@Z", 1)
@library("??_V@YAXPAX@Z", 1)
@library("??_V@YAXPEAX@Z", 1)
@library("_ZdlPv", 1)
@library("_ZdaPv", 1)
@library("free", 1)
def _free(os: Process, args: list[Value]) -> Value:
    os.release(args[0])
    return 0


@library("realloc", 2)
def _realloc(os: Process, args: list[Value]) -> Value:
    """A block made bigger or smaller: what it held is kept, as far as the new size goes."""
    block, size = args
    if size is None or (block and block not in os.blocks):
        return None
    if block and not size:
        os.release(block)
        return 0
    grown = os.allocate(size)
    if block:
        os.engine.write(grown, os.engine.read(block, min(os.blocks[block], size)))
        os.release(block)
    return grown


@library("memcpy", 3)
@library("memmove", 3)
def _memcpy(os: Process, args: list[Value]) -> Value:
    target, source, size = args
    if target is None or source is None or size is None or size > 0x10_0000:
        return None
    os.engine.write(target, os.engine.read(source, size))
    return target


def _order(left: bytes, right: bytes) -> int:
    """How C orders two runs of bytes: negative, zero or positive, as a 32-bit number."""
    return ((left > right) - (left < right)) & 0xFFFFFFFF


@library("strcmp", 2)
@library("strncmp", 3)
def _strcmp(os: Process, args: list[Value]) -> Value:
    first, second, *rest = args
    if first is None or second is None or None in rest:
        return None
    limit = rest[0] or 0 if rest else 0x1000
    read = os.engine.memory.read
    left, right = (read(at, limit, READ, short=True).split(b"\0", 1)[0] for at in (first, second))
    return _order(left, right)


@library("strcasecmp", 2)
@library("_stricmp", 2)
@library("_strcmpi", 2)
@library("stricmp", 2)
def _stricmp(os: Process, args: list[Value]) -> Value:
    if None in args:
        return None
    read = os.engine.memory.read
    left, right = (read(at or 0, 0x1000, READ, short=True).split(b"\0", 1)[0] for at in args)
    return _order(left.lower(), right.lower())


@library("wcslen", 1)
@library("lstrlenW", 1)
def _wcslen(os: Process, args: list[Value]) -> Value:
    if args[0] is None:
        return None
    data = os.engine.memory.read(args[0], 0x8000, READ, short=True)
    end = data[: len(data) & ~1].decode("utf-16-le", "surrogatepass").find("\0")
    return None if end < 0 else end


def _text(os: Process, at: Value, unit: int = 1) -> bytes | None:
    """The bytes of a C string, without its end; nothing when the address is unknown.

    `unit` is 2 for a wide string, whose end is a zero of two bytes at an even place.
    """
    if at is None:
        return None
    data = os.engine.memory.read(at, 0x1000 * unit, READ, short=True)
    end = next((i for i in range(0, len(data), unit) if not any(data[i : i + unit])), len(data))
    return data[:end]


def _units(data: bytes, unit: int) -> list[int]:
    """A string's characters as numbers, so a wide string orders by character, not by byte."""
    return [int.from_bytes(data[i : i + unit], "little") for i in range(0, len(data), unit)]


def _compares(unit: int, fold: bool, counted: bool, missing: bool = False) -> Service:
    """A model of one of C's string comparisons: narrow or wide, any case or not, counted or not.

    `missing` is for Windows' `lstrcmp` family, which takes a null string as the least
    there is and does not fault (Wine's dlls/kernelbase/locale.c and its locale tests).
    """

    def model(os: Process, args: list[Value]) -> Value:
        if missing and 0 in args[:2]:
            return ((args[0] != 0) - (args[1] != 0)) & 0xFFFFFFFF
        left, right = (_text(os, at, unit) for at in args[:2])
        if left is None or right is None or (counted and args[2] is None):
            return None
        both = [_units(text, unit)[: args[2] if counted else None] for text in (left, right)]
        if fold:
            # ponytail: only A to Z are folded, as the C locale does.
            both = [[c + 32 if 65 <= c <= 90 else c for c in text] for text in both]
        return ((both[0] > both[1]) - (both[0] < both[1])) & 0xFFFFFFFF

    return model


# Windows' lstrcmp orders by the user's locale; here it is by character, which agrees on
# whether two strings are equal and on the order of plain ASCII text.
for _names, _unit, _fold, _counted in (
    (("lstrcmpA",), 1, False, False),
    (("lstrcmpiA",), 1, True, False),
    (("lstrcmpiW",), 2, True, False),
    (("_strnicmp", "strncasecmp", "_strncmpi"), 1, True, True),
    (("wcscmp", "lstrcmpW"), 2, False, False),
    (("_wcsicmp", "wcsicmp"), 2, True, False),
    (("wcsncmp",), 2, False, True),
    (("_wcsnicmp",), 2, True, True),
):
    for _name in _names:
        _model = _compares(_unit, _fold, _counted, _name.startswith("lstrcmp"))
        library(_name, 3 if _counted else 2)(_model)


def _parses(unit: int, based: bool, bits: int = 32) -> Service:
    """A model of one of C's text-to-number functions: `atoi`'s family, or `strtol`'s."""

    def model(os: Process, args: list[Value]) -> Value:
        data = _text(os, args[0], unit)
        base = (args[2] if based else 10) or 0
        if data is None or base is None or (based and args[1] is None):
            return None
        text = "".join(map(chr, _units(data, unit)))
        at = len(text) - len(text.lstrip(" \t\n\v\f\r"))
        negative = text[at : at + 1] == "-"
        at += text[at : at + 1] in ("-", "+")
        if base in (0, 16) and text[at : at + 2].lower() == "0x":
            at, base = at + 2, 16
        base = base or (8 if text[at : at + 1] == "0" else 10)
        value, start = 0, at
        while (
            at < len(text)
            and text[at].isascii()
            and text[at].isalnum()
            and int(text[at], 36) < base
        ):
            value, at = value * base + int(text[at], 36), at + 1
        if based and args[1]:
            end = (args[0] or 0) + unit * (at if at > start else 0)
            os.engine.write(args[1], end.to_bytes(os.word, "little"))
        # ponytail: a number too large wraps instead of stopping at the largest, as C's does.
        return (-value if negative else value) & ((1 << (bits or 8 * os.word)) - 1)

    return model


for _names, _unit, _based in (
    (("atoi", "atol"), 1, False),
    (("_wtoi", "_wtol"), 2, False),
    (("strtol", "strtoul"), 1, True),
    (("wcstol", "wcstoul"), 2, True),
):
    for _name in _names:
        library(_name, 3 if _based else 1)(_parses(_unit, _based))


def _found(at: Value, index: int) -> Value:
    return 0 if index < 0 else (at or 0) + index


# In C the end of a string counts as a byte of it, so a search for zero finds the end.
@library("strchr", 2)
def _strchr(os: Process, args: list[Value]) -> Value:
    text = _text(os, args[0])
    if text is None or args[1] is None:
        return None
    return _found(args[0], (text + b"\0").find(bytes([args[1] & 0xFF])))


@library("strrchr", 2)
def _strrchr(os: Process, args: list[Value]) -> Value:
    text = _text(os, args[0])
    if text is None or args[1] is None:
        return None
    return _found(args[0], (text + b"\0").rfind(bytes([args[1] & 0xFF])))


def _wide_search(last: bool) -> Service:
    """`wcschr` or `wcsrchr`: a character's first or last place in a wide string."""

    def model(os: Process, args: list[Value]) -> Value:
        text = _text(os, args[0], 2)
        if text is None or args[1] is None:
            return None
        units = [*_units(text, 2), 0]  # the end counts, as for the narrow ones
        wanted = args[1] & 0xFFFF
        places = [index for index, unit in enumerate(units) if unit == wanted]
        return (args[0] or 0) + 2 * places[-1 if last else 0] if places else 0

    return model


library("wcschr", 2)(_wide_search(False))
library("wcsrchr", 2)(_wide_search(True))


@library("strstr", 2)
def _strstr(os: Process, args: list[Value]) -> Value:
    text, wanted = _text(os, args[0]), _text(os, args[1])
    return None if text is None or wanted is None else _found(args[0], text.find(wanted))


def _copies(unit: int, after: bool) -> Service:
    """A model that copies a string to another's start, or (`after`) to its end."""

    def model(os: Process, args: list[Value]) -> Value:
        before = _text(os, args[0], unit) if after else b""
        source = _text(os, args[1], unit)
        if args[0] is None or before is None or source is None:
            return None
        os.engine.write(args[0] + len(before), source + bytes(unit))
        return args[0]

    return model


for _name, _unit, _after in (
    ("strcpy", 1, False), ("lstrcpyA", 1, False), ("strcat", 1, True), ("lstrcatA", 1, True),
    ("wcscpy", 2, False), ("lstrcpyW", 2, False), ("wcscat", 2, True), ("lstrcatW", 2, True),
):  # fmt: skip
    library(_name, 2)(_copies(_unit, _after))


def _counted_copies(unit: int, after: bool) -> Service:
    """`strncpy` and `strncat`, narrow or wide: at most a count of characters.

    The copy fills what is left of the count with zeros and adds no end of its own
    when the source fills it; the append always ends what it wrote.
    """

    def model(os: Process, args: list[Value]) -> Value:
        to, source_at, count = args
        before = _text(os, to, unit) if after else b""
        source = _text(os, source_at, unit)
        if to is None or before is None or source is None or count is None or count > 0x10_0000:
            return None
        piece = source[: count * unit]
        piece += bytes(unit) if after else bytes(count * unit - len(piece))
        os.engine.write(to + len(before), piece)
        return to

    return model


for _name, _unit, _after in (
    ("strncpy", 1, False), ("wcsncpy", 2, False), ("strncat", 1, True), ("wcsncat", 2, True),
):  # fmt: skip
    library(_name, 3)(_counted_copies(_unit, _after))


def _prints(first: int, wide: bool) -> Service:
    """A model of a function that formats into a buffer; its template is argument `first`."""
    unit, code = (2, "utf-16-le") if wide else (1, "cp1252")

    def model(os: Process, args: list[Value]) -> Value:
        template = _text(os, args[first], unit)
        if template is None or None in args:
            return None
        places = iter(range(first + 1, 256))
        text = printf.render(
            template.decode(code, "replace"),
            lambda: os.argument(next(places)),
            lambda at, unit: _text(os, at, unit),
            word=os.word,
            windows=os.system == "windows",
            wide=wide,
        )
        if text is None:
            return None
        if first == 2:
            # ponytail: a result too long for the count is cut and still ended, and the
            # length is what was written; C99 gives the full length and Microsoft's gives -1.
            text = text[: max((args[1] or 0) - 1, 0)]
        os.engine.write(args[0] or 0, text.encode(code, "replace") + bytes(unit))
        return len(text)

    return model


for _name, _first, _wide in (
    ("sprintf", 1, False), ("wsprintfA", 1, False), ("wsprintfW", 1, True),
    ("snprintf", 2, False), ("_snprintf", 2, False), ("_snwprintf", 2, True),
    ("swprintf", 1, True), ("_swprintf", 1, True),
):  # fmt: skip
    library(_name, _first + 1)(_prints(_first, _wide))


# ponytail: Microsoft's multibyte forms are answered as the plain ones, which is right for
# the made-up machine's single-byte code page; a double-byte code page needs its own walk.
for _name, _plain in (
    ("_mbsstr", "strstr"), ("_mbschr", "strchr"), ("_mbsrchr", "strrchr"), ("_mbscmp", "strcmp"),
    ("_mbsicmp", "_stricmp"), ("_mbscpy", "strcpy"), ("_mbscat", "strcat"), ("_mbslen", "strlen"),
):  # fmt: skip
    LIBRARY[_name] = LIBRARY[_plain]


@library("memcmp", 3)
def _memcmp(os: Process, args: list[Value]) -> Value:
    left, right, size = args
    if left is None or right is None or size is None or size > 0x10_0000:
        return None
    return _order(os.engine.read(left, size), os.engine.read(right, size))


@library("memset", 3)
def _memset(os: Process, args: list[Value]) -> Value:
    target, value, size = args
    if target is None or value is None or size is None or size > 0x10_0000:
        return None
    os.engine.write(target, bytes([value & 0xFF]) * size)
    return target


# The byte order of the network is the other way round from that of every processor here.
@library("htons", 1)
@library("ntohs", 1)
def _swap16(_os: Process, args: list[Value]) -> Value:
    if args[0] is None:
        return None
    return int.from_bytes((args[0] & 0xFFFF).to_bytes(2, "big"), "little")


@library("htonl", 1)
@library("ntohl", 1)
def _swap32(_os: Process, args: list[Value]) -> Value:
    if args[0] is None:
        return None
    return int.from_bytes((args[0] & 0xFFFFFFFF).to_bytes(4, "big"), "little")


@library("inet_addr", 1)
def _inet_addr(os: Process, args: list[Value]) -> Value:
    """Dotted text as the four bytes of an address, in the order they go on the wire."""
    text = b"" if args[0] == 0 else _text(os, args[0])
    if text is None:
        return None
    parts = text.split(b".")
    # ponytail: the four-part decimal form only; the shorter and hex forms are "no address".
    if len(parts) != 4 or not all(part.isdigit() and int(part) < 256 for part in parts):
        return 0xFFFFFFFF
    return int.from_bytes(bytes(map(int, parts)), "little")


@library("inet_ntoa", 1)
def _inet_ntoa(os: Process, args: list[Value]) -> Value:
    if args[0] is None:
        return None
    at = os.allocate(16)
    address = (args[0] & 0xFFFFFFFF).to_bytes(4, "little")
    os.engine.write(at, ".".join(map(str, address)).encode() + b"\0")
    return at


@library("gethostname", 2)
def _host_name(os: Process, args: list[Value]) -> Value:
    """The machine's name, cut to the room there is for it, as musl does."""
    at, room = args
    if at is None or room is None:
        return None
    if room:
        os.engine.write(at, NAME.encode()[: room - 1] + b"\0")
    return 0


@library("__errno_location", 0)
@library("__error", 0)
def _errno(os: Process, _args: list[Value]) -> Value:
    return os.errno_at()


@library("isatty", 1)
def _isatty(os: Process, args: list[Value]) -> Value:
    if args[0] is None:
        return None
    if isinstance(os.files.open.get(number_of(os, args[0])), Terminal):
        return 1
    os.engine.write(os.errno_at(), ENOTTY.to_bytes(4, "little"))
    return 0
