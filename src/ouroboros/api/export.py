"""Exporters, after Ghidra's: the program written out in a format other tools read.

`ouro export <target> --format <name>`, a script (`write`, or the shipped `ExportProgram.py`)
and `ouro decompile` reach the same code. Ghidra's exporters were read for what each writes
(its help page, `ExporterPlugin/exporter.htm`); none of its code is copied. An exporter reads
the project file and writes text a line or a record at a time, so a large program is never
held whole. None writes a program (`ouro` writes none), so Ghidra's Original File, Raw Bytes
and GZF exporters have no counterpart here.

- `c`: every function decompiled, what is out of date done first (Ghidra's C/C++).
- `ascii` and `html`: the listing: each instruction and string with its bytes, labels,
  comments, bookmarks and references both ways, and what lies between them counted
  (Ghidra's Ascii and HTML). In the HTML every reference is a link to its place.
- `json`: what the project file holds of the program, table by table (where Ghidra has XML).
- `sarif`: the findings as SARIF 2.1.0, which tools that gather static-analysis results read.
  Ghidra's SARIF exporter writes the program itself; `json` does that here.
- `ihex`: the bytes of memory that has bytes, as Intel HEX records (Ghidra's Intel Hex).
"""

from __future__ import annotations

import heapq
import html
import json
import shlex
import textwrap
from collections.abc import Callable, Iterator
from itertools import groupby
from pathlib import Path
from typing import Any, TextIO

from ouroboros.abi import mangled
from ouroboros.analysis.session import Analysis
from ouroboros.analysis.signatures import KNOWN_FUNCTIONS
from ouroboros.codegen import names
from ouroboros.codegen.unit import Unit
from ouroboros.core.languages import Target
from ouroboros.core.registry import registry
from ouroboros.core.text import Length, in_comment, one_line
from ouroboros.db.program import Function, ProgramDB
from ouroboros.passes.pcode.shared import report_unguarded
from ouroboros.passes.pipeline import PassPipeline

FORMATS = ("c", "ascii", "html", "json", "sarif", "ihex")
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
# Bytes shown beside an instruction or a string; a longer one shows these and `..`.
SHOWN_BYTES = 8

# The names the compiler's runtime gives the functions it adds to a program, found by
# their bytes where the file names none.
# ponytail: ELF only; the start-up code of PE and Mach-O files is printed.
RUNTIME = {name for known in KNOWN_FUNCTIONS.values() for name, _ in known}
RUNTIME |= {"__libc_csu_init", "__libc_csu_fini", "_dl_relocate_static_pie"}

# The functions the compiler calls for arithmetic the processor has no instruction for. Its
# own library has them, for a program to be linked with again.
ARITHMETIC = {
    f"__{sign}{name}{width}"
    for sign, name in (
        ("u", "div"), ("u", "mod"), ("", "div"), ("", "mod"), ("", "mul"), ("", "ashl"),
        ("", "ashr"), ("", "lshr"), ("u", "divmod"), ("", "divmod"),
    )
    for width in ("si3", "di3", "ti3", "di4", "ti4")
}  # fmt: skip

# What the JSON holds, table by table, each in an order that does not change.
TABLES = {
    "segments": "SELECT * FROM segments ORDER BY start, id",
    "entries": "SELECT * FROM entries ORDER BY address",
    "imports": "SELECT * FROM imports ORDER BY slot",
    "symbols": "SELECT * FROM symbols ORDER BY address, id",
    "functions": "SELECT * FROM functions ORDER BY entry",
    "instructions": "SELECT * FROM instructions ORDER BY address",
    "xrefs": "SELECT * FROM xrefs ORDER BY source, target, kind",
    "comments": "SELECT * FROM comments ORDER BY address, kind",
    "bookmarks": "SELECT * FROM bookmarks ORDER BY address, id",
    "strings": "SELECT * FROM strings ORDER BY address",
    "data": "SELECT * FROM data ORDER BY address",
    "libraries": "SELECT * FROM libraries ORDER BY position",
    "exports": "SELECT * FROM exports ORDER BY name, address",
    "equates": "SELECT * FROM equates ORDER BY rowid",
    "equate_references": "SELECT * FROM equate_references ORDER BY rowid",
    "findings": "SELECT * FROM findings ORDER BY address, kind, detail",
}

# A piece of a listing line: text, or text that names an address (a link in the HTML).
Part = str | tuple[int, str]


