"""With structure recovery asked for, pointer parameters print as `p->field`.

The goldens were written by `ouro decompile <binary> --passes
tests/corpus/structures.toml`; like the other C goldens they pin the output.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.decompile.test_decompile_golden import ouro
from tests.support import CORPUS, golden_c

from ouroboros.api.export import once

SETTINGS = CORPUS / "structures.toml"
# data.O0 walks an array of structures by index, which only the outputs printed from
# C's syntax tree ask to read as one.
BINARIES = [
    "elf-x86_64/data.O0",
    "elf-x86_64/data.O2",
    "elf-aarch64/data.O1",
    "sym-elf-x86_64/gate.O1",
]
# Only `main` reads through a parameter here, and what C passes that is no structure.
NONE_HERE = "sym-elf-x86_64/gate.O1"


@pytest.mark.parametrize("name", BINARIES)
def test_structures_match_golden(name: str, tmp_path: Path) -> None:
    binary = CORPUS / name
    golden = CORPUS / "golden" / "c-structures" / f"{name.replace('/', '.')}.c"
    out = tmp_path / "out.c"
    project = str(tmp_path / "p.ouro")
    arguments = [str(binary), "--project", project, "--passes", str(SETTINGS), "-o", str(out)]
    assert ouro("decompile", *arguments) == 0
    text = out.read_text()
    assert text == golden.read_text()
    assert ("->field_" in text) == (name != NONE_HERE) and "not decompiled" not in text
    # Every structure is declared once, however many functions use it.
    declared = [line for line in text.splitlines() if line.startswith("struct s_")]
    assert len(declared) == len(set(declared)) and bool(declared) == (name != NONE_HERE)
    # Without the option the same binary still gives its plain golden.
    plain = tmp_path / "plain.c"
    assert (
        ouro("decompile", str(binary), "--project", str(tmp_path / "q.ouro"), "-o", str(plain)) == 0
    )
    assert plain.read_text() == golden_c(binary).read_text()


def test_dot_reads_as_fields() -> None:
    text = (CORPUS / "golden" / "c-structures" / "elf-x86_64.data.O2.c").read_text()
    assert "dot(struct s_5a9427 *param_1, struct s_5a9427 *param_2)" in text
    assert "param_1->field_0 * param_2->field_0 + param_1->field_4 * param_2->field_4" in text


def test_a_structure_two_functions_share_is_printed_once() -> None:
    block = "struct s_1 {\n    uint32_t field_0;\n};\n\n"
    declared: set[str] = set()
    assert once(block + "void f(void)\n{\n}\n", declared).startswith("struct s_1")
    assert once(block + "void g(void)\n{\n}\n", declared) == "void g(void)\n{\n}\n"
