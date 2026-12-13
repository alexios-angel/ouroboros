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
from ouroboros.loaders.dwarf import Parameter, Subprogram, read_dwarf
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
