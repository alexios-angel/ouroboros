"""What lies in the folder where the user stands may have come with the file that is read."""

from __future__ import annotations

import shutil
import subprocess
import sysconfig
from importlib import import_module
from pathlib import Path

import pytest
from tests.support import CORPUS
from tests.unit.test_java_source import PLUGIN
from tests.unit.test_java_writer import needs_java

import ouroboros.__main__  # noqa: F401

needs_clang = pytest.mark.skipif(shutil.which("clang") is None, reason="needs clang")
C = "int twice(int n) { return n + n; }\n"
JAVASCRIPT = "function twice(n) { return n + n; }\n"
READ = {
    "a.c": C,
    "a.i": C,
    "a.js": JAVASCRIPT,
    "a.mjs": JAVASCRIPT,
    "a.cjs": JAVASCRIPT,
    "a.py": "def twice(n):\n    return n + n\n",
    "Foo.java": "class Foo { int twice(int n) { return n + n; } }\n",
    "a.class": CORPUS / "bytecode" / "Shapes.class",
    "a.jar": CORPUS / "bytecode" / "shapes.jar",
    "a.pyc": CORPUS / "bytecode" / "shapes.pyc",
    "elf": CORPUS / "elf-x86_64" / "basic.O2",
    "pe": CORPUS / "pe-x86_64" / "basic.O1.exe",
    "macho": CORPUS / "macho-x86_64" / "basic.O1",
}
NEEDS = {"a.c": needs_clang, "a.i": needs_clang, "Foo.java": needs_java}
# Modules of Python, of ours, and of libraries that are there, that need not be, or that are not.
MODULES = (
    "conftest json lark multiprocessing ouroboros pickle quickjs regex sitecustomize "
    "usercustomize xdsl z3"
)


def test_no_module_is_made_from_a_file_in_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "strange.irdl").write_text("builtin.module { irdl.dialect @strange { } }")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ModuleNotFoundError):
        import_module("strange")
    assert [one.name for one in tmp_path.iterdir()] == ["strange.irdl"]


def set_traps(folder: Path) -> None:
    """Fill a folder with what would make a file `ran`, or spoil the reading, if it were used."""
    for name in MODULES.split():
        (folder / f"{name}.py").write_text("open('ran', 'w').close()\n")
        (folder / f"{name}.irdl").write_text(f"builtin.module {{ irdl.dialect @{name} {{ }} }}")
    for name in ("clang", "java", "claude"):
        for ending in ("", ".bat", ".exe"):
            program = folder / (name + ending)
            program.write_text("#!/bin/sh\necho > ran\n")
            program.chmod(0o755)
    for name in (".clang", "clang.cfg", "compile_flags.txt", ".hotspotrc", "package.json"):
        (folder / name).write_text("--no-such-flag\n")
    if shutil.which("javac"):
        (folder / "Stranger.java").write_text(PLUGIN)
        subprocess.run(["javac", "Stranger.java"], cwd=folder, check=True)
    services = folder / "META-INF" / "services"
    services.mkdir(parents=True)
    (services / "com.sun.source.util.Plugin").write_text("Stranger\n")


@pytest.mark.parametrize("name", [pytest.param(one, marks=NEEDS.get(one, ())) for one in READ])
def test_nothing_of_a_strange_folder_is_run(name: str, tmp_path: Path) -> None:
    """For each kind of file that is read, in a process of its own, with others to help it."""
    set_traps(tmp_path)
    given = READ[name]
    (tmp_path / name).write_bytes(given.encode() if isinstance(given, str) else given.read_bytes())
    before = set(tmp_path.rglob("*"))
    ouro = shutil.which("ouro", path=sysconfig.get_path("scripts"))
    assert ouro is not None
    command = [ouro, "decompile", name, "-j", "2", "-o", "out"]
    ran = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=False)
    assert ran.returncode == 0, ran.stderr
    made = {one.name for one in set(tmp_path.rglob("*")) - before}
    assert made == {"out", f"{name}.ouro"}
