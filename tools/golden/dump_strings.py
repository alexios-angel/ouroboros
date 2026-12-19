#!/usr/bin/env -S uv run
"""Write the string-search goldens: what Ghidra's `findStrings` and `findPascalStrings` find
in `tests.support.strings_sample`, or as much of it as a case says, loaded raw for each case
of `tests.support.STRING_CASES`.

Ghidra's `support/analyzeHeadless` is run under `GHIDRA_INSTALL_DIR` (or `--ghidra`) with a
heap of 768 MiB; it imports the sample with no analysis and runs
`tools/golden/ghidra/DumpStrings.java`, which writes the golden. A golden that exists is
never written over: to make one again, delete it first and say why in the commit.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.support import STRING_BASE, STRING_CASES, golden_strings, strings_sample  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ghidra", type=Path, default=os.environ.get("GHIDRA_INSTALL_DIR"))
    args = parser.parse_args()
    if args.ghidra is None:
        parser.error("set GHIDRA_INSTALL_DIR or give --ghidra")
    with tempfile.TemporaryDirectory() as scratch:
        for name, language, compiler, size, searches in STRING_CASES:
            golden = golden_strings(name)
            if golden.exists():
                continue
            golden.parent.mkdir(parents=True, exist_ok=True)
            sample = Path(scratch) / f"{name}.bin"
            sample.write_bytes(strings_sample()[:size])
            command = [
                str(args.ghidra / "support" / "analyzeHeadless"),
                scratch,
                name,
                "-import",
                str(sample),
                "-loader",
                "BinaryLoader",
                "-loader-baseAddr",
                hex(STRING_BASE),
                "-processor",
                language,
                "-cspec",
                compiler,
                "-noanalysis",
                "-scriptPath",
                str(ROOT / "tools" / "golden" / "ghidra"),
                "-postScript",
                "DumpStrings.java",
                str(golden),
                *searches,
                "-deleteProject",
            ]
            done = subprocess.run(command, env=os.environ | {"MAXMEM": "768M"}, check=False)
            if done.returncode != 0 or not golden.exists():
                print(f"Ghidra stopped with status {done.returncode} on {name}")
                return 1
            print(f"wrote {golden.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
