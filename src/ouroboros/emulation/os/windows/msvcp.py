"""Microsoft's old C++ library (MSVCP60): the string class a 32-bit program links.

A string is four words: an allocator, where the text is, its length and its room.
The character before the text counts who shares it; 0xff means it may not be shared.
What each function does was checked against Wine's `dlls/msvcp60/string.c`; none of
its code is used.

ponytail: the 32-bit names only, and of them the ones a program that inlines the rest
still calls (`_Grow`, `_Eos`, `_Split`, `_Tidy`, `assign`, the destructor). Add a name
when a sample stops at it; the 64-bit names need `this` taken from the first argument.
"""

from __future__ import annotations

from collections.abc import Callable

from ouroboros.emulation.os.process import library
from ouroboros.emulation.os.windows.kernel32 import number
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value

FROZEN = 0xFF
POINTER, SIZE, ROOM = 4, 8, 12
Member = Callable[[Windows, int, int, list[int]], Value]


def member(name: str, count: int) -> Callable[[Member], Member]:
    """Register a member function for the narrow (`D`) and the wide (`G`) string.

    `name` is the mangled name with `{c}` where the character type goes. `this` comes in
    ECX and the callee takes its `count` arguments off the stack, which the name says.
    """

    def register(model: Member) -> Member:
        for letter, unit in (("D", 1), ("G", 2)):

            def asked(os: object, args: list[Value], unit: int = unit) -> Value:
                assert isinstance(os, Windows)
                this = os.engine.reg_read("ECX")
                if this is None or None in args:
                    return None
                return model(os, this, unit, [arg or 0 for arg in args])

            library(name.replace("{c}", letter), count)(asked)
        return model

    return register


STRING = "?$basic_string@{c}U?$char_traits@{c}@std@@V?$allocator@{c}@2@@std@@"


def _fields(os: Windows, this: int) -> tuple[int, int, int]:
    return number(os, this + POINTER), number(os, this + SIZE), number(os, this + ROOM)


def _end(os: Windows, this: int, unit: int, length: int) -> None:
    os.put(this + SIZE, length)
    os.engine.write(number(os, this + POINTER) + length * unit, bytes(unit))


def _tidy(os: Windows, this: int, unit: int, built: bool) -> None:
    text = number(os, this + POINTER)
    if built and text:
        shared = number(os, text - unit, unit)
        if shared in (0, FROZEN):
            os.release(text - unit)
        else:
            os.put(text - unit, shared - 1, unit)
    os.engine.write(this, bytes(16))


def _grow(os: Windows, this: int, unit: int, wanted: int, trim: bool) -> bool:
    text, length, room = _fields(os, this)
    shared = number(os, text - unit, unit) if text else 0
    if not wanted:
        if trim:
            _tidy(os, this, unit, True)
        elif text:
            _end(os, this, unit, 0)
    elif room < wanted or trim or shared not in (0, FROZEN):
        new_room = wanted
        if not trim and text and not shared:
            new_room |= 0xF
            if new_room // 3 < room // 2:
                new_room = room + room // 2
        made = os.allocate((new_room + 2) * unit)
        length = min(length, new_room)
        if text:
            os.engine.write(made + unit, os.engine.read(text, length * unit))
        _tidy(os, this, unit, True)
        os.put(this + POINTER, made + unit)
        os.put(this + ROOM, new_room)
        _end(os, this, unit, length)
    return wanted > 0


@member("?_Eos@" + STRING + "AAEXI@Z", 1)
def _eos(os: Windows, this: int, unit: int, args: list[int]) -> Value:
    _end(os, this, unit, args[0])
    return 0


@member("?_Tidy@" + STRING + "AAEX_N@Z", 1)
def _tidied(os: Windows, this: int, unit: int, args: list[int]) -> Value:
    _tidy(os, this, unit, bool(args[0] & 0xFF))
    return 0


@member("??1" + STRING + "QAE@XZ", 0)
def _destroyed(os: Windows, this: int, unit: int, _args: list[int]) -> Value:
    _tidy(os, this, unit, True)
    return 0


@member("?_Grow@" + STRING + "AAE_NI_N@Z", 2)
def _grown(os: Windows, this: int, unit: int, args: list[int]) -> Value:
    return int(_grow(os, this, unit, args[0], bool(args[1] & 0xFF)))


@member("?_Split@" + STRING + "AAEXXZ", 0)
def _split(os: Windows, this: int, unit: int, _args: list[int]) -> Value:
    """Text shared with another string is copied, so a change stays this string's own."""
    text, length, _ = _fields(os, this)
    if text and number(os, text - unit, unit) not in (0, FROZEN):
        kept = os.engine.read(text, length * unit)
        _tidy(os, this, unit, True)
        if _grow(os, this, unit, length, False):
            os.engine.write(number(os, this + POINTER), kept)
            _end(os, this, unit, length)
    return 0


@member("?assign@" + STRING + "QAEAAV12@PB{c}I@Z", 2)
def _assigned(os: Windows, this: int, unit: int, args: list[int]) -> Value:
    # The new text is read first, so it may be a piece of the string's own.
    source, length = args
    kept = os.engine.read(source, length * unit) if length else b""
    if _grow(os, this, unit, length, False):
        os.engine.write(number(os, this + POINTER), kept)
        _end(os, this, unit, length)
    return this


@library("?_Xran@std@@YAXXZ", 0)
def _out_of_range(os: object, _args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    os.engine.stop("the program threw a C++ exception: invalid string position")
    return 0
