"""The flat interface's data and equates: defined, refused, found and cleared as Ghidra's are,
held against goldens Ghidra wrote (`tools/golden/dump_data.py`), and kept by the project."""

from __future__ import annotations

import io
import json
import sqlite3
import struct
from pathlib import Path

import pytest
from tests.support import (
    DATA_BASE,
    DATA_CASES,
    EQUATE_CASES,
    data_sample,
    equate_sample,
    golden_data,
)

from ouroboros.analysis.session import Analysis
from ouroboros.api.export import write
from ouroboros.api.flat import (
    STRING_TYPES,
    CodeUnitInsertionException,
    Data,
    DuplicateNameException,
    Equate,
    FlatProgramAPI,
    InvalidInputException,
    Program,
)
from ouroboros.core.registry import registry
from ouroboros.db.program import InstructionRow, ProgramDB
from ouroboros.db.schema import MIGRATIONS
from ouroboros.loaders.common import load_binary
from ouroboros.sleigh.decoder import Scalar


def loaded(
    folder: Path,
    language: str = "x86:LE:64:default",
    compiler: str = "gcc",
    sample: bytes | None = None,
) -> Path:
    """The data sample, or `sample`, loaded raw, as Ghidra loaded it for the goldens."""
    binary = folder / "data.bin"
    binary.write_bytes(data_sample() if sample is None else sample)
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


def equated(equate: Equate | None) -> str:
    """An equate as the goldens write it."""
    if equate is None:
        return "null"
    shown = "".join(f" {address:x}:{operand}" for address, operand in equate.references)
    return f"{equate.name} {equate.value:x} {len(equate.references)}{shown}"


def listed(equates: list[Equate]) -> str:
    return " | ".join(map(equated, equates)) or "none"


def instruction(api: FlatProgramAPI, address: int) -> InstructionRow:
    found = api.getInstructionAt(address)
    assert found is not None
    return found


def datum(api: FlatProgramAPI, address: int) -> Data:
    """The data at `address`, or else the byte nothing defines there, as the goldens take it."""
    found = api.getDataAt(address) or api.getUndefinedDataAt(address)
    assert found is not None
    return found


def taken(api: FlatProgramAPI, step: str) -> str:
    """What one step of `tools/golden/ghidra/DumpData.java` gives, as it writes it."""
    name, *rest = step.split(",")
    at = int(rest[0], 16) if rest else 0
    # The goldens' name for three blanks.
    named = "   " if rest and rest[-1] == "-" else rest[-1] if rest else ""
    try:
        match name:
            case "equate":
                return equated(api.createEquate(instruction(api, at), int(rest[1]), named))
            case "dataEquate":
                return equated(api.createEquate(datum(api, at), named))
            case "getEquate":
                return equated(api.getEquate(instruction(api, at), int(rest[1]), int(rest[2], 16)))
            case "getDataEquate":
                return equated(api.getEquate(datum(api, at)))
            case "equates":
                return listed(api.getEquates(instruction(api, at), int(rest[1])))
            case "removeEquate":
                api.removeEquate(instruction(api, at), int(rest[1]), int(rest[2], 16))
                return "done"
            case "removeDataEquate":
                api.removeEquate(datum(api, at))
                return "done"
            case "removeEquates":
                api.removeEquates(instruction(api, at), int(rest[1]))
                return "done"
            case "removeInstruction":
                api.removeInstructionAt(at)
                return "done"
            case "equateTable":
                return listed(list(Program(api).getEquateTable().getEquates()))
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
    except (CodeUnitInsertionException, DuplicateNameException, InvalidInputException) as error:
        return f"error {type(error).__name__} {error}"


@pytest.mark.parametrize(("name", "language", "compiler", "steps"), DATA_CASES)
def test_data_is_what_ghidra_makes_of_it(
    tmp_path: Path, name: str, language: str, compiler: str, steps: tuple[str, ...]
):
    with FlatProgramAPI(loaded(tmp_path, language, compiler)) as api:
        lines = [f"{step}: {taken(api, step)}" for step in steps]
    assert lines == golden_data(name).read_text().splitlines()


@pytest.mark.parametrize(("name", "language", "compiler", "steps"), EQUATE_CASES)
def test_equates_are_what_ghidra_makes_of_them(
    tmp_path: Path, name: str, language: str, compiler: str, steps: tuple[str, ...]
):
    with FlatProgramAPI(loaded(tmp_path, language, compiler, equate_sample())) as api:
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


def test_equates_are_kept_exported_and_shown_on_operands(tmp_path: Path):
    project = loaded(tmp_path, sample=equate_sample())
    with FlatProgramAPI(project) as api:
        api.disassemble(DATA_BASE)
        move = instruction(api, DATA_BASE)
        assert api.getNumOperands(move) == 2
        assert api.getOpObjects(move, 0) == ["EAX"]
        assert api.getOpObjects(move, 1) == [Scalar(32, 0x10, False)]
        assert api.getOpObjects(move, 2) == api.getOpObjects(move, -1) == []
        api.createEquate(move, 1, "SIXTEEN")
        # A name of Java's blanks alone is empty, as `String.trim` makes it.
        with pytest.raises(InvalidInputException, match="Name is empty string"):
            api.createEquate(move, 1, "\x01 \t")
        # Where Ghidra fails for want of the equate, nothing is done.
        api.removeEquate(move, 1, 0x11)
        api.removeEquate(instruction(api, DATA_BASE + 5), 1, 0x10)
    with FlatProgramAPI(project) as api:
        assert api.getEquate(instruction(api, DATA_BASE), 1, 0x10) == Equate(
            "SIXTEEN", 0x10, ((DATA_BASE, 1),)
        )
        # A number is looked for in 64 bits, as a Java `long` holds it.
        add = instruction(api, DATA_BASE + 5)
        assert api.createEquate(add, 1, "MINUS8").value == (1 << 64) - 8
        assert api.getEquate(add, 1, -8) == api.getEquate(add, 1, (1 << 64) - 8) is not None
    with ProgramDB(project) as program:
        out = io.StringIO()
        write(Analysis(program), "json", out)
        tables = json.loads(out.getvalue())
    # The number is kept as Ghidra keeps it, a signed 64-bit integer.
    assert tables["equates"] == [
        {"name": "SIXTEEN", "value": 0x10},
        {"name": "MINUS8", "value": -8},
    ]
    assert tables["equate_references"] == [
        {"address": DATA_BASE, "operand": 1, "name": "SIXTEEN"},
        {"address": DATA_BASE + 5, "operand": 1, "name": "MINUS8"},
    ]


def test_an_equate_takes_a_number_unsigned_in_the_bits_it_is_shown_in(tmp_path: Path):
    # mov qword ptr [rbp - 0x60], -0x1: Ghidra shows the -1 in 32 bits.
    project = loaded(tmp_path, sample=bytes.fromhex("48c745a0ffffffff"))
    with FlatProgramAPI(project) as api:
        api.disassemble(DATA_BASE)
        move = instruction(api, DATA_BASE)
        assert api.getOpObjects(move, 1) == [Scalar(32, -1, True)]
        assert api.createEquate(move, 1, "ALL").value == 0xFFFFFFFF
