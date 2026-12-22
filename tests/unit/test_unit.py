"""A program's functions put together as one file: the headers, the operations, the structures,
the declarations and the global objects they take for granted."""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from ouroboros.analysis.session import Analysis
from ouroboros.codegen.unit import Unit
from ouroboros.core.languages import Target
from ouroboros.db.program import ProgramDB
from ouroboros.passes.shared import Global

# What the made program has in its data: each object's name and the bytes in it.
OBJECTS = {
    "numbers": struct.pack("<3I", 1, 2, 3),
    "ratios": struct.pack("<4d", 1.5, -2.0, 0, 0),
    "limits": struct.pack("<2d", 1.5, math.inf),
    "greeting": b"hello\0",
    "steps": struct.pack("<2q", 1, -1),
    "total": struct.pack("<Q", 7),
    "tiny.0": b"A",
    "table": bytes(range(64)),
}


@pytest.fixture
def program(tmp_path: Path) -> Iterator[ProgramDB]:
    """A program with some data, whose functions each test writes."""
    placed = {name: 0x2000 + 64 * at for at, name in enumerate(OBJECTS)}
    data = b"".join(held.ljust(64, b"\xcc") for held in OBJECTS.values())
    (tmp_path / "p.bin").write_bytes(data)
    with ProgramDB(tmp_path / "p.ouro", tmp_path / "p.bin") as program:
        program.set_meta("binary", "p.bin")
        program.set_meta("language", "x86:LE:64:default")
        program.set_meta("pointer_size", 8)
        program.add_segment(".text", 0x1000, 0x100, 0, 0, executable=True)
        program.add_segment(".data", 0x2000, len(data), 0, len(data), writable=True)
        program.add_segment(".bss", 0x3000, 0x20, 0, 0, writable=True)
        for name, address in placed.items():
            program.add_symbol(address, name, "object", len(OBJECTS[name]))
        yield program


def written(program: ProgramDB, *texts: str, language: str = "c") -> str:
    """One file of the functions `texts`."""
    analysis = Analysis(program)
    try:
        unit = Unit(analysis, dict(enumerate(texts)), Target.of(language))
        parts, functions = unit.write()
    finally:
        analysis.close()
    return "\n".join([*parts, *functions.values()])


def accepted(text: str, language: str, folder: Path) -> bool:
    """Whether a compiler takes the file, without a warning; so where there is none."""
    compiler, version = {"c": ("gcc", "gnu17"), "c++": ("g++", "c++20")}[language]
    if shutil.which(compiler) is None:
        return True
    file = folder / f"f.{language}"
    file.write_text(text)
    command = [compiler, f"-std={version}", "-x", language, "-fsyntax-only", "-Wall", "-Werror"]
    return subprocess.run([*command, file], check=False).returncode == 0


PAIR = "struct pair {\n    uint32_t low;\n    uint32_t high;\n};\n\n"
SUM = """\
uint32_t sum(struct pair *param_1)
{
    return param_1->low + param_1->high + (uint32_t)*(uint128_t *)param_1;
}
"""
READS = """\
uint32_t reads(struct pair *param_1)
{
    qsort(param_1, 1, 8, (void *)strcmp);
    return sum(param_1) + carry32(param_1->low, 1) + (uint32_t)pipe2((int *)param_1, 0);
}
"""


def test_a_file_has_what_its_functions_need(program: ProgramDB, tmp_path: Path) -> None:
    text = written(program, PAIR + SUM, PAIR + READS)
    assert text.startswith(
        "#define _GNU_SOURCE\n#include <stdbool.h>\n#include <stdint.h>\n#include <stdlib.h>\n"
        "#include <string.h>\n#include <unistd.h>\n\ntypedef unsigned __int128 uint128_t"
    )
    # A structure is declared once, before the first function.
    assert text.count("struct pair {") == 1
    assert text.index("struct pair {") < text.index("uint32_t sum(")
    assert accepted(text, "c", tmp_path)


