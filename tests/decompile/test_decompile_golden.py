"""`ouro analyze` then `ouro decompile` gives the committed C for every corpus binary."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from tests.support import decompile_binaries, golden_c

from ouroboros.__main__ import main


def ouro(*arguments: str) -> int:
    """Run a command: in this process, or through the single-file build when one is named."""
    packed = os.environ.get("OURO_ZIPAPP")
    if packed is None:
        return main(list(arguments))
    # -S hides installed packages, so the file must carry everything it imports.
    return subprocess.run(
        [sys.executable, "-S", packed, *arguments], capture_output=True
    ).returncode


@pytest.mark.parametrize("binary", decompile_binaries(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_decompiled_c_matches_golden(binary: Path, tmp_path: Path) -> None:
    golden = golden_c(binary)
    assert golden.exists(), f"no golden for {binary.name}; see tools/golden/dump_decompile.py"
    project = str(tmp_path / "p.ouro")
    out = tmp_path / "out.c"
    assert ouro("analyze", str(binary), "--project", project) == 0
    assert ouro("decompile", str(binary), "--project", project, "-o", str(out)) == 0
    assert out.read_text() == golden.read_text()
    assert "not decompiled" not in out.read_text()
