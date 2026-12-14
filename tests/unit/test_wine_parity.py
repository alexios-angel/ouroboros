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


# kernel32/tests/locale.c: (first, its length, second, its length, any case?) -> answer.
ORDINALS = [
    ("test", MINUS, "test", MINUS, 0, EQUAL),
    ("test", MINUS, "TeSt", MINUS, 0, GREATER),
    ("TeSt", MINUS, "test", MINUS, 0, LESS),
    ("test", MINUS, "TeSt", MINUS, 1, EQUAL),
    ("test", 3, "TeSt", MINUS, 1, LESS),
    ("test", MINUS, "TeSt", 3, 1, GREATER),
    ("a\0a", 3, "a\0b", 3, 0, LESS),
    ("a\0a", 3, "a\0b", 3, 1, LESS),
    ("test", 5, "test3", 5, 0, LESS),
    ("test", 4, "test", 5, 0, LESS),
    ("bill's", MINUS, "bills", MINUS, 0, LESS),
    ("coop", MINUS, "co-op", MINUS, 0, GREATER),
    ("\u0102", MINUS, "\u0201", MINUS, 0, LESS),
    ("\u0102", MINUS, "\u0201", MINUS, 1, LESS),
]


@pytest.mark.parametrize(("first", "size", "second", "other", "fold", "answer"), ORDINALS)
def test_strings_compare_by_their_characters_alone(
    system: Process, first: str, size: int, second: str, other: int, fold: int, answer: int
) -> None:
    one, two = text(system, first, True), text(system, second, True)
    assert call(system, "CompareStringOrdinal", one, size, two, other, fold) == (answer, UNSET)


def test_an_ordinal_comparison_needs_both_strings_and_folds_to_upper_case(
    system: Process,
) -> None:
    some = text(system, "test", True)
    refused = (0, INVALID_PARAMETER)
    assert call(system, "CompareStringOrdinal", 0, 0, 0, 0, 0) == refused
    assert call(system, "CompareStringOrdinal", some, MINUS, 0, 0, 0) == refused
    assert call(system, "CompareStringOrdinal", 0, 0, some, MINUS, 0) == refused
    # Every pair of ASCII characters: by number, and by the number of its upper case.
    one, two = system.allocate(4), system.allocate(4)
    for first in range(128):
        for second in range(128):
            system.engine.write(one, first.to_bytes(2, "little"))
            system.engine.write(two, second.to_bytes(2, "little"))
            for fold in (0, 1):
                left, right = (ord(chr(c).upper()) if fold else c for c in (first, second))
                want = 2 + (left > right) - (left < right)
                assert call(system, "CompareStringOrdinal", one, 1, two, 1, fold)[0] == want


def test_a_symmetric_key_is_made_and_chains_from_call_to_call(system: Process) -> None:
    """bcrypt/tests/bcrypt.c: making an AES key, its strength, and CBC carried between calls."""
    engine, at = system.engine, system.allocate(0x400)
    names = {0x100: "AES", 0x140: "ChainingMode", 0x180: "ChainingModeCBC", 0x1C0: "KeyStrength"}
    for place, name in names.items():
        engine.write(at + place, (name + "\0").encode("utf-16-le"))
    plain = bytes(range(16))
    secret, ivbuf, out, size = at + 0x200, at + 0x220, at + 0x240, at + 0x260
    engine.write(secret, plain)

    def ask(name: str, *arguments: int) -> object:
        return LIBRARY[name][1](system, list(arguments))

    def word(place: int, count: int = 8) -> int:
        return int.from_bytes(engine.read(place, count), "little")

    assert ask("BCryptOpenAlgorithmProvider", at, at + 0x100, 0, 0) == 0
    aes = word(at)
    # No provider, or a secret of a length AES has no key for: refused, the handle untouched.
    engine.write(at + 8, UNSET.to_bytes(8, "little"))
    assert ask("BCryptGenerateSymmetricKey", 0, at + 8, 0, 0, secret, 16, 0) == 0xC0000008
    for length in (1, 17):
        refused = ask("BCryptGenerateSymmetricKey", aes, at + 8, 0, 0, secret, length, 0)
        assert refused == 0xC000000D
    assert word(at + 8) == UNSET
    assert ask("BCryptGenerateSymmetricKey", aes, at + 8, 0, 0, secret, 16, 0) == 0
    key = word(at + 8)
    assert ask("BCryptGetProperty", key, at + 0x1C0, at + 0x10, 4, size, 0) == 0
    assert (word(at + 0x10, 4), word(size, 4)) == (128, 4)
    assert ask("BCryptSetProperty", key, at + 0x140, at + 0x180, 0, 0) == 0
    # Nothing to encipher needs no room; asking for the room changes nothing.
    assert ask("BCryptEncrypt", key, 0, 0, 0, 0, 0, 0, 0, size, 0) == 0 and word(size, 4) == 0
    engine.write(ivbuf, plain)
    assert ask("BCryptEncrypt", key, secret, 16, 0, ivbuf, 16, 0, 0, size, 0) == 0
    assert word(size, 4) == 16 and engine.read(ivbuf, 16) == plain
    # With the vector given; then with none, which goes on from the last block; then with
    # the vector's first byte raised by one.
    steps = [
        (plain, "c6a13b37878f5b826f4f8162a1c8d879"),
        (None, "b58a1064d8aca99bd9b0405b8545f5bb"),
        (bytes([1]) + plain[1:], "e37cd363dd7c87a09aff0e3e60e09c82"),
    ]
    for vector, expected in steps:
        if vector is not None:
            engine.write(ivbuf, vector)
        given = (ivbuf, 16) if vector is not None else (0, 0)
        assert ask("BCryptEncrypt", key, secret, 16, 0, *given, out, 16, size, 0) == 0
        assert word(size, 4) == 16 and engine.read(out, 16).hex() == expected
        if vector is not None:
            assert engine.read(ivbuf, 16) == engine.read(out, 16)


def test_the_service_manager_opens_only_this_machines_active_database(system: Process) -> None:
    """advapi32/tests/service.c: opening the manager, a service, and closing a handle."""
    missing, failed, active = (
        text(system, name, False) for name in ("DoesNotExist", "ServicesFailed", "ServicesActive")
    )
    far, here = text(system, "DOESNOTEXIST", False), text(system, "", False)
    assert call(system, "OpenSCManagerA", 0, missing, 1) == (0, 123)
    assert call(system, "OpenSCManagerA", 0, failed, 1) == (0, 1065)
    assert call(system, "OpenSCManagerA", far, active, 1) == (0, 1722)
    assert call(system, "OpenSCManagerA", here, active, 1)[0]
    manager, error = call(system, "OpenSCManagerA", 0, 0, 1)
    assert isinstance(manager, int) and manager and error == 0
    assert call(system, "OpenServiceA", 0, 0, 0) == (0, 6)
    assert call(system, "OpenServiceA", manager, 0, 0x8000_0000) == (0, 487)
    assert call(system, "OpenServiceA", manager, text(system, "deadbeef", False), 1) == (0, 1060)
    assert call(system, "CloseServiceHandle", 0) == (0, 6)
    assert call(system, "CloseServiceHandle", manager)[0] == 1
