"""JavaScript source prints as the committed text, for the edition asked for.

The goldens were written by `tools/golden/dump_js.py`. The fixtures here are
ones the built-in parser reads, so the single-file build passes without the
optional one.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.decompile.test_decompile_golden import ouro
from tests.support import CORPUS

# A fixture, the edition asked for (none: as it is), and the golden's name.
CASES = [
    ("shapes.js", "", "shapes.js"),
    ("plain.js", "es2015", "plain.es2015.js"),
    ("plain.js", "", "plain.js"),
    ("plain.js", "es5", "plain.es5.js"),
]


def golden_js(name: str) -> Path:
    return CORPUS / "golden" / "js" / name


def arguments(fixture: str, edition: str, project: Path) -> list[str]:
    to = ["--to", f"javascript:{edition}"] if edition else []
    return [str(CORPUS / "js" / fixture), "--project", str(project), *to]


@pytest.mark.parametrize(("fixture", "edition", "name"), CASES, ids=[c[2] for c in CASES])
def test_javascript_matches_golden(fixture: str, edition: str, name: str, tmp_path: Path) -> None:
    golden = golden_js(name)
    assert golden.exists(), f"no golden for {name}; see tools/golden/dump_js.py"
    out = tmp_path / "out.js"
    given = arguments(fixture, edition, tmp_path / "p.ouro")
    assert ouro("decompile", *given, "-o", str(out)) == 0
    assert out.read_text() == golden.read_text()
    # A second run finds nothing to do and prints the same.
    assert ouro("decompile", *given, "-o", str(out)) == 0
    assert out.read_text() == golden.read_text()
