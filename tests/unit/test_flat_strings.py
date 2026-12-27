"""The flat interface's strings: found as Ghidra finds them, held against goldens Ghidra
wrote (`tools/golden/dump_strings.py`), and kept by the project as its data."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.support import (
    STRING_BASE,
    STRING_CASES,
    golden_strings,
    string_line,
    strings_sample,
)

from ouroboros.analysis import string_search
from ouroboros.analysis.string_search import FoundString
from ouroboros.api.flat import FlatProgramAPI
from ouroboros.api.flat_data import Data
from ouroboros.api.ghidra.errors import CodeUnitInsertionException
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import load_binary

SAMPLE = strings_sample()
END = STRING_BASE + len(SAMPLE)


def loaded(
    folder: Path,
    language: str = "x86:LE:64:default",
    compiler: str = "gcc",
    size: int | None = None,
) -> Path:
    """The string sample, or `size` bytes of it, loaded raw as Ghidra loaded it for the
    goldens."""
    binary = folder / "strings.bin"
    binary.write_bytes(SAMPLE[:size])
    project = folder / "strings.ouro"
    options: dict[str, str | int] = {"language": language, "compiler": compiler}
    load_binary(binary, project, "raw", options | {"base": STRING_BASE}).close()
    return project


def searched(api: FlatProgramAPI, search: str) -> list[str]:
    """A search written as the goldens write it, and what it finds, as they write that."""
    kind, shortest, alignment, *flags = search.split(",")
    if kind == "findStrings":
        nul, every = (flag == "true" for flag in flags)
        found = api.findStrings(None, int(shortest), int(alignment), nul, every)
    else:
        found = api.findPascalStrings(None, int(shortest), int(alignment), False)
    return [search] + [string_line(s.address, s.length, s.type, s.value) for s in found]


def lines_of(project: Path, searches: tuple[str, ...]) -> list[str]:
    with FlatProgramAPI(project) as api:
        return [line for search in searches for line in searched(api, search)]


@pytest.mark.parametrize(
    ("name", "language", "compiler", "size", "searches"),
    STRING_CASES,
    ids=[case[0] for case in STRING_CASES],
)
def test_strings_are_found_as_ghidra_finds_them(
    tmp_path: Path,
    name: str,
    language: str,
    compiler: str,
    size: int | None,
    searches: tuple[str, ...],
):
    project = loaded(tmp_path, language, compiler, size)
    assert lines_of(project, searches) == golden_strings(name).read_text().splitlines()


@pytest.mark.parametrize("piece", [1, 3, 8])
def test_memory_read_a_piece_at_a_time_gives_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, piece: int
):
    name, language, compiler, _, searches = STRING_CASES[0]
    project = loaded(tmp_path, language, compiler)
    monkeypatch.setattr(string_search, "PIECE", piece)
    assert lines_of(project, searches) == golden_strings(name).read_text().splitlines()


def test_a_search_looks_where_it_is_told(tmp_path: Path):
    project = loaded(tmp_path)
    with FlatProgramAPI(project) as api:
        everything = api.findStrings(None, 4, 1, False, True)
        block = api.getMemoryBlock("ram")
        assert block is not None
        assert api.findStrings(block, 4, 1, False, True) == everything
        middle = STRING_BASE + 0x100
        halves = [(middle, END), (STRING_BASE, middle)]
        assert api.findStrings(halves, 4, 1, False, True) == everything, "ranges that touch"
        cut = api.findStrings([(STRING_BASE, STRING_BASE + 9)], 4, 1, False, False)
        assert cut == [FoundString(STRING_BASE + 2, 7, "string", "Hello, ")]
        assert api.findStrings([(END, END + 0x100)], 1, 1, False, True) == []
        # A range that begins off the alignment begins at the next aligned address.
        found = api.findStrings([(STRING_BASE + 1, END)], 3, 2, False, True)
        assert found and all(string.address % 2 == 0 for string in found)
        assert found[0] == FoundString(STRING_BASE + 2, 13, "string", "Hello, world")
        # A length written before the range is not read.
        short = STRING_BASE + SAMPLE.index(b"short")
        assert [s.value for s in api.findPascalStrings([(short, END)], 3, 1, False)][:1] == [
            "pascal"
        ]
        assert api.findPascalStrings([(short - 2, END)], 3, 1, False)[0].value == "short"

    # Memory with no bytes in the file is not read, so text that runs to the end of the
    # file's bytes is not ended by a zero there, and a string is not found to end there.
    with ProgramDB(project) as program:
        program.add_segment("bss", END, 0x100, 0, 0, writable=True, executable=False)
        program.commit()
    name, _, _, _, searches = STRING_CASES[0]
    assert lines_of(project, searches) == golden_strings(name).read_text().splitlines()
    with FlatProgramAPI(project) as api, pytest.raises(CodeUnitInsertionException):
        api.createAsciiString(END)

    # A block is searched alone.
    with ProgramDB(project) as program:
        program.add_segment("again", END + 0x1000, 0x40, 0, 0x40, writable=False, executable=False)
        program.commit()
    with FlatProgramAPI(project) as api:
        assert api.findStrings(block, 4, 1, False, True) == everything
        again = api.getMemoryBlock("again")
        assert again is not None
        assert api.findStrings(again, 4, 1, False, True) == [
            FoundString(again.start + 2, 13, "string", "Hello, world"),
            FoundString(again.start + 0x16, 20, "string", "tab\there\r\nnext line"),
            FoundString(again.start + 0x2C, 9, "string", "odd start"),
        ]


def test_strings_are_held_as_data(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        hello = STRING_BASE + SAMPLE.index(b"Hello")
        made = api.createAsciiString(hello)
        assert made == Data(hello, 13, "Hello, world", "TerminatedCString")
        with ProgramDB(api.program.path) as other:
            assert other.string_at(hello) == "Hello, world", "held as soon as it is made"
        assert api.createAsciiString(hello) == made, "a string held already is given back"
        assert api.getDataAt(hello) == made
        assert api.getDataContaining(hello + 12) == made
        assert api.getDataContaining(hello + 13) is None
        assert api.getDataAfter(hello - 1) == made
        assert api.getDataBefore(hello + 1) == made
        assert api.getDataAfter(made) is None and api.getDataBefore(made) is None
        # Over data that begins elsewhere Ghidra says where it is; at data with another
        # length, only that there is a conflict.
        with pytest.raises(CodeUnitInsertionException, match="Conflicting data exists at"):
            api.createAsciiString(hello + 1)
        with pytest.raises(CodeUnitInsertionException, match="Data conflict"):
            api.createAsciiString(hello, 5)

        # A length of 0 or less asks for a terminated string, which Ghidra refuses where one
        # is held already.
        for none in (0, -1):
            with pytest.raises(CodeUnitInsertionException, match="Data conflict"):
                api.createAsciiString(hello, none)

        # A byte that is not ASCII reads as U+FFFD; a length is taken as it is given.
        bad = STRING_BASE + SAMPLE.index(b"\xffab")
        assert api.createAsciiString(bad, 3) == Data(bad, 3, "�ab")
        assert api.getDataAfter(made) == Data(bad, 3, "�ab")
        wide = STRING_BASE + SAMPLE.index("wide text".encode("utf-16-le"))
        assert api.createUnicodeString(wide) == Data(wide, 20, "wide text", "TerminatedUnicode")
        # A zero character begins at an even byte of the string, wherever the string begins.
        odd = STRING_BASE + SAMPLE.index("odd wide".encode("utf-16-le"))
        found = api.createUnicodeString(odd)
        assert odd % 2 and found == Data(odd, 18, "odd wide", "TerminatedUnicode")

        # With no zero before the end of memory, a terminated string has no end, and one of a
        # length memory does not hold has no room.
        last = END - len(b"the end of memory")
        with pytest.raises(CodeUnitInsertionException, match="Failed to resolve data length"):
            api.createAsciiString(last)
        assert api.createAsciiString(last, 17) == Data(last, 17, "the end of memory")
        with pytest.raises(CodeUnitInsertionException, match="Failed to resolve data length"):
            api.createAsciiString(END)
        with pytest.raises(CodeUnitInsertionException, match="Insufficent memory"):
            api.createAsciiString(END - 1, 2)

        api.removeDataAt(hello + 3)
        assert api.getDataAt(hello) is None and api.getDataAt(bad) is not None
        api.removeData(Data(bad, 3, "�ab"))
        assert api.getDataAt(bad) is None
        api.removeDataAt(hello)
        assert api.getDataAt(wide) is not None

        # Two pairs of zero bytes that straddle characters come before the zero character.
        api.setBytes(STRING_BASE, "A\u0100B\u0100\0".encode("utf-16-le"))
        straddled = api.createUnicodeString(STRING_BASE)
        assert straddled == Data(STRING_BASE, 10, "A\u0100B\u0100", "TerminatedUnicode")


def test_strings_the_analysis_let_overlap_are_told_apart(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        outer, inner = STRING_BASE + 2, STRING_BASE + 4
        api.program.add_string(outer, 13, "Hello, world")
        api.program.add_string(inner, 3, "llo")
        assert api.getDataContaining(inner + 1) == Data(inner, 3, "llo"), "the one begun last"
        assert api.getDataAfter(Data(outer, 13, "Hello, world")) is None, "after its last byte"
        assert api.getDataAfter(outer) == Data(inner, 3, "llo")


def test_code_is_not_data(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(STRING_BASE)
        with pytest.raises(CodeUnitInsertionException):
            api.createAsciiString(STRING_BASE)


def test_a_compiler_that_gives_no_wide_character_size_has_ghidras(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path, "x86:LE:32:default", "borlanddelphi")) as api:
        assert api.analysis.conventions.wide_char_size == 2
        assert {s.type for s in api.findStrings(None, 4, 1, True, False)} == {"string", "unicode"}


def test_a_two_byte_length_is_signed(tmp_path: Path):
    # Ghidra reads it as a Java short, so a length of 0x8000 or more counts no run at all.
    fits = (0x7FFF).to_bytes(2, "little") + b"a" * 0x7FFF + b"\0"
    too_long = (0x8000).to_bytes(2, "little") + b"b" * 0x8000 + b"\0"
    binary = tmp_path / "long.bin"
    binary.write_bytes(fits + too_long)
    project = tmp_path / "long.ouro"
    options = {"language": "x86:LE:64:default", "compiler": "gcc", "base": STRING_BASE}
    load_binary(binary, project, "raw", options).close()
    with FlatProgramAPI(project) as api:
        found = api.findPascalStrings(None, 4, 1, False)
    assert found == [FoundString(STRING_BASE, 2 + 0x7FFF, "PascalString", "a" * 0x7FFF)]


def test_two_byte_characters_are_read_in_the_programs_order(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path, "AARCH64:BE:64:v8A", "default")) as api:
        big = STRING_BASE + SAMPLE.index("big wide".encode("utf-16-be"))
        assert api.createUnicodeString(big) == Data(big, 18, "big wide", "TerminatedUnicode")
