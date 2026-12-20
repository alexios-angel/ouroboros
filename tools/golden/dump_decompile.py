#!/usr/bin/env -S uv run
"""Write the decompiled C of the corpus binaries as goldens, as `ouro decompile` prints
it, or with `--high` or `--abstract` as `ouro decompile` does with that option.

A golden that exists is never written over: this only adds the ones that are
missing, for a new binary or a new target. To replace one on purpose, delete
it first and say why in the commit.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.support import decompile_binaries, golden_c, golden_high  # noqa: E402

from ouroboros.__main__ import main as ouro  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("high", "abstract"):
        parser.add_argument(f"--{name}", action="store_const", const=name, dest="level")
    level = parser.parse_args().level
    for binary in decompile_binaries():
        golden = golden_high(binary, level) if level else golden_c(binary)
        if golden.exists():
            print(f"kept   {golden.relative_to(ROOT)}")
            continue
        golden.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as scratch:
            project = str(Path(scratch) / "p.ouro")
            status = ouro(["analyze", str(binary), "--project", project])
            options = [f"--{level}"] if level else []
            status = status or ouro(
                ["decompile", str(binary), "--project", project, "-o", str(golden), *options]
            )
        if status:
            return status
        print(f"wrote  {golden.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
