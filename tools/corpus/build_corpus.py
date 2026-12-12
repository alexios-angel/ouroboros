#!/usr/bin/env -S uv run
"""Compile the corpus programs in tests/corpus/src into the committed test binaries.

The binaries are committed, so this only runs when a source file changes.
Record the compiler version it prints in the commit message.
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "tests" / "corpus" / "src"

# One row per target: folder, compiler command, and the build variants.
TARGETS = {
    "elf-x86_64": (["gcc"], {"O0": ["-O0"], "O2": ["-O2"]}),
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("targets", nargs="*", default=list(TARGETS), choices=list(TARGETS))
    args = parser.parse_args()
    for target in args.targets:
        compiler, variants = TARGETS[target]
        out = ROOT / "tests" / "corpus" / target
        out.mkdir(parents=True, exist_ok=True)
        version = subprocess.run([*compiler, "--version"], capture_output=True, text=True)
        print(f"{target}: {version.stdout.splitlines()[0]}")
        for source in sorted(SRC.glob("*.c")):
            for name, flags in variants.items():
                binary = out / f"{source.stem}.{name}"
                subprocess.run([*compiler, *flags, "-o", str(binary), str(source)], check=True)
                print(f"  {binary.relative_to(ROOT)}")
        # One statically linked program, for the wide range of instructions libc holds.
        static = out / "basic.static"
        subprocess.run(
            [*compiler, "-O2", "-static", "-o", str(static), str(SRC / "basic.c")], check=True
        )
        print(f"  {static.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
