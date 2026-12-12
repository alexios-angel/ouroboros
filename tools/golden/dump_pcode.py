#!/usr/bin/env python3
"""Write Ghidra's p-code for every instruction of some binaries as golden files.

This is the only place Ghidra runs, and only to make test data. Run it with
PyGhidra from the Ghidra install; `tools/golden/README.md` has the command.

One JSON line per instruction: "a" address, "b" bytes in hex, "t" Ghidra's
disassembly, "p" the p-code as [opcode, output, inputs]. A varnode is
[space name, offset, size]. The first input of LOAD and STORE names an address
space; it is written as ["space", name, size] so that the file does not depend
on Ghidra's internal space numbers.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import tempfile
from pathlib import Path
from typing import Any

MASK = (1 << 64) - 1


def dump(pyghidra: Any, binary: Path, output: Path, unique: bool) -> None:
    with (
        tempfile.TemporaryDirectory() as project,
        pyghidra.open_program(str(binary), project_location=project, analyze=True) as flat,
    ):
        program = flat.getCurrentProgram()
        factory = program.getAddressFactory()

        def varnode(vn: Any) -> list[Any]:
            return [
                vn.getAddress().getAddressSpace().getName(),
                vn.getOffset() & MASK,
                vn.getSize(),
            ]

        seen = set()
        count = 0
        with gzip.GzipFile(output, "wb", mtime=0) as raw:
            for instruction in program.getListing().getInstructions(True):
                data = bytes(b & 0xFF for b in instruction.getBytes()).hex()
                if unique:
                    if data in seen:
                        continue
                    seen.add(data)
                ops = []
                for op in instruction.getPcode():
                    name = op.getMnemonic()
                    inputs = [varnode(vn) for vn in op.getInputs()]
                    if name in ("LOAD", "STORE"):
                        space = factory.getAddressSpace(int(inputs[0][1]))
                        inputs[0] = ["space", space.getName(), inputs[0][2]]
                    out = op.getOutput()
                    ops.append([name, None if out is None else varnode(out), inputs])
                line = {
                    "a": instruction.getAddress().getOffset() & MASK,
                    "b": data,
                    "t": str(instruction.toString()),
                    "p": ops,
                }
                raw.write((json.dumps(line, separators=(",", ":")) + "\n").encode())
                count += 1
        print(f"{binary.name}: {count} instructions, language {program.getLanguageID()}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries", type=Path, nargs="+")
    parser.add_argument("--out-dir", type=Path, required=True, help="where the .jsonl.gz go")
    parser.add_argument("--ghidra", type=Path, default=os.environ.get("GHIDRA_INSTALL_DIR"))
    parser.add_argument(
        "--unique",
        action="store_true",
        help="keep one instruction per distinct byte string, for large binaries",
    )
    args = parser.parse_args()

    import pyghidra

    pyghidra.start(install_dir=args.ghidra)
    for binary in args.binaries:
        # A golden is named after the corpus folder and the binary in it.
        output = args.out_dir / f"{binary.parent.name}.{binary.name}.jsonl.gz"
        dump(pyghidra, binary, output, args.unique)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
