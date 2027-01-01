"""`ouro source` writes a whole program as source files, within the limits it is given."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sysconfig
from pathlib import Path

import pytest

from ouroboros import _ouro
from ouroboros.__main__ import main
from ouroboros.api import source

CORPUS = Path(__file__).parents[1] / "corpus"
PROGRAM = CORPUS / "elf-x86_64" / "basic.O2"


def programs() -> dict[str, list[Path]]:
    """The programs of the corpus, by the kind of their file and the processor they are for."""
    found: dict[str, list[Path]] = {}
    for path in sorted(path for path in CORPUS.glob("*/*") if path.is_file()):
        with path.open("rb") as file:
            kind = {b"\x7fE": "elf", b"MZ": "pe", b"\xcf\xfa": "macho"}.get(file.read(2))
        if kind is not None:
            processor = path.parent.name.rpartition("-")[2]
            found.setdefault(f"{kind}-{processor}", []).append(path)
    return found


PROGRAMS = programs()


def files(folder: Path) -> dict[str, bytes]:
    found = (path for path in folder.rglob("*") if path.is_file())
    return {str(path.relative_to(folder)): path.read_bytes() for path in found}


def test_the_same_files_are_written_with_any_number_of_threads(tmp_path: Path) -> None:
    for jobs in ("1", "8"):
        assert main(["source", str(PROGRAM), "-o", str(tmp_path / jobs), "-j", jobs]) == 0
    one = files(tmp_path / "1")
    assert one == files(tmp_path / "8")
    assert "ouro.h" in one
    # Its types say that the code was read as that of a 64-bit program.
    line = b"static uint32_t gcd(uint32_t param_1, uint32_t param_2)\n{\n"
    assert any(line in text for name, text in one.items() if name.endswith(".c"))


def test_it_starts_without_what_the_other_commands_need(tmp_path: Path) -> None:
    """To load all of that takes longer than a small program takes the engine."""
    ouro = shutil.which("ouro", path=sysconfig.get_path("scripts"))
    assert ouro is not None
    command = [ouro, "source", str(PROGRAM), "-o", str(tmp_path / "out")]
    told = os.environ | {"PYTHONPROFILEIMPORTTIME": "1"}
    ran = subprocess.run(command, env=told, capture_output=True, text=True, check=True)
    loaded = {line.rpartition("|")[2].strip() for line in ran.stderr.splitlines()}
    assert "ouroboros.loaders.elf" in loaded
    others = ("__main__", "dialects.pcode", "loaders.pe", "passes.pcode.heritage")
    assert loaded.isdisjoint({"lark", *(f"ouroboros.{name}" for name in others)})
    assert "ouro.h" in files(tmp_path / "out")


@pytest.mark.parametrize(
    "words",
    [
        ["--help"],
        [],
        ["a", "b"],
        ["a", "-o", "b", "-j", "many"],
        [str(PROGRAM), "-o", "b", "--memory", "\x1b[2J"],
    ],
)
def test_it_says_the_same_as_when_all_commands_are_loaded(
    words: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    said = []
    for start, given in ((source.main, words), (main, ["source", *words])):
        try:
            status: object = start(given)
        except SystemExit as end:
            status = end.code
        said.append((status, capsys.readouterr()))
    assert said[0] == said[1]
    assert "\x1b" not in said[0][1].err


def test_too_little_storage_is_an_error_and_leaves_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    assert main(["source", str(PROGRAM), "-o", str(out), "--storage", "1K"]) == 1
    assert "1000 bytes that may be written" in capsys.readouterr().err
    assert files(out) == {}


def test_a_library_calls_its_own_functions_by_their_names(tmp_path: Path) -> None:
    """Others may have one in their place, so each call is one of a stub that a linker writes."""
    small, built = tmp_path / "small.c", tmp_path / "small"
    small.write_text(
        "__attribute__((noipa)) int further(int a, int b) { return a - b; }\n"
        "int calls(int a, int b) { return further(a, b) + 1; }\n"
        "int goes(int a, int b) { return further(b, a); }\n",
        encoding="utf-8",
    )
    options = ["-O2", "-shared", "-fPIC", "-nostdlib"]
    subprocess.run(["gcc", *options, "-o", built, small], check=True)
    assert main(["source", str(built), "-o", str(tmp_path / "out")]) == 0
    text = b"".join(files(tmp_path / "out").values()).decode()
    assert "return further(param_1, param_2) + 1;" in text
    assert "return further(param_2, param_1);" in text


# A small program that uses a library. What only one file has in it tells the files apart.
EVERYWHERE = """
#include <stdint.h>
#include <stdio.h>
#define KEPT __attribute__((noipa))
typedef struct uv_loop_s uv_loop_t;
struct held { uint32_t count; uv_loop_t *loop; uint16_t last; };
uint64_t uv_now(const uv_loop_t *);
uint64_t now(const uv_loop_t *), hands(const uv_loop_t *), asked(uint64_t), handed(uint64_t);
void asks(struct held *), counts(struct held *), says(struct held *), said(const char *);
"""
USES_A_LIBRARY = {
    "asks.c": """
