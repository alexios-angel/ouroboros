"""`ouro sleigh` writes the `.sla` file Ghidra's compiler writes, and takes its command line.

The messages and statuses held here are the ones Ghidra 12.2's `sleigh` gives for the
same sources and command lines.
"""

from __future__ import annotations

import shutil
import zlib
from pathlib import Path

import pytest
from tests.support import SLEIGH, SLEIGH_CASES, golden_sla

from ouroboros.__main__ import main as ouro
from ouroboros.api import sleigh

PREAMBLE = (
    "define endian=little;\n"
    "define space ram type=ram_space size=4 default;\n"
    "define space register type=register_space size=4;\n"
)
TOKEN = "define token instr(8) op=(0,7);\n"
REGISTERS = "define register offset=0 size=4 [ r0 r1 ];\n"


def stream(path: Path) -> bytes:
    """What a `.sla` file holds, after its four-byte header and the compression."""
    return zlib.decompress(path.read_bytes()[4:])


def spec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PREAMBLE + body, encoding="utf-8")
    return path


def lines(text: str) -> list[str]:
    return text.splitlines()


@pytest.mark.parametrize(
    ("source", "options", "golden", "nops"), SLEIGH_CASES, ids=[case[2] for case in SLEIGH_CASES]
)
def test_writes_the_file_ghidras_compiler_writes(
    source: str,
    options: tuple[str, ...],
    golden: str,
    nops: int,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / golden
    assert sleigh.main([*options, str(SLEIGH / source), str(output)]) == 0
    assert stream(output) == stream(golden_sla(golden))
    assert f"{nops} NOP constructors found" in lines(capsys.readouterr().err)


def test_options_come_from_a_file_too(tmp_path: Path) -> None:
    inner = tmp_path / "inner.txt"
    inner.write_text("# what the outer file asks for\n\n  -DEXTRA=1  \n", encoding="utf-8")
    outer = tmp_path / "outer.txt"
    outer.write_text(f"-i\n{inner}\n", encoding="utf-8")
    output = tmp_path / "tiny.sla"
    assert sleigh.main(["-i", str(outer), str(SLEIGH / "tiny.slaspec"), str(output)]) == 0
    assert stream(output) == stream(golden_sla("tiny-extra.sla"))


def test_files_are_named_as_ghidra_names_them(tmp_path: Path) -> None:
    source = tmp_path / "tiny.slaspec"
    shutil.copy(SLEIGH / "tiny.slaspec", source)
    # The source is found without its suffix, and the output goes beside it.
    assert sleigh.main([str(tmp_path / "tiny")]) == 0
    assert stream(tmp_path / "tiny.sla") == stream(golden_sla("tiny.sla"))
    assert sleigh.main([str(source), str(tmp_path / "out")]) == 0
    assert (tmp_path / "out.sla").is_file()
    assert sleigh.named(Path("/a/x.SLASPEC"), None) == (Path("/a/x.SLASPEC"), Path("/a/x.sla"))
    assert sleigh.named(Path("/a/x"), Path("/b/y.SLA")) == (Path("/a/x.slaspec"), Path("/b/y.SLA"))


@pytest.mark.parametrize(
    ("options", "body", "status", "said"),
    [
        (
            [],
            "define register offset=0 size=4 [ r0 R0\n  sp SP ];\n" + TOKEN + ":nop is op=0 { }\n",
            2,
            [
                "bad.slaspec:4: Name collision: r0 --- Duplicate symbol R0 defined at "
                "bad.slaspec:4",
                "bad.slaspec:5: Name collision: sp --- Duplicate symbol SP defined at "
                "bad.slaspec:5",
                "No output produced",
            ],
        ),
        (
            [],
            "define ram offset=0x100 size=4 [ port PORT ];\n" + TOKEN + ":nop is op=0 { }\n",
            2,
            [
                "bad.slaspec:4: Name collision: port --- Duplicate symbol PORT defined at "
                "bad.slaspec:4",
                "No output produced",
            ],
        ),
        (
            ["-e"],
            REGISTERS + TOKEN + ":mov is op=2 { tmp = r1; r0 = tmp; }\n",
            2,
            [
                "bad.slaspec:6: Must use 'local' keyword to define symbol 'tmp'",
                "No output produced",
            ],
        ),
        (
            [],
            REGISTERS + TOKEN + ":get is op=2 { export r0; }\n",
            2,
            [
                "bad.slaspec:6: Cannot have export statement in root constructor",
                "No output produced",
            ],
        ),
        (
            [],
            "@endif\n",
            5,
            [
                "bad.slaspec:4: @endif with no @if before it",
                "Errors during preprocessing, halting compilation",
            ],
        ),
    ],
    ids=[
        "registers-by-case",
        "memory-by-case",
        "temporary-without-local",
        "export-in-root",
        "stray-endif",
    ],
)
def test_a_source_ghidra_refuses_is_refused(
    options: list[str],
    body: str,
    status: int,
    said: list[str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = spec(tmp_path / "bad.slaspec", body)
    assert sleigh.main([*options, str(source)]) == status
    assert lines(capsys.readouterr().err) == said
    assert sorted(path.name for path in tmp_path.iterdir()) == ["bad.slaspec"]


def test_what_ghidra_allows_is_allowed_too(tmp_path: Path) -> None:
    registers = "define register offset=0 size=4 [ r0 R0 ];\n"
    clash = spec(tmp_path / "clash.slaspec", registers + TOKEN + ":nop is op=0 { }\n")
    assert sleigh.main(["-s", str(clash)]) == 0
    local = spec(tmp_path / "local.slaspec", REGISTERS + TOKEN + ":m is op=2 { t = r1; r0 = t; }\n")
    assert sleigh.main([str(local)]) == 0
    assert sleigh.main(["-e", str(local), str(tmp_path / "again")]) == 2
    said = spec(
        tmp_path / "said.slaspec", REGISTERS + TOKEN + ":m is op=2 { local t = r1; r0 = t; }\n"
    )
    assert sleigh.main(["-e", str(said)]) == 0


def test_a_part_past_an_operands_end_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.copytree(SLEIGH / "inc", tmp_path / "inc")
    text = (SLEIGH / "big.slaspec").read_text(encoding="utf-8")
    line = "{ rd = zext(src:2); }"
    assert text.count(line) == 1
    source = tmp_path / "past.slaspec"
    source.write_text(text.replace(line, "{ local t:8 = src:8; rd = t:4; }"), encoding="utf-8")
    assert sleigh.main([str(source)]) == 2
    said = lines(capsys.readouterr().err)
    assert said[-2:] == ["past.slaspec:21: part of an operand past its end", "No output produced"]


def test_a_source_that_is_not_there(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert sleigh.main([str(tmp_path / "missing")]) == 3
    assert lines(capsys.readouterr().err) == [
        f'input file "{tmp_path / "missing.slaspec"}" is not there',
        "Unrecoverable error(s), halting compilation",
    ]


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["-y", "{x}"], "-y: the XML debug form is not written here; the .sla is"),
        (["-dx86", "{x}"], "-dx86: Ghidra's modules are not here; give the folder as -Dx86=<path>"),
        (["-DX", "{x}"], "-DX: a macro is defined as NAME=VALUE"),
        (["-q", "{x}"], "unrecognized arguments: -q"),
        (["-s"], "name the .slaspec file to compile, or a folder with -a"),
        (["-i"], "-i: name the file of options"),
        (["-a", "{x}"], "{x} is not a directory"),
        (["-a", "{x}", "more"], "too many parameters with -a: more"),
    ],
)
def test_a_command_line_ghidra_refuses_is_refused(
    argv: list[str], said: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "dir").mkdir()
    place = tmp_path / ("dir" if "more" in argv else "x")
    assert sleigh.main([word.format(x=place) for word in argv]) == 1
    assert f"ouro sleigh: {said.format(x=place)}" in capsys.readouterr().err


def test_no_command_line_prints_how_to_use_it(capsys: pytest.CaptureFixture[str]) -> None:
    assert sleigh.main([]) == 2
    assert "-a <directory-path>" in capsys.readouterr().out


def test_a_folder_is_compiled_breadth_first(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "all"
    good = REGISTERS + TOKEN + ":nop is op=0 { }\n"
    made = [
        spec(folder / "sub2" / "w.slaspec", "define register offset=0 size=4 [ r0 R0 ];\n" + TOKEN),
        spec(folder / "z.slaspec", good),
        spec(folder / "sub" / "deeper" / "y.slaspec", "@endif\n"),
        spec(folder / "a.slaspec", good),
        spec(folder / "sub" / "x.slaspec", good),
    ]
    w, z, y, a, x = made
    # Folders list their names backwards here, so the order the files are met in is
    # the compiler's own, whatever order the file system keeps.
    listed = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(sorted(listed(self), reverse=True)))
    assert sleigh.main(["-a", str(folder)]) == -2
    printed = lines(capsys.readouterr().out)
    # The failures are listed by name, not in the order they were met.
    assert printed == [
        f"Compiling {a}:", "",
        f"Compiling {z}:", "",
        f"Compiling {x}:", "",
        f"Compiling {w}:", "",
        f"Compiling {y}:", "",
        "3 languages successfully compiled",
        f"{y} failed to compile",
        f"{w} failed to compile",
        "2 languages total failed to compile",
    ]  # fmt: skip
    assert [path.with_suffix(".sla").is_file() for path in made] == [False, True, False, True, True]


def test_constructors_that_do_nothing_are_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = SLEIGH / "nops.slaspec"
    assert sleigh.main([str(source), str(tmp_path / "a")]) == 0
    assert lines(capsys.readouterr().err) == [
        "2 NOP constructors found",
        "Use -n switch to list each individually",
    ]
    assert sleigh.main(["-n", str(source), str(tmp_path / "b")]) == 0
    assert lines(capsys.readouterr().err) == [
        "NOP detected at nops.slaspec:8",
        "NOP detected at nops.slaspec:11",
        "2 NOP constructors found",
    ]


def test_warnings_not_given_are_said(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["-u", "-l", "-t", "-c", "-f", "-x", str(SLEIGH / "tiny.slaspec"), str(tmp_path / "t")]
    assert sleigh.main(argv) == 0
    said = capsys.readouterr().err
    for letter in "ultcfx":
        assert f"ouro sleigh: -{letter}: " in said


def test_a_stopped_run_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def stop(*_: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(sleigh, "write", stop)
    assert sleigh.main([str(SLEIGH / "tiny.slaspec"), str(tmp_path / "tiny")]) == 130
    assert list(tmp_path.iterdir()) == []


def test_it_is_ghidras_sleigh_by_name(tmp_path: Path) -> None:
    assert ouro(["ghidra", "sleigh", str(SLEIGH / "tiny.slaspec"), str(tmp_path / "a")]) == 0
    assert ouro(["sleigh", str(SLEIGH / "tiny.slaspec"), str(tmp_path / "b")]) == 0
    assert stream(tmp_path / "a.sla") == stream(tmp_path / "b.sla")