def test_a_function_of_the_programs_own_needs_nothing_else(program: ProgramDB) -> None:
    own = [f"uint64_t {name}(uint64_t param_1)\n{{\n}}\n" for name in ("close", "gcd")]
    calls = "void f(void)\n{\n    close(3);\n    gcd(6, 4);\n    __printf_chk(1, 2);\n}\n"
    text = written(program, calls)
    assert "#include <unistd.h>" in text and "static inline uint64_t gcd(" in text
    # The checked form of a function is one no header declares.
    assert "#include <stdio.h>" not in text
    declared = "extern int __printf_chk(int flag, const char *format, ...);\n"
    text = written(program, *own, calls)
    first = "#include <stdbool.h>\n#include <stdint.h>\n"
    assert text == "\n".join([first, declared, *own, calls])


CALLS = """\
uint64_t f(uint64_t param_1)
{
    if (carry64(param_1, sizeof(int))) return some();
    many(1);
    many(g(1, 2), 2);
    __builtin_trap();
    puts("(");
    return other(1, (uint32_t[]){1, 2}[1]) + (uint64_t)h + (uint64_t)other_still(f(3));
}
"""


@pytest.mark.parametrize(("language", "outside"), [("c", "extern"), ("c++", 'extern "C"')])
def test_what_is_named_before_it_is_defined_is_declared(
    language: str, outside: str, program: ProgramDB, tmp_path: Path
) -> None:
    first = "uint64_t e(void)\n{\n    return 1;\n}\n"
    later = [
        "uint32_t g(uint32_t param_1, uint32_t param_2) /* a note */\n{\n    return e();\n}\n",
        "void h(void)\n{\n}\n",
    ]
    text = written(program, first, CALLS, *later, language=language)
    declared = [
        # Of what nothing is known of, how many arguments the calls pass, or the least of them.
        f"{outside} uint64_t many(uint64_t, ...);",
        f"{outside} uint64_t other(uint64_t, uint64_t);",
        f"{outside} uint64_t other_still(uint64_t);",
        f"{outside} uint64_t some(void);",
        "uint32_t g(uint32_t param_1, uint32_t param_2);",
        "void h(void);",
    ]
    assert "\n\n" + "\n".join(declared) + "\n\nuint64_t e(void)\n{" in text
    assert accepted(text, language, tmp_path)


def test_the_headers_of_other_libraries_come_last_in_the_order_they_are_needed(
    program: ProgramDB,
) -> None:
    calls = ("printf", "jpeg_start_decompress", "atomic_load", "crc32", "stdc_count_ones")
    text = written(
        program, f"void f(void)\n{{\n{''.join(f'    {name}(1);\n' for name in calls)}}}\n"
    )
    headers = "stdatomic.h stdbit.h stdbool.h stdint.h stdio.h jpeglib.h zlib.h"
    assert text.startswith("".join(f"#include <{name}>\n" for name in headers.split()) + "\n")


CPLUSPLUS = """\
uint32_t f(void)
{
    return std::popcount(1u) + std::max(1u, 2u);
}
"""


def test_a_file_of_cplusplus_has_the_headers_of_what_it_names(
    program: ProgramDB, tmp_path: Path
) -> None:
    text = written(program, CPLUSPLUS, language="c++")
    assert text.startswith("#include <algorithm>\n#include <bit>\n#include <stdbool.h>\n")
    # What is the library's own is not declared or defined once more.
    assert text.count("max") == text.count("popcount") == 1
    assert accepted(text, "c++", tmp_path)


USES = """\
uint64_t reads(uint8_t *param_1)
{
    if (*(uint32_t *)&DAT_00003004 == 0) return DAT_00003008 + DAT_01 + DAT_x;
    memcpy(param_1, greeting, 6);
    *(double *)ratios = *(double *)((uint64_t)ratios + 8) + ((double *)limits)[1];
    total = ((uint32_t *)numbers)[1] + *(uint32_t *)numbers + (uint64_t)((int64_t *)steps)[1];
    return *(uint32_t *)&total + table[7] + tiny_0 + *(uint64_t *)total;
}
"""
DEFINED = """\
uint32_t numbers[3] = {1, 2, 3};
double ratios[4] = {1.5, -2.0};
uint8_t limits[16] = {0, 0, 0, 0, 0, 0, 248, 63, 0, 0, 0, 0, 0, 0, 240, 127};
uint8_t greeting[6] = "hello";
int64_t steps[2] = {1, -1};
uint64_t total = 7;
uint8_t tiny_0 = 65;
uint8_t table[64] = {
    0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24,
    25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47,
    48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63
};
uint32_t DAT_00003004;
uint64_t DAT_00003008;
"""


