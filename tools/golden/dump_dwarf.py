#!/usr/bin/env -S uv run
"""Print the ground truth a -g build carries: its functions, ranges and typed parameters.

A dev tool, like the Ghidra and CLE scripts beside it: it reads the DWARF of a
binary built with debug information so the names, types and function starts the
decompiler recovers can be scored against it. Nothing under src/ needs it.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ouroboros.core.io import BinaryBuffer
from ouroboros.loaders.dwarf import read_dwarf
from ouroboros.loaders.elf import Elf


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, help="an ELF file built with -g (DWARF 4)")
    parser.add_argument("--json", action="store_true", help="write JSON instead of a listing")
    args = parser.parse_args()
    with BinaryBuffer(args.binary) as buf:
        sections = {s.name: buf.read(s.offset, s.size) for s in Elf(buf).sections}
    functions = read_dwarf(sections)
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "name": f.name,
                        "low": f.low,
                        "high": f.high,
                        "returns": f.returns,
                        "parameters": [{"name": p.name, "type": p.type} for p in f.parameters],
                    }
                    for f in functions
                ],
                indent=1,
            )
        )
        return 0
    for function in functions:
        parameters = ", ".join(f"{p.type} {p.name}".strip() for p in function.parameters)
        where = f"[{function.low:#x}..{function.high:#x}]"
        print(f"{function.returns} {function.name}({parameters})  {where}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
