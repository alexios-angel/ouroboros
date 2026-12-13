"""Java and Python bytecode print as the committed listings, and Java bytecode as Java.

The goldens were written by `tools/golden/dump_bytecode.py`. A compiled
Python file can only be read under the Python that wrote it, so its test is
skipped under any other.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from tests.decompile.test_decompile_golden import ouro
from tests.support import CORPUS

BINARIES = ["Shapes.class", "Choice.class", "shapes.jar", "shapes.pyc"]
# The ones also printed as Java source.
JAVA = ["Shapes.class", "Choice.class"]
# The ones also printed as Python source.
PYTHON = ["shapes.pyc"]


def golden_listing(name: str) -> Path:
    return CORPUS / "golden" / "bytecode" / f"{name}.txt"


def golden_java(name: str) -> Path:
    return CORPUS / "golden" / "bytecode" / f"{name}.java"


def golden_python(name: str) -> Path:
    return CORPUS / "golden" / "bytecode" / f"{name}.py"


def same_python(name: str) -> bool:
    """Whether this Python can read the compiled Python fixture."""
    path = CORPUS / "bytecode" / name
    return path.suffix != ".pyc" or path.read_bytes()[:4] == importlib.util.MAGIC_NUMBER


@pytest.mark.parametrize("name", BINARIES)
def test_listing_matches_golden(name: str, tmp_path: Path) -> None:
    if not same_python(name):
        pytest.skip("the fixture was compiled by another Python")
    golden = golden_listing(name)
    assert golden.exists(), f"no golden for {name}; see tools/golden/dump_bytecode.py"
    out = tmp_path / "out.txt"
    arguments = [str(CORPUS / "bytecode" / name), "--project", str(tmp_path / "p.ouro")]
    assert ouro("decompile", *arguments, "-o", str(out)) == 0
    assert out.read_text() == golden.read_text()
    # A second run finds nothing to do and prints the same.
    assert ouro("decompile", *arguments, "-o", str(out)) == 0
    assert out.read_text() == golden.read_text()


@pytest.mark.parametrize("name", JAVA)
def test_java_matches_golden(name: str, tmp_path: Path) -> None:
    golden = golden_java(name)
    assert golden.exists(), f"no golden for {name}; see tools/golden/dump_bytecode.py"
    out = tmp_path / "out.java"
    arguments = [str(CORPUS / "bytecode" / name), "--project", str(tmp_path / "p.ouro")]
    assert ouro("decompile", *arguments, "--to", "java", "-o", str(out)) == 0
    assert out.read_text() == golden.read_text()


@pytest.mark.parametrize("name", PYTHON)
def test_python_matches_golden(name: str, tmp_path: Path) -> None:
    if not same_python(name):
        pytest.skip("the fixture was compiled by another Python")
    golden = golden_python(name)
    assert golden.exists(), f"no golden for {name}; see tools/golden/dump_bytecode.py"
    out = tmp_path / "out.py"
    arguments = [str(CORPUS / "bytecode" / name), "--project", str(tmp_path / "p.ouro")]
    assert ouro("decompile", *arguments, "--to", "python", "-o", str(out)) == 0
    assert out.read_text() == golden.read_text()
