"""`ouro source`: a whole program as a folder of source files and headers.

The compiled engine does all of it in one go, on all cores and without a project file. Python
only tells it what the processor and its calling convention are. So `main` is there for who
wants nothing but this: what the other commands need takes longer to load than a small program
takes the engine.
"""

from __future__ import annotations

import argparse
import json
import struct
import tempfile
from collections.abc import Sequence
from pathlib import Path

from ouroboros import _ouro
from ouroboros.analysis.session import FOR_A_PROCESSOR, Analysis
from ouroboros.api.command import carried_out, opened, say, shown
from ouroboros.loaders import elf
from ouroboros.loaders.common import LoaderError
from ouroboros.passes.pcode.told import told_of
from ouroboros.sleigh import image

ABOUT = "write the whole program as a folder of source files and headers, on all cores"


def main(words: Sequence[str]) -> int:
    """`ouro source` with these words after it."""
    parser = argparse.ArgumentParser(prog="ouro source", description=ABOUT)
    options(parser)
    args = parser.parse_args(words)
    with shown():
        return carried_out(args)


def options(made: argparse.ArgumentParser) -> None:
    made.set_defaults(run=run)
    made.add_argument("target", type=Path, help="the program")
    made.add_argument("-o", "--output", type=Path, required=True, help="the folder to write to")
    made.add_argument("-j", "--jobs", type=int, default=0, help="threads; 0 means one a core")
    made.add_argument("--memory", help="memory to take at most, such as 8G")
    usual = "256 MiB and 64 times the size of the program"
    made.add_argument("--storage", help=f"how much to write at most, such as 3G; else {usual}")


def run(args: argparse.Namespace) -> int:
    program = args.target.read_bytes()
    may = (args.jobs, args.memory, args.storage)
    say(_ouro.write_source(program, processor(args.target, program), args.output, may))
    return 0


def processor(path: Path, program: bytes) -> tuple[bytes, str]:
    """The decoder's tables for a program, and what its processor and convention are, as JSON."""
    with tempfile.TemporaryDirectory() as scratch:
        # Opening a program notes all that its file says. For an ELF file its first bytes
        # already say which processor it is, so a small file with those does as well.
        loader = None
        if program.startswith(b"\x7fELF"):
            loader, path = elf.ElfLoader.name, Path(scratch) / "small"
            path.write_bytes(stand_in(program))
        project = Path(scratch) / "small.ouro"
        given = argparse.Namespace(target=path, project=project, loader=loader)
        with opened(given) as analysis:
            return told(analysis)


def told(analysis: Analysis) -> tuple[bytes, str]:
    """What the engine needs to know for an opened program."""
    if analysis.frontend not in FOR_A_PROCESSOR:
        raise LoaderError("this is for no processor: `ouro decompile` gives its source")
    return image.flat(analysis.language), json.dumps(description(analysis))


def stand_in(program: bytes) -> bytes:
    """An ELF file for the same processor with one empty segment and nothing else. One that
    is cut off in its header says no processor, which the loader of it says."""
    program = program[:64].ljust(64, b"\0")
    order = "<" if program[5] == 1 else ">"
    size, word, entry = (64, "Q", 56) if program[4] == 2 else (52, "I", 32)
    head = bytearray(program[:size])
    struct.pack_into(f"{order}3{word}", head, 24, 0, size, 0)
    struct.pack_into(f"{order}6H", head, size - 12, size, entry, 1, 0, 0, 0)
    loaded = (1, 4, 0, 0, 0, 0, 1, 1) if entry == 56 else (1, 0, 0, 0, 0, 1, 4, 1)
    return bytes(head) + struct.pack(f"{order}2I6{word}", *loaded)


def description(analysis: Analysis) -> dict[str, object]:
    """What the engine is told of a processor and its convention."""
    language = analysis.language
    declared = dict(language._db.execute("SELECT idx, name FROM userops"))
    userops = [
        declared.get(index, f"userop_{index}") for index in range(max(declared, default=-1) + 1)
    ]
    registers = language._db.execute("SELECT space, offset, size, name FROM registers")
    return told_of(analysis)._asdict() | {
        "ram": language.default_space.index,
        "pointer_size": analysis.pointer_size,
        "context": analysis.contexts.get(0),
        "space_bigendian": [space.bigendian for space in language.spaces],
        "registers": [list(row) for row in registers],
        "userops": userops,
        "kernel": kernel(analysis, userops),
    }


def kernel(analysis: Analysis, userops: list[str]) -> dict[str, object] | None:
    """How a program asks the kernel for a service, or None where that is not known."""
    abi, register = analysis.abi, analysis.language.register
    if abi is None or not abi.syscall_userops:
        return None
    return {
        "entries": [userops.index(name) for name in abi.syscall_userops],
        "number": register(abi.syscall_number),
        "arguments": [register(name) for name in abi.syscall_arguments],
        "result": register(abi.syscall_result),
        "services": {
            str(number): [name, abi.syscall_arity(name)]
            for number, name in abi.syscall_names.items()
        },
    }
