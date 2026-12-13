"""Calls of trampolines print as calls of where control really goes.

The goldens were written by `ouro decompile <binary> -o <golden>` on the
fixtures `tools/corpus/build_corpus.py tramp` builds.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.decompile.test_decompile_golden import ouro
from tests.support import CORPUS

BINARIES = ["tramp-elf-x86_64/stubs.O1", "tramp-elf-x86_64/retpoline.O1"]


@pytest.mark.parametrize("name", BINARIES)
def test_trampolines_match_golden(name: str, tmp_path: Path) -> None:
    golden = CORPUS / "golden" / "c-trampolines" / f"{name.replace('/', '.')}.c"
    out = tmp_path / "out.c"
    arguments = [str(CORPUS / name), "--project", str(tmp_path / "p.ouro"), "-o", str(out)]
    assert ouro("decompile", *arguments) == 0
    assert out.read_text() == golden.read_text()
    assert "not decompiled" not in out.read_text()
