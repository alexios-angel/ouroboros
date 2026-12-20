#!/usr/bin/env python3
"""Write what Ghidra makes of every operand of every instruction of some binaries.

This is the only place Ghidra runs, and only to make test data. Run it with
PyGhidra from the Ghidra install; `tools/golden/README.md` has the command.

One JSON line per instruction: "a" address, "b" bytes in hex, "t" Ghidra's
disassembly, and "o" the objects `Instruction.getOpObjects` gives for each
operand in turn. An object is ["r", name] for a register, ["a", offset] for an
address, ["s", bits, signed, value] for a scalar (the value as it was made,
signed or not), and ["x", text] for anything else.

With `--samples`, it writes `samples.jsonl.gz` instead: the instructions of
`operand_samples`, each decoded alone from its bytes at its address in an
empty program of its language, with "l" the language, "t" and "o" null where Ghidra decodes
nothing, and "b" every byte the sample has.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import random
import tempfile
from pathlib import Path
from typing import Any

MASK = (1 << 64) - 1


# The languages random instructions are made for, with how many bytes each is given and how
# many bits an address has; and instructions chosen for what no corpus program has: a branch
# whose target wraps past either end of memory, a constant that one constructor exports as it
# is and the one above it would show as an address, and text after the mnemonic of an
# instruction with no operand.
OPERAND_LANGUAGES = (
    ("x86:LE:64:default", 15, 64),
    ("x86:LE:32:default", 15, 32),
    ("AARCH64:LE:64:v8A", 4, 64),
    ("AARCH64:LE:64:AppleSilicon", 4, 64),
)
OPERAND_WITNESSES = (
    ("x86:LE:64:default", 0x0, "79bd"),
    ("x86:LE:32:default", 0xFFFFFFF0, "67321ea343"),
    ("AARCH64:LE:64:v8A", 0x400000, "7a8b4871"),
    ("AARCH64:LE:64:v8A", 0xFFFFFFFFFFFFFFF0, "23c8fe54"),
    ("AARCH64:LE:64:v8A", 0x400000, "1f7508d5"),
)


def operand_samples() -> list[tuple[str, int, bytes]]:
    """The witnesses, then 400 instructions of random bytes for each language, each at the
    start or the end of memory or between, for `samples.jsonl.gz`."""
    rng = random.Random(2026)
    samples = [(language, at, bytes.fromhex(text)) for language, at, text in OPERAND_WITNESSES]
    for language, width, bits in OPERAND_LANGUAGES:
        for _ in range(400):
            address = rng.choice((0, 0x10, 0x400000, (1 << bits) - 0x10))
            samples.append((language, address, rng.randbytes(width)))
    return samples


def described(thing: Any) -> list[Any]:
    kind = thing.getClass().getSimpleName()
    if kind == "Register":
        return ["r", str(thing.getName())]
    if kind == "Scalar":
        signed = bool(thing.isSigned())
        value = int(thing.getSignedValue() if signed else thing.getUnsignedValue() & MASK)
        return ["s", int(thing.bitLength()), signed, value]
    if kind in ("GenericAddress", "SegmentedAddress", "OldGenericNamespaceAddress"):
        return ["a", int(thing.getOffset()) & MASK]
    return ["x", str(thing)]


def dump(pyghidra: Any, binary: Path, output: Path, unique: bool) -> None:
    with (
        tempfile.TemporaryDirectory() as project,
        pyghidra.open_program(str(binary), project_location=project, analyze=True) as flat,
    ):
        program = flat.getCurrentProgram()
        seen = set()
        count = 0
        with gzip.GzipFile(output, "wb", mtime=0) as raw:
            for instruction in program.getListing().getInstructions(True):
                data = bytes(b & 0xFF for b in instruction.getBytes()).hex()
                if unique:
                    if data in seen:
                        continue
                    seen.add(data)
                operands = [
                    [described(thing) for thing in instruction.getOpObjects(index)]
                    for index in range(instruction.getNumOperands())
                ]
                line = {
                    "a": instruction.getAddress().getOffset() & MASK,
                    "b": data,
                    "t": str(instruction.toString()),
                    "o": operands,
                }
                raw.write((json.dumps(line, separators=(",", ":")) + "\n").encode())
                count += 1
        print(f"{binary.name}: {count} instructions, language {program.getLanguageID()}")


def samples(output: Path) -> None:
    import jpype
    from ghidra.app.util import PseudoDisassembler
    from ghidra.program.database import ProgramDB
    from ghidra.program.model.lang import LanguageID
    from ghidra.program.util import DefaultLanguageService
    from ghidra.util.task import TaskMonitor
    from java.lang import Object

    chosen = operand_samples()
    service = DefaultLanguageService.getLanguageService()
    consumer = Object()
    lines: dict[int, dict[str, Any]] = {}
    for language_id in dict.fromkeys(language for language, _, _ in chosen):
        language = service.getLanguage(LanguageID(language_id))
        program = ProgramDB("samples", language, language.getDefaultCompilerSpec(), consumer)
        transaction = program.startTransaction("samples")
        memory = program.getMemory()
        space = program.getAddressFactory().getDefaultAddressSpace()

        def at(address: int, space: Any = space) -> Any:
            # A Java long holds the address, signed.
            return space.getAddress(address - (1 << 64) if address >= 1 << 63 else address)

        ours = [(n, sample) for n, sample in enumerate(chosen) if sample[0] == language_id]
        for address in sorted({address for _, (_, address, _) in ours}):
            memory.createInitializedBlock(
                f"at_{address:x}", at(address), 16, 0, TaskMonitor.DUMMY, False
            )
        pseudo = PseudoDisassembler(program)
        for n, (_, address, data) in ours:
            padded = data + bytes(16 - len(data))
            memory.setBytes(at(address), jpype.JArray(jpype.JByte)(padded))
            try:
                instruction = pseudo.disassemble(at(address))
            except Exception:
                instruction = None
            line: dict[str, Any] = {"l": language_id, "a": address, "b": data.hex()}
            if instruction is None:
                line |= {"t": None, "o": None}
            else:
                line["t"] = str(instruction.toString())
                line["o"] = [
                    [described(thing) for thing in instruction.getOpObjects(index)]
                    for index in range(instruction.getNumOperands())
                ]
            lines[n] = line
        program.endTransaction(transaction, False)
        program.release(consumer)
    with gzip.GzipFile(output, "wb", mtime=0) as raw:
        for n in range(len(chosen)):
            raw.write((json.dumps(lines[n], separators=(",", ":")) + "\n").encode())
    decoded = sum(line["o"] is not None for line in lines.values())
    print(f"samples: {decoded} of {len(chosen)} decoded")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries", type=Path, nargs="*")
    parser.add_argument("--out-dir", type=Path, required=True, help="where the .jsonl.gz go")
    parser.add_argument("--ghidra", type=Path, default=os.environ.get("GHIDRA_INSTALL_DIR"))
    parser.add_argument(
        "--unique",
        action="store_true",
        help="keep one instruction per distinct byte string, for large binaries",
    )
    parser.add_argument("--samples", action="store_true", help="decode operand_samples instead")
    args = parser.parse_args()

    import pyghidra

    pyghidra.start(install_dir=args.ghidra)
    if args.samples:
        output = args.out_dir / "samples.jsonl.gz"
        if not output.exists():
            samples(output)
    for binary in args.binaries:
        # A golden is named after the corpus folder and the binary in it, and is
        # never written over: to make one again, delete it first.
        output = args.out_dir / f"{binary.parent.name}.{binary.name}.jsonl.gz"
        if output.exists():
            continue
        dump(pyghidra, binary, output, args.unique)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
