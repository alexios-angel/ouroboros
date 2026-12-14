"""What Wine's conformance tests expect of Windows functions, asked of the models.

Each case restates, in this file's own words, an expectation from the Wine test
named beside it (`dlls/<library>/tests/<file>.c`); nothing of Wine's is copied.
The count of cases here is the measure of how far the Windows models agree with
what Windows does, so a case is added whenever a model is written or changed.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_engine import machine

from ouroboros.emulation.os.process import LIBRARY, Process

# Wine's tests set the last error to this first, to see whether a call touched it.
UNSET = 0xDEADBEEF
INVALID_PARAMETER, INSUFFICIENT_BUFFER, INVALID_FLAGS = 87, 122, 1004
MINUS = 0xFFFFFFFF
FOOBAR = "foobar"


@pytest.fixture(scope="module")
def system(tmp_path_factory: pytest.TempPathFactory) -> Process:
    return machine(tmp_path_factory.mktemp("wine"), "emu-pe-x86_64/netwin.O1.exe")[1]


def call(system: Process, name: str, *arguments: int) -> tuple[object, int]:
    """The model's answer and the last error it left, as a Wine test reads them."""
    system.last_error = UNSET  # ty: ignore[unresolved-attribute]
    answer = LIBRARY[name][1](system, list(arguments))
    return answer, system.last_error  # ty: ignore[unresolved-attribute]


def text(system: Process, value: str, wide: bool) -> int:
    data = (value + "\0").encode("utf-16-le" if wide else "latin-1")
    at = system.allocate(len(data))
    system.engine.write(at, data)
    return at


def filled(system: Process, size: int) -> int:
    at = system.allocate(size)
    system.engine.write(at, b"x" * size)
    return at


# kernel32/tests/codepage.c: (wide source?, source length, room, flags) -> answer, error.
CONVERSIONS = [
    (True, MINUS, 8, 0, 7, UNSET),
    (True, MINUS, 7, 0, 7, UNSET),
    (True, MINUS, 6, 0, 0, INSUFFICIENT_BUFFER),
    (True, MINUS, 1, 0, 0, INSUFFICIENT_BUFFER),
    (True, MINUS, 0, 0, 7, UNSET),
    (True, -2002 & MINUS, 10, 0, 7, UNSET),
    (False, -2002 & MINUS, 10, 0, 7, UNSET),
    (False, MINUS, 6, 0, 0, INSUFFICIENT_BUFFER),
    (True, MINUS, MINUS, 0, 0, INVALID_PARAMETER),
    (False, MINUS, MINUS, 0, 0, INVALID_PARAMETER),
    (True, MINUS, -1000 & MINUS, 0, 0, INVALID_PARAMETER),
    (True, MINUS, 0x7FFFFFFF, 0, 7, UNSET),
    (True, MINUS, 16, 0x100, 0, INVALID_FLAGS),
    (True, MINUS, 16, 0x800, 0, INVALID_FLAGS),
    (False, MINUS, 16, 0x10, 0, INVALID_FLAGS),
]


@pytest.mark.parametrize(("wide", "length", "room", "flags", "answer", "error"), CONVERSIONS)
def test_text_is_converted_between_code_pages_as_windows_does(
    system: Process, wide: bool, length: int, room: int, flags: int, answer: int, error: int
) -> None:
    source, target = text(system, FOOBAR, wide), filled(system, 32)
    if wide:
        got = call(system, "WideCharToMultiByte", 0, flags, source, length, target, room, 0, 0)
    else:
        got = call(system, "MultiByteToWideChar", 0, flags, source, length, target, room)
    assert got == (answer, error)
    held = system.engine.read(target, 8)
    if answer and room and wide:
        assert held == b"foobar\0x"
    if error == INSUFFICIENT_BUFFER and wide:
        # What fits is written, and nothing past it.
        assert held[:room] == b"foobar"[:room] and held[room] == ord("x")


def test_a_conversion_with_nothing_to_read_or_nowhere_to_write_is_refused(
    system: Process,
) -> None:
    source = text(system, FOOBAR, True)
    refused = (0, INVALID_PARAMETER)
    assert call(system, "WideCharToMultiByte", 0, 0, source, MINUS, 0, 7, 0, 0) == refused
    assert call(system, "WideCharToMultiByte", 0, 0, 0, 0, 0, 0, 0, 0) == refused
    assert call(system, "WideCharToMultiByte", 0, 0, 0, MINUS, 0, 0, 0, 0) == refused
    assert Path(__file__).name == "test_wine_parity.py"


LESS, EQUAL, GREATER = 1, 2, 3
IGNORE_CASE = 1

# kernel32/tests/locale.c: (flags, first, its length, second, its length) -> answer.
COMPARISONS = [
    (IGNORE_CASE, "Salut", MINUS, "Salute", MINUS, LESS),
    (IGNORE_CASE, "Salut", MINUS, "SaLuT", MINUS, EQUAL),
    (IGNORE_CASE, "Salut", MINUS, "hola", MINUS, GREATER),
    (IGNORE_CASE, "haha", MINUS, "hoho", MINUS, LESS),
    (IGNORE_CASE, "haha", MINUS, "hoho", 0, GREATER),
    (IGNORE_CASE, "Salut", 5, "saLuT", MINUS, EQUAL),
    (0, "'o", MINUS, "-o", MINUS, LESS),
    (0, "'", MINUS, "-", MINUS, LESS),
    (0, "`o", MINUS, "/m", MINUS, GREATER),
    (0, "/m", MINUS, "`o", MINUS, LESS),
]


@pytest.mark.parametrize(("flags", "first", "size", "second", "other", "answer"), COMPARISONS)
def test_strings_compare_as_windows_orders_them(
    system: Process, flags: int, first: str, size: int, second: str, other: int, answer: int
) -> None:
    one, two = text(system, first, False), text(system, second, False)
    assert call(system, "CompareStringA", 0x800, flags, one, size, two, other) == (answer, UNSET)


def test_lstrcmp_takes_a_missing_string_as_the_least(system: Process) -> None:
    empty = text(system, "", False)
    for one, two, answer in ((empty, empty, 0), (0, 0, 0), (empty, 0, 1), (0, empty, -1)):
        got = call(system, "lstrcmpA", one, two)[0]
        assert isinstance(got, int) and got & MINUS == answer & MINUS


def test_memory_asked_for_at_an_address_is_there_or_nowhere(system: Process) -> None:
    """kernel32/tests/virtual.c: an address asked for is the one given, or the call fails."""
    reserve, commit, invalid_address = 0x2000, 0x1000, 487
    # Committing what nobody reserved is refused; reserving grants the address itself.
    assert call(system, "VirtualAlloc", 0x3000_0000, 0x66000, commit, 4) == (0, invalid_address)
    asked = call(system, "VirtualAlloc", 0x3000_0000, 0x66000, reserve | commit, 4)
    assert asked == (0x3000_0000, UNSET)
    # An address inside a 64 KiB step is rounded down to it; memory in use is refused.
    assert call(system, "VirtualAlloc", 0x3200_1234, 0x1000, reserve, 4)[0] == 0x3200_0000
    assert call(system, "VirtualAlloc", 0x3006_0000, 0x10_0000, reserve, 4) == (0, invalid_address)
    # Committing inside the reservation gives the page asked for, and it can be written.
    assert call(system, "VirtualAlloc", 0x3000_3010, 0x20, commit, 4)[0] == 0x3000_3000
    system.engine.write(0x3000_3000, b"ok")
