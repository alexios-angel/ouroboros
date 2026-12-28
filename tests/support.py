"""What the tests share: where the corpus is, how to get one of its binaries analysed,
and how to hold two functions of the decompiler against each other."""

from __future__ import annotations

import gzip
import json
import shutil
import struct
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from xdsl.dialects import cf, func
from xdsl.dialects.builtin import ArrayAttr, IntAttr, ModuleOp, StringAttr, UnitAttr, i1
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.printer import Printer

from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import registry
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    AT,
    BoolOp,
    BranchIndOp,
    CallIndOp,
    CallOp,
    CallOtherOp,
    ConstOp,
    InputOp,
    LoadOp,
    ReadOp,
    ReturnOp,
    StoreOp,
    UndefOp,
    VarnodeAttr,
    WriteOp,
    compute,
    int_type,
)
from ouroboros.loaders.common import load_binary
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode import flat, rebuild
from ouroboros.passes.pcode import heritage as heritage_module
from ouroboros.passes.pcode import simplify as simplify_module
from ouroboros.passes.pcode.frame import recover_frame
from ouroboros.passes.pcode.lanes import take_from_lanes
from ouroboros.passes.pcode.pairs import find_pairs, join_returns
from ouroboros.passes.pcode.prototype import (
    Calls,
    integer_registers,
    recover_signature,
    stacked_of,
    trim_calls,
)
from ouroboros.passes.pcode.reals import reals_of
from ouroboros.passes.pcode.ssa import (
    REGISTER,
    STACK,
    UNIQUE,
    Key,
    call_effects,
    clobber,
    cover,
    overwritten,
    promote,
    register_key,
    second_register,
    to_cf,
)
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.roads import DEFAULT_PASSES
from ouroboros.sleigh.types import OPCODE_NUMBERS

ADD = OPCODE_NUMBERS["INT_ADD"]

CORPUS = Path(__file__).resolve().parent / "corpus"


@contextmanager
def analysed(scratch: Path, binary: Path) -> Iterator[Analysis]:
    """Load `binary` into a project under `scratch` and run the analyzers over it."""
    project = scratch / f"{binary.name}.ouro"
    if not project.exists():
        load_binary(binary, project).close()
    with ProgramDB(project, binary) as program:
        analysis = Analysis(program)
        try:
            Scheduler(analysis).run()
            yield analysis
        finally:
            analysis.close()


# The C fixtures whose trees are kept. The corpus has programs made of the last one as well.
C_FIXTURES = {
    name: CORPUS / "src" / folder / f"{name}.c"
    for folder, names in (
        ("source", ("flow", "loops", "numbers", "objects", "old", "parts", "puzzle", "records")),
        ("obf", ("mba",)),
    )
    for name in names
}


def clang_tree(name: str) -> dict[str, Any]:
    """The tree clang made of a C fixture (`tools/corpus/make_csource.py`)."""
    return json.loads(gzip.decompress((CORPUS / "csource" / f"{name}.json.gz").read_bytes()))


def decompile_binaries() -> list[Path]:
    """The corpus binaries whose decompiled C is kept as goldens."""
    found = [
        path
        for folder in (
            "elf-x86_64",
            "obf-x86_64",
            "elf-aarch64",
            "os-elf-x86_64",
            "os-elf-aarch64",
            "mt-elf-x86_64",
            "mt-elf-aarch64",
            "sym-elf-x86_64",
            "sym-elf-aarch64",
            "lib-elf-x86_64",
            "lib-elf-aarch64",
        )
        for path in sorted((CORPUS / folder).iterdir())
        if path.suffix in (".O0", ".O1", ".O2", ".stripped")
    ]
    return found


# The file name each exporter's golden has (C has none: the decompile goldens hold it).
EXPORT_GOLDENS = {
    "ascii": "sample.txt",
    "html": "sample.html",
    "json": "sample.json",
    "sarif": "sample.sarif",
    "ihex": "sample.hex",
}


def golden_export(format: str) -> Path:
    return CORPUS / "golden" / "export" / EXPORT_GOLDENS[format]


# The SLEIGH sources written for the tests, each with the options it is compiled with, the
# name of the `.sla` file Ghidra's own compiler made of it, and how many constructors that
# do nothing it counted.
SLEIGH = CORPUS / "sleigh"
SLEIGH_CASES = (
    ("tiny.slaspec", (), "tiny.sla", 1),
    ("tiny.slaspec", ("-DEXTRA=1",), "tiny-extra.sla", 1),
    ("nops.slaspec", (), "nops.sla", 2),
    ("big.slaspec", (), "big.sla", 1),
)


def golden_sla(name: str) -> Path:
    return CORPUS / "golden" / "sleigh" / name


def strings_sample() -> bytes:
    """Bytes laid out for Ghidra's string search to meet each of its cases, loaded raw for
    its goldens: text ended by a zero, by a byte that is not text and by the end of memory;
    runs too short, and runs that begin off their alignment; characters of two and four
    bytes in both byte orders and at each offset; and lengths of one byte and of two, before
    text and as its first bytes. `STRINGS_CUT` bytes of it end with characters of two and of
    four bytes that both run to the end."""
    little, big = "utf-16-le", "utf-16-be"
    return b"".join(
        [
            b"\x01\x02",
            b"Hello, world\x00",
            b"\xffab\x00c\x00",
            b"\x80tab\there\r\nnext line\x00",
            b"x\x81odd start\x81\x82",
            b"\x00\x00\x00",
            "wide text\0".encode(little),
            b"\x00",
            "odd wide\0".encode(little),
            "no zero".encode(little),
            b"\xff\xfe",
            "big wide\0".encode(big),
            b"\x00\x00\x00",
            "four\0".encode("utf-32-le"),
            b"\x00",
            "four, odd\0".encode("utf-32-le"),
            "big four\0".encode("utf-32-be"),
            (5).to_bytes(2, "little") + b"short\x00",
            (6).to_bytes(2, "big") + b"pascal\x00",
            b"\x07seven..\x00",
            b"\x08eight...\x90",
            b"%" + b"x" * 37 + b"\x00",
            b"\x00 " + b"y" * 32 + b"\x90",
            (4).to_bytes(2, "little") + "wide".encode(little) + b"\x00\x00",
            b"aaaa\x00bbbb\x00cc\x00",
            b"\x01misaligned text\x00",
            b"del\x7fete\x00",
            b"\x90" + STRINGS_TAIL,
            b"z" * 300 + b"\x00",
            b"\x90\x91\x92",
            b"the end of memory",
        ]
    )