@pytest.mark.parametrize("language", ["c", "c++"])
def test_the_global_objects_are_defined_with_what_is_in_them(
    language: str, program: ProgramDB, tmp_path: Path
) -> None:
    for address in (0x3004, 0x3008, 0x3010):
        program.add_xref(0x1000, address, "read")
    program.add_symbol(0x1000, "reads", "function", 0x40)
    # One that nothing mentions is not there.
    program.add_symbol(0x3000, "unused", "object", 4)
    text = written(program, USES.replace(" + DAT_01 + DAT_x", ""), language=language)
    assert f"\n\n{DEFINED}\nuint64_t reads(" in text
    # The casts that say what the declarations now do are gone.
    assert "    ratios[0] = *(double *)((uint64_t)ratios + 8) + ((double *)limits)[1];\n" in text
    assert "    total = numbers[1] + numbers[0] + (uint64_t)steps[1];\n" in text
    # What is at the address a number is has nothing to do with the number's own type.
    assert "    return *(uint32_t *)&total + table[7] + tiny_0 + *(uint64_t *)total;\n" in text
    assert accepted(text, language, tmp_path)
    # A name that looks like that of an object the program has no name for need not be one.
    assert "DAT_01;" not in written(program, USES)


def test_numbers_are_read_the_way_the_processor_keeps_them(program: ProgramDB) -> None:
    program.set_meta("language", "AARCH64:BE:64:v8A")
    text = "uint64_t f(void)\n{\n    return total + ((uint32_t *)numbers)[0];\n}\n"
    made = written(program, text)
    assert "uint32_t numbers[3] = {0x1000000, 0x2000000, 0x3000000};\n" in made
    assert "uint64_t total = 0x700000000000000;\n" in made


SHARED = """\
uint64_t f(void)
{
    return total + ((uint32_t *)numbers)[1] + greeting[0] + ((uint64_t *)steps)[1] + tiny_0;
}
"""
WHO = "shared by main, work"
GUARDED = f"""\
_Thread_local uint32_t own_1;
volatile uint32_t numbers[3] = {{1, 2, 3}}; /* {WHO}; written without a lock */
uint8_t greeting[6] = "hello"; /* {WHO}; guarded by gate; read without it in show, work */
uint64_t steps[2] = {{1, 0xffffffffffffffff}}; /* {WHO} */
_Atomic uint64_t total = 7; /* {WHO} */
uint8_t tiny_0 = 65;
"""


def test_what_threads_share_is_defined_with_who_shares_it(
    program: ProgramDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = {symbol.name: symbol.address for symbol in program.symbols()}
    roots = ["main", "work"]
    shared = [
        Global(at["total"], "total", 8, "atomic", roots, []),
        # A part of an object says who shares the whole of it.
        Global(at["numbers"] + 4, "DAT_00002004", 4, "", roots, []),
        Global(at["steps"] + 8, "DAT_00002108", 8, "atomic", roots, []),
        Global(at["greeting"], "greeting", 1, "lock gate", roots, ["show", "work"]),
        # Nothing here names this one.
        Global(at["ratios"], "ratios", 8, "atomic", roots, []),
        # Where a thread's own copy is counts from the start of the thread's data.
        Global(at["tiny.0"], "own.1", 4, "thread local", [], []),
    ]
    monkeypatch.setattr("ouroboros.codegen.unit.shared_globals", lambda _: shared)
    assert f"\n\n{GUARDED}\nuint64_t f(" in written(program, SHARED)
