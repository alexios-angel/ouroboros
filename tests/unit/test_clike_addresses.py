"""What the analysis takes a program of C source for: one laid out for a processor, whose every
number that is an address there is one, an address just outside an object too."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from tests.unit.test_addresses import said
from tests.unit.test_c_source import needs_clang, written

from ouroboros.analysis.objects import object_at
from ouroboros.analysis.session import Analysis
from ouroboros.dialects.pcode import ConstOp
from ouroboros.loaders.clang import GAP
from ouroboros.passes.pcode.types import Addresses

SOURCE = """static int first[4] = {1, 2, 3, 4}; static char large[300000]; static short last = 5;
int f(int i) { return first[i - 1] + large[i] + last; }
int g(int i) { return "one"[i] + (i + 48)["another" - 48]; }"""
# An object, how far from where it begins an address is, and which object that is one of.
BESIDE = [
    ("first", 0, "first"),
    ("first", 15, "first"),
    ("first", 16, "first"),
    ("first", -4, "first"),
    ("first", -GAP, "first"),
    ("first", -GAP - 1, None),
    # What lies between two is of the nearer one.
    ("first", 16 + GAP // 2 - 100, "first"),
    ("large", -GAP // 2 + 100, "large"),
    # A large object has as much room after it as it is large, up to what is another's.
    ("large", 600_000 - GAP - 100, "large"),
    ("large", 600_000 - GAP + 100, "last"),
    ("last", 2 + GAP, "last"),
    ("last", 2 + GAP + 1, None),
    # A text has the same room, though others were read before it.
    ("text_1", -48, "text_1"),
]


@needs_clang
def test_c_source_is_laid_out_for_a_processor(tmp_path: Path) -> None:
    with written(tmp_path, SOURCE) as program:
        analysis = Analysis(program)
        assert analysis.conventions.stack_pointer == "RSP"
        analysis.close()
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        analysis.language.register("RSP")


@needs_clang
def test_an_address_beside_an_object_is_one_of_it(tmp_path: Path) -> None:
    with written(tmp_path, SOURCE) as program, closing(Analysis(program)) as analysis:
        starts = {symbol.name: symbol.address for symbol in program.symbols()}
        places = [(starts[name] + far, wanted) for name, far, wanted in BESIDE]
        found = [object_at(analysis, address) for address, _ in places]
        assert [one and one.name for one in found] == [wanted for _, wanted in places]
        # A small number below zero is none, and is not looked up as one.
        assert object_at(analysis, (1 << 64) - 4) is None
        # A program of machine code has no more than the memory it says it has.
        analysis.frontend = "machine"
        inside = {("first", 0), ("first", 15)}
        found = [object_at(analysis, address) for address, _ in places]
        assert [bool(one) for one in found] == [(name, far) in inside for name, far, _ in BESIDE]
        analysis.frontend = "c"


@needs_clang
def test_a_number_that_is_an_address_in_c_source_is_one(tmp_path: Path) -> None:
    with written(tmp_path, SOURCE) as program, closing(Analysis(program)) as analysis:
        function, symbol = program.function_named("f"), program.symbol_named("first")
        assert function is not None and symbol is not None
        known, first = Addresses.of(analysis, function.entry), symbol.address
        for far in (-4, 0, 8, 16):
            made = known.symbol(ConstOp.of(first + far, 8).result, with_text=True)
            assert made is not None and said(made) == ("first", far, None)
        for number in (5, first - 2 * GAP):
            assert known.symbol(ConstOp.of(number, 8).result, with_text=True) is None
