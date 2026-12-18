#!/usr/bin/env -S uv run
"""Write the `.sla` goldens: what Ghidra's own SLEIGH compiler makes of the sources in
`tests/corpus/sleigh`, each with the options `tests.support.SLEIGH_CASES` gives it.

Ghidra's `support/sleigh` is run under `GHIDRA_INSTALL_DIR` (or `--ghidra`) with a heap of
512 MiB. A golden that exists is never written over: to make one again, delete it first
and say why in the commit.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.support import SLEIGH, SLEIGH_CASES, golden_sla  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ghidra", type=Path, default=os.environ.get("GHIDRA_INSTALL_DIR"))
    args = parser.parse_args()
    if args.ghidra is None:
        parser.error("set GHIDRA_INSTALL_DIR or give --ghidra")
    compiler = args.ghidra / "support" / "sleigh"
    for source, options, name, _ in SLEIGH_CASES:
        golden = golden_sla(name)
        if golden.exists():
            continue
        golden.parent.mkdir(parents=True, exist_ok=True)
        command = [str(compiler), *options, str(SLEIGH / source), str(golden)]
        environment = os.environ | {"MAXMEM": "512M"}
        done = subprocess.run(command, env=environment, check=False)
        if done.returncode != 0:
            golden.unlink(missing_ok=True)
            print(f"Ghidra's compiler stopped with status {done.returncode} on {source}")
            return 1
        print(f"wrote {golden.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