# A character of four bytes, then one of two whose last byte ends the bytes, both runs of
# text that memory cut at `STRINGS_CUT` ends.
STRINGS_TAIL = b"d\x00\x00\x00\x00c\x00"


# Where the string sample is loaded, and for each golden of Ghidra's string search: its name,
# the language and compiler the sample is loaded with, how many of its bytes (None for all),
# and the searches run, each written
# `findStrings,<shortest>,<alignment>,<zero needed>,<every width>` or
# `findPascalStrings,<shortest>,<alignment>`.
STRING_BASE = 0x10000
STRINGS_CUT = strings_sample().index(STRINGS_TAIL) + len(STRINGS_TAIL)
STRING_CASES = (
    (
        "x86-64-gcc",
        "x86:LE:64:default",
        "gcc",
        None,
        (
            "findStrings,4,1,true,false",
            "findStrings,4,1,false,true",
            "findStrings,3,2,false,true",
            "findStrings,5,4,true,true",
            "findStrings,1,1,false,false",
            "findPascalStrings,3,1",
            "findPascalStrings,1,2",
        ),
    ),
    (
        "x86-64-gcc-cut",
        "x86:LE:64:default",
        "gcc",
        STRINGS_CUT,
        ("findStrings,1,1,false,true", "findStrings,4,1,false,true"),
    ),
    (
        "x86-64-windows",
        "x86:LE:64:default",
        "windows",
        None,
        (
            "findStrings,4,1,true,false",
            "findStrings,2,4,false,false",
            "findPascalStrings,3,1",
            "findPascalStrings,2,4",
        ),
    ),
    (
        "aarch64-be",
        "AARCH64:BE:64:v8A",
        "default",
        None,
        ("findStrings,4,1,false,true", "findStrings,3,2,true,true", "findPascalStrings,3,1"),
    ),
)


def golden_strings(name: str) -> Path:
    return CORPUS / "golden" / "strings" / f"{name}.txt"


def string_line(address: int, length: int, kind: str, value: str) -> str:
    """One string as the string goldens write it: where it starts in hexadecimal, its length,
    its kind and its text, with each character outside printable ASCII, and the backslash,
    written `\\uXXXX`."""
    text = "".join(c if " " <= c <= "~" and c != "\\" else f"\\u{ord(c):04x}" for c in value)
    return f"{address:x} {length} {kind} {text}"


# Where the data sample is loaded.
DATA_BASE = 0x10000


def data_sample() -> bytes:
    """Bytes laid out for Ghidra's data to meet each of its cases, loaded raw for its goldens:
    numbers of each width with their top bit set, a float and a double, a character in ASCII
    and one out of it, a string of one-byte characters and one of two-byte characters, code
    (`xchg ax, ax` and `ret` for x86), a string of two-byte characters that begins with a
    byte-order mark, and bytes with no zero among them to the end of memory."""
    return b"".join(
        [
            bytes.fromhex("ff018000"),
            (0x80000001).to_bytes(4, "little"),
            (0x8000000000000001).to_bytes(8, "little"),
            struct.pack("<f", -2.25) + bytes(4),
            struct.pack("<d", 1 / 3),
            b"A\xe9\0\0",
            b"hi\0\0",
            "h\xe9\0".encode("utf-16-le") + bytes(2),
            bytes.fromhex("6690c3cccccccccc"),
            "\ufeffA\0".encode("utf-16-le") + bytes(2),
            bytes.fromhex("1122334455667788"),
        ]
    )


# The steps each data golden takes, as `tools/golden/ghidra/DumpData.java` reads them. Both
# languages take these: each type, on bytes read in the language's order; data given back,
# refused for each reason in Ghidra's order, and strings whose end is not found; lookups and
# walks over what is defined and what is not; clearing and removing; strings of each type.
DATA_STEPS = (
    "first",
    "last",
    "undefinedAt,10000",
    "undefinedAt,20000",
    "undefinedAfter,10047",
    "undefinedBefore,10000",
    "data,10000,byte",
    "first",
    "data,10000,byte",
    "data,10000,char",
    "data,10001,word",
    "data,10002,byte",
    "data,10004,dword",
    "data,10008,qword",
    "data,10010,float",
    "data,10018,double",
    "data,1000c,qword",
    "data,10020,char",
    "data,10021,char",
    "ascii,10024",
    "unicode,10028",
    "unicode,10038",
    "data,10044,qword",
    "data,20000,byte",
    "data,10040,TerminatedCString",
    "data,10040,string",
    "data,10044,TerminatedUnicode",
    "at,10003",
    "at,10005",
    "containing,10006",
    "containing,10003",
    "after,10004",
    "before,10010",
    "undefinedAt,10006",
    "undefinedAfter,10000",
    "undefinedAfter,10004",
    "undefinedBefore,10010",
    "undefinedBefore,10024",
    "clear,10005,10006",
    "at,10004",
    "remove,10009",
    "at,10008",
    "dwords,10004,3",
    "dwords,10014,2",
    "at,10014",
    "data,1002e,string",
    "data,10024,unicode",
    "ascii,10024",
    "ascii,10024,3",
    "ascii,10024,2",
    "ascii,10024,0",
    "clear,10020,1002f",
    "ascii,10020,2",
    "ascii,10022,6",
    "data,10028,unicode",
    "data,10040,qword",
    "last",
)
# Steps on x86 alone, after those: data over code, walks past it, and code cleared.
CODE_STEPS = (
    "disassemble,10030",
    "data,10031,byte",
    "data,1002f,word",
    "undefinedAt,10031",
    "undefinedAfter,1002f",
    "undefinedBefore,10033",
    "clear,10031,10031",
    "undefinedAt,10030",
    "undefinedAt,10032",
    "clear,10000,10047",
    "first",
    "last",
)
# Each data golden's name, the language and compiler the sample is loaded with, and its steps.
DATA_CASES = (
    ("x86-64-gcc", "x86:LE:64:default", "gcc", (*DATA_STEPS, *CODE_STEPS)),
    ("aarch64-be", "AARCH64:BE:64:v8A", "default", DATA_STEPS),
)


