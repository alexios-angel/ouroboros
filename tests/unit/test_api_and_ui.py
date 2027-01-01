from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import main
from ouroboros.api.flat import FlatProgramAPI
from ouroboros.core.text import LONGEST_NAME, STEERING, as_name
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


# What a name can hold: a new title for the window, the end of a line, and the sign that turns
# the direction of writing. And what is left of it.
STEERS = "a\x1b]0;title\x07\n\u202eb"
SHOWN = "a\\x1b]0;title\\x07\\n\\u202eb"


def kept(project: Path, text: str) -> dict[str, str]:
    """What a project has of a text that is the name of each thing that can have one. What is
    found out of a program is no name."""
    with ProgramDB(project) as program:
        program.add_segment(text, 0, 16, 0, 0)
        program.add_symbol(1, text, "function")
        program.add_import(2, text)
        program.add_export(3, text)
        program.add_entry(4, text)
        program.add_thread_local(5, text, 8)
        program.add_finding(6, "toolchain", text)
        program.add_function(7, text)
        function, variable = program.function_at(7), program.thread_local_at(5)
        assert function is not None and variable is not None
        return {
            "segment": program.segments()[0].name,
            "symbol": program.symbols_at(1)[0].name,
            "import": next(program.imports())[1],
            "export": next(program.exports())[1],
            "entry": next(program.entries())[1],
            "variable": variable[0],
            "finding": next(program.findings())[2],
            "function": function.name,
        }


def test_a_name_is_kept_as_one_line_that_steers_nothing(tmp_path: Path) -> None:
    names = kept(tmp_path / "x.ouro", STEERS)
    assert names == dict.fromkeys(names, SHOWN)


def test_a_name_that_is_longer_than_real_ones_is_cut_and_stays_its_own(tmp_path: Path) -> None:
    whole = "a" * 10_000
    one, other = (kept(tmp_path / f"{last}.ouro", whole + last) for last in "bc")
    assert one.pop("finding") == whole + "b"
    cut = set(one.values())
    assert cut == {as_name(whole + "b")} and [len(name) for name in cut] == [LONGEST_NAME]
    assert not cut & set(other.values())
    # Once is enough, and what fits stays as it is.
    assert cut == set(map(as_name, cut))
    assert as_name(whole[:LONGEST_NAME]) == whole[:LONGEST_NAME]


def test_a_project_that_is_used_again_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    program = tmp_path / "prog"
    shutil.copy(CORPUS / "elf-x86_64" / "basic.O0", program)
    there = f"{program}.ouro"
    for given, said in (
        ([program], ""),  # It is made here,
        ([program], f"going on with {there}\n"),
        ([there], ""),  # and here the user names it.
        ([program, "--project", there], ""),
    ):
        assert main(["report", *map(str, given)]) == 0
        assert capsys.readouterr().err == said


def test_a_project_of_somebody_else_steers_nothing(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with ProgramDB(project) as program:
        # Written past `ProgramDB`, as whoever makes a project file by hand can.
        for table, column in (("functions", "name"), ("symbols", "name"), ("findings", "detail")):
            program.execute(f"UPDATE {table} SET {column} = {column} || ?", (STEERS,))
        program.commit()
        assert "\x1b]" not in render(program, View(), 120, 30)
    name = str(project)
    assert main(["report", name]) == 0
    assert main(["export", name, "--format", "ascii"]) == 0
    assert main(["diff", name, name]) == 0
    # Messages about what goes wrong, and those of `ouro headless` and `ouro bsim`.
    assert main(["report", name + STEERS]) == 1
    assert main(["headless", str(project.parent), "p", "-import", name + STEERS]) != 0
    assert main(["bsim", "getmetadata", f"file:{name}{STEERS}"]) != 0
    said = capsys.readouterr()
    assert said.out.count("\\x1b]0;title") > 3 and said.err.count("\\x1b]0;title") > 2
    assert STEERING.search(said.out + said.err) is None
