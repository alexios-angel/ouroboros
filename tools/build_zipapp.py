#!/usr/bin/env -S uv run
"""Build `ouro` as one file that runs with nothing but a Python interpreter.

The file holds the package, the processor data and the pure-Python packages
it imports. Run it as `python ouro.pyz analyze program`.
"""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import tempfile
import zipapp
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# xdsl with everything it imports, lark and demangle. All of them are pure Python.
BUNDLED = (
    "xdsl",
    "immutabledict",
    "ordered_set",
    "typing_extensions",
    "lark",
    "demangle",
    "esprima",
)
SKIPPED = shutil.ignore_patterns("__pycache__", "*.pyc", "*.so", "*.pyd")


def bundle(name: str, stage: Path) -> None:
    spec = importlib.util.find_spec(name)
    if spec is None or spec.origin is None:
        raise SystemExit(f"{name} is not installed")
    origin = Path(spec.origin)
    if origin.name == "__init__.py":
        shutil.copytree(origin.parent, stage / name, ignore=SKIPPED)
    else:
        shutil.copy(origin, stage / origin.name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "ouro.pyz")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        stage = Path(scratch)
        shutil.copytree(ROOT / "src" / "ouroboros", stage / "ouroboros", ignore=SKIPPED)
        shutil.copytree(ROOT / "vendor" / "ghidra-data", stage / "ouroboros" / "_specs")
        for name in BUNDLED:
            bundle(name, stage)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        zipapp.create_archive(
            stage,
            args.output,
            interpreter="/usr/bin/env python3",
            main="ouroboros.__main__:main",
            compressed=True,
        )
    print(f"{args.output}: {args.output.stat().st_size / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
