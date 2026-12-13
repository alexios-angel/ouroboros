#!/usr/bin/env -S uv run
"""Write the listings of the bytecode fixtures as goldens.

A golden that exists is never written over: this only adds the ones that are
missing. To replace one on purpose, delete it first and say why in the commit.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.decompile.test_bytecode_golden import BINARIES, golden_listing  # noqa: E402
from tests.support import CORPUS  # noqa: E402

from ouroboros.__main__ import main as ouro  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    for name in BINARIES:
        golden = golden_listing(name)
        if golden.exists():
            print(f"kept   {golden.relative_to(ROOT)}")
            continue
        golden.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as scratch:
            project = str(Path(scratch) / "p.ouro")
            binary = str(CORPUS / "bytecode" / name)
            status = ouro(["decompile", binary, "--project", project, "-o", str(golden)])
        if status:
            return status
        print(f"wrote  {golden.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