def equate_sample() -> bytes:
    """x86-64 code whose operands show numbers of each kind Ghidra makes of them, loaded raw
    at `DATA_BASE` for the equate golden, then bytes for data: a byte, one nothing will
    define (its top bit set), a word and a character."""
    return b"".join(
        [
            bytes.fromhex("b810000000"),  # mov eax, 0x10
            bytes.fromhex("4883c4f8"),  # add rsp, -0x8
            bytes.fromhex("488b45f8"),  # mov rax, qword ptr [rbp - 0x8]
            bytes.fromhex("807dff41"),  # cmp byte ptr [rbp - 0x1], 0x41
            bytes.fromhex("48b9abaaaaaaaaaaaaaa"),  # mov rcx, 0xaaaaaaaaaaaaaaab
            bytes.fromhex("6a05"),  # push 0x5
            bytes.fromhex("c3cccc"),  # ret
            bytes.fromhex("ff8034124100000000000000000000"),
        ]
    )


# The steps of the equate golden: equates made on operands and on data, refused for each of
# Ghidra's reasons, found, taken over by another at the same operand, removed one way and
# another, and taken away with what they are on.
EQUATE_STEPS = (
    "disassemble,10000",
    "equate,10000,1,SIXTEEN",
    "equate,10000,0,REGISTER",
    "equate,10000,2,NONE",
    "equate,10005,1,MINUS8",
    "equate,10009,1,DISPLACEMENT",
    "equate,1000d,0,DISPLACEMENT",
    "equate,1000d,1,-",
    "equate,1000d,1,LETTER",
    "equate,1000d,1,LETTER2",
    "equates,1000d,1",
    "equates,1000d,0",
    "getEquate,1000d,1,41",
    "getEquate,1000d,1,42",
    "getEquate,10005,1,fffffffffffffff8",
    "getEquate,10005,1,f8",
    "equate,10011,1,BIG",
    "equate,1001b,0,FIVE",
    "equate,1001d,0,RETURN",
    "data,10020,byte",
    "dataEquate,10020,FF",
    "getDataEquate,10020",
    "dataEquate,10021,UNDEFINED",
    "getDataEquate,10021",
    "data,10022,word",
    "dataEquate,10022,WORD",
    "data,10024,char",
    "dataEquate,10024,CHAR",
    "getDataEquate,10024",
    "dataEquate,10020,FF2",
    "equateTable",
    "removeDataEquate,10020",
    "removeEquate,10005,1,fffffffffffffff8",
    "removeEquate,1000d,1,41",
    "removeEquates,10009,1",
    "equateTable",
    "clear,10011,10011",
    "removeInstruction,1001b",
    "equate,10000,1,AFTER",
    "clear,10021,10022",
    "equateTable",
)
# Each equate golden's name, the language and compiler the sample is loaded with, and its
# steps.
EQUATE_CASES = (("equates-x86-64", "x86:LE:64:default", "gcc", EQUATE_STEPS),)

# The steps of the memory-block golden, over `equate_sample` loaded raw at `DATA_BASE`: blocks
# made from bytes, from a stream and with none, refused for each of Ghidra's reasons, read and
# written, and removed with what is in them, a function that only reaches into one too.
BLOCK_STEPS = (
    "imageBase",
    "blocks",
    "block,20000,,c3",
    "block,20000,extra,c3",
    "blockAt,20000",
    "block,1002e,overlap,0000",
    "block,fff8,span,00000000000000000000000000000000",
    "block,fffffffffffffff8,wrap,00000000000000000000000000000000",
    "block,40000,none,",
    "uninitialized,40000,empty,0",
    "uninitialized,30000,bss,10",
    "byte,30000",
    "setByte,30000,ff",
    "byte,20000",
    "setByte,20000,90",
    "byte,20000",
    "setByte,20000,c3",
    "stream,50000,stream,01020304,2",
    "byte,50001",
    "byte,50002",
    "setByte,50002,1",
    "stream,50010,short,0102,4",
    "byte,50011",
    "byte,50012",
    "block,70000,-,00",
    "blocks",
    "block,60000,a,9090",
    "block,60002,b,c3",
    "disassemble,60000",
    "function,60000,across",
    "what,60002",
    "disassemble,20000",
    "function,20000,there",
    "label,20000,THERE",
    "comment,20000,note",
    "bookmark,20000,note",
    "reference,10000,20000",
    "reference,20000,10005",
    "what,20000",
    "removeBlock,20000",
    "what,20000",
    "what,10000",
    "what,10005",
    "blockAt,20000",
    "block,20000,again,90",
    "what,20000",
    "byte,20000",
    "removeBlock,60002",
    "what,60000",
    "function,60000,second",
    "what,60000",
    "removeFunction,60000",
    "what,60000",
    "block,80000,c,90c3",
    "block,80002,d,c3",
    "disassemble,80000",
    "function,80000,inside",
    "entry,80002",
    "isEntry,80002",
    "removeBlock,80002",
    "what,80000",
    "isEntry,80002",
    "block,90000,u,c3",
    "function,90000,undecoded",
    "what,90000",
    "function,30000,nocode",
    "what,30000",
    "removeBlock,10000",
    "block,fff0,span,0000000000000000000000000000000000000000000000000000000000000000",
    "blocks",
)
BLOCK_CASES = (("blocks-x86-64", "x86:LE:64:default", "gcc", BLOCK_STEPS),)


