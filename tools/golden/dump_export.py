#!/usr/bin/env -S uv run
"""Write the exporters' goldens, from the project `tests.support.export_sample` makes by hand.

A golden that exists is never written over: this only adds the ones that are missing, for a
new exporter. To replace one on purpose, delete it first and say why in the commit.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.support import EXPORT_GOLDENS, export_sample, golden_export  # noqa: E402

from ouroboros.analysis.session import Analysis  # noqa: E402
from ouroboros.api.export import write  # noqa: E402
from ouroboros.db.program import ProgramDB  # noqa: E402


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    with (
        tempfile.TemporaryDirectory() as scratch,
        ProgramDB(export_sample(Path(scratch))) as program,
    ):
        analysis = Analysis(program)
        for format in EXPORT_GOLDENS:
            golden = golden_export(format)
            if golden.exists():
                continue
            golden.parent.mkdir(parents=True, exist_ok=True)
            with golden.open("w", encoding="utf-8", newline="\n") as out:
                write(analysis, format, out)
            print(f"wrote {golden.relative_to(ROOT)}")
        analysis.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
