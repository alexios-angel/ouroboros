#!/usr/bin/env -S uv run
"""Write the data goldens: what Ghidra's flat interface does with data, step by step, in
`tests.support.data_sample` loaded raw, for each case of `tests.support.DATA_CASES`; and with
equates and with memory blocks, in `tests.support.equate_sample`, for each case of
`tests.support.EQUATE_CASES` and `tests.support.BLOCK_CASES`.

Ghidra's `support/analyzeHeadless` is run under `GHIDRA_INSTALL_DIR` (or `--ghidra`) with a
heap of 768 MiB; it imports the sample with no analysis and runs
`tools/golden/ghidra/DumpData.java`, which writes the golden. A golden that exists is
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

from tests.support import (  # noqa: E402
    BLOCK_CASES,
    DATA_BASE,
    DATA_CASES,
    EQUATE_CASES,
    data_sample,
    equate_sample,
    golden_data,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ghidra", type=Path, default=os.environ.get("GHIDRA_INSTALL_DIR"))
    args = parser.parse_args()
    if args.ghidra is None:
        parser.error("set GHIDRA_INSTALL_DIR or give --ghidra")
    with tempfile.TemporaryDirectory() as scratch:
        cases = [(*case, data_sample()) for case in DATA_CASES]
        cases += [(*case, equate_sample()) for case in (*EQUATE_CASES, *BLOCK_CASES)]
        for name, language, compiler, steps, contents in cases:
            golden = golden_data(name)
            if golden.exists():
                continue
            golden.parent.mkdir(parents=True, exist_ok=True)
            sample = Path(scratch) / f"{name}.bin"
            sample.write_bytes(contents)
            command = [
                str(args.ghidra / "support" / "analyzeHeadless"),
                scratch,
                name,
                "-import",
                str(sample),
                "-loader",
                "BinaryLoader",
                "-loader-baseAddr",
                hex(DATA_BASE),
                "-processor",
                language,
                "-cspec",
                compiler,
                "-noanalysis",
                "-scriptPath",
                str(ROOT / "tools" / "golden" / "ghidra"),
                "-postScript",
                "DumpData.java",
                str(golden),
                *steps,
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
