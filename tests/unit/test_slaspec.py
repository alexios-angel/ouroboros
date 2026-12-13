"""The SLEIGH compiler here builds what Ghidra's compiler built."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from ouroboros.sleigh.compile_sla import compile_language
from ouroboros.sleigh.slaspec.errors import SleighError
from ouroboros.sleigh.slaspec.lexer import lines
from ouroboros.sleigh.slaspec.patterns import Case, context_block, token_block
from ouroboros.sleigh.specs import find_language


def rows(path: Path) -> dict[str, list[tuple[object, ...]]]:
    with sqlite3.connect(path) as db:
        names = [
            name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        ]
        return {
            name: db.execute(f"SELECT * FROM {name} ORDER BY 1, 2").fetchall() for name in names
        }


@pytest.mark.parametrize("language_id", ["x86:LE:64:default", "AARCH64:LE:64:v8A"])
def test_source_compiles_to_the_same_database(language_id: str, tmp_path: Path) -> None:
    """Every row of the compiled language is the same from source as from the `.sla`:
    symbols, operands, decision trees, context changes and p-code templates, down to
    the numbers of the temporaries."""
    folder, ldefs = find_language(language_id)
    compile_language(folder, ldefs, language_id, tmp_path / "sla.psla")
    compile_language(folder, ldefs, language_id, tmp_path / "source.psla", from_source=True)
    want, got = rows(tmp_path / "sla.psla"), rows(tmp_path / "source.psla")
    assert want.keys() == got.keys()
    for name in want:
        assert len(want[name]) > 0
        assert got[name] == want[name], f"table {name} differs"


def test_preprocessor(tmp_path: Path) -> None:
    tmp_path.joinpath("inc.sinc").write_text("included $(WIDTH)\n")
    tmp_path.joinpath("top.slaspec").write_text(
        '@define WIDTH "8"\n@ifdef WIDTH\n@include "inc.sinc"\n@else\nnever\n@endif\n'
        '@if WIDTH == "4"\nfour\n@elif WIDTH == "8"\neight\n@endif\n'
    )
    kept = [text.strip() for _, text, _ in lines(tmp_path, "top.slaspec", {}) if text.strip()]
    assert kept == ["included 8", "eight"]


def test_a_bad_specification_is_refused(tmp_path: Path) -> None:
    tmp_path.joinpath("bad.slaspec").write_text("define endian=little;\ndefine nonsense;\n")
    from ouroboros.sleigh.slaspec import compile_events

    with pytest.raises(SleighError, match=r"bad\.slaspec:2"):
        list(compile_events(tmp_path, "bad.slaspec"))


def test_pattern_kinds() -> None:
    token = Case(instruction=token_block(1, False, 0, 3, 5))
    context = Case(context=context_block(0, 1, 2), kind="c")
    both = token.both(context)
    assert both is not None and both.kind == "b"
    # What both demand in common is nothing, and it is written as a context pattern.
    assert both.common(context).kind == "c"
    assert both.common(token).kind == "i"
    assert Case(kind="b").simplified().kind == "i"
    assert both.specializes(token) and not token.specializes(both)
