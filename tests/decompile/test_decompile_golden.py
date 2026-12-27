"""`ouro analyze` then `ouro decompile` gives the committed C for every corpus binary."""

from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path

import pytest
from tests.support import decompile_binaries, golden_c, golden_high, golden_named, golden_names

from ouroboros.__main__ import function_texts, listing, main, opened
from ouroboros.api.export import left_out
from ouroboros.codegen import names
from ouroboros.db.program import ProgramDB

# The Python of an environment that `ouro` was installed in, when that is what to test.
INSTALLED = os.environ.get("OURO_INSTALLED")


def ouro(*arguments: str) -> int:
    """Run a command: in this process, or as it is installed."""
    if INSTALLED is None:
        return main(list(arguments))
    # -I hides the checkout, so what is installed must have everything it needs.
    command = [INSTALLED, "-I", "-m", "ouroboros", *arguments]
    return subprocess.run(command, capture_output=True).returncode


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


@pytest.mark.parametrize("level", ["high", "abstract"])
@pytest.mark.parametrize("binary", decompile_binaries(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_high_c_matches_golden(binary: Path, level: str, tmp_path: Path) -> None:
    """C printed from C's syntax tree, after the passes over it, gives the committed text;
    with `--abstract`, after the abstractions programmers name are found as well."""
    golden = golden_high(binary, level)
    assert golden.exists(), f"no golden for {binary.name}; see tools/golden/dump_decompile.py"
    project = str(tmp_path / "p.ouro")
    out = tmp_path / "out.c"
    assert ouro("analyze", str(binary), "--project", project) == 0
    assert ouro("decompile", str(binary), "--project", project, f"--{level}", "-o", str(out)) == 0
    assert out.read_text() == golden.read_text()
    assert "not decompiled" not in out.read_text()


def in_order(program: ProgramDB, texts: dict[int, str], plain: str) -> bool:
    """Whether the functions `texts` are in a listing, one after the other, but for those
    that are left out."""
    printed = dict(texts)
    left_out(program, printed)
    headings = [text.partition("\n{\n")[0].rpartition("\n")[2] for text in printed.values()]
    places = [plain.index(f"\n{heading}\n{{\n") for heading in headings]
    return bool(places) and places == sorted(places)


@pytest.mark.parametrize("binary", decompile_binaries(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_named_c_matches_golden(binary: Path, tmp_path: Path) -> None:
    """The stored suggestions, replayed, give the committed named C; no model is asked."""
    sidecar, golden = golden_names(binary), golden_named(binary)
    assert sidecar.exists() and golden.exists(), "see tools/golden/dump_names.py"
    project = tmp_path / "p.ouro"
    out = tmp_path / "out.c"
    arguments = [str(binary), "--project", str(project), "--names", str(sidecar), "-o", str(out)]
    assert ouro("decompile", *arguments) == 0
    assert out.read_text() == golden.read_text()
    # A binary that keeps its symbols (the flatten fixture) gives the suggester
    # nothing to rename, so its named text equals the unnamed text; otherwise the
    # applied names must have changed something.
    if names.read_sidecar(sidecar):
        assert out.read_text() != golden_c(binary).read_text()
    if INSTALLED is not None:
        return
    # Taking the names off again gives back the unnamed text, byte for byte.
    with opened(argparse.Namespace(target=binary, project=project, loader=None)) as analysis:
        texts = function_texts(analysis, "c")
        plain = listing(analysis, "c")
        # What the functions need comes first.
        assert in_order(analysis.program, texts, plain)
    naming = names.decide(texts, names.read_sidecar(sidecar))
    assert naming.dropped == []
    # No suggestions for a symbol-keeping binary; otherwise some were applied.
    assert not names.read_sidecar(sidecar) or naming.locals or naming.globals
    for entry, text in texts.items():
        assert naming.strip(entry, naming.apply(entry, text)) == text
    assert plain == golden_c(binary).read_text()
