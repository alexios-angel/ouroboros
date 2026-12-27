"""Text as Windows' functions handle it: between encodings, compared, folded and searched."""

from __future__ import annotations

import string
import unicodedata
from collections.abc import Callable

from ouroboros.core.bits import as_signed
from ouroboros.emulation.memory import READ
from ouroboros.emulation.os.process import LIBRARY, Process, library
from ouroboros.emulation.os.windows.declare import (
    INSUFFICIENT_BUFFER,
    INVALID_FLAGS,
    INVALID_PARAMETER,
    both,
    encoded,
    fail,
    quiet,
    windows,
)
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value

# ponytail: Latin code pages and UTF-8 only; a row per code page when a program asks for another.
CODE_PAGES = {0: "cp1252", 1: "cp437", 1252: "cp1252", 437: "cp437", 65001: "utf-8"}


def _text_given(os: Windows, source: int, length: int, codec: str, wide: bool) -> str | None:
    """The text a conversion is given: so many characters, or for minus one all up to the
    terminator, which is converted too."""
    if length & 0x8000_0000:
        text = os.text(source, wide)
        return None if text is None else text + "\0"
    data = os.engine.read(source, length * (2 if wide else 1))
    return data.decode("utf-16-le" if wide else codec, "replace")


def _convert(os: Windows, args: list[Value], wide_in: bool) -> Value:
    """Checked against Wine's `dlls/kernelbase/locale.c` and its code-page tests."""
    page, flags, source, length, target, room = args[:6]
    codec = CODE_PAGES.get(-1 if page is None else page)
    if flags is None or length is None or room is None:
        return None
    target = target or 0
    room &= 0xFFFFFFFF
    if not source or not length or codec is None or room & 0x8000_0000 or (room and not target):
        return fail(os, INVALID_PARAMETER)
    # The flags each direction knows; any other bit is refused.
    if flags & 0xFFFFFFFF & ~(0x6F0 if wide_in else 0xF):
        return fail(os, INVALID_FLAGS)
    text = _text_given(os, source, length, codec, wide_in)
    if text is None:
        return None
    out = text.encode(codec, "replace") if wide_in else text.encode("utf-16-le")
    count = len(out) // (1 if wide_in else 2)
    if not room:
        return count
    if room < count:
        # What fits is written all the same.
        os.engine.write(target, out[: room * (1 if wide_in else 2)])
        return fail(os, INSUFFICIENT_BUFFER)
    os.engine.write(target, out)
    return count


windows("MultiByteToWideChar", 6)(lambda os, args: _convert(os, args, False))
windows("WideCharToMultiByte", 8)(lambda os, args: _convert(os, args, True))
windows("GetACP", 0)(lambda _os, _: 1252)
windows("GetOEMCP", 0)(lambda _os, _: 437)
windows("GetConsoleCP", 0)(lambda _os, _: 437)
windows("GetConsoleOutputCP", 0)(lambda _os, _: 437)
windows("IsValidCodePage", 1)(lambda _os, args: int((args[0] or 0) > 1 and args[0] in CODE_PAGES))


@windows("GetCPInfo", 2)
def _code_page(os: Windows, args: list[Value]) -> Value:
    page, info = args
    if not info or page not in CODE_PAGES:
        return fail(os, INVALID_PARAMETER)
    # The longest character in bytes, the default character, and no lead bytes.
    longest = 4 if page == 65001 else 1
    os.engine.write(info, longest.to_bytes(4, "little") + b"?\0" + bytes(12))
    return 1


quiet({"AreFileApisANSI": 0}, 1)


def kinds(character: str) -> int:
    """The flags `GetStringTypeW` gives one character: upper, lower, digit and the rest."""
    category = unicodedata.category(character)
    tests = (
        (character.isupper(), 0x1), (character.islower(), 0x2), (category == "Nd", 0x4),
        (character.isspace(), 0x8), (category[0] in "PS", 0x10), (category == "Cc", 0x20),
        (category == "Zs" or character == "\t", 0x40), (character in string.hexdigits, 0x80),
        (character.isalpha(), 0x100), (category != "Cn", 0x200),
    )  # fmt: skip
    return sum(flag for holds, flag in tests if holds)


@windows("GetStringTypeW", 4)
def _string_type(os: Windows, args: list[Value]) -> Value:
    """Checked against Wine's `dlls/kernelbase/locale.c`: no text is an invalid parameter,
    a count of -1 means up to and with the ending zero.

    ponytail: the first kind of information only (letters, digits, spaces); the other two
    are nobody-knows until a program asks.
    """
    kind, source, count, out = args
    if not source:
        return fail(os, INVALID_PARAMETER)
    if kind != 1 or count is None or not out:
        return None
    if count & 0x8000_0000:
        count = (_wide_count(os, source) or 0) + 1
    text = os.engine.read(source, 2 * count).decode("utf-16-le", "surrogatepass")
    os.engine.write(out, b"".join(kinds(c).to_bytes(2, "little") for c in text))
    return 1


def _wide_count(os: Windows, at: int) -> Value:
    return LIBRARY["wcslen"][1](os, [at])


def _upper(code: int) -> int:
    """A character in upper case, which is how Windows folds case to compare.

    ponytail: Python's own table, for a character whose upper case is one character;
    Windows has a table of its own, which differs for a few letters past ASCII.
    """
    upper = chr(code).upper() if code < 0xD800 else ""
    return ord(upper) if len(upper) == 1 else code


