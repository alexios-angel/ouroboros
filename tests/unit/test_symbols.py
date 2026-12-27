"""Symbols as a script for Ghidra makes and reads them (`SymbolTable` of `api/symbol_table.py`,
`api/ghidra/objects.py`): what Ghidra's own goldens do not show."""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from tests.support import DATA_BASE

from ouroboros.api.export import write
from ouroboros.api.flat import FlatProgramAPI
from ouroboros.api.ghidra.addresses import Address, AddressSet
from ouroboros.api.ghidra.errors import AddressFormatException, MemoryAccessException
from ouroboros.api.ghidra.evaluator import evaluate
from ouroboros.api.ghidra.objects import Objects
from ouroboros.api.ghidra.program import Program
from ouroboros.api.ghidra.symbols import SourceType, SymbolTable, SymbolType
from ouroboros.api.java import ConcurrentModificationException, UnsupportedOperationException
from ouroboros.core.registry import registry
from ouroboros.db import schema
from ouroboros.db.program import LIBRARY
from ouroboros.loaders.common import load_binary

# At 0, a call of 0x10; at 5, an instruction of 11 bytes (`mov qword ptr [rip], 0`); at
# 0x10, a return; after it, bytes that are no code; at 0x17, a call through a register.
CODE = bytes.fromhex("e80b00000048c7050000000000000000c3ccccccccccccffd0c3")
CALL, STORE, CALLEE, PAD = DATA_BASE, DATA_BASE + 5, DATA_BASE + 0x10, DATA_BASE + 0x11
THROUGH = DATA_BASE + 0x17
# At 0, `jmp 8`; at 8, `mov eax, 1; ret`.
JUMP = bytes.fromhex("e903000000ccccccb801000000c3")


def loaded(folder: Path, code: bytes = CODE) -> Path:
    """`code` loaded raw at `DATA_BASE` as x86-64."""
    binary = folder / "code.bin"
    binary.write_bytes(code)
    project = folder / "code.ouro"
    options: dict[str, str | int] = {"language": "x86:LE:64:default", "base": DATA_BASE}
    load_binary(binary, project, "raw", options).close()
    return project


def table(api: FlatProgramAPI) -> SymbolTable:
    return Program(api.currentProgram).getSymbolTable()


def at(api: FlatProgramAPI, address: int) -> Address:
    """`address` as a script's `toAddr` gives it: a number is a namespace's ID to
    `getSymbols`, as PyGhidra passes it to Java."""
    found = Objects(api.currentProgram).toAddr(address)
    assert found is not None
    return found


def names(symbols: Any) -> list[str]:
    return [str(one) for one in symbols]


def exported(api: FlatProgramAPI) -> dict[str, list[dict[str, Any]]]:
    """The program as `ouro export --format json` writes it."""
    out = io.StringIO()
    write(api.analysis, "json", out)
    return json.loads(out.getvalue())


# The names Ghidra makes for places.


