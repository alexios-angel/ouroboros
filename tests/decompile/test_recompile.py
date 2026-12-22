"""The C that is printed, compiled again, does what the program it was read from does.

Nothing else says as plainly whether the C is right. Each golden has to be taken by a
compiler that allows nothing the newer standards forbid, and the program it makes has to
print what the original prints, and end as that ends, for a few command lines. The other
tests hold what is printed against the goldens, so nothing is decompiled here.

A program for AArch64 is held against the same source built for this machine, and C that was
read from C source against gcc's build of that.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
from functools import partial
from pathlib import Path

import pytest
from tests.decompile import (
    test_csource_golden,
    test_structures_golden,
    test_trampolines_golden,
)
from tests.support import (
    C_FIXTURES,
    CORPUS,
    decompile_binaries,
    golden_c,
    golden_high,
    golden_named,
)

pytestmark = pytest.mark.skipif(
    shutil.which("gcc") is None or platform.machine() != "x86_64" or sys.platform != "linux",
    reason="needs gcc and a machine that runs the corpus",
)

FORBIDDEN = (
    "implicit-function-declaration", "implicit-int", "int-conversion", "incompatible-pointer-types",
)  # fmt: skip
STRICT = ["-std=gnu11", "-O1", *(f"-Werror={kind}" for kind in FORBIDDEN)]
WORDS: list[list[str]] = [[], ["x"], ["x", "y"], ["7", "8", "9", "10"]]
# The numbers the two programs that look their arguments up do something for.
MORE_WORDS: dict[str, list[list[str]]] = {
    "table": [[str(number)] for number in range(8)],
    "gate": [["326", "22"], ["332", "4"], ["5", "1"], ["255", "0"]],
}
# Which argument of a call is worked out first is the compiler's to say. `data.c` prints a
# number that another argument changes: gcc's build prints it as it was and clang's as it
# then is.
OTHER_ORDER = {("elf-aarch64", "data.O1"): (" 0\n", " 1\n")}
# How often to run a program whose threads race, so that what it prints depends on how they
# are run: two threads of the first add to a total without a lock, and one's share may be
# lost, and two of the second claim one thing, which the first to come gets.
RACES = {"threads.O1": 10, "atomic.O1": 10}
# Each program that has a whole listing for a golden, and where that is.
LISTINGS = [
    (binary, golden(binary))
    for golden in (golden_c, golden_named, golden_high, partial(golden_high, level="abstract"))
    for binary in decompile_binaries()
] + [
    (CORPUS / name, CORPUS / "golden" / folder / f"{name.replace('/', '.')}.c")
    for folder, names in (
        ("c-structures", test_structures_golden.BINARIES),
        ("c-trampolines", test_trampolines_golden.BINARIES),
    )
    for name in names
]
LISTINGS += [
    (C_FIXTURES[name], test_csource_golden.golden_csource(name, level))
    for name, level in test_csource_golden.CASES
]
# The fixture that is C as it was before 1989.
OLD = "old.c"


def original(binary: Path, scratch: Path) -> Path | None:
    """The program a golden is held against. None for one that asks the kernel by the
    numbers AArch64 has for its services."""
    if binary.suffix == ".c":
        edition = "gnu89" if binary.name == OLD else "gnu17"
        built = scratch / "first"
        subprocess.run(["gcc", "-w", f"-std={edition}", "-o", built, binary], check=True)
        return built
    folder = binary.parent.name
    if "aarch64" not in folder:
        return binary
    if binary.name.startswith("rawsys"):
        return None
    built = binary.parent.with_name(folder.replace("aarch64", "x86_64"))
    same = built / binary.name
    return same if same.exists() else same.with_suffix(".O2")


def does(program: Path, words: list[str]) -> tuple[str, int]:
    """What a program prints and how it ends."""
    ran = subprocess.run(
        ["program", *words],
        executable=program,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=20,
        check=False,
    )
    return ran.stdout.decode("latin-1"), ran.returncode


def compiled(source: Path, made: Path) -> str:
    """Compile a listing as it says it is to be, but for no old C. Gives the errors."""
    lead = "/* Compile with: gcc "
    (line,) = [line for line in source.read_text().splitlines() if line.startswith(lead)]
    told = line.removeprefix(lead).removesuffix(" */").replace("FILE.c", str(source)).split()
    ran = subprocess.run(
        ["gcc", *STRICT, "-o", str(made), *told], capture_output=True, text=True, check=False
    )
    return ran.stderr if ran.returncode else ""


@pytest.mark.parametrize(
    ("binary", "listing"), LISTINGS, ids=[f"{p.parent.name}/{p.stem}" for _, p in LISTINGS]
)
def test_the_printed_c_does_what_the_program_does(
    binary: Path, listing: Path, tmp_path: Path
) -> None:
    again = tmp_path / "again"
    assert compiled(listing, again) == ""
    first = original(binary, tmp_path)
    if first is None:
        return
    before, after = OTHER_ORDER.get((binary.parent.name, binary.name), ("", ""))
    runs = range(RACES.get(binary.name, 1))
    for words in WORDS + MORE_WORDS.get(binary.stem, []):
        ends = [does(first, words) for _ in runs]
        wanted = {(printed.removesuffix(before) + after, status) for printed, status in ends}
        found = {does(again, words) for _ in runs}
        assert wanted & found, (words, wanted, found)
