"""Java written from the syntax tree of C's family, for methods of real class files."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import main

PROGRAMS = sorted((CORPUS / "src" / "java").glob("*.java"))
needs_java = pytest.mark.skipif(
    not (shutil.which("javac") and shutil.which("java")), reason="needs a Java development kit"
)


def printed(path: Path, folder: Path, refused: int = 0) -> str:
    """All methods of a class file or of Java source as Java, but for so many `refused`."""
    out = folder / f"{path.stem}.java"
    arguments = [str(path), "--project", str(folder / f"{path.stem}.ouro"), "--to", "java"]
    main(["decompile", *arguments, "-o", str(out)])
    text = out.read_text()
    assert text.count("not decompiled") == refused
    return text


def test_the_methods_of_a_class_read_as_their_source(tmp_path: Path) -> None:
    text = printed(CORPUS / "bytecode" / "Shapes.class", tmp_path)
    assert (
        "static int gcd(int param_1, int param_2) {\n"
        "    while (param_2 != 0) {\n"
        "        int local_1 = param_1 % param_2;\n"
        "        param_1 = param_2;\n"
        "        param_2 = local_1;\n"
        "    }\n"
        "    return param_1;\n"
        "}\n"
    ) in text
    assert "Shapes(int param_1) {\n    super();\n    this.side = param_1;\n}\n" in text
    assert "synchronized void bump() {\n    this.count++;\n}\n" in text
    assert "    case 100000:\n        return 3;\n" in text
    # What was thrown is said to be, what guards it is not, and nor is what a lambda runs.
    assert "/* a handler; what it guards is not read */" in text
    assert "/* invokedynamic */ run(" in text


def ran(*command: str | Path) -> str:
    """What a program prints, however it ends."""
    done = subprocess.run([str(part) for part in command], capture_output=True, text=True)
    said = done.stdout + done.stderr
    if "Could not" in said:
        pytest.skip(f"Java did not start: {said.strip()[:80]}")
    return said


def compiled(folder: Path, *sources: Path) -> Path:
    """The class files of Java sources, which have no warnings but of what the class file did
    not keep the types of."""
    # Texts are joined by calls that the class file has, and not by one it only names.
    options = ("-J-Xmx256m", "-g:none", "-XDstringConcat=inline", "-Xlint:none", "-nowarn")
    said = ran("javac", *options, "-d", folder, *sources)
    assert "error" not in said, said
    return folder


@pytest.fixture(scope="module")
def classes(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return compiled(tmp_path_factory.mktemp("classes"), *PROGRAMS)


@needs_java
@pytest.mark.parametrize("of", ["class file", "source"])
@pytest.mark.parametrize("source", PROGRAMS, ids=lambda source: source.stem)
def test_a_program_made_again_of_what_is_written_does_the_same(
    source: Path, of: str, classes: Path, tmp_path: Path
) -> None:
    """Its fields are taken from the source, up to the first empty line, without the values
    they start with, but for constants; every method is what was written of the class file or
    of the source."""
    name = source.stem
    head, _, rest = source.read_text().partition("{")
    declared = rest.partition("\n\n")[0]
    fields = re.sub(r"(?m)^(?!.*static final)(.*?) = .*;", r"\1;", declared)
    methods = printed(source if of == "source" else classes / f"{name}.class", tmp_path)
    again = tmp_path / "again" / f"{name}.java"
    again.parent.mkdir()
    again.write_text(f"{head}{{{fields}\n\n{methods}}}\n")
    made = compiled(tmp_path / "made", again)
    wanted, given = (ran("java", "-Xmx64m", "-cp", folder, name) for folder in (classes, made))
    assert given == wanted