def golden_data(name: str) -> Path:
    return CORPUS / "golden" / "data" / f"{name}.txt"


# Python scripts for Ghidra, each run unchanged by Ghidra's PyGhidra
# (`tools/golden/dump_objects.py`) and by `ouro headless` (`tests/unit/test_objects.py`), on
# `equate_sample` loaded raw at `DATA_BASE` as each of these languages, by a short name. What
# a script prints is its golden.
OBJECT_SCRIPTS = CORPUS / "scripts"
OBJECT_LANGUAGES = {"x86-64": "x86:LE:64:default", "x86-32": "x86:LE:32:default"}


def object_options(sample: Path, script: str, language: str) -> list[str]:
    """What both are given after the project's place and name: `sample` imported as
    `language` (a short name) with no analysis and `script` run on it, then the project
    deleted."""
    return [
        "-import",
        str(sample),
        "-loader",
        "BinaryLoader",
        "-loader-baseAddr",
        hex(DATA_BASE),
        "-processor",
        OBJECT_LANGUAGES[language],
        "-cspec",
        "gcc",
        "-noanalysis",
        "-scriptPath",
        str(OBJECT_SCRIPTS),
        "-postScript",
        script,
        "-deleteProject",
    ]


def golden_objects(script: str, language: str) -> Path:
    return CORPUS / "golden" / "objects" / f"{Path(script).stem}-{language}.txt"


# Programs and scripts written for PyGhidra, and what PyGhidra's command line wrote running
# them (tools/golden/dump_pyghidra.py).
PYGHIDRA = CORPUS / "pyghidra"
# The files of the folder the command lines below are read in; `nofile` and `missing.py`
# are not there.
PYGHIDRA_FILES = ("bin", "other", "s.py", "t.py")
PYGHIDRA_COMMAND_LINES = (
    [],
    ["bin"],
    ["s.py"],
    ["s.py", "a", "b"],
    ["bin", "s.py"],
    ["bin", "s.py", "a", "b"],
    ["bin", "s.py", "t.py"],
    ["s.py", "bin"],
    ["bin", "other"],
    ["bin", "other", "s.py"],
    ["nofile"],
    ["missing.py"],
    ["nofile", "s.py"],
    ["--skip-analysis", "bin", "s.py", "a"],
    ["bin", "--skip-analysis", "s.py"],
    ["bin", "s.py", "--skip-analysis"],
    ["s.py", "--skip-analysis", "a"],
    ["bin", "s.py", "a", "--project-name", "p"],
    ["s.py", "-x", "1"],
    ["s.py", "--foo"],
    ["bin", "s.py", "-v"],
    ["--project-name", "p", "--project-path", "dir", "bin", "s.py"],
    ["--project-name", "p.py", "bin"],
    ["-D", "a=b", "-X", "mx1g", "bin"],
    ["-Da=b", "-Xmx1g", "s.py"],
    ["-v", "-d", "-g"],
    ["--install-dir", "dir", "s.py"],
    ["--", "s.py", "a"],
    ["s.py", "--", "a"],
)


def golden_pyghidra(name: str) -> Path:
    return CORPUS / "golden" / "pyghidra" / name


def pyghidra_runs(scratch: Path) -> list[tuple[str, Path, list[str]]]:
    """The runs of PyGhidra's command line whose goldens are under `golden/pyghidra`: the
    golden's name, the file the run writes it to, and the words after PyGhidra's own options
    for Java and its install. Each run has a folder of its own in `scratch`."""
    runs = []
    for name in ("Legacy", "Cli", "Projects"):
        place = scratch / name
        place.mkdir()
        (place / "sample.bin").write_bytes(equate_sample())
        out = place / "out.txt"
        # A copy, so that nothing a run makes beside its binary lands in the corpus.
        binary = place / "gate.O1"
        shutil.copyfile(CORPUS / "sym-elf-x86_64" / "gate.O1", binary)
        if name == "Legacy":
            words = [str(PYGHIDRA / "Legacy.py"), str(out), str(place / "sample.bin"), str(place)]
        elif name == "Projects":
            sample = str(place / "sample.bin")
            words = [str(PYGHIDRA / "Projects.py"), str(out), str(place), str(binary), sample]
        else:
            words = [
                "--skip-analysis",
                "--project-path",
                str(place),
                "--project-name",
                "cli",
                str(binary),
                str(PYGHIDRA / "Cli.py"),
                str(out),
                "one",
                "two",
            ]
        runs.append((f"{name}.txt", out, words))
    return runs


