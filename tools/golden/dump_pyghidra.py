#!/usr/bin/env -S uv run
"""Write PyGhidra's goldens under `tests/corpus/golden/pyghidra/`:

- `command-lines.json`: what PyGhidra's command line makes of each command line of
  `tests.support.PYGHIDRA_COMMAND_LINES`, read in a folder holding the files
  `tests.support.PYGHIDRA_FILES` names;
- one text file for each run of `tests.support.pyghidra_runs`: what the program or script
  under `tests/corpus/pyghidra/` writes when PyGhidra's command line runs it.

PyGhidra runs under `GHIDRA_INSTALL_DIR` (or `--ghidra`), through `pyghidra_cli.py`, with a
Java heap of 768 MiB. A run that stops writes no golden. A golden that exists is never
written over: to make one again, delete it first and say why in the commit.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.support import (  # noqa: E402
    PYGHIDRA_COMMAND_LINES,
    PYGHIDRA_FILES,
    golden_pyghidra,
    pyghidra_runs,
)

LAUNCH = Path(__file__).with_name("pyghidra_cli.py")


def _command_lines(env: dict[str, str]) -> int:
    """Write `command-lines.json` when it is not there: 0, or 1 when PyGhidra stopped."""
    lines = golden_pyghidra("command-lines.json")
    if lines.exists():
        return 0
    with tempfile.TemporaryDirectory() as scratch:
        for name in PYGHIDRA_FILES:
            (Path(scratch) / name).write_text("")
        # No command line names this file.
        cases = Path(scratch) / "cases.json"
        cases.write_text(json.dumps([list(words) for words in PYGHIDRA_COMMAND_LINES]))
        done = subprocess.run(
            [str(LAUNCH), "parse", str(cases)],
            cwd=scratch,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    if done.returncode != 0:
        print(done.stderr[-4000:])
        print(f"PyGhidra's parser stopped with status {done.returncode}")
        return 1
    lines.write_text(json.dumps(json.loads(done.stdout), indent=1) + "\n")
    print(f"wrote {lines.relative_to(ROOT)}")
    return 0


def _runs(scratch: Path, env: dict[str, str], ghidra: Path) -> int:
    """Write the golden of each run that has none, each run in a folder of `scratch`: 0, or
    1 when PyGhidra stopped."""
    for name, out, words in pyghidra_runs(scratch):
        golden = golden_pyghidra(name)
        if golden.exists():
            continue
        command = [str(LAUNCH), "run", "-X", "mx768m", "--install-dir", str(ghidra), *words]
        done = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
        if done.returncode != 0 or not out.exists():
            print(done.stdout[-4000:], done.stderr[-4000:], sep="\n")
            print(f"PyGhidra stopped with status {done.returncode} on {name}")
            return 1
        shutil.copyfile(out, golden)
        print(f"wrote {golden.relative_to(ROOT)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ghidra", type=Path, default=os.environ.get("GHIDRA_INSTALL_DIR"))
    args = parser.parse_args()
    if args.ghidra is None:
        parser.error("set GHIDRA_INSTALL_DIR or give --ghidra")
    wheels = args.ghidra / "Ghidra" / "Features" / "PyGhidra" / "pypkg" / "dist"
    env = os.environ | {"UV_FIND_LINKS": str(wheels), "GHIDRA_INSTALL_DIR": str(args.ghidra)}
    golden_pyghidra("").mkdir(parents=True, exist_ok=True)
    if _command_lines(env) != 0:
        return 1
    with tempfile.TemporaryDirectory() as scratch:
        return _runs(Path(scratch), env, args.ghidra)


if __name__ == "__main__":
    sys.exit(main())
