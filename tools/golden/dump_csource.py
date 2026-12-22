#!/usr/bin/env -S uv run
"""Write what the C source fixtures print as, at each level, as goldens.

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

from tests.decompile.test_csource_golden import CASES, arguments, golden_csource  # noqa: E402

from ouroboros.__main__ import main as ouro  # noqa: E402


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    for name, level in CASES:
        golden = golden_csource(name, level)
        if golden.exists():
            print(f"kept   {golden.relative_to(ROOT)}")
            continue
        golden.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as folder:
            asked = arguments(name, level, Path(folder))
            status = ouro(["decompile", *asked, "-o", str(golden)])
        if status:
            return status
        print(f"wrote  {golden.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
