"""What an address is of that lies between the objects of a program."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tests.unit.test_addresses import said

from ouroboros.analysis.objects import counted_from, ended_at, object_at
from ouroboros.db.program import ProgramDB
from ouroboros.dialects.pcode import ConstOp
from ouroboros.passes.pcode.types import Addresses

# Where a program has data that is only read, and data that is written, with two objects in
# each: one of 4 bytes, and one that begins 0x20 bytes on.
READ, WRITTEN = 0x1000, 0x2000
OBJECTS = {READ: ("few", "many"), WRITTEN: ("count", "line")}


@pytest.mark.parametrize(
    ("address", "made", "wanted"),
    [
        # `line - 1`, which is in what fills the gap before `line`.
        (WRITTEN + 0x1F, True, ("line", -1)),
        # Right after an object is its end, and further on is nearer to it than to the next.
        (WRITTEN + 6, True, ("DAT_00002004", 2)),
        # A number no code makes as an address may be any.
        (WRITTEN + 0x1F, False, ("DAT_00002004", 0x1B)),
        # What is only read may have a constant there, which has no name.
        (READ + 0x1F, True, ("DAT_00001004", 0x1B)),
        # An address in an object is of that one.
        (WRITTEN + 3, True, ("count", 3)),
        (WRITTEN + 0x20, True, ("line", 0)),
        # So is the last byte of an array, where the next object begins right after it.
        (WRITTEN + 0x40, True, ("line", 0x20)),
    ],
)
def test_an_address_in_a_gap_is_counted_from_what_begins_after_it(
    tmp_path: Path, address: int, made: bool, wanted: tuple[str, int]
) -> None:
    with ProgramDB(tmp_path / "gap.ouro") as program:
        for start, (first, second) in OBJECTS.items():
            program.add_segment(first, start, 0x60, 0, 0, writable=start == WRITTEN)
            program.add_symbol(start, first, "object", 4)
            program.add_symbol(start + 0x20, second, "object", 0x21)
            program.add_symbol(start + 0x41, f"after_{second}", "object", 4)
        analysis: Any = SimpleNamespace(program=program, frontend="p-code", laid_out={})
        known = Addresses(program, lambda at: object_at(analysis, at))
        known.made |= {address} if made else set()
        known.counted_from = lambda at, step, letter: counted_from(
            analysis, at, step, known.made, by_letter=letter
        )
        symbol = known.symbol(ConstOp.of(address, 8).result, False)
    assert symbol is not None and said(symbol)[:2] == wanted


@pytest.mark.parametrize(
    ("address", "made", "wanted"),
    [
        # The end of memory, which no reference is kept to, as there is nothing there.
        (WRITTEN + 0x80, False, ("stack", 0x20)),
        # The end of an array with a gap after it.
        (WRITTEN + 0x20, True, ("queue", 0x20)),
        # The same number, which no code makes as an address.
        (WRITTEN + 0x20, False, ("DAT_00002020", 0)),
        # An address further on is in no array.
        (WRITTEN + 0x24, True, ("DAT_00002020", 4)),
    ],
)
def test_the_end_of_an_array_is_counted_from_its_start(
    tmp_path: Path, address: int, made: bool, wanted: tuple[str, int]
) -> None:
    with ProgramDB(tmp_path / "end.ouro") as program:
        program.add_segment(".bss", WRITTEN, 0x80, 0, 0, writable=True)
        program.add_symbol(WRITTEN, "queue", "object", 0x20)
        program.add_symbol(WRITTEN + 0x60, "stack", "object", 0x20)
        analysis: Any = SimpleNamespace(program=program, frontend="p-code", laid_out={})
        known = Addresses(program, lambda at: object_at(analysis, at))
        known.ended_at = lambda at: ended_at(analysis, at)
        known.made |= {address} if made else set()
        symbol = known.symbol(ConstOp.of(address, 8).result, False)
        # Past the end of memory there is no address at all.
        assert known.symbol(ConstOp.of(WRITTEN + 0x81, 8).result, False) is None
    assert symbol is not None and said(symbol)[:2] == wanted
