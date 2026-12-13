#!/usr/bin/env -S uv run --no-project --python 3.12 --with cle python
"""Write what angr's loader CLE finds in each corpus binary, as loader goldens.

CLE is the oracle only: it needs native code, so nothing under `src/` may use
it (CLAUDE.md hard rule 2). Addresses are written relative to the base CLE
loaded the object at, so they can be compared with any other base.

    tools/golden/dump_loader.py --out-dir tests/corpus/golden/loader <binaries>
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cle


def describe(binary: Path) -> dict[str, object]:
    loader = cle.Loader(str(binary), auto_load_libs=False)
    main = loader.main_object
    base = main.mapped_base
    symbols = {
        symbol.name: symbol.rebased_addr - base
        for symbol in main.symbols
        if symbol.name and symbol.is_function and not symbol.is_import and symbol.rebased_addr
    }
    return {
        "format": type(main).__name__,
        "entry": main.entry - base,
        "segments": [
            [s.vaddr - base, s.memsize, s.is_readable, s.is_writable, s.is_executable]
            for s in main.segments
            if s.memsize
        ],
        "functions": dict(sorted(symbols.items())),
        "imports": sorted(name for name in main.imports if name),
        "relocations": len(main.relocs),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("binaries", type=Path, nargs="+")
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for binary in args.binaries:
        out = args.out_dir / f"{binary.parent.name}.{binary.name}.json"
        if out.exists():
            # A golden is never overwritten.
            print(f"kept   {out}")
            continue
        try:
            found = describe(binary)
        except cle.CLEError as error:
            print(f"failed {binary}: {error}")
            continue
        out.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
        print(f"wrote  {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
