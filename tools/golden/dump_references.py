#!/usr/bin/env python3
"""Write the references Ghidra makes for each instruction when it disassembles it.

This is the only place Ghidra runs, and only to make test data. Run it with
PyGhidra from the Ghidra install; `tools/golden/README.md` has the command.

It reads the instructions of the operand goldens (`dump_operands.py`), and
disassembles each alone, at its address and with nothing else in memory, in a
program of its language that is never analysed. One JSON line per instruction,
in the order of the operand golden: "l" the language, "a" the address, "b" the
bytes, "f" the name of the instruction's flow type, "w" the addresses its
branches and calls go to (`getFlows`), and "r" its references in the order
Ghidra keeps them, each [to, type, operand, primary]; "f", "w" and "r" are null
where Ghidra decodes nothing.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from pathlib import Path
from typing import Any

# This folder's `ghidra/` holds Ghidra scripts in Java, and would hide Java's `ghidra` package.
HERE = Path(__file__).resolve().parent
sys.path[:] = [entry for entry in sys.path if Path(entry or ".").resolve() != HERE]
MASK = (1 << 64) - 1
# The language of a corpus program's operand golden, by its folder.
LANGUAGES = {"elf-x86_64": "x86:LE:64:default", "elf-aarch64": "AARCH64:LE:64:v8A"}
PAGE = 0x1000


def read(golden: Path) -> list[dict[str, Any]]:
    """The instructions of an operand golden, each with its language."""
    language = LANGUAGES.get(golden.name.split(".")[0])
    with gzip.open(golden, "rt", encoding="utf-8") as lines:
        found = [json.loads(line) for line in lines]
    return [{"l": line.get("l") or language, "a": line["a"], "b": line["b"]} for line in found]


def where(address: Any, space: Any) -> int | str | None:
    """An address as its offset where it is in `space`, else in Ghidra's words."""
    if address is None:
        return None
    return address.getOffset() & MASK if address.getAddressSpace() == space else str(address)


def told(reference: Any, space: Any) -> list[Any]:
    kind = str(reference.getReferenceType())
    to = where(reference.getToAddress(), space)
    return [to, kind, int(reference.getOperandIndex()), bool(reference.isPrimary())]


def at(space: Any, address: int) -> Any:
    """An address of `space`. A Java long holds it, signed."""
    return space.getAddress(address - (1 << 64) if address >= 1 << 63 else address)


def mapped(program: Any, lines: list[dict[str, Any]]) -> None:
    """Give `program` a page of zeros wherever an instruction of `lines` may lie."""
    from ghidra.util.task import TaskMonitor

    memory = program.getMemory()
    space = program.getAddressFactory().getDefaultAddressSpace()
    pages = {address & ~(PAGE - 1) for line in lines for address in (line["a"], line["a"] + 15)}
    for page in sorted(pages):
        start = at(space, page)
        memory.createInitializedBlock(f"at_{page:x}", start, PAGE, 0, TaskMonitor.DUMMY, False)


def disassembled(program: Any, line: dict[str, Any]) -> None:
    """Disassemble the instruction of `line` alone in `program`, and add what Ghidra made of it."""
    import jpype
    from ghidra.app.cmd.disassemble import DisassembleCommand
    from ghidra.program.model.address import AddressSet
    from ghidra.util.task import TaskMonitor

    manager = program.getReferenceManager()
    space = program.getAddressFactory().getDefaultAddressSpace()
    start = at(space, line["a"])
    last = at(space, line["a"] + 15)
    program.getListing().clearCodeUnits(start, last, False)
    manager.removeAllReferencesFrom(start, last)
    data = bytes.fromhex(line["b"]).ljust(16, b"\0")
    program.getMemory().setBytes(start, jpype.JArray(jpype.JByte)(data))
    DisassembleCommand(start, AddressSet(start, last), False).applyTo(program, TaskMonitor.DUMMY)
    instruction = program.getListing().getInstructionAt(start)
    if instruction is None:
        line.update(f=None, w=None, r=None)
        return
    line["f"] = str(instruction.getFlowType())
    line["w"] = [where(flow, space) for flow in instruction.getFlows()]
    line["r"] = [told(reference, space) for reference in manager.getReferencesFrom(start)]


def program_of(language_id: str, consumer: Any) -> Any:
    """An empty program of a language, which is never analysed."""
    from ghidra.program.database import ProgramDB
    from ghidra.program.model.lang import LanguageID
    from ghidra.program.util import DefaultLanguageService

    service = DefaultLanguageService.getLanguageService()
    language = service.getLanguage(LanguageID(language_id))
    return ProgramDB("references", language, language.getDefaultCompilerSpec(), consumer)


def dump(golden: Path, output: Path) -> None:
    from java.lang import Object

    lines = read(golden)
    consumer = Object()
    for language_id in dict.fromkeys(line["l"] for line in lines):
        program = program_of(language_id, consumer)
        transaction = program.startTransaction("references")
        ours = [line for line in lines if line["l"] == language_id]
        mapped(program, ours)
        for line in ours:
            disassembled(program, line)
        program.endTransaction(transaction, False)
        program.release(consumer)
    with gzip.GzipFile(output, "wb", mtime=0) as raw:
        raw.writelines((json.dumps(line, separators=(",", ":")) + "\n").encode() for line in lines)
    print(f"{golden.name}: {sum(line['f'] is not None for line in lines)} of {len(lines)} decoded")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("goldens", type=Path, nargs="+", help="operand goldens to read")
    parser.add_argument("--out-dir", type=Path, required=True, help="where the .jsonl.gz go")
    parser.add_argument("--ghidra", type=Path, default=os.environ.get("GHIDRA_INSTALL_DIR"))
    args = parser.parse_args()

    import pyghidra

    pyghidra.start(install_dir=args.ghidra)
    for golden in args.goldens:
        # A golden is named after the operand golden it was made from, and is never
        # written over: to make one again, delete it first.
        output = args.out_dir / golden.name
        if not output.exists():
            dump(golden, output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
