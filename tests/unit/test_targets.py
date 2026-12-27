"""Languages and versions as data: what can be read, what can be printed, and for which version."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import emitter_of, main
from ouroboros.codegen.c_spelling import thread_local
from ouroboros.core.languages import LANGUAGES, Target
from ouroboros.core.registry import registry
from ouroboros.db.program import ProgramDB

BASIC = CORPUS / "elf-x86_64" / "basic.O2"


@pytest.mark.parametrize(
    ("text", "language", "version"),
    [
        ("c", "c", "c11"),
        ("c23", "c", "c23"),
        ("C:c99", "c", "c99"),
        ("c:17", "c", "c17"),
        ("c++", "c++", "c++17"),
        ("c++20", "c++", "c++20"),
        ("cpp:23", "c++", "c++23"),
        ("rust", "rust", "2024"),
        ("rust:2018", "rust", "2018"),
        ("java:21", "java", "21"),
        ("python3.12", "python", "3.12"),
        ("py:3.9", "python", "3.9"),
    ],
)
def test_a_target_is_read_however_it_is_written(text: str, language: str, version: str) -> None:
    assert Target.parse(text) == Target(language, version)


@pytest.mark.parametrize("text", ["c:c77", "rust:2019", "cobol", "c++:98", ""])
def test_an_unknown_language_or_version_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match=r"has no version|not a language"):
        Target.parse(text)


def test_versions_are_ordered() -> None:
    assert Target.parse("c23").at_least("c11") and not Target.parse("c99").at_least("c11")
    assert Target.parse("rust:2021").at_least("2021") and not Target.parse("rust:2018").at_least(
        "2021"
    )
    for language in LANGUAGES.values():
        assert language.default in language.versions


def test_thread_local_is_spelled_as_the_version_has_it() -> None:
    spelled = {
        text: thread_local(Target.parse(text)) for text in ("c99", "c11", "c17", "c23", "c++")
    }
    assert spelled == {
        "c99": "__thread",
        "c11": "_Thread_local",
        "c17": "_Thread_local",
        "c23": "thread_local",
        "c++": "thread_local",
    }


def decompiled(tmp_path: Path, binary: Path, *arguments: str) -> str:
    out = tmp_path / f"out{len(list(tmp_path.iterdir()))}.txt"
    here = tmp_path / binary.name
    if not here.exists():
        shutil.copy(binary, here)
    assert main(["decompile", str(here), "-o", str(out), *arguments]) == 0
    return out.read_text()


def test_the_asked_for_version_changes_only_what_it_must(tmp_path: Path) -> None:
    plain = decompiled(tmp_path, BASIC)
    assert decompiled(tmp_path, BASIC, "--to", "c") == plain
    assert decompiled(tmp_path, BASIC, "--to", "c23") == plain
    new = decompiled(tmp_path, BASIC, "--to", "rust")
    old = decompiled(tmp_path, BASIC, "--to", "rust:2018")
    assert 'c"gcd=%u' in new and 'b"gcd=%u' in old and "c_char" in old
    # Nothing but the string literals differs between the editions.
    changed = [a for a, b in zip(new.splitlines(), old.splitlines(), strict=True) if a != b]
    assert changed and all('c"' in line for line in changed)
    # Going back to the default prints what it printed before.
    assert decompiled(tmp_path, BASIC, "--to", "rust") == new


def test_thread_local_follows_the_version_in_a_whole_listing(tmp_path: Path) -> None:
    binary = CORPUS / "mt-elf-x86_64" / "tls.O1"
    for version, word in (
        ("c", "_Thread_local"), ("c23", "thread_local"), ("c99", "__thread"),
        ("c++20", "thread_local"),
    ):  # fmt: skip
        text = decompiled(tmp_path, binary, "--to", version)
        assert f"\n{word} uint64_t mine = 3;\n" in text, version


@pytest.mark.parametrize(
    ("name", "c", "cxx", "rust"),
    [
        ("sum", "sum", "sum", "sum"),
        # Each of these is a word of some of the languages and a name in the others.
        ("new", "new", "new_", "new"),
        ("match", "match", "match", "match_"),
        ("int", "int_", "int_", "int"),
        ("static", "static_", "static_", "static_"),
        # What no language has a letter for, and a digit where a name starts.
        ("a.part-0", "a_part_0", "a_part_0", "a_part_0"),
        ("7zip", "_7zip", "_7zip", "_7zip"),
        ("größe", "größe", "größe", "größe"),
    ],
)
def test_a_name_is_written_as_each_language_can(name: str, c: str, cxx: str, rust: str) -> None:
    assert [LANGUAGES[one].fitting(name) for one in ("c", "c++", "rust")] == [c, cxx, rust]


def test_a_program_may_use_the_words_of_the_language_it_is_printed_in(tmp_path: Path) -> None:
    plain = BASIC.with_name("basic.O0")
    shutil.copy(plain, tmp_path)
    assert main(["analyze", str(tmp_path / plain.name)]) == 0
    with ProgramDB(tmp_path / f"{plain.name}.ouro") as program:
        gcd = program.function_named("gcd")
        assert gcd is not None
        program.rename_function(gcd.entry, "match")
        program.commit()
    for language, word in (("c", "match"), ("c++", "match"), ("rust", "match_")):
        text = decompiled(tmp_path, plain, "--to", language)
        # Where it is defined and where `main` calls it.
        assert len(re.findall(rf"\b{word}\(", text)) == 2, language


def test_cxx_reaches_memory_through_named_casts(tmp_path: Path) -> None:
    text = decompiled(tmp_path, BASIC, "--to", "c++")
    assert "reinterpret_cast<" in text and "*(uint64_t *)" not in text


@pytest.mark.skipif(shutil.which("g++") is None, reason="needs a C++ compiler")
def test_a_cxx_function_is_accepted_by_the_compiler(tmp_path: Path) -> None:
    text = decompiled(tmp_path, BASIC, "--to", "c++:20", "--function", "gcd")
    source = tmp_path / "gcd.cpp"
    source.write_text("#include <cstdint>\n" + text)
    ran = subprocess.run(
        ["g++", "-std=c++20", "-fsyntax-only", str(source)], capture_output=True, text=True
    )
    assert ran.returncode == 0, ran.stderr


def test_a_pair_that_is_not_built_is_refused_by_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.copy(CORPUS / "bytecode" / "Shapes.class", tmp_path)
    shutil.copy(BASIC, tmp_path)
    assert main(["decompile", str(tmp_path / "Shapes.class"), "--to", "rust"]) == 1
    assert "jvm code cannot be printed as rust yet" in capsys.readouterr().err
    assert main(["decompile", str(tmp_path / BASIC.name), "--to", "java"]) == 1
    assert "machine code cannot be printed as java yet" in capsys.readouterr().err
    assert main(["decompile", str(tmp_path / BASIC.name), "--to", "python"]) == 1
    assert "machine code cannot be printed as python yet" in capsys.readouterr().err
    assert main(["decompile", str(tmp_path / BASIC.name), "--emitter", "bytecode"]) == 1
    assert "machine code cannot be printed as bytecode" in capsys.readouterr().err
    assert main(["decompile", str(tmp_path / BASIC.name), "--to", "c:c77"]) == 1
    assert "c has no version" in capsys.readouterr().err
    assert main(["decompile", str(tmp_path / BASIC.name), "--to", "rust", "--abstract"]) == 1
    assert "--abstract prints C or C++, not rust" in capsys.readouterr().err


def test_ouro_languages_prints_the_table(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["languages"]) == 0
    printed = capsys.readouterr().out
    assert "prints as: c, c++, c++-abstract, c++-high, c-abstract, c-high, mlir, rust" in printed
    assert "prints as: bytecode, java, mlir" in printed
    assert "prints as: bytecode, mlir, python" in printed
    assert "[c11]" in printed and "[2024]" in printed


def test_every_printable_language_has_its_emitter() -> None:
    gives = {frontend.gives for frontend in registry.all("frontends")}
    for language in LANGUAGES:
        printer = emitter_of(language)
        assert printer is not None and gives & set(printer.reads)
    # An emitter names a language there is, and no two print one language at one level.
    printers = [(one.language, one.level) for one in registry.all("emitters") if one.language]
    assert {language for language, _ in printers} <= set(LANGUAGES)
    assert len(set(printers)) == len(printers)


def toolchain(tmp_path: Path, binary: Path, capsys: pytest.CaptureFixture[str]) -> str:
    tmp_path.mkdir(exist_ok=True)
    here = tmp_path / binary.name
    shutil.copy(binary, here)
    assert main(["report", str(here)]) == 0
    return "\n".join(line for line in capsys.readouterr().out.splitlines() if "toolchain" in line)


def test_the_file_says_what_made_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert "GCC: (" in toolchain(tmp_path, BASIC, capsys)
    java = toolchain(tmp_path, CORPUS / "bytecode" / "Shapes.class", capsys)
    assert "Java " in java and "class file version" in java
    assert "Java " in toolchain(tmp_path, CORPUS / "bytecode" / "shapes.jar", capsys)


def test_python_source_reads_as_what_it_compiles_to(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = CORPUS / "src" / "bytecode" / "shapes.py"
    text = decompiled(tmp_path, source)
    assert "gcd:  ; python" in text and "generator: stops at each yield" in text
    assert "Python source, compiled for reading" in toolchain(tmp_path / "again", source, capsys)


def test_python_source_that_does_not_parse_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = tmp_path / "broken.py"
    broken.write_text("def f(:\n    pass\n")
    assert main(["decompile", str(broken)]) != 0
    assert "not readable Python" in capsys.readouterr().err
