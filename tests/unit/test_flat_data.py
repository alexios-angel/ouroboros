"""The flat interface's data: defined, refused, found and cleared as Ghidra's are, held against
goldens Ghidra wrote (`tools/golden/dump_data.py`), and kept by the project."""

from __future__ import annotations

import io
import json
import sqlite3
import struct
from pathlib import Path

import pytest
from tests.support import DATA_BASE, DATA_CASES, data_sample, golden_data

from ouroboros.analysis.session import Analysis
from ouroboros.api.export import write
from ouroboros.api.flat import (
    STRING_TYPES,
    CodeUnitInsertionException,
    Data,
    FlatProgramAPI,
)
from ouroboros.core.registry import registry
from ouroboros.db.program import ProgramDB
from ouroboros.db.schema import MIGRATIONS
from ouroboros.loaders.common import load_binary


def loaded(folder: Path, language: str = "x86:LE:64:default", compiler: str = "gcc") -> Path:
    """The data sample loaded raw, as Ghidra loaded it for the goldens."""
    binary = folder / "data.bin"
    binary.write_bytes(data_sample())
    project = folder / "data.ouro"
    options: dict[str, str | int] = {"language": language, "compiler": compiler}
    load_binary(binary, project, "raw", options | {"base": DATA_BASE}).close()
    return project


def escaped(text: str) -> str:
    """Text as the goldens write it: each UTF-16 unit outside printable ASCII, and the
    backslash, as `\\uXXXX`."""
    units = struct.iter_unpack(">H", text.encode("utf-16-be", "surrogatepass"))
    return "".join(
        chr(unit) if 0x20 <= unit <= 0x7E and unit != 0x5C else f"\\u{unit:04x}"
        for (unit,) in units
    )


def line(data: Data | None) -> str:
    """Data as the goldens write it."""
    if data is None:
        return "null"
    value = data.value
    if value is None:
        shown = "null"
    elif data.datatype in STRING_TYPES:
        assert isinstance(value, str)
        shown = f"text {escaped(value)}"
    elif data.datatype == "char":
        assert isinstance(value, str)
        shown = f"char {ord(value)}"
    elif isinstance(value, float):
        (bits,) = struct.unpack(">Q", struct.pack(">d", value))
        shown = f"float {bits:x}"
    else:
        signed = str(data.datatype == "undefined").lower()
        shown = f"scalar {8 * data.length} {signed} {value}"
    return f"{data.address:x} {data.length} {data.datatype} {str(data.defined).lower()} {shown}"


def taken(api: FlatProgramAPI, step: str) -> str:
    """What one step of `tools/golden/ghidra/DumpData.java` gives, as it writes it."""
    name, *rest = step.split(",")
    at = int(rest[0], 16) if rest else 0
    try:
        match name:
            case "data":
                return line(api.createData(at, rest[1]))
            case "dwords":
                api.createDwords(at, int(rest[1]))
                return "done"
            case "ascii":
                return line(api.createAsciiString(at, *(int(n) for n in rest[1:])))
            case "unicode":
                return line(api.createUnicodeString(at))
            case "clear":
                api.clearListing(at, int(rest[1], 16))
                return "done"
            case "remove":
                api.removeDataAt(at)
                return "done"
            case "disassemble":
                return str(api.disassemble(at)).lower()
            case "first" | "last":
                return line(getattr(api, f"get{name.title()}Data")())
        lookups = {
            "at": api.getDataAt,
            "containing": api.getDataContaining,
            "after": api.getDataAfter,
            "before": api.getDataBefore,
            "undefinedAt": api.getUndefinedDataAt,
            "undefinedAfter": api.getUndefinedDataAfter,
            "undefinedBefore": api.getUndefinedDataBefore,
        }
        return line(lookups[name](at))
    except CodeUnitInsertionException as error:
        return f"error CodeUnitInsertionException {error}"


@pytest.mark.parametrize(("name", "language", "compiler", "steps"), DATA_CASES)
def test_data_is_what_ghidra_makes_of_it(
    tmp_path: Path, name: str, language: str, compiler: str, steps: tuple[str, ...]
):
    with FlatProgramAPI(loaded(tmp_path, language, compiler)) as api:
        lines = [f"{step}: {taken(api, step)}" for step in steps]
    assert lines == golden_data(name).read_text().splitlines()


