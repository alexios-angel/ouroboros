from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import main
from ouroboros.api.flat import FlatProgramAPI
from ouroboros.db.program import ProgramDB
from ouroboros.ui.tui import REVERSE, View, handle, render


@pytest.fixture
def project(tmp_path: Path) -> Path:
    target = tmp_path / "basic.O0"
    shutil.copy(CORPUS / "elf-x86_64" / "basic.O0", target)
    assert main(["analyze", str(target)]) == 0
    return Path(f"{target}.ouro")


def test_flat_api(project: Path) -> None:
    with FlatProgramAPI(project) as api:
        gcd = api.getFunction("gcd")
        assert gcd is not None and api.getFunctionAt(gcd.entry) == gcd
        assert api.getFunctionContaining(gcd.entry + 4) == gcd
        assert api.getBytes(gcd.entry, 4) == api.program.read(gcd.entry, 4)
        assert len(api.getBytes(gcd.entry, 4)) == 4 and api.getByte(gcd.entry) < 256
        text = api.decompileFunction(gcd)
        assert "gcd(" in text and "while (" in text
        assert api.decompileFunction(gcd.entry) == text, "the stored text is served again"
        callers = {api.getFunctionContaining(x.source) for x in api.getReferencesTo(gcd.entry)}
        assert api.getFunction("main") in callers
        first = api.getFirstFunction()
        assert first is not None and api.getFunctionAfter(first) is not None
        api.setEOLComment(gcd.entry, "greatest common divisor")
        assert api.getEOLComment(gcd.entry) == "greatest common divisor"


def test_a_label_renames_and_requeues(project: Path) -> None:
    with FlatProgramAPI(project) as api:
        main_function = api.getFunction("main")
        gcd = api.getFunction("gcd")
        assert main_function is not None and gcd is not None
        before = api.decompileFunction(main_function)
        assert "gcd(" in before
        symbol = api.createLabel(gcd.entry, "greatest")
        assert symbol is not None and api.getFunction("greatest") is not None
        after = api.decompileFunction(main_function)
        assert "greatest(" in after and "gcd(" not in after


def test_tui_draws_and_moves(project: Path) -> None:
    assert main(["decompile", str(project), "-o", str(project.with_suffix(".c"))]) == 0
    with ProgramDB(project) as program:
        view = View()
        handle(program, view, "g", lambda prompt: "gcd")
        screen = render(program, view, 120, 30)
        lines = screen.splitlines()
        assert len(lines) == 30 and "gcd" in lines[0]
        assert any(REVERSE in line and "gcd" in line for line in lines[1:])
        assert "PUSH RBP" in screen and "while (" in screen
        before = view.chosen
        assert handle(program, view, "j", input) and view.chosen == before + 1
        assert handle(program, view, "k", input) and view.chosen == before
        handle(program, view, "g", lambda prompt: "nothing_here")
        assert "no function named" in render(program, view, 120, 30)
        assert not handle(program, view, "q", input)
        # However far down, the view stays on a function.
        view.chosen = 10_000
        assert "(" in render(program, view, 80, 10).splitlines()[0]