def export_sample(scratch: Path) -> Path:
    """A project file made by hand for the exporters' goldens, so that they show what each
    exporter writes and nothing of what the analysis finds: two functions, labels, strings, each
    kind of comment, a bookmark, findings in and out of a function, a patch, an instruction
    decoded inside another (as code that jumps into an instruction has), and a segment that runs
    across a 64 KiB line and on past the file's bytes."""
    code = bytes.fromhex("55 4889e5 e807000000 5d c3 cccccccccc 488d05e1ef0000 c3 cccccccccccccccc")
    data = b"hi\0<&>\0\0" + (1).to_bytes(8, "little")
    (scratch / "sample.bin").write_bytes(code + data)
    project = scratch / "sample.bin.ouro"
    with ProgramDB(project) as program:
        for key, value in (("binary", "sample.bin"), ("language", "x86:LE:64:default")):
            program.set_meta(key, value)
        program.set_meta("format", "raw")
        program.set_meta("pointer_size", 8)
        # A value with no form in JSON, which the JSON gives as hexadecimal.
        program.set_meta("stamp", bytes.fromhex("0b5e55ed"))
        program.add_segment(".text", 0x1000, 0x20, 0, 0x20, executable=True)
        program.add_segment(".data", 0xFFF8, 0x20, 0x20, 0x10, writable=True)
        program.add_patch(0x10000, (2).to_bytes(8, "little"))
        for entry, name, stop in ((0x1000, "main", 0x100B), (0x1010, "helper", 0x1018)):
            program.add_function(entry, name)
            program.add_symbol(entry, name, "function")
            program.execute("INSERT INTO blocks VALUES (?, ?, ?)", (entry, stop, entry))
        program.add_entry(0x1000, "main")
        program.add_symbol(0xFFF8, "greeting", "object", 3)
        program.add_symbol(0x10000, "counter", "object", 8)
        for row in (
            (0x1000, 1, "PUSH RBP", "", True),
            (0x1001, 3, "MOV RBP,RSP", "", True),
            (0x1004, 5, "CALL 0x1010", "C", True),
            (0x1006, 2, "ADD byte ptr [RAX],AL", "", True),
            (0x1009, 1, "POP RBP", "", True),
            (0x100A, 1, "RET", "r", False),
            (0x1010, 7, "LEA RAX,[0xfff8]", "", True),
            (0x1017, 1, "RET", "r", False),
        ):
            program.add_instruction(*row)
        program.add_xref(0x1004, 0x1010, "call")
        program.add_xref(0x1010, 0xFFF8, "data")
        program.add_string(0xFFF8, 3, "hi")
        program.add_string(0xFFFB, 4, "<&>")
        program.set_comment(0x1000, "The program starts here.\nIt calls helper.", "plate")
        program.set_comment(0x1004, "the only call", "pre")
        program.set_comment(0x1004, "into helper", "eol")
        program.set_comment(0x100A, "end of main", "post")
        program.set_comment(0x1010, "gives the greeting", "repeatable")
        program.add_bookmark(0x1010, "Note", "review", "look here")
        program.add_finding(0x1010, "made up", "a finding in a function")
        program.add_finding(0xFFF8, "made up", "a finding in data")
    return project


def golden_c(binary: Path) -> Path:
    return CORPUS / "golden" / "c" / f"{binary.parent.name}.{binary.name}.c"


def golden_high(binary: Path, level: str = "high") -> Path:
    """The C of a corpus binary as `ouro decompile --high`, or `--abstract`, prints it."""
    return CORPUS / "golden" / f"c-{level}" / f"{binary.parent.name}.{binary.name}.c"


def golden_names(binary: Path) -> Path:
    """The stored name suggestions for a corpus binary."""
    return CORPUS / "golden" / "names" / f"{binary.parent.name}.{binary.name}.json"


def golden_named(binary: Path) -> Path:
    """The C of a corpus binary with those suggestions applied."""
    return CORPUS / "golden" / "c-named" / f"{binary.parent.name}.{binary.name}.c"


def listed(take: Callable[[], int]) -> list[int]:
    """The next list of a written function: how many numbers it has, and then each."""
    return [take() for _ in range(take())]


def held_by(take: Callable[[], int]) -> list[int]:
    """What a property holds, its form first."""
    form = take()
    if form == flat.UNIT:
        return [form]
    if form in (flat.INT, flat.ADDRESS):
        return [form, take()]
    if form == flat.PLACE:
        return [form, take(), take(), take()]
    count = take()
    if form == flat.LIST:
        return [form, count, *(number for _ in range(count) for number in held_by(take))]
    return [form, count, *(take() for _ in range(count))]


def carried_by(take: Callable[[], int]) -> list[int]:
    """What the next operation carries: for each thing which it is, and what it holds."""
    return [number for _ in range(take()) for number in (take(), *held_by(take))]


def unchanged(numbers: Sequence[int], rested: bool = False) -> list[int]:
    """The answer that describes a written function exactly as it was written.

    It is made from the numbers alone, as the twin makes its answers, so it also shows
    that the numbers hold all an answer needs.
    """
    read = iter(numbers)
    take = read.__next__
    assert take() == flat.VERSION
    listed(take)
    for _ in range(take()):
        take(), take()
    # An answer says what changed, and is for a function written without what its
    # operations carry: one written with that is made anew.
    assert take() == 0
    blocks: list[tuple[list[int], list[int]]] = []
    wiring: list[tuple[list[int], list[int]]] = []
    values = 0
    ops = 0
    for _ in range(take()):
        count = len(listed(take))
        arguments = list(range(values, values + count))
        values += count
        own = []
        for _ in range(take()):
            take(), carried_by(take)
            operands = listed(take)
            values += len(listed(take))
            own.append(ops)
            ops += 1
            wiring.append((operands, listed(take)))
        blocks.append((arguments, own))
    answer = [1, int(rested), 0, 0, 0, len(blocks)]
    for number, (arguments, own) in enumerate(blocks):
        answer += [number, len(arguments), *arguments, len(own), *own]
    for operands, successors in wiring:
        answer += [len(operands), *operands, len(successors), *successors]
    # Who reads each value and who leads to each block are in the same order in both.
    return answer + list(read)


