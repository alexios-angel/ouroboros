#!/usr/bin/env -S uv run
"""Write the object goldens: what each Python script for Ghidra under `tests/corpus/scripts/`
prints when Ghidra runs it on `tests.support.equate_sample`, loaded raw as each language of
`tests.support.OBJECT_LANGUAGES`.

Ghidra's headless analyzer runs under `GHIDRA_INSTALL_DIR` (or `--ghidra`), started by PyGhidra
through `pyghidra_printed.py` with a heap of 768 MiB. It imports the sample with no analysis
and runs the script after, with the options `tests.support.object_options` gives, which
`tests/unit/test_objects.py` gives `ouro headless` too. What the script prints is the golden;
a run that stops, or whose log has an error, writes none. A golden that exists is never
written over: to make one again, delete it first and say why in the commit.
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
    OBJECT_LANGUAGES,
    OBJECT_SCRIPTS,
    equate_sample,
    golden_objects,
    object_options,
)

LAUNCH = Path(__file__).with_name("pyghidra_printed.py")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ghidra", type=Path, default=os.environ.get("GHIDRA_INSTALL_DIR"))
    args = parser.parse_args()
    if args.ghidra is None:
        parser.error("set GHIDRA_INSTALL_DIR or give --ghidra")
    wheels = args.ghidra / "Ghidra" / "Features" / "PyGhidra" / "pypkg" / "dist"
    with tempfile.TemporaryDirectory() as scratch:
        sample = Path(scratch) / "sample.bin"
        sample.write_bytes(equate_sample())
        runs = [
            (one, language)
            for one in sorted(OBJECT_SCRIPTS.glob("*.py"))
            for language in OBJECT_LANGUAGES
        ]
        for script, language in runs:
            golden = golden_objects(script.name, language)
            if golden.exists():
                continue
            golden.parent.mkdir(parents=True, exist_ok=True)
            command = [
                str(LAUNCH),
                str(golden),
                "--install-dir",
                str(args.ghidra),
                "-X",
                "mx768m",
                "ghidra.app.util.headless.AnalyzeHeadless",
                scratch,
                "objects",
                *object_options(sample, script.name, language),
            ]
            done = subprocess.run(
                command,
                env=os.environ | {"UV_FIND_LINKS": str(wheels)},
                capture_output=True,
                text=True,
                check=False,
            )
            failed = [line for line in done.stdout.splitlines() if line.startswith("ERROR")]
            if done.returncode != 0 or failed:
                golden.unlink(missing_ok=True)
                print(done.stdout[-4000:], done.stderr[-4000:], sep="\n")
                print(f"Ghidra stopped with status {done.returncode} on {golden.name}")
                return 1
            print(f"wrote {golden.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