def thunk_text(program: ProgramDB, function: Function) -> str:
    """One line for a function that only passes control on: what it is and where it goes. It
    is a comment, as every call of the function is written as a call of where it goes."""
    hop = program.trampoline_at(function.entry)
    kind = "import" if hop is None else hop.kind
    if hop is not None and hop.final is None and hop.register:
        body = f"void {function.name}(void) {{ (*{hop.register})(); }}"
    elif kind == "import":
        body = f"extern {function.thunk}();"
    else:
        body = f"void {function.name}(void) {{ {function.thunk}(); }}"
    return f"/* {kind} trampoline at {function.entry:#x}: {in_comment(body)} */\n"


def function_texts(analysis: Analysis, emitter: str, thunks: bool = False) -> dict[int, str]:
    """The stored output of every function, by entry address, in address order.

    Functions that only pass control on are left out unless `thunks` asks for them.
    """
    program = analysis.program
    failures = dict(
        program.execute("SELECT function, error FROM decompile_state WHERE error IS NOT NULL")
    )
    texts, length = {}, Length(program.binary_size)
    for function in program.functions():
        if function.thunk:
            if thunks:
                texts[function.entry] = thunk_text(program, function)
            continue
        text = program.output(function.entry, emitter)
        if function.entry in failures:
            said = f"{function.name}: not decompiled: {failures[function.entry]}"
            # Python has no comment that opens and closes.
            python = emitter == "python"
            text = f"# {one_line(said)}\n" if python else f"/* {in_comment(said)} */\n"
        if text is not None:
            texts[function.entry] = length.of(text.rstrip("\n") + "\n")
    return texts


def startup(program: ProgramDB, function: Function) -> bool:
    """Whether a function is code the C library or the linker adds to a program: one in
    a section they make, one the compiler's runtime names, or the entry point of a
    program whose `main` is another function, with what that does after its last call."""
    segment = program.segment_at(function.entry)
    section = "" if segment is None else segment.name
    if section in (".init", ".fini") or section.startswith(".plt") or function.name in RUNTIME:
        return True
    main = program.function_named("main")
    if main is None or main.entry == function.entry:
        return False
    start = program.meta("entry")
    if function.entry == start:
        return True
    follows = program.execute(
        "SELECT 1 FROM blocks WHERE function = ? AND stop = ?", (start, function.entry)
    ).fetchone()
    unnamed = function.name == f"FUN_{function.entry:08x}"
    return (follows is not None and unnamed) and all(
        xref.source == function.entry for xref in program.xrefs_to(function.entry)
    )


def left_out(program: ProgramDB, texts: dict[int, str]) -> list[str]:
    """Takes the code the C library, the linker and the compiler add to a program out of
    `texts`, and gives the comment that names what was taken out, if anything was."""
    # What only passes control on is among them where it was asked for.
    functions = [each for each in map(program.function_at, texts) if each and not each.thunk]
    added = {
        "start-up code the C library and the linker add": [
            each for each in functions if startup(program, each)
        ],
        "code the compiler adds to do arithmetic": [
            each
            for each in functions
            if each.name in ARITHMETIC or each.name.startswith("compiler_rt.")
        ],
    }
    said = []
    for what, found in added.items():
        if found:
            said.append(f"Left out as {what}: {', '.join(each.name for each in found)}.")
        for each in found:
            texts.pop(each.entry, None)
    if not said:
        return []
    text = in_comment(" ".join(said))
    text = textwrap.fill(text, 96, initial_indent="/* ", subsequent_indent="   ")
    return [text + " */\n"]


def compile_with(program: ProgramDB, language: str) -> str:
    """The comment that says how to compile a listing so that it does what the program does."""
    compiler, file = ("gcc", "FILE.c") if language == "c" else ("g++", "FILE.cpp")
    # Only an ELF library is linked by the name its file has.
    files = [name for name, _ in program.libraries() if name.startswith("lib") and ".so" in name]
    names = [name.removeprefix("lib").partition(".so")[0] for name in files]
    # The line is there to be copied into a shell, and a name can hold any sign.
    linked = "".join(f" {shlex.quote(f'-l{name}')}" for name in names if name != "c")
    # In a processor numbers wrap around, and so do addresses. `-fwrapv` tells of numbers only.
    options = "-fno-strict-overflow -fno-strict-aliasing"
    return f"/* Compile with: {in_comment(f'{compiler} {options} {file}{linked}')} */\n"


def demangled(analysis: Analysis, function: Function, text: str, language: str) -> str:
    """A function's text with the name its own language writes it under right above the
    C spelling of it, where its name was mangled."""
    written = analysis.program.meta(f"mangled.{function.name}")
    readable = mangled.read(written) if written and language in ("c", "c++", "rust") else None
    if readable is None:
        return text
    whole = names.functions(text)[-1]
    cut = len(text) - len(whole)
    cut += whole.rfind("};\n\n") + 4 if whole.startswith("struct ") else 0
    return f"{text[:cut]}/* {in_comment(readable.demangled)} */\n{text[cut:]}"


