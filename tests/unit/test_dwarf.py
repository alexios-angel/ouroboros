"""The DWARF reader recovers a -g build's functions, ranges and typed parameters."""

from __future__ import annotations

import shutil
import struct
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest
from tests.support import CORPUS

from ouroboros.core.io import BinaryBuffer
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import load_binary
from ouroboros.loaders.dwarf import Parameter, Subprogram, _sleb, read_dwarf, uleb
from ouroboros.loaders.elf import Elf


def _from_elf(path: Path) -> list[Subprogram]:
    with BinaryBuffer(path) as buf:
        sections = {s.name: buf.read(s.offset, s.size) for s in Elf(buf).sections}
    return read_dwarf(sections)


def test_reads_functions_names_ranges_and_typed_parameters() -> None:
    found = {function.name: function for function in _from_elf(CORPUS / "dbg-x86_64" / "info.O0g")}
    assert set(found) == {"add", "scale", "mix", "pick", "main"}

    assert found["add"].returns == "int"
    assert found["add"].parameters == [Parameter("a", "int"), Parameter("b", "int")]
    assert 0 < found["add"].low < found["add"].high

    assert found["scale"].returns == "long int"
    assert found["scale"].parameters == [Parameter("value", "long int"), Parameter("factor", "int")]

    assert found["mix"].returns == "unsigned int"
    assert found["mix"].parameters == [
        Parameter("first", "unsigned char"),
        Parameter("count", "unsigned int"),
    ]

    assert found["pick"].parameters == [
        Parameter("text", "const char *"),
        Parameter("index", "int"),
    ]
    assert found["main"].parameters == []

    # The four leaf functions have ranges that do not overlap.
    ranges = sorted((function.low, function.high) for function in found.values())
    for (_, end), (start, _) in pairwise(ranges):
        assert end <= start


def test_no_debug_information_is_empty() -> None:
    assert read_dwarf({}) == []
    assert read_dwarf({".debug_info": b"", ".debug_abbrev": b""}) == []


def test_dwarf_version_5_is_refused_by_name() -> None:
    # A unit header that says version 5, which this reader does not read.
    info = struct.pack("<IHIB", 7, 5, 0, 8) + b"\x00"
    with pytest.raises(ValueError, match="DWARF 5"):
        read_dwarf({".debug_info": info, ".debug_abbrev": b"\x00"})


# Abbreviations: a function with a name elsewhere, where it starts and how long it is; an entry
# with two thousand attributes that take no byte; and a pointer to another type.
NAMED = b"\x01\x2e\x00\x03\x0e\x11\x01\x12\x0b\x00\x00"
FLAGS = b"\x01\x2e\x00" + b"\x3f\x19" * 2000 + b"\x00\x00"
POINTER = b"\x02\x0f\x00\x49\x13\x00\x00"
TYPED = b"\x01\x2e\x00\x49\x13\x11\x01\x12\x0b\x00\x00"


def unit(entries: bytes, table: int = 0) -> bytes:
    return struct.pack("<IHIB", 7 + len(entries), 4, table, 8) + entries


def function(refers: int) -> bytes:
    """One of the functions above, with where its name or its type is."""
    return b"\x01" + struct.pack("<IQB", refers, 0x1000, 1)


@pytest.mark.parametrize(
    ("info", "abbrev", "names"),
    [
        pytest.param(unit(b"\x01" * 2000), FLAGS, b"", id="attributes of no length"),
        pytest.param(unit(function(0) * 2000), NAMED, b"A" * 2000, id="one long name"),
        pytest.param(
            b"".join(unit(b"\x00", 11 * (index % 1000)) for index in range(1000)),
            NAMED * 1000,
            b"",
            id="tables within one another",
        ),
    ],
)
def test_what_says_the_same_again_and_again_is_refused(
    info: bytes, abbrev: bytes, names: bytes
) -> None:
    sections = {
        ".debug_info": info,
        ".debug_abbrev": abbrev + b"\x00",
        ".debug_str": names + b"\x00",
    }
    with pytest.raises(ValueError, match="again and again"):
        read_dwarf(sections)


def test_types_that_go_round_in_a_circle_have_no_name() -> None:
    # The pointer is at 11, right after the header of the unit, and points to itself.
    info = unit(b"\x02" + struct.pack("<I", 11) + function(11))
    (found,) = read_dwarf({".debug_info": info, ".debug_abbrev": TYPED + POINTER + b"\x00"})
    assert found == Subprogram("", 0x1000, 0x1001, "?")


def test_numbers_of_any_length_are_read_up_to_what_a_register_holds() -> None:
    assert uleb(b"\xe5\x8e\x26", 0) == (624485, 3)
    assert uleb(b"\xff" * 9 + b"\x01", 0) == ((1 << 64) - 1, 10)
    assert _sleb(b"\xc0\xbb\x78", 0) == (-123456, 3)
    assert _sleb(b"\x3f", 0) == (63, 1)
    with pytest.raises(ValueError, match="no end"):
        uleb(b"\xff" * 100, 0)


def test_the_loader_names_functions_from_dwarf_when_the_symbol_table_is_gone(
    tmp_path: Path,
) -> None:
    strip = shutil.which("strip")
    if strip is None:
        pytest.skip("strip is needed to remove the symbol table")
    stripped = tmp_path / "info.nosym"
    shutil.copy(CORPUS / "dbg-x86_64" / "info.O0g", stripped)
    # GNU objcopy will not drop .symtab, so strip everything but keep the DWARF.
    subprocess.run(
        [
            strip,
            "--strip-all",
            *(f"--keep-section=.debug_{s}" for s in ("info", "abbrev", "str")),
            stripped,
        ],
        check=True,
    )
    load_binary(stripped, tmp_path / "info.ouro").close()
    with ProgramDB(tmp_path / "info.ouro", stripped) as program:
        for name in ("add", "scale", "mix", "pick", "main"):
            symbol = program.symbol_named(name)
            assert symbol is not None and symbol.source == "dwarf"
