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
    BLOCK_CASES,
    CORPUS,
    DATA_BASE,
    DATA_CASES,
    EQUATE_CASES,
    data_sample,
    equate_sample,
    golden_data,
)

from ouroboros.analysis.packing import section_entropy
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.api.export import write
from ouroboros.api.flat import FlatProgramAPI, Program
from ouroboros.api.flat_data import STRING_TYPES, Data
from ouroboros.api.flat_equates import Equate
from ouroboros.api.ghidra.errors import (
    AddressOverflowException,
    CodeUnitInsertionException,
    DuplicateNameException,
    InvalidInputException,
    MemoryAccessException,
    MemoryConflictException,
)
from ouroboros.api.ghidra.offsets import MASK64
from ouroboros.api.java import IllegalArgumentException, IllegalStateException, java_str
from ouroboros.core.registry import registry
from ouroboros.db.program import InstructionRow, ProgramDB, Segment
from ouroboros.db.schema import MIGRATIONS
from ouroboros.loaders.common import load_binary
from ouroboros.sleigh.decoder import DecodeError
from ouroboros.sleigh.operands import Scalar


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


def block_line(block: Segment | None) -> str:
    """A block as the goldens write it: name, first and last address, whether it is
    initialized, and its permissions."""
    if block is None:
        return "null"
    allowed = (block.readable, block.writable, block.executable)
    rights = "".join(letter if yes else "-" for letter, yes in zip("rwx", allowed, strict=True))
    initialized = str(block.file_size == block.size).lower()
    return f"{block.name} {block.start:x} {block.stop - 1:x} {initialized} {rights}"


def what(api: FlatProgramAPI, at: int) -> str:
    """What is at an address, as the goldens' `what` step writes it."""
    labels = sorted(symbol.name for symbol in api.program.symbols_at(at) if symbol.kind == "label")
    sources = sorted(f"{xref.source:x}" for xref in api.getReferencesTo(at))
    targets = sorted(f"{xref.target:x}" for xref in api.getReferencesFrom(at))
    function = api.getFunctionContaining(at)
    return "; ".join(
        [
            f"labels {' '.join(labels) or 'none'}",
            f"comment {api.getEOLComment(at) or 'null'}",
            f"bookmarks {len(api.getBookmarks(at))}",
            f"from {' '.join(targets) or 'none'}",
            f"to {' '.join(sources) or 'none'}",
            f"function {'null' if function is None else function.name}",
            f"code {str(api.getInstructionAt(at) is not None).lower()}",
        ]
    )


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
            case "block":
                return block_line(
                    api.createMemoryBlock(block_name(rest[1]), at, bytes.fromhex(rest[2]), False)
                )
            case "stream":
                stream = io.BytesIO(bytes.fromhex(rest[2]))
                made = api.createMemoryBlock(block_name(rest[1]), at, stream, int(rest[3], 16))
                return block_line(made)
            case "uninitialized":
                made = api.createMemoryBlock(block_name(rest[1]), at, None, int(rest[2], 16))
                return block_line(made)
            case "blockAt":
                return block_line(api.getMemoryBlock(at))
            case "blocks":
                return " | ".join(map(block_line, api.getMemoryBlocks())) or "none"
            case "removeBlock":
                block = api.getMemoryBlock(at)
                assert block is not None
                api.removeMemoryBlock(block)
                return "done"
            case "byte":
                return f"{api.getByte(at):x}"
            case "setByte":
                api.setByte(at, int(rest[1], 16))
                return "done"
            case "label":
                symbol = api.createLabel(at, rest[1], False)
                return "null" if symbol is None else symbol.name
            case "comment":
                return str(api.setEOLComment(at, rest[1])).lower()
            case "bookmark":
                api.createBookmark(at, "golden", rest[1])
                return "done"
            case "reference":
                api.createMemoryReference(at, int(rest[1], 16))
                return "done"
            case "function":
                function = api.createFunction(at, rest[1])
                return "null" if function is None else function.name
            case "removeFunction":
                api.removeFunctionAt(at)
                return "done"
            case "entry":
                api.addEntryPoint(at)
                return "done"
            case "isEntry":
                return str(any(address == at for address, _ in api.program.entries())).lower()
            case "imageBase":
                return f"{api.currentProgram.getImageBase():x}"
            case "what":
                return what(api, at)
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
    except (
        AddressOverflowException,
        CodeUnitInsertionException,
        DuplicateNameException,
        IllegalArgumentException,
        IllegalStateException,
        InvalidInputException,
        MemoryAccessException,
        MemoryConflictException,
    ) as error:
        said = java_str(error.getMessage())
        return f"error {error.getClass().getSimpleName()} {said}"