def once(text: str, declared: set[str]) -> str:
    """A function's text without the structure declarations an earlier function printed."""
    kept = []
    while text.startswith("struct "):
        block, _, text = text.partition("};\n\n")
        if block not in declared:
            declared.add(block)
            kept.append(block + "};\n\n")
    return "".join(kept) + text


def listing(
    analysis: Analysis,
    emitter: str,
    only: str | None = None,
    naming: names.Naming | None = None,
    version: str = "",
    thunks: bool = False,
) -> str:
    """Every function's text in address order, under suggested names when some are given.
    A whole program in C is one file a compiler takes: it leaves out what the C library,
    the linker and the compiler add, and declares first what the functions need."""
    texts = function_texts(analysis, emitter, thunks)
    language = registry.get("emitters", emitter).language
    parts = []
    if not only and language in ("c", "c++"):
        parts = left_out(analysis.program, texts)
        needed, texts = Unit(analysis, texts, Target.of(language, version)).write()
        if naming is not None:
            needed = [names.rename(part, naming.globals) for part in needed]
        parts += [compile_with(analysis.program, language), *needed]
    declared: set[str] = set()
    for entry, text in texts.items():
        function = analysis.program.function_at(entry)
        assert function is not None
        if naming is not None:
            text = naming.apply(entry, text)
        if only and only not in (function.name, f"{entry:#x}", names.defined_name(text)):
            continue
        parts.append(demangled(analysis, function, once(text, declared), language))
    return "\n".join(parts)


def decompile_queued(analysis: Analysis, pipeline: PassPipeline, jobs: int = 1) -> tuple[int, int]:
    """Decompile what the pipeline has queued: how many functions were done, and how many failed."""
    done = 0
    failed = 0
    for _entry, result in pipeline.work(analysis, jobs=jobs):
        done += 1
        failed += isinstance(result, Exception)
    if done:
        report_unguarded(analysis.program)
        analysis.program.commit()
    return done, failed


def write(
    analysis: Analysis,
    format: str,
    out: TextIO,
    *,
    pipeline: PassPipeline | None = None,
    jobs: int = 1,
    record_size: int = 16,
) -> None:
    """Write the program to `out` in one of `FORMATS`.

    `c` prints what `pipeline` prints (C, unless it names another language), decompiling first
    in `jobs` processes what is not up to date. `record_size` is the bytes of an Intel HEX record.
    """
    program = analysis.program
    if format == "c":
        pipeline = pipeline or PassPipeline()
        pipeline.enqueue(analysis)
        decompile_queued(analysis, pipeline, jobs)
        out.write(listing(analysis, pipeline.emitter, version=pipeline.version))
        return
    exporters: dict[str, Callable[[], Iterator[str]]] = {
        "ascii": lambda: (_text(parts) for _, parts in _lines(program)),
        "html": lambda: _html(program),
        "json": lambda: _json(program),
        "sarif": lambda: _sarif(program),
        "ihex": lambda: _intel_hex(program, record_size),
    }
    if format not in exporters:
        raise ValueError(f"no exporter {format}; there are {', '.join(FORMATS)}")
    out.writelines(exporters[format]())


def _name(program: ProgramDB) -> str:
    return Path(str(program.meta("binary"))).name


def _lines(program: ProgramDB) -> Iterator[tuple[int | None, list[Part]]]:
    """The listing, a line at a time, each with the address it is the place of, if any."""
    segments = program.segments()
    width = 16 if any(segment.stop > 1 << 32 for segment in segments) else 8
    yield None, [f"; {_name(program)}: {program.meta('language')}, {program.meta('format')}"]
    for segment in segments:
        flags = (segment.readable, segment.writable, segment.executable)
        rwx = "".join(flag if on else "-" for flag, on in zip("rwx", flags, strict=True))
        yield None, [""]
        yield (
            None,
            [f"; {segment.name}: {segment.start:0{width}x} to {segment.stop:0{width}x}, {rwx}"],
        )
        cursor = segment.start
        for address, group in groupby(_items(program, segment.start, segment.stop), lambda x: x[0]):
            if address > cursor:
                yield None, [_gap(cursor, address, width)]
                cursor = address
            lines = _header(program, address, width)
            for _, length, text, is_string in group:
                if length:
                    data = program.read(address, min(length, SHOWN_BYTES + 1))
                    shown = " ".join(f"{byte:02x}" for byte in data[:SHOWN_BYTES])
                    shown += " .." if length > SHOWN_BYTES else ""
                    place = f"    {address:0{width}x}  {shown:<{3 * SHOWN_BYTES + 2}}  "
                    said = f"ds {json.dumps(text)}" if is_string else text
                    lines.append(_notes(program, address, place, said, width))
                    cursor = max(cursor, address + length)
            lines += [[f"    ; {line}"] for line in _comment(program, address, "post")]
            # The first line with something on it is the address's place, for a link to it.
            anchored = False
            for parts in lines:
                here = not anchored and parts != [""]
                anchored |= here
                yield (address if here else None), parts
        if cursor < segment.stop:
            yield None, [_gap(cursor, segment.stop, width)]


