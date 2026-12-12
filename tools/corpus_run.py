#!/usr/bin/env -S uv run
"""Analyse and decompile every corpus binary in one process, and report peak memory."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.support import decompile_binaries  # noqa: E402

from ouroboros.__main__ import main as ouro  # noqa: E402


def peak_mib() -> float:
    """The most memory this process has held, in MiB."""
    try:
        import resource
    except ImportError:
        # Windows has no `resource`; what Python itself allocated stands in.
        return tracemalloc.get_traced_memory()[1] / 2**20
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Linux counts in KiB, macOS in bytes.
    return peak / 2**20 if sys.platform == "darwin" else peak / 2**10


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-peak", action="store_true", help="print peak_mib=<number>")
    args = parser.parse_args()
    if os.name == "nt":
        tracemalloc.start()
    for binary in decompile_binaries():
        with tempfile.TemporaryDirectory() as scratch:
            project = str(Path(scratch) / "p.ouro")
            status = ouro(["decompile", str(binary), "--project", project, "-o", os.devnull])
            if status:
                return status
    if args.report_peak:
        print(f"peak_mib={peak_mib():.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