@pytest.mark.parametrize(("name", "language", "compiler", "steps"), DATA_CASES)
def test_data_is_what_ghidra_makes_of_it(
    tmp_path: Path, name: str, language: str, compiler: str, steps: tuple[str, ...]
):
    with FlatProgramAPI(loaded(tmp_path, language, compiler)) as api:
        lines = [f"{step}: {taken(api, step)}" for step in steps]
    assert lines == golden_data(name).read_text().splitlines()


def block_name(given: str) -> str:
    """A block's name in a step: the goldens' \"-\" stands for three blanks."""
    return "   " if given == "-" else given


@pytest.mark.parametrize(("name", "language", "compiler", "steps"), (*EQUATE_CASES, *BLOCK_CASES))
def test_equates_and_blocks_are_what_ghidra_makes_of_them(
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


def test_blocks_ghidra_puts_in_a_space_of_their_own_or_cannot_hold(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path, sample=equate_sample())) as api:
        with pytest.raises(IllegalArgumentException, match="overlay"):
            api.createMemoryBlock("over", 0x20000, b"\x90", True)
        with pytest.raises(IllegalArgumentException, match="Invalid block name: a\tb"):
            api.createMemoryBlock("a\tb", 0x20000, b"\x90", False)
        with pytest.raises(IllegalStateException, match="memory block byte size of 16 GByte"):
            api.createMemoryBlock("huge", 0x20000, None, (16 << 30) + 1, False)
        with pytest.raises(IllegalStateException, match="program size of 16 GBytes"):
            api.createMemoryBlock("negative", 0x20000, None, -(1 << 40), False)
        with pytest.raises(IllegalArgumentException, match="Length must be > 0, got -1"):
            api.createMemoryBlock("negative", 0x20000, None, -1, False)
        # A block of 16 GiB is no bigger than a block may be, but more than a program may hold.
        with pytest.raises(IllegalStateException, match="program size of 16 GBytes"):
            api.createMemoryBlock("exact", 0x20000, None, 16 << 30, False)
        # Ghidra makes a block at the last address of all; the project file holds no address
        # past 2**63 - 1, so there it is refused by name, and not as an overflow.
        with pytest.raises(IllegalArgumentException, match="past 7fffffffffffffff"):
            api.createMemoryBlock("top", MASK64, b"\xff", False)
        assert api.createMemoryBlock("last", MASK64 >> 1, b"\xff", False).size == 1
        # All of a program's blocks may hold 16 GiB together, and no more.
        held = len(equate_sample()) + 1
        api.createMemoryBlock("big", 1 << 40, None, (16 << 30) - held, False)
        with pytest.raises(IllegalStateException, match="program size of 16 GBytes"):
            api.createMemoryBlock("more", 0x20000, None, 1, False)


def test_a_block_is_kept_by_the_project_and_taken_away_whole(tmp_path: Path):
    project = loaded(tmp_path, sample=equate_sample())
    with FlatProgramAPI(project) as api:
        api.createMemoryBlock("made", 0x20000, bytes(range(256)), False)
        api.createMemoryBlock("bss", 0x30000, None, 8, False)
    with FlatProgramAPI(project) as api:
        block = api.getMemoryBlock("made")
        assert block is not None and block.held and block.file_size == 256
        assert api.getBytes(0x20010, 4) == bytes(range(0x10, 0x14))
        assert section_entropy(api.program, block) == 8.0
        # The analysis decodes only memory that may run; a script's `disassemble` decodes any
        # memory that has bytes.
        api.analysis.schedule("disassemble", 0x20090)
        Scheduler(api.analysis).run(only="disassemble")
        assert api.getInstructionAt(0x20090) is None
        assert api.disassemble(0x20090) and not api.analysis.scripted
        assert not api.disassemble(0x30000)
        api.addEntryPoint(0x20004)
        api.program.add_import(0x20008, "puts")
        api.analysis.schedule("disassemble", 0x20002)
        api.program.commit()
        api.removeMemoryBlock(block)
        assert api.getMemoryBlock(0x20000) is None
        # As in Ghidra, an entry point stays where its memory has gone.
        assert [address for address, _ in api.program.entries()] == [DATA_BASE, 0x20004]
        assert api.program.import_at(0x20008) is None
        for table in ("worklist", "block_bytes", "instructions"):
            assert api.program.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table