def _compared(os: Windows, args: list[Value], unit: int, fold: bool) -> Value:
    """Two counted strings ordered: 1 for less, 2 for equal, 3 for greater, as Windows answers.

    A count of -1 means the string runs to its end. Ordered by character
    (Wine's dlls/kernelbase/locale.c orders by the locale's weights).
    """
    texts = []
    for at, count in (args[0:2], args[2:4]):
        if at is None or count is None:
            return None
        length = as_signed(count, 32)
        size = 0x1000 * unit if length < 0 else length * unit
        data = os.engine.memory.read(at, size, READ, short=True)
        codes = [int.from_bytes(data[i : i + unit], "little") for i in range(0, len(data), unit)]
        if length < 0 and 0 in codes:
            codes = codes[: codes.index(0)]
        texts.append([_upper(c) for c in codes] if fold else codes)
    return 2 + (texts[0] > texts[1]) - (texts[0] < texts[1])


@windows("CompareStringOrdinal", 5)
def _compare_ordinal(os: Windows, args: list[Value]) -> Value:
    if args[0] == 0 or args[2] == 0:
        return fail(os, INVALID_PARAMETER)
    return _compared(os, args, 2, bool(args[4]))


# The flag of `CompareString` that asks for any case to match.
IGNORE_CASE = 1
both("CompareString", 6)(
    lambda os, args, wide: _compared(
        os, args[2:], 2 if wide else 1, bool((args[1] or 0) & IGNORE_CASE)
    )
)


@both("lstrcpyn", 3)
def _copy_counted(os: Windows, args: list[Value], wide: bool) -> Value:
    """Checked against Wine's `dlls/kernelbase/string.c`: at most `count - 1` characters
    and always an ending zero; the count is taken as unsigned, and none writes nothing."""
    to, source, count = args
    text = os.text(source, wide)
    if not to or text is None or count is None:
        return None
    if count & 0xFFFFFFFF:
        os.engine.write(to, encoded(text[: (count & 0xFFFFFFFF) - 1], wide))
    return to


LOCALES = frozenset({0, 0x7F, 0x400, 0x409, 0x800, 0x1000})


def _lower(code: int) -> int:
    low = chr(code).lower()
    return ord(low) if len(low) == 1 else code


def _mapped(os: Windows, flags: Value, args: list[Value], wide: bool) -> Value:
    """Text in another case, as `LCMapString` gives it (Wine's `dlls/kernelbase/locale.c`).

    A count of -1 takes the ending zero with it; no room asks how much is needed.

    ponytail: upper case, lower case and a plain copy; sort keys, widths and kana are
    nobody-knows until a program asks.
    """
    source, count, to, room = args
    if flags is None or count is None or room is None:
        return None
    if not source or not count or not (to or not room):
        return fail(os, INVALID_PARAMETER)
    if flags & 0x300 == 0x300:
        return fail(os, INVALID_FLAGS)
    if flags & ~0x300:
        return None
    unit, code = (2, "utf-16-le") if wide else (1, "cp1252")
    if count & 0x8000_0000:
        whole = os.text(source, wide)
        if whole is None:
            return None
        text = whole + "\0"
    else:
        text = os.engine.read(source, unit * count).decode(code, "replace")
    change = _upper if flags & 0x200 else _lower if flags & 0x100 else int
    made = "".join(chr(change(ord(character))) for character in text).encode(code, "replace")
    if not room:
        return len(made) // unit
    if room * unit < len(made):
        return fail(os, INSUFFICIENT_BUFFER)
    os.engine.write(to or 0, made)
    return len(made) // unit


@both("LCMapString", 6)
def _map_string(os: Windows, args: list[Value], wide: bool) -> Value:
    if args[0] is not None and args[0] & 0xFFFFFFFF not in LOCALES:
        return fail(os, INVALID_PARAMETER)
    return _mapped(os, args[1], args[2:], wide)


@windows("LCMapStringEx", 9)
def _map_string_named(os: Windows, args: list[Value]) -> Value:
    # ponytail: every locale name is taken as the user's own.
    return _mapped(os, args[1], args[2:6], True)


# The shell's string searches (shlwapi, kernelbase), as Wine's `dlls/kernelbase/string.c`
# works them out: nothing to search in or for, an empty search too, finds nothing.
def _searches(fold: bool) -> Callable[[Windows, list[Value], bool], Value]:
    def model(os: Windows, args: list[Value], wide: bool) -> Value:
        if not args[0] or not args[1]:
            return None if None in args else 0
        text, wanted = os.text(args[0], wide), os.text(args[1], wide)
        if text is None or wanted is None:
            return None
        # ponytail: case is folded as Python folds it, not by the machine's locale table.
        index = text.lower().find(wanted.lower()) if fold else text.find(wanted)
        return args[0] + index * (2 if wide else 1) if wanted and index >= 0 else 0

    return model


both("StrStr", 2)(_searches(False))
both("StrStrI", 2)(_searches(True))


@windows("wcsstr", 2)
def _wcsstr(os: Windows, args: list[Value]) -> Value:
    """C's own search: an empty search is found at the start."""
    text, wanted = (os.text(at, True) if at else None for at in args)
    if text is None or wanted is None or not args[0]:
        return None
    index = text.find(wanted)
    return args[0] + 2 * index if index >= 0 else 0


def _compares(fold: bool) -> Callable[[Windows, list[Value], bool], Value]:
    def model(os: Windows, args: list[Value], wide: bool) -> Value:
        left, right = (os.text(at, wide) if at else None for at in args)
        if left is None or right is None:
            return None
        if fold:
            left, right = left.lower(), right.lower()
        return ((left > right) - (left < right)) & 0xFFFFFFFF

    return model


both("StrCmp", 2)(_compares(False))
both("StrCmpI", 2)(_compares(True))


@library("lstrlenA", 1)
def _length(os: Process, args: list[Value]) -> Value:
    text = os.engine.text_at(args[0])
    return None if text is None else len(text)
