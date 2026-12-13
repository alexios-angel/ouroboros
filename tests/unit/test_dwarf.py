"""The DWARF reader recovers a -g build's functions, ranges and typed parameters."""

from __future__ import annotations

import struct
from itertools import pairwise

import pytest
from tests.support import CORPUS

from ouroboros.loaders.dwarf import Parameter, from_elf, read_dwarf


def test_reads_functions_names_ranges_and_typed_parameters() -> None:
    found = {function.name: function for function in from_elf(CORPUS / "dbg-x86_64" / "info.O0g")}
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