static KEPT uint64_t later(uint64_t time) { return time + 1; }
KEPT uint64_t now(const uv_loop_t *loop) { return later(uv_now(loop)); }
KEPT void asks(struct held *held) { held->last = later(uv_now(held->loop)) + held->count; }
static KEPT uint64_t last(uint64_t time) { return later(time) + 2; }
KEPT uint64_t asked(uint64_t time) { return last(time); }
""",
    "hands.c": """
static KEPT uint64_t three(uint64_t time) { return time * 3; }
KEPT uint64_t hands(const uv_loop_t *loop) { return three(now(loop)); }
static KEPT uint64_t four(uint64_t time) { return three(time) * 4; }
KEPT uint64_t handed(uint64_t time) { return four(time); }
""",
    "counts.c": """
static KEPT uint32_t more(uint32_t count) { return count * 5; }
KEPT void counts(struct held *held) { asks(held); held->count = more(held->count); }
static KEPT void less(struct held *held) { counts(held); held->count /= 7; }
KEPT void counted(struct held *held) { less(held); }
""",
    "says.c": """
static KEPT void says_so(const char *text) { fputs(text, stderr); }
KEPT void says(struct held *held) { says_so("counted"); held->count = 0; counts(held); }
static KEPT void says_more(const char *text) { says_so(text); fputc('.', stderr); }
KEPT void said(const char *text) { says_more(text); }
""",
    "main.c": """
static KEPT int ends(uint64_t time) { fflush(stderr); return (int)time; }
int main(int count, char **words)
{
    struct held held = {0};
    says(&held);
    said(words[0]);
    return ends(asked(count) + handed(count));
}
""",
}


def test_only_files_that_call_a_library_need_its_header(tmp_path: Path) -> None:
    """Whoever lacks the header reads all the others. The data of a library is not ours."""
    for name, text in USES_A_LIBRARY.items():
        (tmp_path / name).write_text(EVERYWHERE + text, encoding="utf-8")
    (tmp_path / "uv.c").write_text("long uv_now(void *loop) { return 1; }\n", encoding="utf-8")
    (tmp_path / "uv.h").write_text('#error "no such library"\n', encoding="utf-8")
    for command in ("-shared -fPIC -o libuv.so uv.c", "-O2 -o small -L. -luv"):
        given = [] if "uv.c" in command else list(USES_A_LIBRARY)
        subprocess.run(["gcc", *given, *command.split()], cwd=tmp_path, check=True)
    out = tmp_path / "out"
    assert main(["source", str(tmp_path / "small"), "-o", str(out)]) == 0
    # Each is read by itself, so that one which fails says nothing of the others.
    reads = ["gcc", "-w", "-fsyntax-only", f"-I{tmp_path}"]
    ran = {path.name: subprocess.run([*reads, path], check=False) for path in out.glob("*.c")}
    assert USES_A_LIBRARY.keys() <= ran.keys()
    assert {name for name, one in ran.items() if one.returncode} == {"asks.c", "hands.c"}


@pytest.mark.parametrize("kind", PROGRAMS)
def test_no_step_fails_on_a_program_of_the_corpus(kind: str, tmp_path: Path) -> None:
    """One that fails does not stop the engine, and only its report tells of it."""
    first = PROGRAMS[kind][0]
    processor = source.processor(first, first.read_bytes())
    failed = {}
    for path in PROGRAMS[kind]:
        out = tmp_path / path.parent.name / path.name
        said = _ouro.write_source(path.read_bytes(), processor, out, (2, None, None))
        if ", 0 steps failed;" not in said:
            failed[path.name] = said
    assert failed == {}


def test_a_size_that_is_none_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["source", str(PROGRAM), "-o", str(tmp_path), "--memory", "much"]) == 1
    assert "much" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["bytecode/Choice.class", "bytecode/shapes.pyc", "js/plain.js"])
def test_what_is_for_no_processor_is_an_error(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["source", str(CORPUS / name), "-o", str(tmp_path / "out")]) == 1
    assert "`ouro decompile`" in capsys.readouterr().err
    assert files(tmp_path) == {}


@pytest.mark.parametrize("size", [4, 20, 60])
def test_a_program_that_is_cut_off_in_its_header_is_an_error(
    size: int, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cut = tmp_path / "cut"
    cut.write_bytes(PROGRAM.read_bytes()[:size])
    assert main(["source", str(cut), "-o", str(tmp_path / "out")]) == 1
    assert "ELF" in capsys.readouterr().err


@pytest.mark.parametrize(
    "name", ["elf-x86_64/basic.O2", "elf-aarch64/basic.O1", "elf-i386/rawsys.O1"]
)
def test_a_small_file_says_the_same_of_the_processor(name: str, tmp_path: Path) -> None:
    program = CORPUS / name
    small = tmp_path / "small"
    small.write_bytes(source.stand_in(program.read_bytes()))
    # Bytes that are no ELF file make `processor` open the file that is named.
    whole, stand_in = (source.processor(path, b"") for path in (program, small))
    assert whole == stand_in
    assert json.loads(whole[1])["pointer_size"] in (4, 8)