def _gap(start: int, stop: int, width: int) -> str:
    """A line for bytes that are neither an instruction nor a string."""
    count = stop - start
    return f"    {start:0{width}x}  ?? ({count} byte{'' if count == 1 else 's'})"


def _items(program: ProgramDB, start: int, stop: int) -> Iterator[tuple[int, int, str, int]]:
    """What the listing shows in a segment, in address order, as address, length, text and
    whether it is a string: labels (of no length), instructions and strings."""
    span = (start, stop)
    labels = program.execute(
        "SELECT DISTINCT address, 0, '', 0 FROM symbols WHERE address >= ? AND address < ?"
        " ORDER BY address",
        span,
    )
    code = program.execute(
        "SELECT address, length, text, 0 FROM instructions WHERE address >= ? AND address < ?"
        " ORDER BY address",
        span,
    )
    strings = program.execute(
        "SELECT address, length, value, 1 FROM strings WHERE address >= ? AND address < ?"
        " ORDER BY address",
        span,
    )
    return heapq.merge(labels, code, strings)


def _header(program: ProgramDB, address: int, width: int) -> list[list[Part]]:
    """The lines above what is at an address: its function, comments, labels and references."""
    lines: list[list[Part]] = []
    function = program.function_at(address)
    if function is not None:
        said = f"; function {function.name}"
        said += ", which does not return" if function.noreturn else ""
        said += f", which passes control to {function.thunk}" if function.thunk else ""
        lines += [[""], [said]]
    lines += [[f"; {line}"] for line in _comment(program, address, "plate")]
    if program.execute("SELECT 1 FROM entries WHERE address = ?", (address,)).fetchone():
        lines.append(["; entry point"])
    lines += [[f"{name}:"] for name in dict.fromkeys(s.name for s in program.symbols_at(address))]
    sources = list(program.xrefs_to(address))
    if sources:
        parts: list[Part] = [f"    ; XREF[{len(sources)}]: "]
        for index, xref in enumerate(sources):
            parts += [", "] if index else []
            parts += [(xref.source, f"{xref.source:0{width}x}"), f"({xref.kind})"]
        lines.append(parts)
    for mark in program.bookmarks(address):
        lines.append([f"    ; bookmark {mark.type}, {mark.category}: {mark.comment}"])
    lines += [[f"    ; {line}"] for line in _comment(program, address, "pre")]
    return lines


def _notes(program: ProgramDB, address: int, place: str, said: str, width: int) -> list[Part]:
    """An instruction's or a string's line with its comments and where it refers to."""
    notes: list[list[Part]] = [
        [" ".join(_comment(program, address, kind))] for kind in ("eol", "repeatable")
    ]
    notes = [note for note in notes if note != [""]]
    for xref in program.xrefs_from(address):
        notes.append(
            ["-> ", (xref.target, _called(program, xref.target, width)), f" ({xref.kind})"]
        )
    if not notes:
        return [place + said]
    parts: list[Part] = [f"{place}{said:<32}"]
    for index, note in enumerate(notes):
        parts += ["  ; " if index == 0 else "; ", *note]
    return parts


def _called(program: ProgramDB, address: int, width: int) -> str:
    """What a reference reaches, by name where it has one."""
    function = program.function_at(address)
    if function is not None:
        return function.name
    symbol = next(iter(program.symbols_at(address)), None)
    if symbol is not None:
        return symbol.name
    text = program.string_at(address)
    return f"{address:0{width}x}" if text is None else json.dumps(text)


def _comment(program: ProgramDB, address: int, kind: str) -> list[str]:
    text = program.comment_at(address, kind)
    return [] if text is None else text.splitlines()


def _text(parts: list[Part]) -> str:
    return "".join(part if isinstance(part, str) else part[1] for part in parts).rstrip() + "\n"


