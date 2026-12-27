"""Small programs in C, written anew from their source: gcc takes what is written, and it
prints what the program as it was printed."""

import subprocess
from pathlib import Path

import pytest
from tests.unit.test_c_frontend import needs_gcc
from tests.unit.test_c_source import needs_clang

from ouroboros.__main__ import main

HEAD = "".join(
    f"#include <{name}.h>\n" for name in ("signal", "stdarg", "stdio", "stdlib", "string")
)
PROGRAMS = {
    "names in the letters of any language": """
        struct größer { int 高さ; }; static int λ(struct größer *ж) { return ж->高さ * 2; }
        int main(void) { struct größer é２ = {21}; printf("%d ü", λ(&é２)); return 0; }""",
    "names that differ in what does not show": """
        int a\u200b = 3, a\u200c = 4;
        int main(void) { printf("%d", a\u200b * 10 + a\u200c); return 0; }""",
}
# What newer releases of gcc refuse outright.
STRICT = ("-Werror=incompatible-pointer-types", "-Werror=int-conversion")


def printed(folder: Path, name: str, *more: str) -> str:
    """What gcc's build of a file prints."""
    flags = ["-fwrapv", "-fno-strict-aliasing", "-O1", *more]
    made = subprocess.run(
        ["gcc", *flags, "-o", name, f"{name}.c", "-lm"],
        cwd=folder, capture_output=True, text=True, check=False,
    )  # fmt: skip
    errors = [line for line in made.stderr.splitlines() if "error:" in line]
    assert made.returncode == 0, errors
    made = subprocess.run([folder / name], capture_output=True, text=True, check=True, timeout=20)
    return made.stdout


def rewritten(folder: Path, name: str) -> str:
    """What a program prints once it is written anew from a file."""
    assert main(["decompile", str(folder / name), "--abstract", "-o", str(folder / "now.c")]) == 0
    assert "not decompiled" not in (folder / "now.c").read_text()
    return printed(folder, "now", *STRICT)


@needs_clang
@needs_gcc
@pytest.mark.parametrize("what", PROGRAMS)
def test_a_program_written_anew_does_what_it_did(tmp_path: Path, what: str) -> None:
    (tmp_path / "was.c").write_text(HEAD + PROGRAMS[what])
    assert rewritten(tmp_path, "was.c") == printed(tmp_path, "was") != ""