def test_memory_a_block_was_not_loaded_with_is_not_read_or_written(tmp_path: Path):
    project = loaded(tmp_path)
    end = DATA_BASE + len(data_sample())
    with ProgramDB(project) as program:
        # Eight bytes from the file, then eight it does not have.
        program.add_segment("part", end + 0x100, 0x10, 0, 8, writable=True)
        program.commit()
    with FlatProgramAPI(project) as api:
        assert api.getLong(end + 0x100) == int.from_bytes(data_sample()[:8], "little")
        # Ghidra reads a number across blocks and stops at one that is not initialized.
        with pytest.raises(
            MemoryAccessException, match=f"Could not get short at ram:{end + 0x107:08x}"
        ):
            api.getShort(end + 0x107)
        with pytest.raises(MemoryAccessException, match="read from uninitialized block"):
            api.getByte(end + 0x108)
        with pytest.raises(MemoryAccessException, match="write to an uninitialized block"):
            api.setBytes(end + 0x107, b"\0\0")
        with pytest.raises(MemoryAccessException, match=f"ram:{end + 0x10:08x} does not exist"):
            api.getByte(end + 0x10)


def test_a_removed_function_leaves_a_name_it_was_given_once(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path, sample=equate_sample())) as api:
        api.createFunction(DATA_BASE)
        api.removeFunctionAt(DATA_BASE)
        assert api.program.symbols_at(DATA_BASE) == []
        api.createLabel(DATA_BASE, "here", False)
        assert api.createFunction(DATA_BASE).name == "here"
        api.removeFunctionAt(DATA_BASE)
        assert [symbol.name for symbol in api.program.symbols_at(DATA_BASE)] == ["here"]


def test_a_block_may_not_reach_over_the_image_base(tmp_path: Path):
    # A file that can be put anywhere is put at 0x100000, which is its image base, as in Ghidra.
    load_binary(CORPUS / "elf-x86_64/data.O0", tmp_path / "p.ouro").close()
    with FlatProgramAPI(tmp_path / "p.ouro") as api:
        assert api.currentProgram.getImageBase() == 0x100000
        with pytest.raises(MemoryConflictException, match=r"span image base address \(00100000\)"):
            api.createMemoryBlock("over", 0xFFFFF, b"\0\0", False)
        # The base itself may begin a block: nothing of this file is mapped there.
        assert api.createMemoryBlock("at", 0x100000, b"\0", False).start == 0x100000
        assert api.createMemoryBlock("below", 0xFFFF0, bytes(16), False).stop == 0x100000


def test_a_block_takes_what_it_holds_of_a_stream_and_is_seen_at_once(tmp_path: Path):
    project = loaded(tmp_path, sample=equate_sample())
    stream = io.BytesIO(b"\x01\x02\x03\x04")
    with FlatProgramAPI(project) as api:
        api.createMemoryBlock("two", 0x20000, stream, 2, False)
        assert stream.read() == b"\x03\x04", "the rest is left to whoever reads on"
        with ProgramDB(project) as other:
            assert other.segment_at(0x20000) is not None
        api.removeMemoryBlock(api.getMemoryBlock(0x20000))
        with ProgramDB(project) as other:
            assert other.segment_at(0x20000) is None


def test_a_removed_block_leaves_nothing_of_what_it_held(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path, sample=equate_sample())) as api:
        block = api.createMemoryBlock("code", 0x20000, bytes.fromhex("c3c3"), False)
        api.program.add_recovered(0x20000, b"\x90", 0x20000, 0x20000)
        assert api.analysis.pcode(0x20000)[0] == 1
        api.createFunction(0x20001, "nothing")
        api.removeMemoryBlock(block)
        assert api.getFunctionAt(0x20001) is None, "a function with no code goes by its entry"
        with pytest.raises(DecodeError):
            api.analysis.pcode(0x20000)
        api.createMemoryBlock("again", 0x20000, bytes.fromhex("cc"), False)
        assert api.getBytes(0x20000, 1) == b"\xcc", "unpacked code went with its block"
