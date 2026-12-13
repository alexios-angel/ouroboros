#!/usr/bin/env -S uv run
"""Write what the JavaScript fixtures print as, for each edition tested, as goldens.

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

from tests.decompile.test_js_golden import CASES, arguments, golden_js  # noqa: E402

from ouroboros.__main__ import main as ouro  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    for fixture, edition, name in CASES:
        golden = golden_js(name)
        if golden.exists():
            print(f"kept   {golden.relative_to(ROOT)}")
            continue
        golden.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as scratch:
            given = arguments(fixture, edition, Path(scratch) / "p.ouro")
            status = ouro(["decompile", *given, "-o", str(golden)])
        if status:
            return status
        print(f"wrote  {golden.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