def test_data_is_kept_by_the_project_and_exported(tmp_path: Path):
    project = loaded(tmp_path)
    with FlatProgramAPI(project) as api:
        api.createDWord(DATA_BASE + 4)
        api.createAsciiString(DATA_BASE + 0x24)
    with FlatProgramAPI(project) as api:
        assert api.getDataAt(DATA_BASE + 4) == Data(DATA_BASE + 4, 4, 0x80000001, "dword")
        assert api.getDataAfter(DATA_BASE + 4) == Data(
            DATA_BASE + 0x24, 3, "hi", "TerminatedCString"
        )
        assert api.getDataTypes("dword") == ["dword"] and api.getDataTypes("int") == []
        with pytest.raises(ValueError, match="no data type 'int'"):
            api.createData(DATA_BASE, "int")
    with ProgramDB(project) as program:
        out = io.StringIO()
        write(Analysis(program), "json", out)
        tables = json.loads(out.getvalue())
    assert tables["data"] == [{"address": DATA_BASE + 4, "length": 4, "type": "dword"}]
    assert tables["strings"] == [
        {"address": DATA_BASE + 0x24, "length": 3, "value": "hi", "type": "TerminatedCString"}
    ]


def test_clearing_takes_references_from_there_and_keeps_the_rest(tmp_path: Path):
    project = loaded(tmp_path)
    with FlatProgramAPI(project) as api:
        start = DATA_BASE + 0x30
        assert api.disassemble(start)
        api.createLabel(start, "code")
        api.setEOLComment(start, "kept")
        api.createMemoryReference(start + 1, DATA_BASE, "data")
        api.createMemoryReference(start + 2, DATA_BASE, "data")
        api.removeInstructionAt(start + 1)
        assert api.getInstructionAt(start) is None and api.getInstructionAt(start + 2)
        assert [x.source for x in api.getReferencesTo(DATA_BASE)] == [start + 2]
        assert api.getSymbolAt(start) is not None and api.getEOLComment(start) == "kept"

        # A block, or a list of ranges each up to its stop, is cleared range by range.
        api.createByte(DATA_BASE)
        api.createByte(DATA_BASE + 2)
        api.clearListing([(DATA_BASE + 1, DATA_BASE + 2), (DATA_BASE + 3, DATA_BASE + 4)])
        assert api.getDataAt(DATA_BASE) and api.getDataAt(DATA_BASE + 2)
        api.clearListing([(DATA_BASE + 2, DATA_BASE + 3)])
        assert api.getDataAt(DATA_BASE + 2) is None
        block = api.getMemoryBlock(DATA_BASE)
        assert block is not None
        api.clearListing(block)
        assert api.getFirstData() == api.getUndefinedDataAt(DATA_BASE)
        assert api.getInstructionAt(start + 2) is None


def test_memory_with_no_bytes_from_the_file(tmp_path: Path):
    project = loaded(tmp_path)
    end = DATA_BASE + len(data_sample())
    with ProgramDB(project) as program:
        program.add_segment("bss", end, 0x10, 0, 0, writable=True, executable=False)
        program.commit()
    with FlatProgramAPI(project) as api:
        assert api.createQWord(end - 4) == Data(end - 4, 8, None, "qword"), "across the edge"
        assert api.getLastData() == Data(end + 0xF, 1, None, "undefined", False)
        assert api.getUndefinedDataAfter(end - 5) == Data(end + 4, 1, None, "undefined", False)
        with pytest.raises(CodeUnitInsertionException, match="Failed to resolve"):
            api.createAsciiString(end + 4)
        # ponytail: Ghidra gives no text here; `ouro` keeps the empty text.
        assert api.createAsciiString(end + 4, 2) == Data(end + 4, 2, "", "string")


def test_memory_in_blocks_that_touch_and_blocks_apart(tmp_path: Path):
    project = loaded(tmp_path)
    end = DATA_BASE + len(data_sample())
    with ProgramDB(project) as program:
        # The file's first bytes again, right after it; then a block with none, apart.
        program.add_segment("again", end, 0x10, 0, 0x10, writable=False, executable=False)
        program.add_segment("apart", end + 0x100, 0x10, 0, 0, writable=True, executable=False)
        program.commit()
    with FlatProgramAPI(project) as api:
        # A string is read on into the block that follows, to the zero there.
        assert api.createAsciiString(end - 2) == Data(
            end - 2, 6, "w\ufffd\ufffd\x01\ufffd", "TerminatedCString"
        )
        with pytest.raises(CodeUnitInsertionException, match="Insufficent memory"):
            api.createQWord(end + 0xC)
        assert api.getUndefinedDataAfter(end + 0xF) == Data(
            end + 0x100, 1, None, "undefined", False
        )
        assert api.getUndefinedDataBefore(end + 0x100) == Data(
            end + 0xF, 1, -0x80, "undefined", False
        )
        api.createQWord(end + 0x108)
        assert api.getUndefinedDataAfter(end + 0x107) is None
        assert api.getLastData() == Data(end + 0x108, 8, None, "qword")


