"""Finds things by what their bytes look like: function starts, strings, known functions."""

from __future__ import annotations

import re
from collections.abc import Iterator

from ouroboros.analysis.flow import import_vm, imported_name
from ouroboros.analysis.patterns import LONGEST, FunctionStarts, pattern_regex
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_analyzer
from ouroboros.db.program import Segment
from ouroboros.emulation.vm import CALLED, INDIRECT

CHUNK = 1 << 16
SHORTEST_STRING = 4
# ponytail: a string longer than this that crosses a chunk boundary is missed.
LONGEST_STRING = 4096

ASCII = re.compile(rb"[\x20-\x7e\t\n\r]{%d,}\x00" % SHORTEST_STRING)
UTF16 = re.compile(rb"(?:[\x20-\x7e\t\n\r]\x00){%d,}\x00\x00" % SHORTEST_STRING)

# Library routines that receive the address of `main`, with the position of
# that argument.
STARTERS = {"__libc_start_main": 0}

# Functions a compiler's runtime adds to every program, by processor and
# compiler. The pattern is matched against the start of an unnamed function.
KNOWN_FUNCTIONS: dict[tuple[str, str], list[tuple[str, str]]] = {
    ("x86:LE:64", "gcc"): [
        ("deregister_tm_clones", "0x488d3d........ 0x488d05........ 0x4839f8 0x74.."),
        ("register_tm_clones", "0x488d3d........ 0x488d35........ 0x4829fe 0x4889f0"),
        ("__do_global_dtors_aux", "0xf30f1efa 0x803d........00 0x75.. 0x55"),
        ("frame_dummy", "0xf30f1efa 0xe9......ff"),
    ],
}


def chunks(analysis: Analysis, segment: Segment, overlap: int) -> Iterator[tuple[int, bytes]]:
    """The bytes of a segment that come from the file, a piece at a time.

    Each piece runs `overlap` bytes into the next one.
    """
    for start in range(segment.start, segment.start + segment.file_size, CHUNK):
        size = min(CHUNK + overlap, segment.start + segment.file_size - start)
        yield start, analysis.program.read(start, size)


@register_analyzer
class Prologues:
    """Looks through bytes no instruction covers for the usual start of a function."""

    name = "prologue"
    priority = 30

    def seed(self, analysis: Analysis) -> None:
        for segment in analysis.program.segments():
            if segment.executable:
                analysis.schedule(self.name, segment.start)

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        segment = program.segment_at(address)
        starts = FunctionStarts(program.meta("language"), program.meta("compiler", "default"))
        if segment is None or not starts:
            return
        for base, data in chunks(analysis, segment, LONGEST):
            # Looking back from the first piece would leave the segment.
            lead = b"" if base == segment.start else program.read(base - LONGEST, LONGEST)
            shift = base - len(lead)
            for offset in starts.find(
                lead + data,
                len(lead),
                lambda at, shift=shift: program.instruction_containing(shift + at - 1) is not None,
            ):
                found = shift + offset
                if found >= base + CHUNK or program.instruction_containing(found) is not None:
                    continue
                # Recorded as an entry so that a run started again finds it,
                # and so that it is kept although nothing refers to it.
                program.add_entry(found, "")
                program.add_function(found)
                analysis.schedule("disassemble", found)
                analysis.schedule("function", found)


@register_analyzer
class EntryPoint:
    """Names `main`, which the code at the entry point hands to the C library."""

    name = "entrypoint"
    priority = 22

    def seed(self, analysis: Analysis) -> None:
        entry = analysis.program.meta("entry")
        if entry is not None:
            analysis.schedule(self.name, entry)

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        if program.function_named("main") is not None or analysis.conventions is None:
            return
        vm = import_vm(analysis)
        vm.budget = 256
        if vm.run(address) not in (CALLED, INDIRECT):
            return
        position = STARTERS.get(imported_name(analysis, vm.target) or "")
        arguments = analysis.conventions.default.integer_arguments
        if position is None or position >= len(arguments):
            return
        main = vm.get_register(arguments[position])
        segment = None if main is None else program.segment_at(main)
        if main is None or segment is None or not segment.executable:
            return
        if not program.add_function(main, "main"):
            program.rename_function(main, "main")
        analysis.schedule("disassemble", main)
        analysis.schedule("function", main)


@register_analyzer
class KnownFunctions:
    """Names functions whose first bytes match a known runtime routine."""

    name = "signatures"
    priority = 45

    def seed(self, analysis: Analysis) -> None:
        analysis.schedule(self.name, 0)

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        processor = ":".join(program.meta("language").split(":")[:3])
        known = [
            (name, re.compile(pattern_regex(pattern), re.DOTALL))
            for name, pattern in KNOWN_FUNCTIONS.get((processor, program.meta("compiler")), [])
        ]
        if not known:
            return
        unnamed = [f.entry for f in program.functions() if f.name == f"FUN_{f.entry:08x}"]
        for entry in unnamed:
            start = program.read(entry, LONGEST)
            for name, pattern in known:
                if pattern.match(start) and program.function_named(name) is None:
                    program.rename_function(entry, name)
                    break


@register_analyzer
class Strings:
    """Records the text constants in a program's data."""

    name = "strings"
    priority = 40

    def seed(self, analysis: Analysis) -> None:
        for segment in analysis.program.segments():
            if segment.readable and not segment.executable and segment.file_size:
                analysis.schedule(self.name, segment.start)

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        segment = program.segment_at(address)
        if segment is None:
            return
        wide = program.meta("os") == "windows"
        for base, data in chunks(analysis, segment, LONGEST_STRING):
            for match in ASCII.finditer(data):
                if match.start() < CHUNK:
                    text = match.group()[:-1]
                    program.add_string(base + match.start(), len(text) + 1, text.decode("ascii"))
            for match in UTF16.finditer(data) if wide else ():
                if match.start() < CHUNK:
                    text = match.group()[:-2]
                    program.add_string(
                        base + match.start(), len(text) + 2, text.decode("utf-16-le")
                    )
