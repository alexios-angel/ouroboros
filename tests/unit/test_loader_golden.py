"""Every loader against what CLE, angr's loader, finds for the same binary.

CLE is the oracle only (CLAUDE.md hard rule 2 and section 12 item 15a): it
needs native code, so nothing under `src/` uses it. `tools/golden/dump_loader.py`
wrote these goldens with `uv run --with cle`; here `ouro`'s own loaders are
compared against them.

Addresses are compared as offsets from the entry point, so the comparison does
not care that CLE rebases a position-independent object while `ouro` keeps the
file's own addresses. CLE keeps Mach-O's leading underscore on import names and
lists several names for one address; both are accepted.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.support import CORPUS, load_binary

from ouroboros.db.program import ProgramDB

GOLDEN = Path(__file__).resolve().parents[1] / "corpus" / "golden" / "loader"
CASES = sorted(GOLDEN.glob("*.json"))


def _binary(golden: Path) -> Path:
    folder, name = golden.stem.split(".", 1)
    return CORPUS / folder / name


@pytest.mark.parametrize("golden", CASES, ids=lambda g: g.stem)
def test_ouro_loader_agrees_with_cle(golden: Path, tmp_path: Path) -> None:
    want = json.loads(golden.read_text())
    binary = _binary(golden)
    project = tmp_path / "p.ouro"
    load_binary(binary, project).close()
    with ProgramDB(project, binary) as program:
        entry = program.meta("entry")
        # Every function CLE names, at the same offset from the entry point.
        at_offset: dict[int, set[str]] = {}
        for symbol in program.symbols("function"):
            at_offset.setdefault(symbol.address - entry, set()).add(symbol.name)
        for name, address in want["functions"].items():
            offset = address - want["entry"]
            here = at_offset.get(offset, set())
            # A function is found when ouro has one at that offset. CLE lists
            # several names for one address (aliases such as memmove and
            # __libc_memmove); ouro keeps one, so a name need not match.
            assert here, f"{name} missing at entry{offset:+#x}"
        # Every import CLE names, underscore aside.
        have = {name.lstrip("_") for _, name, _ in program.imports()}
        for name in want["imports"]:
            assert name.lstrip("_") in have, f"import {name} missing"