def _html(program: ProgramDB) -> Iterator[str]:
    title = html.escape(_name(program))
    yield (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{title}</title>\n"
        "<style>a { color: inherit; } :target { background: #fff3a0; }</style>\n"
        "</head>\n<body>\n<pre>\n"
    )
    for anchor, parts in _lines(program):
        made = "".join(
            html.escape(part)
            if isinstance(part, str)
            else f'<a href="#a{part[0]:x}">{html.escape(part[1])}</a>'
            for part in parts
        ).rstrip()
        yield (made if anchor is None else f'<span id="a{anchor:x}">{made}</span>') + "\n"
    yield "</pre>\n</body>\n</html>\n"


def _plain(value: object) -> str:
    """A value JSON has no form for, as text: bytes as hexadecimal."""
    if isinstance(value, bytes):
        return value.hex()
    raise TypeError(f"{type(value).__name__} is not written as JSON")


def _json(program: ProgramDB) -> Iterator[str]:
    meta = dict(program.execute("SELECT key, value FROM meta ORDER BY key").fetchall())
    yield '{\n"meta": ' + json.dumps(meta, default=_plain)
    for table, sql in TABLES.items():
        yield f',\n"{table}": ['
        cursor = program.execute(sql)
        keys = [column[0] for column in cursor.description]
        for index, values in enumerate(cursor):
            row: dict[str, Any] = dict(zip(keys, values, strict=True))
            if table == "functions":
                row["blocks"] = program.spans(row["entry"])
            yield ("\n" if index == 0 else ",\n") + json.dumps(row, default=_plain)
        yield "\n]"
    yield "\n}\n"


def _sarif(program: ProgramDB) -> Iterator[str]:
    """The findings, as results of SARIF 2.1.0, at their addresses in the binary."""
    artifact = {"uri": _name(program)}
    kinds = [kind for (kind,) in program.execute("SELECT DISTINCT kind FROM findings ORDER BY 1")]
    rules = [{"id": kind, "shortDescription": {"text": kind}} for kind in kinds]
    run = {
        "tool": {"driver": {"name": "ouro", "rules": rules}},
        "artifacts": [{"location": artifact}],
        "results": [],
    }
    whole = json.dumps({"$schema": SARIF_SCHEMA, "version": "2.1.0", "runs": [run]}, indent=1)
    # The results go where the empty list is, one at a time; nothing before them can hold
    # this text, since a quote inside a JSON string is written with a backslash.
    before, _, after = whole.rpartition('"results": []')
    yield before + '"results": ['
    for index, (address, kind, detail) in enumerate(program.findings()):
        location: dict[str, Any] = {
            "physicalLocation": {
                "artifactLocation": {**artifact, "index": 0},
                "address": {"absoluteAddress": address},
            }
        }
        function = program.execute(
            "SELECT f.name FROM blocks b JOIN functions f ON f.entry = b.function"
            " WHERE b.start <= ? AND ? < b.stop",
            (address, address),
        ).fetchone()
        if function is not None:
            location["logicalLocations"] = [{"name": function[0], "kind": "function"}]
        result = {
            "ruleId": kind,
            "level": "note",
            "message": {"text": detail},
            "locations": [location],
        }
        yield ("\n" if index == 0 else ",\n") + json.dumps(result)
    yield "\n]" + after + "\n"


def _intel_hex(program: ProgramDB, record_size: int) -> Iterator[str]:
    """The bytes each segment has in the file, as data records under the extended linear
    addresses they need, and the end record."""
    if not 1 <= record_size <= 255:
        raise ValueError(f"an Intel HEX record holds 1 to 255 bytes, not {record_size}")
    segments = [segment for segment in program.segments() if segment.file_size]
    for segment in segments:
        if segment.start + segment.file_size > 1 << 32:
            raise ValueError(
                f"Intel HEX holds 32-bit addresses, and {segment.name} is at {segment.start:#x}"
            )
    high = 0
    for segment in segments:
        address, stop = segment.start, segment.start + segment.file_size
        while address < stop:
            if address >> 16 != high:
                high = address >> 16
                yield _record(0, 4, high.to_bytes(2, "big"))
            # A record does not cross into the next 64 KiB, where its 16-bit offset would wrap.
            size = min(record_size, stop - address, 0x10000 - (address & 0xFFFF))
            yield _record(address & 0xFFFF, 0, program.read(address, size))
            address += size
    yield _record(0, 1, b"")


def _record(offset: int, kind: int, data: bytes) -> str:
    body = bytes([len(data), offset >> 8, offset & 0xFF, kind]) + data
    return f":{body.hex().upper()}{-sum(body) & 0xFF:02X}\n"
