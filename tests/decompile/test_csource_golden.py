"""C source prints as the committed text, from the trees clang made of the fixtures.

The goldens were written by `tools/golden/dump_csource.py` and the trees by
`tools/corpus/make_csource.py`, so only the test that reads a `.c` file needs clang.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.decompile.test_decompile_golden import ouro
from tests.support import C_FIXTURES, CORPUS, clang_tree
from tests.unit.test_c_source import needs_clang

# How C source prints unless another way is asked for, and one level above that.
CASES = [(name, level) for name in C_FIXTURES for level in ("high", "abstract")]


def golden_csource(name: str, level: str) -> Path:
    return CORPUS / "golden" / "csource" / f"{name}.{level}.c"


def arguments(name: str, level: str, folder: Path) -> list[str]:
    """What asks for a fixture at a level, by the tree clang made of it."""
    tree = folder / f"{name}.json"
    tree.write_text(json.dumps(clang_tree(name)))
    asked = ["--abstract"] if level == "abstract" else []
    return [str(tree), "--project", str(folder / "p.ouro"), *asked]


@pytest.mark.parametrize(("name", "level"), CASES, ids=[".".join(case) for case in CASES])
def test_c_source_matches_golden(name: str, level: str, tmp_path: Path) -> None:
    golden = golden_csource(name, level)
    assert golden.exists(), f"no golden for {name}; see tools/golden/dump_csource.py"
    out = tmp_path / "out.c"
    assert ouro("decompile", *arguments(name, level, tmp_path), "-o", str(out)) == 0
    assert out.read_text() == golden.read_text()
    assert "not decompiled" not in out.read_text()


@needs_clang
def test_a_file_of_c_source_prints_as_the_tree_clang_makes_of_it(tmp_path: Path) -> None:
    source, out = tmp_path / "old.c", tmp_path / "out.c"
    source.write_text(C_FIXTURES["old"].read_text())
    assert ouro("decompile", str(source), "-o", str(out)) == 0
    assert out.read_text() == golden_csource("old", "high").read_text()