def regions_of(region: Region) -> Iterator[Region]:
    """A region and every region its operations hold, however deeply, each once.

    A region comes before the regions its own operations hold.
    """
    pending = [region]
    while pending:
        region = pending.pop()
        yield region
        held = [inner for block in region.blocks for op in block.ops for inner in op.regions]
        pending.extend(reversed(held))


def well_linked(region: Region) -> None:
    """Every link of a region agrees with the link that is its other end.

    So does every link of the regions its operations hold.
    """
    read_by: dict[int, Any] = {}

    def walk(read: Any) -> None:
        before, use = None, read.first_use
        while use is not None:
            assert use._prev_use is before and id(use) not in read_by
            read_by[id(use)] = read
            before, use = use, use._next_use

    regions = list(regions_of(region))
    for inner in regions:
        blocks = list(inner.blocks)
        assert inner._first_block is blocks[0] and inner._last_block is blocks[-1]
        for at, block in enumerate(blocks):
            assert block.parent is inner
            assert block._prev_block is (blocks[at - 1] if at else None)
            walk(block)
            for index, argument in enumerate(block._args):
                assert argument.block is block and argument.index == index
                walk(argument)
            ops = list(block.ops)
            assert block._first_op is (ops[0] if ops else None)
            assert block._last_op is (ops[-1] if ops else None)
            for index, op in enumerate(ops):
                assert op.parent is block and op._prev_op is (ops[index - 1] if index else None)
                assert all(held.parent is op for held in op.regions)
                for result in op.results:
                    walk(result)
    slots = 0
    for inner in regions:
        for block in inner.blocks:
            for op in block.ops:
                for read, uses in (
                    (op._operands, op._operand_uses),
                    (op._successors, op._successor_uses),
                ):
                    for index, (what, use) in enumerate(zip(read, uses, strict=True)):
                        assert use._operation is op and use._index == index
                        assert read_by[id(use)] is what
                        slots += 1
    # No list holds a reader that is not an operand or a successor of an operation here.
    assert slots == len(read_by)


def copy_of(module: ModuleOp, numbers: list[int]) -> ModuleOp:
    """A copy of a function with every list of readers in the function's own order.

    Cloning alone lists a value's readers in the order the clone was built, and the
    order of work goes by the lists. `numbers` is the function, written.
    """
    copy = module.clone()
    region = body_of(copy)
    rebuild.put(region, flat.write(region), unchanged(numbers))
    return copy


def shape_of(module: ModuleOp) -> tuple[str, list[type], list[list[tuple[int, int]]]]:
    """A function as printed, each operation's class, and who reads each value and leads
    to each block, in order.

    Operations are counted, not named, so two functions built apart have one shape exactly
    when a pass that goes by either could not tell them apart. The regions that operations
    hold are part of the shape. The print is the generic one, which leaves out nothing an
    operation carries; the form a class prints itself in may.
    """
    region = body_of(module)
    well_linked(region)
    blocks = [block for inner in regions_of(region) for block in inner.blocks]
    ops = [op for block in blocks for op in block.ops]
    place = {op: at for at, op in enumerate(ops)}
    links = []
    for block in blocks:
        links.append([(place[use.operation], use.index) for use in block.uses])
        for value in (*block.args, *(result for op in block.ops for result in op.results)):
            links.append([(place[use.operation], use.index) for use in value.uses])
    printed = StringIO()
    Printer(stream=printed, print_generic_format=True).print_op(module)
    return printed.getvalue(), [type(op) for op in ops], links


def small() -> tuple[ModuleOp, Region]:
    """Three blocks: the first adds five to its argument, doubles the sum for nobody and
    hands the sum to the third, which hands it to the second, which returns it."""
    entry = Block(arg_types=[int_type(4)])
    five = ConstOp.of(5, 4)
    total = compute(ADD, (entry.args[0], five.result), 4)
    double = compute(ADD, (total.result, total.result), 4)
    after = Block(arg_types=[int_type(4)])
    after.add_op(func.ReturnOp(after.args[0]))
    middle = Block(arg_types=[int_type(4)])
    middle.add_op(cf.BranchOp(after, middle.args[0]))
    entry.add_ops([five, total, double, cf.BranchOp(middle, total.result)])
    region = Region([entry, after, middle])
    return ModuleOp([func.FuncOp("f", ((int_type(4),), (int_type(4),)), region)]), region


Around = Callable[[ModuleOp, Region, tuple[str, ...], Callable[[], bool]], bool]
WANTED = (
    ("elf-x86_64/wide.O2", ("main", "mul128", "add128", "muldiv")),
    ("elf-x86_64/basic.O0", ("gcd", "classify", "main")),
    ("obf-x86_64/mba.O1", ("mba_long", "opaque_even", "opaque_square")),
    ("obf-x86_64/flatten.O1", ("flat_gcd", "flat_steps")),
)


def corpus_functions(scratch: Path, whole_corpus: bool = False) -> Iterator[tuple[Analysis, int]]:
    """Functions of the corpus, each as the analysis of its program and its address.

    They are some functions of four programs or, with `whole_corpus`, every function of
    every program that has a C golden.
    """
    programs: Sequence[tuple[Path, Sequence[str] | None]] = [
        (CORPUS / binary, names) for binary, names in WANTED
    ]
    if whole_corpus:
        programs = [(binary, None) for binary in decompile_binaries()]
    for binary, names in programs:
        folder = scratch / f"{binary.parent.name}-{binary.name}"
        folder.mkdir()
        with analysed(folder, binary) as analysis:
            if names is None:
                entries = [function.entry for function in analysis.program.functions()]
            else:
                found = [analysis.program.function_named(name) for name in names]
                assert None not in found, (binary, names)
                entries = [function.entry for function in found if function is not None]
            for entry in entries:
                yield analysis, entry