def test_a_terminated_string_is_looked_for_in_16_kib(tmp_path: Path):
    binary = tmp_path / "long.bin"
    binary.write_bytes(b"a" * 0x3FFF + b"\0" + b"b" * 0x4000 + b"\0")
    project = tmp_path / "long.ouro"
    options = {"language": "x86:LE:64:default", "compiler": "gcc", "base": DATA_BASE}
    load_binary(binary, project, "raw", options).close()
    with FlatProgramAPI(project) as api:
        assert api.createAsciiString(DATA_BASE).length == 0x4000
        with pytest.raises(CodeUnitInsertionException, match="Failed to resolve"):
            api.createAsciiString(DATA_BASE + 0x4000)


def test_data_takes_its_references_with_it(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        held = api.createQWord(DATA_BASE + 8)
        api.createMemoryReference(DATA_BASE + 0xF, DATA_BASE, "data")
        api.removeData(held)
        assert api.getReferencesFrom(DATA_BASE + 0xF) == []
        # A string of a length of 0 or less is a terminated one.
        made = api.createAsciiString(DATA_BASE + 0x24, 0)
        assert made == Data(DATA_BASE + 0x24, 3, "hi", "TerminatedCString")
        # Partly over memory with no bytes from the file, a string has no text.
        with ProgramDB(api.program.path) as program:
            end = DATA_BASE + len(data_sample())
            program.add_segment("bss", end, 0x10, 0, 0, writable=True, executable=False)
            program.commit()
    with FlatProgramAPI(api.program.path) as api:
        assert api.createAsciiString(end - 2, 4) == Data(end - 2, 4, "", "string")


def test_disassembling_runs_the_disassembler_alone(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        api.analysis.schedule("function", DATA_BASE)
        assert api.disassemble(DATA_BASE + 0x30)
        queued = api.program.execute("SELECT analyzer, address FROM worklist").fetchall()
        assert queued == [("function", DATA_BASE)]


def test_refusals_and_lookups_that_meet_more_than_one_kind(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        byte = api.createByte(DATA_BASE + 0x2F)
        assert api.disassemble(DATA_BASE + 0x30)
        # An instruction over it is said before data over it.
        with pytest.raises(
            CodeUnitInsertionException, match="instruction exists at address 00010030"
        ):
            api.createDWord(DATA_BASE + 0x2E)
        # A length of 0 or less gives back held data that is not a terminated string.
        assert api.createAsciiString(DATA_BASE + 0x2F, 0) == byte
        # The nearest before an address, of data and strings both.
        api.createByte(DATA_BASE)
        api.createAsciiString(DATA_BASE + 0x24)
        string = api.getDataAt(DATA_BASE + 0x24)
        assert api.getDataBefore(DATA_BASE + 0x2F) == string
        assert api.getDataAfter(DATA_BASE + 0x24) == byte
        # Clearing an address takes whatever covers it, the analysis's strings too.
        api.program.add_string(DATA_BASE + 0x2E, 4, "over")
        api.clearListing(DATA_BASE + 0x31)
        assert api.getDataAt(DATA_BASE + 0x2E) is None
        assert api.getInstructionAt(DATA_BASE + 0x30) is None


def test_the_first_data_comes_after_code(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path)) as api:
        assert api.disassemble(DATA_BASE)
        code = api.getInstructionContaining(DATA_BASE + 0x1D)
        assert code is not None
        after = code.address + code.length
        first = api.getFirstData()
        assert first is not None and (first.address, first.datatype) == (after, "undefined")


def test_strings_the_analysis_finds_have_ghidras_types(tmp_path: Path):
    binary = tmp_path / "wide.bin"
    binary.write_bytes(b"\0" * 4 + "wide text".encode("utf-16-le") + b"\0" * 4 + b"narrow\0")
    project = tmp_path / "wide.ouro"
    options = {"language": "x86:LE:64:default", "compiler": "windows", "base": DATA_BASE}
    load_binary(binary, project, "raw", options).close()
    with ProgramDB(project) as program:
        program.set_meta("os", "windows")
        program.commit()
    with FlatProgramAPI(project) as api:
        registry.get("analyzers", "strings").run(api.analysis, DATA_BASE)
        assert api.getDataAt(DATA_BASE + 4) == Data(DATA_BASE + 4, 20, "wide text", "unicode")
        narrow = DATA_BASE + 4 + 20 + 2
        assert api.getDataAt(narrow) == Data(narrow, 7, "narrow", "string")


def test_strings_kept_before_their_types_were_are_ghidras_string(tmp_path: Path):
    path = tmp_path / "old.ouro"
    db = sqlite3.connect(path)
    for number, migration in enumerate(MIGRATIONS[:11]):
        db.executescript(f"BEGIN;{migration}PRAGMA user_version = {number + 1};COMMIT;")
    db.execute("INSERT INTO strings VALUES (16, 3, 'hi')")
    db.commit()
    db.close()
    with ProgramDB(path) as program:
        assert program.execute("SELECT type FROM strings").fetchall() == [("string",)]