def test_a_place_inside_an_instruction_is_named_from_where_it_starts(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        for apart in (2, 10):
            api.createMemoryReference(CALL, STORE + apart, "data")
        # Ten bytes in or more are counted in hexadecimal, as Ghidra counts them.
        assert api.getSymbolAt(STORE + 2).name == f"LAB_{STORE:08x}+2"
        assert api.getSymbolAt(STORE + 10).name == f"LAB_{STORE:08x}+0xa"
        # A name Ghidra makes for where the instruction starts is not taken.
        api.createMemoryReference(CALLEE, STORE, "call")
        assert api.getSymbolAt(STORE).name == f"SUB_{STORE:08x}"
        assert api.getSymbolAt(STORE + 2).name == f"LAB_{STORE:08x}+2"
        api.createLabel(STORE, "store", False)
        assert api.getSymbolAt(STORE + 2).name == "store+2"


def test_a_place_is_named_by_the_strongest_reference_to_it(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        for at, kinds, prefix in (
            (PAD, ["data"], "DAT_"),
            (PAD + 1, ["slot"], "DAT_"),
            (PAD + 2, ["jump"], "LAB_"),
            (PAD + 3, ["tailcall"], "LAB_"),
            (PAD + 4, ["call"], "SUB_"),
            (PAD + 5, ["data", "jump"], "LAB_"),
            # An instruction is a label unless a call goes to it.
            (STORE, ["data"], "LAB_"),
        ):
            for kind in kinds:
                api.createMemoryReference(CALLEE, at, kind)
            assert api.getSymbolAt(at).name == f"{prefix}{at:08x}"


def test_a_call_refers_to_nothing_where_it_comes_back(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        # The disassembler notes the address the call saves, which Ghidra does not.
        assert [xref.kind for xref in api.program.xrefs_to(STORE)] == ["data"]
        assert api.getReferencesTo(STORE) == [] and api.getSymbolAt(STORE) is None
        assert not table(api).hasSymbol(STORE)
        assert [xref.target for xref in api.getReferencesFrom(CALL)] == [CALLEE]
        assert api.getReference(CALL, STORE) is None
        # A call through a register saves where it comes back to as well.
        assert api.disassemble(THROUGH)
        assert [xref.kind for xref in api.program.xrefs_to(THROUGH + 2)] == ["data"]
        assert api.getReferencesFrom(THROUGH) == []
        # Other references from a call, of another kind there, or from what is no call, stay.
        api.createMemoryReference(CALL, CALL + 2, "data")
        api.createMemoryReference(CALL, STORE, "jump")
        api.createMemoryReference(STORE, CALLEE, "data")
        assert [xref.kind for xref in api.getReferencesTo(STORE)] == ["jump"]
        assert [xref.target for xref in api.getReferencesFrom(CALL)] == [CALL + 2, STORE, CALLEE]
        assert [xref.source for xref in api.getReferencesTo(CALLEE)] == [CALL, STORE]


def test_a_name_ghidra_makes_finds_the_place_it_names(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = f"SUB_{CALLEE:08x}"
        assert [symbol.address for symbol in api.getSymbols(made)] == [CALLEE]
        assert evaluate(Program(api.currentProgram), made) == CALLEE
        found = table(api).getSymbol(made, CALLEE, None)
        assert found is not None and found.isDynamic()
        assert table(api).getSymbol(made, CALL, None) is None
        for other in (f"LAB_{CALLEE:08x}", f"SUB_{CALLEE:08x}_", "SUB_zz", f"SUB_{1 << 64:x}"):
            assert api.getSymbols(other) == []
        # Ghidra's getSymbolAt(address, name) looks only among the symbols kept there.
        assert api.getSymbolAt(CALLEE, made) is None
        # A place with a label of its own is no longer named so.
        api.createLabel(CALLEE, "callee", False)
        assert api.getSymbols(made) == [] and evaluate(Program(api.currentProgram), made) is None


def test_a_label_may_take_a_name_of_the_form_ghidra_makes(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        made = f"SUB_{CALLEE:08x}"
        # Kept at the place it names, it is found once.
        api.createLabel(CALLEE, made)
        assert [symbol.address for symbol in api.getSymbols(made)] == [CALLEE]
        assert api.removeSymbol(CALLEE, made)
        # Kept elsewhere while Ghidra names the place so, it is found where it is kept; in a
        # namespace, the place Ghidra names so is found as well.
        assert api.disassemble(CALL)
        api.createLabel(STORE, made, False)
        assert [one.getAddress().getOffset() for one in table(api).getSymbols(made)] == [STORE]
        assert [symbol.address for symbol in api.getSymbols(made)] == [STORE, CALLEE]
        # A function named as Ghidra names it is found once too.
        assert api.createFunction(CALL) is not None
        assert [symbol.address for symbol in api.getSymbols(f"FUN_{CALL:08x}")] == [CALL]


def test_a_label_of_the_name_ghidra_makes_for_its_place_is_the_made_symbol(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        # Ghidra's createLabel gives back the symbol of that name there, and the made one
        # is found by its name (`SymbolManager.getSymbol`), so no label is made.
        found = api.createLabel(CALLEE, f"SUB_{CALLEE:08x}", False)
        assert found.dynamic and table(api).getUserSymbols(CALLEE) == []


# A made symbol as a script holds it.


def test_a_made_symbol_is_named_as_its_place_is_now_and_goes_when_a_label_comes(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createMemoryReference(CALLEE, PAD, "data")
        made = table(api).getPrimarySymbol(PAD)
        assert made is not None and made.isDynamic() and str(made) == f"DAT_{PAD:08x}"
        # Ghidra names a dynamic symbol anew once the program has changed (SymbolDB.getName,
        # doGetName), from the strongest reference to its place now.
        api.createMemoryReference(CALL, PAD, "call")
        assert str(made) == f"SUB_{PAD:08x}"
        # Ghidra's createLabel deletes the dynamic symbol of the place it names
        # (SymbolManager.createLabel, deleteDynamicSymbol), which stays a made one.
        api.createLabel(PAD, "pad", False)
        assert made.isDeleted() and made.isDynamic()
        with pytest.raises(ConcurrentModificationException, match=r"Object has been deleted\."):
            made.setName("named", SourceType.USER_DEFINED)


def test_a_made_symbol_is_not_deleted_when_its_last_reference_goes(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        reference = api.createMemoryReference(CALLEE, PAD, "data")
        made = table(api).getPrimarySymbol(PAD)
        assert made is not None and made.isDynamic()
        api.removeReference(reference)
        assert table(api).getPrimarySymbol(PAD) is None and not table(api).hasSymbol(PAD)
        # Ghidra's ReferenceDBManager.removeReference leaves the symbol cache alone, so the
        # dynamic symbol is neither deleted (DbCache.delete) nor refreshed (DbObject.isDeleted
        # refreshes only after DbCache.invalidate); its name says nothing refers there.
        assert not made.isDeleted() and str(made) == f"UNK_{PAD:08x}"


def test_a_made_symbol_kept_past_its_program_is_still_not_deleted(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = table(api).getPrimarySymbol(CALLEE)
        assert made is not None and made.isDynamic()
    # A made symbol has no record, so deleting it gives false before anything is written
    # (`SymbolDB.delete`): it asks nothing of the program, which is closed by now.
    assert not made.delete()


def test_a_made_symbol_named_is_a_label_for_each_object_of_it(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        one, two = table(api).getPrimarySymbol(CALLEE), table(api).getPrimarySymbol(CALLEE)
        assert one is not None and two is not None and one == two
        # Ghidra's cache gives each holder the one object for the place, which its setName
        # makes a label kept there.
        one.setName("callee", SourceType.USER_DEFINED)
        assert str(two) == "callee" and not two.isDynamic() and not two.isDeleted()
        assert one == two and table(api).getUserSymbols(CALLEE) == [one]
        assert two.delete() and one.isDeleted()
        # The place, referred to still, has a new made symbol, which no old object is.
        again = table(api).getPrimarySymbol(CALLEE)
        assert again is not None and again.isDynamic() and not again.isDeleted()


def test_a_made_symbol_a_function_comes_to_is_deleted_and_named_for_it(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = table(api).getPrimarySymbol(CALLEE)
        assert made is not None and str(made) == f"SUB_{CALLEE:08x}"
        assert api.createFunction(CALLEE, "callee") is not None
        # Ghidra deletes it (`createMemoryFunctionSymbol`), and names a dynamic symbol at a
        # function's entry by `FUN_` (`getDynamicInstructionName`).
        assert made.isDeleted() and str(made) == f"FUN_{CALLEE:08x}"
        # Nor is it the function's symbol, which is of another type (`SymbolDB.equals`).
        function = table(api).getPrimarySymbol(CALLEE)
        assert function is not None and made != function


def test_a_made_symbol_a_label_came_to_stays_deleted_when_the_label_goes(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = table(api).getPrimarySymbol(CALLEE)
        assert made is not None and made.isDynamic()
        # Ghidra deletes it as the label comes (`deleteDynamicSymbol`), whether it is asked
        # of then or not, and its cache makes the place a new one once the label goes.
        api.createLabel(CALLEE, "callee", False)
        assert api.removeSymbol(CALLEE, "callee")
        again = table(api).getPrimarySymbol(CALLEE)
        assert again is not None and again.isDynamic() and not again.isDeleted()
        assert made.isDeleted()


def test_a_made_symbol_a_function_came_to_stays_deleted_when_the_function_goes(
    tmp_path: Path,
):
    # At 0, a jump to 0x10; at 0x10, a return.
    jump = bytes.fromhex("eb0e") + b"\xcc" * 14 + bytes.fromhex("c3")
    with FlatProgramAPI(loaded(tmp_path, jump)) as api:
        assert api.disassemble(CALL)
        made = table(api).getPrimarySymbol(CALLEE)
        assert made is not None and str(made) == f"LAB_{CALLEE:08x}"
        # The function a thunk passes to is made with it, and Ghidra deletes the dynamic symbol
        # of each place a function is made at (`createMemoryFunctionSymbol`).
        assert api.createFunction(CALL) is not None
        assert api.getFunctionAt(CALLEE) is not None
        api.removeFunctionAt(CALLEE)
        assert api.getFunctionAt(CALLEE) is None and api.getFunctionAt(CALL) is None
        assert made.isDeleted()
        made = table(api).getPrimarySymbol(CALLEE)
        assert made is not None and made.isDynamic() and not made.isDeleted()
        assert api.createFunction(CALLEE) is not None
        api.removeFunctionAt(CALLEE)
        assert made.isDeleted()


def test_a_made_symbol_stays_where_labels_came_while_nothing_referred_to_its_place(
    tmp_path: Path,
):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = table(api).getPrimarySymbol(CALLEE)
        assert made is not None and made.isDynamic()
        for reference in api.getReferencesTo(CALLEE):
            api.removeReference(reference)
        # With nothing referring to the place, Ghidra's createLabel finds no dynamic symbol
        # there to delete; once a label is there, the next finds the label primary.
        api.createLabel(CALLEE, "a", False)
        api.createMemoryReference(CALL, CALLEE, "call")
        api.createLabel(CALLEE, "b", False)
        assert api.removeSymbol(CALLEE, "a") and api.removeSymbol(CALLEE, "b")
        assert not made.isDeleted() and str(made) == f"SUB_{CALLEE:08x}"


def test_a_made_symbol_given_the_name_its_place_has_now_stays_made(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createMemoryReference(THROUGH, STORE, "data")
        made = table(api).getPrimarySymbol(STORE)
        assert made is not None and str(made) == f"LAB_{STORE:08x}"
        api.createMemoryReference(CALLEE, STORE, "call")
        # Ghidra's setName returns where the name is the one the symbol has
        # (`SymbolDB.doSetNameAndNamespace`), a dynamic one's being its place's now.
        made.setName(f"SUB_{STORE:08x}", SourceType.USER_DEFINED)
        assert made.isDynamic() and not made.isDeleted()
        assert table(api).getUserSymbols(STORE) == []


def test_a_walk_of_every_symbol_gives_the_made_one_it_holds_before_a_label_made_since(
    tmp_path: Path,
):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createLabel(CALL, "a", False)
        seen = []
        for symbol in table(api).getAllSymbols(True):
            seen.append((str(symbol), symbol.isDeleted()))
            if str(symbol) == "a":
                api.createLabel(CALLEE, "c", False)
        # Ghidra's walk holds the next made symbol it found (`IncludeDynamicSymbolIterator`):
        # the label made at its place deletes it, and of two at one place the made one goes
        # first.
        assert seen == [("a", False), (f"SUB_{CALLEE:08x}", True), ("c", False)]


# Symbols alike.


def test_symbols_of_one_program_at_two_places_are_not_equal(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createMemoryReference(THROUGH, STORE, "data")
        callee, store = table(api).getPrimarySymbol(CALLEE), table(api).getPrimarySymbol(STORE)
        assert callee is not None and store is not None
        assert callee.isDynamic() and store.isDynamic() and callee != store
        # Nor are labels of one name (`SymbolDB.equals` compares the addresses).
        for at in (CALLEE, STORE):
            api.createLabel(at, "twin", False)
        one, two = (table(api).getSymbol("twin", at, None) for at in (CALLEE, STORE))
        assert one is not None and two is not None and one != two


def test_made_symbols_of_two_programs_are_equal_by_name_and_place(tmp_path: Path):
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    with (
        FlatProgramAPI(loaded(tmp_path / "one")) as one,
        FlatProgramAPI(loaded(tmp_path / "two")) as two,
    ):
        for api in (one, two):
            assert api.disassemble(CALL)
        mine, theirs = table(one).getPrimarySymbol(CALLEE), table(two).getPrimarySymbol(CALLEE)
        assert mine is not None and theirs is not None and mine.isDynamic()
        assert str(mine) == str(theirs) == f"SUB_{CALLEE:08x}"
        # Ghidra's SymbolDB.equals compares name, address, type and parent symbol, and a
        # dynamic symbol has no parent symbol (getParentSymbol gives null without a record).
        assert mine == theirs and hash(mine) == hash(theirs)
        # Named otherwise, they are not.
        one.createMemoryReference(CALLEE, PAD, "data")
        two.createMemoryReference(CALLEE, PAD, "call")
        mine, theirs = table(one).getPrimarySymbol(PAD), table(two).getPrimarySymbol(PAD)
        assert mine is not None and theirs is not None
        assert (str(mine), str(theirs)) == (f"DAT_{PAD:08x}", f"SUB_{PAD:08x}")
        assert mine != theirs


def test_labels_of_two_programs_are_equal_by_name_and_place(tmp_path: Path):
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    with (
        FlatProgramAPI(loaded(tmp_path / "one")) as one,
        FlatProgramAPI(loaded(tmp_path / "two")) as two,
    ):
        # The first label each program keeps, at one place, under two names.
        one.createLabel(CALLEE, "alpha", False)
        two.createLabel(CALLEE, "beta", False)
        alpha, beta = table(one).getPrimarySymbol(CALLEE), table(two).getPrimarySymbol(CALLEE)
        assert str(alpha) == "alpha" and str(beta) == "beta"
        # Ghidra's SymbolDB.equals: an ID is the same symbol only in one program, and symbols
        # whose names differ are not equal.
        assert alpha != beta
        two.createLabel(CALLEE, "alpha", False)
        theirs = table(two).getSymbol("alpha", CALLEE, None)
        assert alpha == theirs
        # Python asks that equal objects hash alike, so a symbol hashes by its place; Ghidra's
        # hashes by its ID, which `ouro` has not.
        assert len({alpha, theirs}) == 1
        # A label and a function's symbol of one name and place are not equal: they are of
        # two types.
        one.createLabel(STORE, "store", False)
        assert two.createFunction(STORE, "store") is not None
        label, function = table(one).getPrimarySymbol(STORE), table(two).getPrimarySymbol(STORE)
        assert label is not None and function is not None
        assert str(label) == str(function) == "store" and label != function
        # A label and a made symbol of one name and place are not equal either: the made one
        # has no parent symbol, where the label's is the global namespace's.
        made = f"DAT_{PAD:08x}"
        one.createLabel(PAD, made, False)
        two.createMemoryReference(CALLEE, PAD, "data")
        label, dynamic = table(one).getPrimarySymbol(PAD), table(two).getPrimarySymbol(PAD)
        assert label is not None and dynamic is not None and dynamic.isDynamic()
        assert str(label) == str(dynamic) == made and label != dynamic


# Labels, and which is primary.


def test_the_label_made_primary_last_is_the_primary_one(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        api.createLabel(STORE, "a", False)
        api.createLabel(STORE, "b", True)
        api.createLabel(STORE, "c", True)
        # CodeSymbol.setPrimary takes the mark from the old primary label.
        assert api.getSymbolAt(STORE).name == "c"
        # Ghidra's createLabel gives back the symbol its SetLabelPrimaryCmd made primary.
        made = api.createLabel(STORE, "d")
        assert made.name == "d" and made.primary


def test_a_label_already_primary_is_not_made_primary_again(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        api.createLabel(CALLEE, "first", False)
        label = table(api).getPrimarySymbol(CALLEE)
        assert label is not None and label.isPrimary()
        # CodeSymbol.setPrimary: a label that is primary already is not made so again.
        assert not label.setPrimary()
        second = table(api).createLabel(CALLEE, "second", SourceType.USER_DEFINED)
        assert not second.isPrimary()
        # Made primary once, the second time it is found primary already.
        assert second.setPrimary()
        assert second.isPrimary() and not second.setPrimary()
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["second", "first"]


def test_a_label_given_the_name_it_has_is_left_as_it_is(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        api.program.add_symbol(CALLEE, "twin", "object")
        twin = table(api).getPrimarySymbol(CALLEE)
        assert twin is not None and str(twin.getSource()) == "IMPORTED"
        # Ghidra returns before it looks for a duplicate when neither the name nor the
        # namespace changes, and so leaves the source as it was too.
        twin.setName("twin", SourceType.USER_DEFINED)
        assert str(twin) == "twin" and str(twin.getSource()) == "IMPORTED"
        # A label of memory is never named by DEFAULT: Ghidra takes it as ANALYSIS.
        twin.setName("b", SourceType.DEFAULT)
        assert str(twin) == "b" and str(twin.getSource()) == "ANALYSIS"


def test_deleting_a_label_that_is_not_primary_leaves_the_primary_one(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        for name in ("first", "second", "third"):
            api.createLabel(CALLEE, name, False)
        # Only a primary label that goes passes its place on to the last made of the others.
        assert api.removeSymbol(CALLEE, "second")
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["first", "third"]


def test_an_entry_point_stays_while_another_symbol_is_left_there(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        api.createLabel(CALLEE, "first", False)
        api.createLabel(CALLEE, "second", False)
        api.addEntryPoint(CALLEE)
        assert str(table(api).getPrimarySymbol(CALLEE)) == "first"
        # Ghidra's DeleteLabelCmd ends the entry point only where the primary symbol it
        # takes away is the only symbol there.
        assert api.removeSymbol(CALLEE, "first")
        assert str(table(api).getPrimarySymbol(CALLEE)) == "second"
        assert table(api).isExternalEntryPoint(CALLEE)


def test_a_name_kept_twice_at_a_place_is_one_symbol(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        # The ELF loader keeps a name twice where both of a file's symbol tables give it;
        # the first of the two is the one that counts.
        api.program.add_symbol(CALLEE, "twin", "object")
        api.createLabel(CALLEE, "other", False)
        api.program.add_symbol(CALLEE, "twin", "object")
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["twin", "other"]
        assert table(api).getNumSymbols() == 2
        assert evaluate(Program(api.currentProgram), "twin") == CALLEE
        twin = table(api).getPrimarySymbol(CALLEE)
        assert twin is not None and str(twin.getSource()) == "IMPORTED"
        twin.setName("renamed", SourceType.USER_DEFINED)
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["renamed", "other"]
        assert twin.delete()
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["other"]
        # A name read from debugging records is imported too, and so is that of a library's
        # variable.
        for place, kept in ((STORE, "dwarf"), (STORE + 1, LIBRARY)):
            api.program.add_symbol(place, "read", "object", 0, kept)
            read = table(api).getPrimarySymbol(place)
            assert read is not None and str(read.getSource()) == "IMPORTED"
        # A name the analysis gave a function, with no label to have it from, is its own.
        api.program.add_function(CALL, "found")
        found = table(api).getPrimarySymbol(CALL)
        assert found is not None and str(found.getSource()) == "ANALYSIS"


# Symbols deleted.


def test_a_deleted_label_is_not_changed(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        table(api).createLabel(CALLEE, "first", SourceType.USER_DEFINED)
        second = table(api).createLabel(CALLEE, "second", SourceType.USER_DEFINED)
        assert second.delete() and second.isDeleted()
        # Ghidra's CodeSymbol.setPrimary and SymbolDB's setName call checkDeleted first,
        # which refuses a deleted symbol before anything changes.
        for change in (second.setPrimary, lambda: second.setName("x", SourceType.ANALYSIS)):
            with pytest.raises(ConcurrentModificationException, match=r"Object has been deleted\."):
                change()
        assert not second.delete()
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["first"]


def test_removing_a_made_symbol_keeps_nothing_a_failed_rename_left(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        # A function with no code at its entry, as Ghidra makes one (its body is the entry).
        empty = api.createFunction(PAD)
        assert empty is not None
        symbols = table(api)
        gone = symbols.createLabel(STORE, "x", SourceType.USER_DEFINED)
        symbols.createLabel(THROUGH, "z", SourceType.USER_DEFINED)
        assert gone.delete()
        symbols.createLabel(STORE, "x", SourceType.USER_DEFINED)
        # Ghidra refuses to rename a deleted symbol and changes nothing
        # (`SymbolDB.doSetNameAndNamespace` begins with `checkDeleted`).
        with pytest.raises(ConcurrentModificationException):
            gone.setName("y", SourceType.USER_DEFINED)
        # A made symbol is not removed (`DeleteLabelCmd`: a dynamic symbol is refused).
        assert not api.removeSymbol(CALLEE, f"SUB_{CALLEE:08x}")
        # Decompiling changes no symbol, whether it works or not.
        with contextlib.suppress(Exception):
            api.decompileFunction(empty)
        assert names(symbols.getSymbols(at(api, STORE))) == ["x"]


def test_removing_a_symbol_takes_it_as_it_is_now(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        api.createLabel(STORE, "old", False)
        held = table(api).getPrimarySymbol(STORE)
        other = table(api).getPrimarySymbol(STORE)
        assert held is not None and other is not None
        # Renamed through another handle: Ghidra's symbol is its record, read again when used.
        other.setName("new", SourceType.USER_DEFINED)
        assert table(api).removeSymbolSpecial(held)
        assert table(api).getSymbols(at(api, STORE)) == [] and held.isDeleted()


# Functions' symbols.


def test_deleting_a_function_s_symbol_takes_the_function_and_leaves_its_name(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createFunction(CALLEE, "callee")
        symbol = table(api).getPrimarySymbol(CALLEE)
        assert symbol is not None and symbol.delete() and symbol.isDeleted()
        assert api.getFunctionAt(CALLEE) is None
        left = table(api).getPrimarySymbol(CALLEE)
        assert left is not None and str(left) == "callee" and not left.isDynamic()
        # A function's symbol is never made primary (`SymbolDB.setPrimary`), deleted or not;
        # renaming a deleted one is refused.
        assert not symbol.setPrimary()
        with pytest.raises(ConcurrentModificationException):
            symbol.setName("again", SourceType.USER_DEFINED)


def test_a_deleted_function_s_symbol_is_not_the_one_made_for_its_place(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createFunction(CALLEE)
        symbol = table(api).getPrimarySymbol(CALLEE)
        assert symbol is not None and str(symbol) == f"FUN_{CALLEE:08x}"
        assert symbol.delete()
        # With the name Ghidra made, no label is left (FunctionSymbol.delete), so the call to
        # the place has a dynamic symbol made for it; the function's own symbol is deleted.
        made = table(api).getPrimarySymbol(CALLEE)
        assert made is not None and made.isDynamic()
        assert symbol.isDeleted()


def test_renaming_a_function_s_symbol_renames_the_function(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createFunction(CALLEE, "callee")
        symbol = table(api).getPrimarySymbol(CALLEE)
        assert symbol is not None
        # Ghidra's function symbol keeps the function's name, so the function takes the new
        # one and no label is made beside it.
        symbol.setName("renamed", SourceType.USER_DEFINED)
        function = api.getFunctionAt(CALLEE)
        assert function is not None and function.name == "renamed"
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["renamed"]


def test_a_function_named_from_default_or_as_ghidra_names_it(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createFunction(CALLEE, None)
        function = Program(api.currentProgram).getFunctionManager().getFunctionAt(CALLEE)
        # FunctionSymbol.validateNameSource: DEFAULT with a name of its own is ANALYSIS.
        function.setName("callee", SourceType.DEFAULT)
        assert function.getName() == "callee"
        assert str(function.getSymbol().getSource()) == "ANALYSIS"
        # The name Ghidra makes, from any source, is that name from DEFAULT, which is not
        # checked against a label of that name.
        made = f"FUN_{CALLEE:08x}"
        api.createLabel(CALLEE, made, False)
        function.setName(made, SourceType.USER_DEFINED)
        assert function.getName() == made
        assert str(function.getSymbol().getSource()) == "DEFAULT"


def test_a_function_named_as_a_label_there_keeps_the_label_s_source(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        table(api).createLabel(CALLEE, "callee", SourceType.IMPORTED)
        # Ghidra's createMemoryFunctionSymbol promotes the label of the function's name,
        # and the function's symbol takes that label's source.
        assert api.createFunction(CALLEE, "callee") is not None
        symbol = table(api).getPrimarySymbol(CALLEE)
        assert symbol is not None and symbol.getSymbolType() is SymbolType.FUNCTION
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["callee"]
        assert str(symbol.getSource()) == "IMPORTED"


def test_a_function_renamed_by_a_script_is_kept_as_a_script_s_label_is(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createFunction(CALLEE)
        # The function has the name Ghidra makes, so the label renames it.
        api.createLabel(CALLEE, "renamed")
        api.createLabel(STORE, "label")
        kept = exported(api)
        sources = {row["name"]: row["source"] for row in kept["symbols"] + kept["functions"]}
        # One source is written one way, whether a label or a function has the name.
        assert sources["renamed"] == sources["label"]


def test_a_label_made_primary_at_a_function_is_kept_no_more(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createFunction(CALLEE, "f")
        # Ghidra deletes the label and gives the function its name, then puts the function's
        # old name back as a label (SetLabelPrimaryCmd).
        api.createLabel(CALLEE, "b")
        rows = exported(api)["symbols"]
        assert [row["name"] for row in rows if row["address"] == CALLEE] == ["f"]


def test_a_label_made_primary_over_a_function_named_as_ghidra_names_it_keeps_no_label_of_that_name(
    tmp_path: Path,
):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createLabel(CALLEE, "first", False)
        api.createLabel(CALLEE, "second", False)
        assert api.createFunction(CALLEE) is not None
        own = table(api).getPrimarySymbol(CALLEE)
        assert own is not None
        # With no name, the function has the one Ghidra makes, and the other label stays.
        own.setName(None, SourceType.USER_DEFINED)
        made = f"FUN_{CALLEE:08x}"
        assert names(table(api).getSymbols(at(api, CALLEE))) == [made, "second"]
        # SetLabelPrimaryCmd keeps the function's old name as a label only where it was not
        # the name Ghidra made.
        assert api.createLabel(CALLEE, "second", True).name == "second"
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["second"]


def test_a_function_whose_name_is_taken_away_takes_the_first_label_made_there(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        for name in ("first", "second", "third"):
            api.createLabel(CALLEE, name, False)
        assert api.createFunction(CALLEE) is not None
        # removeSymbolSpecial gives the function the first label that is not primary.
        assert api.removeSymbol(CALLEE, "first")
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["second", "third"]


def test_the_label_a_function_takes_its_name_from_is_deleted(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createLabel(CALLEE, "first", False)
        api.createLabel(CALLEE, "second", False, "IMPORTED")
        assert api.createFunction(CALLEE) is not None
        taken = table(api).getSymbol("second", CALLEE, None)
        assert api.removeSymbol(CALLEE, "first")
        # removeSymbolSpecial deletes the label whose name the function takes, and the
        # function takes its source too; a deleted symbol is not renamed.
        assert taken is not None and taken.isDeleted()
        with pytest.raises(ConcurrentModificationException):
            taken.setName("renamed", SourceType.USER_DEFINED)
        own = table(api).getPrimarySymbol(CALLEE)
        assert own is not None and names(table(api).getSymbols(at(api, CALLEE))) == ["second"]
        assert str(own.getSource()) == "IMPORTED"
        # The label is gone from the program, not only hidden behind the function's name.
        rows = exported(api)["symbols"]
        assert [row["name"] for row in rows if row["address"] == CALLEE] == []


def test_a_default_thunk_s_symbol_has_the_name_of_the_function_it_thunks(tmp_path: Path):
    # At 0, `jmp 8`; at 8, `mov eax, 1; ret`.
    with FlatProgramAPI(loaded(tmp_path, bytes.fromhex("e903000000ccccccb801000000c3"))) as api:
        assert api.disassemble(DATA_BASE)
        api.createFunction(DATA_BASE + 8, "callee")
        api.createFunction(DATA_BASE)
        symbol = table(api).getPrimarySymbol(DATA_BASE)
        assert symbol is not None and str(symbol.getSymbolType()) == "Function"
        # Ghidra's FunctionSymbol.doGetName: a thunk with the name Ghidra makes goes by the
        # name of the function it thunks.
        assert symbol.getName() == "callee"


def test_a_function_given_a_blank_name_or_one_ghidra_makes_has_none(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = f"FUN_{CALLEE:08x}"
        # FunctionManagerDB.createFunction: a blank name, or one Ghidra keeps for the names it
        # makes (`isReservedDynamicLabelName`: a prefix, then an address of four digits or
        # more), is no name.
        blank = ("", " \t\u3000", "\x1c\x1f")
        made_names = ("SUB_1234", "LAB_0x00401000", "DAT_ram:1234", "UNK_1234__", "LAB_zz_1234")
        for name in (*blank, *made_names):
            function = api.createFunction(CALLEE, name)
            assert function is not None and function.name == made, name
            assert str(table(api).getPrimarySymbol(CALLEE).getSource()) == "DEFAULT"
            api.removeFunctionAt(CALLEE)
        # Anything else is the name: three digits, a name that starts with `_` or with no
        # prefix of Ghidra's, one that is no address, another space's or one past 64 bits; a
        # blank of Java's that is no white space to it, which Ghidra then refuses.
        kept = ("SUB_123", "_LAB_1234", "my_1234", "LAB_zz12", "LAB_other:1234", f"LAB_{1 << 64:x}")
        for name in kept:
            function = api.createFunction(CALLEE, name)
            assert function is not None and function.name == name
            api.removeFunctionAt(CALLEE)
        assert api.createFunction(CALLEE, "\u00a0") is None
        # With no name, the function takes the name of the primary label there.
        api.createLabel(STORE, "first", False)
        api.createLabel(STORE, "store", True)
        function = api.createFunction(STORE, f"LAB_{STORE:08x}")
        assert function is not None and function.name == "store"


def test_a_function_the_analysis_makes_takes_the_primary_label_s_name(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        # A name the file gives the place, then a label a script makes, not as the primary
        # one; and at another place the same, made the primary one.
        api.program.add_symbol(CALLEE, "loaded", "object")
        api.createLabel(CALLEE, "mine", False)
        api.program.add_symbol(STORE, "twin", "object")
        api.createLabel(STORE, "primary", True)
        assert [api.program.name_at(at) for at in (CALLEE, STORE)] == ["loaded", "primary"]
        assert api.disassemble(CALL)
        api.analyzeChanges()
        # Ghidra's analysis makes a function with no name, and a function made so takes the
        # name of the primary symbol there (SymbolManager.findSymbolToPromote).
        function = api.getFunctionAt(CALLEE)
        assert function is not None and function.name == "loaded"


# Finding symbols.


def test_symbols_of_a_name_come_by_place(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        # Made at the higher place first; Ghidra gives them in the order of their places,
        # as `getSymbols(name, namespace)` does for the global namespace.
        api.createLabel(STORE, "twice", False)
        api.createLabel(CALL, "twice", False)
        for found in (table(api).getSymbols("twice", None), table(api).getGlobalSymbols("twice")):
            assert [one.getAddress().getOffset() for one in found] == [CALL, STORE]


def test_user_symbols_are_those_kept_of_any_source_in_the_order_made(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        symbols = table(api)
        # The call names CALLEE, which keeps no symbol: Ghidra makes one for it, which has no
        # record and so is no user symbol (`SymbolManager.getUserSymbols`).
        assert names(symbols.getSymbols(at(api, CALLEE))) == [f"SUB_{CALLEE:08x}"]
        assert symbols.getUserSymbols(CALLEE) == []
        # A label kept there is one, whatever its source, in the order the labels were made,
        # the primary one where it falls.
        symbols.createLabel(CALLEE, "seen", SourceType.ANALYSIS)
        api.createLabel(CALLEE, "callee", True)
        assert names(symbols.getUserSymbols(CALLEE)) == ["seen", "callee"]
        assert names(symbols.getSymbols(at(api, CALLEE))) == ["callee", "seen"]


def test_the_namespace_of_a_symbol_is_the_global_one(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        symbol = table(api).getPrimarySymbol(CALLEE)
        assert symbol is not None
        # Ghidra's global namespace says it is the global one (SymbolUtilities'
        # `createPreferredLabelOrFunctionSymbol` asks it so of `getGlobalNamespace()`).
        assert symbol.getParentNamespace().isGlobal()
        assert Program(api.currentProgram).getGlobalNamespace().isGlobal()


def test_a_label_has_the_source_it_is_given(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        label = table(api).createLabel(CALLEE, "callee", SourceType.USER_DEFINED)
        # Ghidra's SymbolDB.getSource gives a SourceType, which a script compares with one.
        assert label.getSource() == SourceType.USER_DEFINED
        # `createLabel(address, name, namespace, source)`, None being the global namespace.
        made = table(api).createLabel(STORE, "seen", None, SourceType.ANALYSIS)
        assert str(made) == "seen" and str(made.getSource()) == "ANALYSIS"
        # `createLabel` as a script is given it, which hands `ouro` Ghidra's `SourceType`.
        create_label = Objects(api.currentProgram).method("createLabel", api.createLabel)
        made = create_label(PAD, "pad", False, SourceType.ANALYSIS)
        assert str(made) == "pad" and str(made.getSource()) == "ANALYSIS"
        # Ghidra's table has no `createLabel(address, name)`: a source is always given.
        with pytest.raises(TypeError):
            table(api).createLabel(THROUGH, "through")


# Walks over the table.


def test_a_walk_over_the_table_goes_on_while_the_script_deletes(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        for at, name in ((CALL, "a"), (STORE, "b"), (CALLEE, "c")):
            api.createLabel(at, name, False)
        seen = []
        for symbol in table(api).getSymbolIterator(True):
            seen.append(str(symbol))
            assert symbol.delete()
        assert seen == ["a", "b", "c"] and table(api).getNumSymbols() == 0


def test_a_walk_meets_what_is_made_ahead_of_it(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL) and api.disassemble(THROUGH)
        api.createLabel(CALL, "a", False)
        api.createLabel(STORE, "b", False)
        api.createLabel(CALLEE, "p", False)
        assert api.createFunction(THROUGH, "z") is not None
        seen = []
        for symbol in table(api).getSymbolIterator(True):
            seen.append(str(symbol))
            if str(symbol) == "a":
                # A label at a new place ahead of the walk comes, and two places ahead the
                # label goes and a function comes.
                api.createLabel(STORE + 2, "new", False)
                assert api.removeSymbol(CALLEE, "p")
                assert api.createFunction(CALLEE, "fn") is not None
            if str(symbol) == "b":
                # At the place the walk is at, a label made now is met too.
                api.createLabel(STORE, "b2", False)
        # Ghidra's walk reads its address index as it goes (SymbolManager's
        # SymbolRecordIterator over a DB index iterator that seeks again after a change).
        assert seen == ["a", "b", "b2", "new", "fn", "z"]
        back = []
        for symbol in table(api).getSymbolIterator(False):
            back.append(str(symbol))
            if str(symbol) == "fn":
                api.createLabel(CALL + 1, "behind", False)
        assert back == ["z", "fn", "new", "b2", "b", "behind", "a"]


def test_a_label_made_after_a_function_walks_after_it(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createLabel(STORE, "a", False)
        api.createFunction(CALLEE, "callee")
        # The label made before the function goes, so no label is newer than the function.
        assert api.removeSymbol(STORE, "a")
        api.createLabel(CALLEE, "b", False)
        # Ghidra numbers a new symbol after every one ever made (Table.getKey), the
        # function's own symbol too, and walks a place's symbols in that order.
        assert names(table(api).getSymbolIterator(True)) == ["callee", "b"]


def test_primary_symbols_are_walked_over_memory_and_back_from_its_end(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        for at, name in ((CALL, "a"), (STORE, "b"), (CALLEE, "c"), (STORE, "secondary")):
            api.createLabel(at, name, False)
        # A name the loader keeps past the end of memory is a symbol, but in no memory.
        far = DATA_BASE + 0x1000
        api.program.add_symbol(far, "far", "object")
        symbols = table(api)
        assert names(symbols.getSymbolIterator(True))[-1] == "far"
        # Ghidra walks its index of primary symbols over the memory, from an address over
        # the addresses up to the program's last (going back, down from that last one), or
        # over a set of addresses (`getPrimarySymbolIterator`).
        assert names(symbols.getPrimarySymbolIterator(True)) == ["a", "b", "c"]
        assert names(symbols.getPrimarySymbolIterator(False)) == ["c", "b", "a"]
        assert names(symbols.getPrimarySymbolIterator(STORE, True)) == ["b", "c"]
        assert names(symbols.getPrimarySymbolIterator(STORE, False)) == ["c", "b"]
        factory = Program(api.currentProgram).getAddressFactory()
        space = factory.getDefaultAddressSpace()
        within = factory.getAddressSet(space.getAddress(CALL), space.getAddress(STORE))
        within.add(space.getAddress(far))
        assert names(symbols.getPrimarySymbolIterator(within, True)) == ["a", "b", "far"]
        assert names(symbols.getPrimarySymbolIterator(within, False)) == ["far", "b", "a"]
        with pytest.raises(TypeError):
            symbols.getPrimarySymbolIterator()
        # With memory past it, the walk from an address meets the name outside memory, as
        # Ghidra's walks every address up to the program's last.
        api.createMemoryBlock("high", DATA_BASE + 0x2000, bytes(16), False)
        assert names(symbols.getPrimarySymbolIterator(STORE, True)) == ["b", "c", "far"]
        assert names(symbols.getPrimarySymbolIterator(STORE, False)) == ["far", "c", "b"]
        assert names(symbols.getPrimarySymbolIterator(True)) == ["a", "b", "c"]


# What makes a symbol the one it is: an ID Ghidra never gives twice (`Table.getKey`), and one
# object of it for every holder (`DbCache`), which answers as it last stood once deleted.


def test_a_deleted_label_stays_deleted_when_a_new_label_comes_to_its_place(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        api.createLabel(CALLEE, "first", False)
        api.createLabel(CALLEE, "second", False)
        second = table(api).getSymbol("second", CALLEE, None)
        assert second is not None and second.delete() and second.isDeleted()
        api.createLabel(CALLEE, "third", False)
        third = table(api).getSymbol("third", CALLEE, None)
        assert second.isDeleted() and str(second) == "second" and second != third


def test_a_walk_meets_a_label_made_where_it_is_after_the_one_there_was_deleted(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        api.createLabel(CALL, "a", False)
        api.createLabel(STORE, "b", False)
        seen = []
        for symbol in table(api).getSymbolIterator(True):
            seen.append(str(symbol))
            if str(symbol) == "b":
                assert symbol.delete()
                api.createLabel(STORE, "c", False)
        # "c" has a higher ID than "b" had, so the walk meets it after.
        assert seen == ["a", "b", "c"]


def test_a_deleted_function_s_symbol_is_not_the_symbol_of_a_new_function_there(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        assert api.createFunction(CALLEE, "one") is not None
        one = table(api).getPrimarySymbol(CALLEE)
        assert one is not None and str(one) == "one"
        api.removeFunctionAt(CALLEE)
        assert one.isDeleted()
        assert api.createFunction(CALLEE, "two") is not None
        two = table(api).getPrimarySymbol(CALLEE)
        assert one.isDeleted() and str(one) == "one" and one != two


def test_a_deleted_label_answers_with_its_last_name_source_and_primary(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        api.createLabel(STORE, "old", False)
        held = table(api).getPrimarySymbol(STORE)
        other = table(api).getPrimarySymbol(STORE)
        assert held is not None and other is not None
        other.setName("new", SourceType.ANALYSIS)
        assert other.delete()
        # One object: what one holder changed, the other sees, deleted or not.
        assert (str(held), str(held.getSource())) == ("new", "ANALYSIS")
        api.createLabel(CALLEE, "first", False)
        api.createLabel(CALLEE, "second", False)
        second = table(api).getSymbol("second", CALLEE, None)
        assert second is not None and second.setPrimary() and second.isPrimary()
        assert second.delete() and second.isPrimary()


# A thunk with no name of its own goes by the name of the function it thunks
# (`FunctionSymbol.doGetName`), and is found by that name only.


def test_a_default_thunk_s_symbol_is_found_by_the_name_ghidra_gives_it(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path, JUMP)) as api:
        assert api.disassemble(DATA_BASE)
        api.createFunction(DATA_BASE + 8, "callee")
        api.createFunction(DATA_BASE)
        made = f"FUN_{DATA_BASE:08x}"
        assert str(table(api).getPrimarySymbol(DATA_BASE)) == "callee"
        assert api.getSymbolAt(DATA_BASE, "callee") is not None
        assert api.getSymbolAt(DATA_BASE, made) is None
        # Its record has no name, and a name Ghidra makes is that of the place's primary
        # symbol only where that is the name (`getSymbolForDynamicName`).
        assert table(api).getSymbol(made, DATA_BASE, None) is None
        assert names(table(api).getSymbols(made)) == [] and api.getSymbols(made) == []
        # A place inside its first instruction is named from it.
        api.createMemoryReference(DATA_BASE + 8, DATA_BASE + 2, "data")
        assert str(table(api).getPrimarySymbol(DATA_BASE + 2)) == "callee+2"


def test_a_label_of_the_thunked_name_leaves_a_default_thunk_as_it_was(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path, JUMP)) as api:
        assert api.disassemble(DATA_BASE)
        api.createFunction(DATA_BASE + 8, "callee")
        api.createFunction(DATA_BASE)
        # `tryUpdatingDefaultFunction` renames it to the name it goes by already: no change.
        api.createLabel(DATA_BASE, "callee", False)
        symbol = table(api).getPrimarySymbol(DATA_BASE)
        assert symbol is not None and str(symbol.getSource()) == "DEFAULT"


def test_a_thunk_made_with_a_name_does_not_take_it(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path, JUMP)) as api:
        assert api.disassemble(DATA_BASE)
        api.createFunction(DATA_BASE + 8, "callee")
        # `CreateThunkFunctionCmd` names a thunk by the primary symbol at its entry, if any.
        assert api.createFunction(DATA_BASE, "mine") is not None
        manager = Program(api.currentProgram).getFunctionManager()
        assert manager.getFunctionAt(DATA_BASE).getName() == "callee"


def test_a_thunk_with_no_name_of_its_own_is_no_symbol_of_the_namespace(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path, JUMP)) as api:
        assert api.disassemble(DATA_BASE)
        api.createFunction(DATA_BASE + 8, "callee")
        api.createFunction(DATA_BASE)
        # `SymbolRecordIterator` leaves it out of a namespace's symbols.
        assert names(table(api).getSymbols(0)) == ["callee"]


# A label named as the name Ghidra makes for a function is a label like any other.


def test_a_label_of_the_default_function_name_stays_when_the_function_goes(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = f"FUN_{CALLEE:08x}"
        assert api.createFunction(CALLEE, "callee") is not None
        api.createLabel(CALLEE, made, False)
        function = Program(api.currentProgram).getFunctionManager().getFunctionAt(CALLEE)
        function.setName(made, SourceType.USER_DEFINED)
        api.removeFunctionAt(CALLEE)
        # A function named from `DEFAULT` leaves no label of its name, and the label is
        # left, now the primary one.
        assert names(table(api).getUserSymbols(CALLEE)) == [made]
        assert str(table(api).getPrimarySymbol(CALLEE).getSource()) == "USER_DEFINED"


def test_a_label_of_the_default_function_name_stays_when_the_function_is_renamed(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = f"FUN_{CALLEE:08x}"
        assert api.createFunction(CALLEE, "callee") is not None
        api.createLabel(CALLEE, made, False)
        function = Program(api.currentProgram).getFunctionManager().getFunctionAt(CALLEE)
        function.setName(made, SourceType.USER_DEFINED)
        function.setName("g", SourceType.USER_DEFINED)
        assert names(table(api).getUserSymbols(CALLEE)) == ["g", made]


def test_a_function_named_from_a_label_of_its_default_name_keeps_the_label_s_source(
    tmp_path: Path,
):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = f"FUN_{CALLEE:08x}"
        assert not api.createLabel(CALLEE, made, False).dynamic
        assert api.createFunction(CALLEE) is not None
        symbol = table(api).getPrimarySymbol(CALLEE)
        assert symbol is not None and str(symbol) == made
        assert str(symbol.getSource()) == "USER_DEFINED"
        # Not from `DEFAULT`, so the name comes back as a label when the function goes.
        api.removeFunctionAt(CALLEE)
        assert names(table(api).getUserSymbols(CALLEE)) == [made]


def test_a_function_takes_the_primary_label_s_name_whatever_it_starts_with(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createLabel(CALLEE, "$x", False)
        api.createLabel(CALLEE, "main", False)
        assert str(table(api).getPrimarySymbol(CALLEE)) == "$x"
        function = api.createFunction(CALLEE)
        assert function is not None and function.name == "$x"
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["$x", "main"]
        # A name of the form Ghidra makes is no name, so the same holds.
        api.createLabel(STORE, "$d", False)
        api.createLabel(STORE, "store", False)
        function = api.createFunction(STORE, f"LAB_{STORE:08x}")
        assert function is not None and function.name == "$d"
        # A label made primary by a script is the primary one among rows a loader added.
        api.program.add_symbol(THROUGH, "twin", "object")
        api.createLabel(THROUGH, "other", False)
        api.program.add_symbol(THROUGH, "twin", "object")
        api.createLabel(THROUGH, "$p", True)
        api.program.add_symbol(THROUGH, "later", "object")
        function = api.createFunction(THROUGH)
        assert function is not None and function.name == "$p"


def test_a_function_made_where_one_is_is_that_one_whatever_its_name(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        assert api.createFunction(CALL, "f") is not None
        # `handleExistingFunction` answers before any name is checked.
        found = api.createFunction(CALL, "bad name")
        assert found is not None and found.name == "f"


def test_a_name_of_ghidras_form_with_other_digits_is_no_name_for_a_function(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        # Java's `BigInteger` reads a digit of any script, and full-width ones too.
        assert api.createFunction(CALL, "SUB_\uff11\uff12\uff13\uff14") is not None
        symbol = table(api).getPrimarySymbol(CALL)
        assert symbol is not None and str(symbol) == f"FUN_{CALL:08x}"
        assert str(symbol.getSource()) == "DEFAULT"


def test_a_label_a_function_is_made_from_is_kept_no_more(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createLabel(CALLEE, "callee", False)
        assert api.createFunction(CALLEE, "callee") is not None
        rows = exported(api)["symbols"]
        assert [row["name"] for row in rows if row["address"] == CALLEE] == []


def test_a_label_made_primary_where_the_function_s_name_is_one_ghidra_refuses(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        # A name the loader kept that Ghidra's `validateName` refuses.
        api.program.add_symbol(CALLEE, "a b", "object")
        api.program.commit()
        function = api.createFunction(CALLEE)
        assert function is not None and function.name == "a b"
        # `SetLabelPrimaryCmd` deletes the label and gives the function its name before it
        # fails to make the old name a label; what it did stays, and nothing is raised.
        label = api.createLabel(CALLEE, "x", True)
        assert not label.primary and api.getFunctionAt(CALLEE).name == "x"
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["x"]
        with contextlib.suppress(Exception):
            api.decompileFunction(CALLEE)
        assert api.getFunctionAt(CALLEE).name == "x"


# Places Ghidra makes a symbol for.


def test_an_entry_point_with_no_label_has_a_made_symbol(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        assert not table(api).hasSymbol(STORE)
        # An entry point is referred to from outside, which names a place `EXT_`.
        api.addEntryPoint(STORE)
        made = table(api).getPrimarySymbol(STORE)
        assert made is not None and str(made) == f"EXT_{STORE:08x}"
        assert table(api).hasSymbol(STORE)


def test_a_name_ghidra_makes_inside_an_instruction_finds_nothing(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        api.createMemoryBlock("low", 0, CODE, False)
        assert api.disassemble(0)
        for label in ("a_b_", "a_"):
            api.createLabel(0, label, True)
            api.createMemoryReference(CALL, 2, "data")
            offcut = f"{label}+2"
            assert api.getSymbolAt(2).name == offcut
            # `parseDynamicName` reads no place from it: the part after its last `_` is
            # shorter than four.
            assert api.getSymbols(offcut) == []
            assert table(api).getSymbol(offcut, 2, None) is None
        api.createLabel(2, "a_+2", False)
        assert names(table(api).getUserSymbols(2)) == ["a_+2"]


# Walks.


def test_the_symbol_after_a_place_is_within_the_program(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        api.createLabel(CALL, "a", False)
        api.createLabel(DATA_BASE + 0x1000, "far", False)
        # `getSymbolAfter` walks up to the program's last address.
        assert api.getSymbolAfter(CALL) is None


def test_a_walk_of_all_symbols_meets_a_label_made_after_the_kept_ones_ran_out(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createLabel(CALL, "a", False)
        seen = []
        for symbol in table(api).getAllSymbols(True):
            seen.append(str(symbol))
            if symbol.isDynamic() and "z" not in seen:
                api.createLabel(THROUGH, "z", False)
        # Ghidra's walk of the kept symbols looks again each time it is asked.
        assert seen[0] == "a" and seen[-1] == "z" and len(seen) == 3


# Namespaces: `ouro` keeps every symbol in the global one.


def test_symbols_of_the_global_namespace_by_its_id(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        api.createLabel(CALLEE, "callee", False)
        api.createLabel(STORE, "store", False)
        program = Program(api.currentProgram)
        symbols, namespace = program.getSymbolTable(), program.getGlobalNamespace()
        # PyGhidra passes a number to `getSymbols(long namespaceID)`: the symbols of the
        # namespace with that ID, in the order of their IDs.
        assert names(symbols.getSymbols(namespace.getID())) == ["callee", "store"]
        assert names(symbols.getSymbols(namespace)) == ["callee", "store"]
        assert names(symbols.getSymbols(7)) == []


def test_a_namespace_other_than_the_global_one_is_refused(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        assert api.createFunction(CALLEE, "callee") is not None
        program = Program(api.currentProgram)
        # A function is a namespace in Ghidra, of its parameters, locals and labels.
        function = program.getFunctionManager().getFunctionAt(CALLEE)
        symbols = program.getSymbolTable()
        for ask in (
            lambda: symbols.getSymbols(function),
            lambda: symbols.getSymbols("callee", function),
            lambda: symbols.getSymbol("callee", CALLEE, function),
            lambda: symbols.getLabelOrFunctionSymbols("callee", function),
            lambda: symbols.createLabel(CALLEE, "x", function, SourceType.USER_DEFINED),
            lambda: api.getSymbols("callee", function),
            lambda: api.getSymbol("callee", function),
            lambda: api.createLabel(CALLEE, "x", function, True, "USER_DEFINED"),
        ):
            with pytest.raises(UnsupportedOperationException, match="global namespace"):
                ask()
        assert names(symbols.getSymbols(at(api, CALLEE))) == ["callee"]
        assert function.isGlobal() is False


# Writes a script made stay, whatever fails after them.


def test_what_a_script_clears_stays_cleared_when_a_decompile_then_fails(tmp_path: Path):
    high = 1 << 63
    for through_objects in (False, True):
        folder = tmp_path / str(through_objects)
        folder.mkdir()
        with FlatProgramAPI(loaded(folder)) as api:
            assert api.disassemble(CALL) and api.disassemble(THROUGH)
            empty = api.createFunction(PAD)
            assert empty is not None
            # A range past what a signed 64-bit number holds is in Ghidra's space, empty.
            if through_objects:
                space = Program(api.currentProgram).getAddressFactory().getDefaultAddressSpace()
                within = AddressSet(space.getAddress(THROUGH), space.getAddress(THROUGH + 2))
                within.add(space.getAddress(high), space.getAddress(high))
                Objects(api.currentProgram).method("clearListing", api.clearListing)(within)
            else:
                api.clearListing([(THROUGH, THROUGH + 2), (high, high + 1)])
            assert api.getInstructionAt(THROUGH) is None
            with contextlib.suppress(Exception):
                api.decompileFunction(empty)
            assert api.getInstructionAt(THROUGH) is None


def test_what_was_written_before_stays_when_a_unit_of_work_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        empty = api.createFunction(PAD)
        assert empty is not None
        # A write not committed is the caller's: a function that fails to decompile, or an
        # item of the analysis that fails, takes back its own work only.
        api.program.add_symbol(STORE, "before", "object")
        with contextlib.suppress(Exception):
            api.decompileFunction(empty)
        assert names(table(api).getUserSymbols(STORE)) == ["before"]

        def fail(analysis: object, address: int) -> None:
            raise RuntimeError("the item fails")

        api.program.add_symbol(STORE, "again", "object")
        monkeypatch.setattr(registry.get("analyzers", "function"), "run", fail)
        with pytest.raises(RuntimeError, match="the item fails"):
            api.createFunction(CALLEE)
        assert names(table(api).getUserSymbols(STORE)) == ["before", "again"]
        assert api.getFunctionAt(CALLEE) is not None


# Names of Ghidra's form, read as Java reads them.


def test_a_place_in_hexadecimal_is_read_as_java_reads_its_digits(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        space = Program(api.currentProgram).getAddressFactory().getDefaultAddressSpace()
        # Java's `Character.digit` takes `A` to `F` full width too, and no letter past them;
        # a character past 16 bits is two units to Java, neither of them a digit.
        assert space.getAddress("1000\uff21").getOffset() == 0x1000A
        for text in ("G000", "1000\U0001d7ce"):
            with pytest.raises(AddressFormatException, match="invalid address hex offset"):
                space.getAddress(text)


@pytest.mark.parametrize("name", ["_x_00010000", "00010000", "callee"])
def test_a_default_thunk_is_not_found_by_a_name_no_place_is_read_from(tmp_path: Path, name: str):
    with FlatProgramAPI(loaded(tmp_path, JUMP)) as api:
        assert api.disassemble(DATA_BASE)
        api.createFunction(DATA_BASE + 8, name)
        api.createFunction(DATA_BASE)
        symbol = table(api).getPrimarySymbol(DATA_BASE)
        assert symbol is not None and str(symbol) == name
        # The thunk's record has no name, and `parseDynamicName` reads no place from a name
        # that starts with `_`, has no `_`, or has no address after its last.
        assert table(api).getSymbol(name, DATA_BASE, None) is None


def test_a_name_of_ghidras_form_past_what_the_program_keeps_finds_nothing(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        # A place of the space past what a signed 64-bit number holds, where `ouro` keeps
        # nothing.
        name = f"LAB_{(1 << 64) - 1:x}"
        assert names(table(api).getSymbols(name)) == [] and api.getSymbols(name) == []


# A function named as Ghidra names one, beside a label of that name.


def test_a_label_of_the_name_ghidra_gives_a_function_is_a_symbol_beside_it(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = f"FUN_{CALLEE:08x}"
        assert api.createFunction(CALLEE, "callee") is not None
        api.createLabel(CALLEE, made, False)
        function = Program(api.currentProgram).getFunctionManager().getFunctionAt(CALLEE)
        function.setName(made, SourceType.USER_DEFINED)
        # The function has the name Ghidra makes, from `DEFAULT`, and the label has it too:
        # two symbols of one name, each counted.
        symbols = table(api)
        assert names(symbols.getSymbols(at(api, CALLEE))) == [made, made]
        assert symbols.getNumSymbols() == 2
        # The label is the symbol of that name a script finds and deletes; the function's
        # stays.
        own = symbols.getPrimarySymbol(CALLEE)
        assert own is not None and str(own.getSymbolType()) == "Function"
        assert api.removeSymbol(CALLEE, made)
        assert not own.isDeleted() and names(symbols.getSymbols(at(api, CALLEE))) == [made]


def test_a_label_made_at_a_function_named_from_a_label_of_ghidras_name_is_a_label(
    tmp_path: Path,
):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = f"FUN_{CALLEE:08x}"
        api.createLabel(CALLEE, made, False)
        assert api.createFunction(CALLEE) is not None
        # The function's name is the one Ghidra makes, but from the label, not `DEFAULT`, so
        # `createLabel` does not rename it (`tryUpdatingDefaultFunction`).
        api.createLabel(CALLEE, "x", False)
        assert names(table(api).getSymbols(at(api, CALLEE))) == [made, "x"]


def test_a_label_of_ghidras_name_made_primary_at_a_named_function_leaves_no_old_name(
    tmp_path: Path,
):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = f"FUN_{CALLEE:08x}"
        assert api.createFunction(CALLEE, "callee") is not None
        api.createLabel(CALLEE, made, False)
        # SetLabelPrimaryCmd gives the function the label's name, Ghidra's, so from
        # `DEFAULT`; the old name comes back as a label only beside a name of its own.
        api.createLabel(CALLEE, made, True)
        assert names(table(api).getSymbols(at(api, CALLEE))) == [made]


def made_from_label(api: FlatProgramAPI) -> Any:
    """The label `main` at CALLEE, which the analysis makes the function called there from."""
    main = table(api).createLabel(CALLEE, "main", SourceType.USER_DEFINED)
    assert api.disassemble(CALL)
    api.analyzeChanges()
    assert api.getFunctionAt(CALLEE).name == "main"
    return main


def test_a_label_the_analysis_makes_a_function_from_is_its_symbol(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        main = made_from_label(api)
        # Ghidra's createMemoryFunctionSymbol makes the label the function's symbol: the
        # label is deleted, and the symbols are the functions' (the entry point's too).
        assert main.isDeleted() and table(api).getNumSymbols() == 2
        # Renamed, the function keeps no label of its old name.
        functions = Program(api.currentProgram).getFunctionManager()
        functions.getFunctionAt(CALLEE).setName("g", SourceType.USER_DEFINED)
        assert names(table(api).getSymbols(at(api, CALLEE))) == ["g"]


def test_a_function_made_from_a_label_leaves_its_name_as_a_label_made_then(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        made_from_label(api)
        api.createLabel(CALLEE, "later", False)
        api.removeFunctionAt(CALLEE)
        assert names(table(api).getUserSymbols(CALLEE)) == ["later", "main"]


def test_functions_of_one_name_come_in_the_order_they_were_made(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL) and api.disassemble(THROUGH)
        assert api.createFunction(THROUGH, "f") is not None
        assert api.createFunction(CALLEE, "f") is not None
        symbols = table(api)
        # Ghidra numbers each function's symbol when it is made, and gives the symbols of a
        # name, and of a namespace, in the order of their numbers.
        for found in (symbols.getSymbols("f"), symbols.getSymbols(0)):
            assert [one.getAddress().getOffset() for one in found] == [THROUGH, CALLEE]
        first, second = symbols.getPrimarySymbol(THROUGH), symbols.getPrimarySymbol(CALLEE)
        assert first != second and second.getAddress().getOffset() == CALLEE


def test_functions_kept_before_their_symbols_were_numbered_each_have_a_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # A file of the version before symbols were numbered.
    monkeypatch.setattr(schema, "VERSION", 14)
    project = loaded(tmp_path)
    monkeypatch.undo()
    with contextlib.closing(sqlite3.connect(project)) as db:
        db.execute(
            "INSERT INTO symbols (address, name, kind, source) VALUES (?, ?, 'label', 'user')",
            (CALLEE, "label"),
        )
        db.executemany(
            "INSERT INTO functions (entry, name) VALUES (?, ?)",
            [(THROUGH, "through"), (CALLEE, "callee")],
        )
        db.commit()
    with FlatProgramAPI(project) as api:
        symbols = table(api)
        # When each function was made is not known: each comes after every label kept
        # then, numbered by its place, and a function made since has a number of its own.
        assert names(symbols.getSymbols(0)) == ["label", "callee", "through"]
        assert api.createFunction(STORE, "store") is not None
        held = [symbols.getPrimarySymbol(place) for place in (CALLEE, THROUGH, STORE)]
        assert [one.getAddress().getOffset() for one in held] == [CALLEE, THROUGH, STORE]
        assert held[0] != held[1] and held[0] != held[2] and held[1] != held[2]


# What a script holds of a symbol that goes.


def test_a_made_symbol_named_is_the_object_of_the_label_found_after(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = table(api).getPrimarySymbol(CALLEE)
        assert made is not None and made.isDynamic()
        made.setName("x", SourceType.USER_DEFINED)
        found = table(api).getPrimarySymbol(CALLEE)
        assert found is not None
        found.setName("y", SourceType.USER_DEFINED)
        assert found.delete()
        # Ghidra's cache gives the label's object back: one object, renamed and deleted.
        assert made.isDeleted() and str(made) == "y"


def test_a_function_s_symbol_deleted_with_it_answers_as_it_last_stood(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        assert api.createFunction(CALLEE, "callee") is not None
        own = table(api).getPrimarySymbol(CALLEE)
        assert own is not None
        function = Program(api.currentProgram).getFunctionManager().getFunctionAt(CALLEE)
        function.setName("g", SourceType.USER_DEFINED)
        api.removeFunctionAt(CALLEE)
        # One object of the function's symbol, renamed through the function, deleted with it.
        assert own.isDeleted() and str(own) == "g"


def test_a_label_deleted_after_another_was_made_primary_is_not_primary(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        label = table(api).createLabel(CALLEE, "a", SourceType.USER_DEFINED)
        assert label.isPrimary()
        api.createLabel(CALLEE, "b", True)
        assert api.removeSymbol(CALLEE, "a")
        assert label.isDeleted() and not label.isPrimary()


def test_a_place_s_made_symbol_after_its_named_one_went_is_another(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        made = table(api).getPrimarySymbol(CALLEE)
        assert made is not None
        made.setName("main", SourceType.USER_DEFINED)
        api.analyzeChanges()
        assert api.getFunctionAt(CALLEE).name == "main"
        api.removeFunctionAt(CALLEE)
        assert api.removeSymbol(CALLEE, "main")
        # The label went into the function, and the function and its name after it; the
        # place's made symbol now is another.
        again = table(api).getPrimarySymbol(CALLEE)
        assert again is not None and again.isDynamic() and not again.isDeleted()
        assert made.isDeleted() and again != made


def test_a_walk_of_all_symbols_meets_a_place_referred_to_after_it_met_none_past_it(
    tmp_path: Path,
):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.createLabel(CALLEE, "callee", False)
        api.createLabel(THROUGH, "z", False)
        seen = []
        for symbol in table(api).getAllSymbols(True):
            seen.append(str(symbol))
            if str(symbol) == "callee":
                api.createMemoryReference(CALL, PAD, "data")
        # The entry point has a made symbol, and Ghidra's walk of the made symbols looks
        # again each time it is asked, so it meets a place referred to since it met the last.
        assert seen == [f"EXT_{CALL:08x}", "callee", f"DAT_{PAD:08x}", "z"]


# Code and memory.


def test_a_write_that_ends_on_an_instruction_is_refused(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(THROUGH)
        with pytest.raises(MemoryAccessException) as refused:
            api.setBytes(THROUGH - 2, b"\0\0\0")
        assert (
            refused.value.getMessage()
            == f"Memory change conflicts with instruction at ram:{THROUGH:08x}"
        )


def test_a_function_of_its_entry_alone_is_given_back_once_it_holds_more(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        # Nothing is decoded at THROUGH, so the function holds its entry alone.
        assert api.createFunction(THROUGH) is not None
        # `CreateFunctionCmd` finds the body of a function already there again
        # (`fixupFunctionBody`), and fails while it is the entry alone.
        assert api.createFunction(THROUGH) is None
        assert api.disassemble(THROUGH)
        function = api.createFunction(THROUGH)
        assert function is not None and function.entry == THROUGH


def test_a_listing_is_cleared_up_to_the_last_address_of_the_space(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(CALL)
        api.clearListing(CALL, (1 << 64) - 1)
        assert api.getInstructionAt(CALL) is None