def ssa_steps(
    analysis: Analysis,
    region: Region,
    entry: int = 0,
    calls: Calls | None = None,
    changes: dict[int, Any] | None = None,
) -> list[Callable[[], object]]:
    """What `into_ssa` of `passes/pcode/heritage.py` does to a function, a step at a time.

    Each is run after the one before it. The last is the `simplify`, by the Python alone,
    and gives whether the function came to rest. `changes` is told what a call of each
    function may leave changed, as `calls` answers it, and of this one, at `entry`.
    """
    language, prototype = analysis.language, analysis.conventions.default
    pointer = register_key(language, analysis.conventions.stack_pointer)
    assert pointer is not None
    places: list[Key] = []
    asked = Calls(analysis.program) if calls is None else calls
    changed: dict[int, Any] = {} if changes is None else changes

    def effects() -> None:
        changed.update(overwritten(region, entry, asked.overwrites))
        call_effects(region, language, prototype, pointer, changed)

    def covered() -> None:
        bigendian = language.register_space.bigendian
        places[:] = cover(region, lambda space: space in (REGISTER, UNIQUE), bigendian)

    return [
        lambda: to_cf(region),
        effects,
        covered,
        lambda: clobber(region, language, analysis.conventions, places, changed),
        lambda: promote(region, places, heritage_module.entered(language, analysis.conventions)),
        rounds_of(region),
    ]


def rounds_of(region: Region) -> Callable[[], bool]:
    """A `simplify` of a function by the Python alone. It gives whether that came to rest."""
    return lambda: simplify_module._rounds(region, (simplify_module.GROUP,))


def signature_steps(
    analysis: Analysis, region: Region, entry: int, calls: Calls, changes: dict[int, Any]
) -> list[Callable[[], Any]]:
    """What `recover_prototypes` does to a function, a step at a time: its calls are cut
    down, it is simplified, and what it takes and gives is found, which the last step gives
    as the pass has noted it by then. `changes` says what a call of it may leave changed."""
    language, prototype = analysis.language, analysis.conventions.default
    integers, result = integer_registers(language, prototype)
    how, rounds = reals_of(analysis), rounds_of(region)
    targets: dict[Operation, int] = {}
    second: dict[str, bool] = {}

    def trimmed() -> None:
        targets.update(trim_calls(region, calls, integers, stacked_of(analysis), how))
        given = analysis.program.gives_pair(entry)
        second.update(join_returns(region, second_register(language, prototype), given))

    def signed() -> dict[str, Any]:
        pairs = find_pairs(region, targets)
        if pairs:
            rounds()
        found, registers = recover_signature(region, integers, result, how)
        if take_from_lanes(region, language.default_space.bigendian):
            rounds()
        own = {} if changes[entry] is None else {"overwrites": changes[entry]}
        return {"pairs": pairs, "signature": found | second | own, "parameters": registers}

    return [trimmed, rounds, signed]


def heritage_steps(
    analysis: Analysis, region: Region, calls: Calls | None = None, entry: int = 0
) -> list[Callable[[], Any]]:
    """What `Heritage.apply` does to a lifted function, a step at a time.

    Each is run after the one before it. A `simplify`, by the Python alone, gives whether
    the function came to rest; the step that recovers the signature gives what the pass has
    noted by then, and the one that recovers the stack frame gives the frame. `calls`
    answers where each call goes, in place of the program.
    """
    calls = Calls(analysis.program) if calls is None else calls
    changes: dict[int, Any] = {}
    rounds = rounds_of(region)

    def framed() -> list[tuple[int, int]]:
        context = FunctionContext(analysis, entry)
        recover_frame(region, context, lambda _: rounds())
        return context.notes["frame"]

    return [
        *ssa_steps(analysis, region, entry, calls, changes),
        *signature_steps(analysis, region, entry, calls, changes),
        lambda: heritage_module.drop_stack_checks(region),
        rounds,
        framed,
        rounds,
    ]


def untouched(numbers: list[int]) -> dict[str, Any]:
    """What the compiled `heritage` answers of a function when stopped before its first
    step."""
    return {"rested": False, "function": numbers, "signature": None, "pairs": [], "frame": None}


def through_the_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, around: Around, whole_corpus: bool = False
) -> None:
    """Decompile functions of the corpus, with `around` in place of every `simplify`.

    `around` is given the function, the region, the rule groups that were asked for and a
    call that runs that `simplify`, whichever pass asked. The functions are those
    `corpus_functions` gives.

    The `simplify` that `settle` asks for also says what is left for its folds. `around`
    is told of that run as of any other, and `settle` still gets all that was said.
    """
    for name in DEFAULT_PASSES:
        registry.get("passes", name)
    whole, and_look = simplify_module.simplify, simplify_module.simplify_and_look
    now: list[ModuleOp] = []

    def watched(region: Region, groups: tuple[str, ...] = (simplify_module.GROUP,)) -> bool:
        return around(now[-1], region, groups, lambda: whole(region, groups))

    def watched_look(region: Region, groups: tuple[str, ...]) -> int:
        said: list[int] = []

        def run() -> bool:
            said.append(and_look(region, groups))
            return bool(said[-1] & simplify_module.RESTED)

        around(now[-1], region, groups, run)
        (seen,) = said
        return seen

    for name, held in list(sys.modules.items()):
        if not name.startswith("ouroboros."):
            continue
        if getattr(held, "simplify", None) is whole:
            monkeypatch.setattr(held, "simplify", watched)
        if getattr(held, "simplify_and_look", None) is and_look:
            monkeypatch.setattr(held, "simplify_and_look", watched_look)
    # The compiled `heritage` runs every `simplify` of the pass itself, where `around`
    # would not be asked. Here the Python does the pass, so every run is seen.
    monkeypatch.setattr(heritage_module, "_by_twin", lambda *_: False)
    # The whole corpus is checked after every pass by the decompile tests.
    pipeline = PassPipeline(debug=not whole_corpus)
    for analysis, entry in corpus_functions(tmp_path, whole_corpus):
        now.append(registry.get("frontends", analysis.frontend).lift(analysis, entry))
        pipeline.run_passes(now[-1], FunctionContext(analysis, entry))


# The address spaces of a language, in their order: a place names its space by its place here.
SPACES = ("const", "unique", "register", "ram")
REG = "register"


def noted(address: int, *ops: Operation) -> list[Operation]:
    """Operations as a front end leaves them: each says which instruction it came from."""
    for op in ops:
        op.attributes[AT] = IntAttr(address)
    return list(ops)


def leave(*values: Any) -> ReturnOp:
    return ReturnOp.build(operands=[list(values)])


def known_by_name(given: SSAValue, returned: SSAValue) -> list[Operation]:
    """What the passes after SSA form know by name, and the floating-point numbers that
    calls take and give, at the end of a block that returns one."""
    string = high.SymbolOp.create(
        properties={
            "address": IntAttr(0x3000),
            "symbol": StringAttr("greeting"),
            "text": StringAttr("na\u00efve"),
        },
        result_types=(int_type(8),),
    )
    inside = high.SymbolOp.create(
        properties={
            "address": IntAttr((1 << 64) - 16),
            "symbol": StringAttr("table"),
            "offset": IntAttr(8),
            "size": IntAttr(64),
        },
        result_types=(int_type(8),),
    )
    field = high.MemberOp.create(
        operands=(inside.result,),
        properties={
            "field": StringAttr("angle"),
            "size": IntAttr(8),
            "alias": StringAttr(""),
            "target": StringAttr("shape"),
            "real": UnitAttr(),
        },
        result_types=(int_type(8),),
    )
    takes_reals = {"reals": ArrayAttr([IntAttr(1), IntAttr(3)]), "returns_real": UnitAttr()}
    known = CallOp.create(
        operands=(given, returned),
        properties={"target": IntAttr(0x2000), "outputs": ArrayAttr([]), **takes_reals},
    )
    named = high.CallOp.create(
        operands=(field.result, returned),
        properties={"callee": StringAttr("pow"), **takes_reals},
        result_types=(int_type(8),),
    )
    leaves = ReturnOp.create(operands=(returned,), properties={"returns_real": UnitAttr()})
    return [string, inside, field, known, named, leaves]


def every_form() -> tuple[ModuleOp, Region]:
    """A function whose operations carry every form of thing, and some that carry nothing."""
    entry, first, second = Block(arg_types=[int_type(8)]), Block(), Block()
    given = entry.args[0]
    a0, f0 = VarnodeAttr.of(REG, 0, 8), VarnodeAttr.of(REG, 64, 16)
    # The last eight bytes there are: an offset is written as a signed word.
    last = ReadOp.of("ram", (1 << 64) - 8, 8)
    known = CallOp.build(
        operands=[[given]],
        properties={
            "target": IntAttr(0x2000),
            "inputs": ArrayAttr([a0]),
            "outputs": ArrayAttr([a0, f0]),
        },
        result_types=[[int_type(8), int_type(16)]],
    )
    computed = CallIndOp.build(
        operands=[given, [last.result]],
        properties={"inputs": ArrayAttr([a0]), "outputs": ArrayAttr([])},
        result_types=[[]],
    )
    other = CallOtherOp.build(
        operands=[[given]], properties={"userop": StringAttr("made_up")}, result_types=[[]]
    )
    where = InputOp.create(
        properties={"varnode": VarnodeAttr.of(REG, 8, 8)}, result_types=(int_type(8),)
    )
    jump = BranchIndOp.build(
        operands=[where.result],
        successors=[[first, second]],
        properties={"targets": ArrayAttr([IntAttr(0x1010), IntAttr(0x1020)])},
    )
    entry.add_ops(noted(0x1000, last, known))
    entry.add_ops([computed, *noted(0x1008, other, ConstOp.of(7, 8), ConstOp.of(9, 8))])
    entry.add_ops([ConstOp.of(7, 8), where, *noted(0x100C, jump)])

    flag = BoolOp.create(operands=(given,), result_types=(i1,))
    first.add_ops(
        [flag, *noted(0x1010, cf.ConditionalBranchOp(flag.result, second, [], second, []))]
    )
    loaded, nothing = LoadOp.of(given, 8), UndefOp.create(result_types=(int_type(8),))
    second.add_ops([loaded, StoreOp.of(given, loaded.result), nothing])
    # What `heritage` makes of calls and of the stack frame. A call cut down to the
    # arguments its callee takes no longer says which registers they arrive in.
    trimmed = CallOp.build(
        operands=[[given]],
        properties={"target": IntAttr(0x2000), "outputs": ArrayAttr([a0])},
        result_types=[[int_type(8)]],
    )
    through = CallIndOp.build(
        operands=[given, []], properties={"outputs": ArrayAttr([])}, result_types=[[]]
    )
    named = high.CallOp.build(
        operands=[[given]],
        properties={"callee": StringAttr("by_name")},
        result_types=[[int_type(8)]],
    )
    held = high.VarOp.build(
        properties={"offset": IntAttr(-24), "size": IntAttr(16)}, result_types=[int_type(8)]
    )
    # A slot of the stack frame lies below the stack pointer on entry, or above it.
    below = ReadOp.of(STACK, -8, 8)
    second.add_ops(noted(0x1020, trimmed, named))
    second.add_ops([through, held, below, WriteOp.of(STACK, 16, 8, below.result)])
    second.add_ops(known_by_name(given, nothing.result))
    region = Region([entry, first, second])
    return ModuleOp([func.FuncOp("f", ((int_type(8),), ()), region)]), region
