"""A program's functions put together as one file: the headers, the operations and the
structures they take for granted."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from ouroboros.codegen.unit import Unit


def written(*texts: str) -> str:
    """One file of the functions `texts`."""
    parts, functions = Unit(dict(enumerate(texts))).write()
    return "\n".join([*parts, *functions.values()])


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


def test_a_file_has_what_its_functions_need(tmp_path: Path) -> None:
    text = written(PAIR + SUM, PAIR + READS)
    assert text.startswith(
        "#define _GNU_SOURCE\n#include <stdbool.h>\n#include <stdint.h>\n#include <stdlib.h>\n"
        "#include <string.h>\n#include <unistd.h>\n\ntypedef unsigned __int128 uint128_t"
    )
    # A structure is declared once, before the first function.
    assert text.count("struct pair {") == 1
    assert text.index("struct pair {") < text.index("uint32_t sum(")
    if shutil.which("gcc"):
        (tmp_path / "f.c").write_text(text)
        subprocess.run(["gcc", "-fsyntax-only", "-Wall", "-Werror", tmp_path / "f.c"], check=True)


def test_a_function_of_the_programs_own_needs_nothing_else() -> None:
    own = [f"uint64_t {name}(uint64_t param_1)\n{{\n}}\n" for name in ("close", "gcd")]
    calls = "void f(void)\n{\n    close(3);\n    gcd(6, 4);\n    __printf_chk(1, 2);\n}\n"
    text = written(calls)
    assert "#include <unistd.h>" in text and "static inline uint64_t gcd(" in text
    # The checked form of a function is one no header declares.
    assert "#include <stdio.h>" not in text
    text = written(*own, calls)
    assert text == "\n".join(["#include <stdbool.h>\n#include <stdint.h>\n", *own, calls])


def test_the_headers_of_other_libraries_come_last_in_the_order_they_are_needed() -> None:
    calls = ("printf", "jpeg_start_decompress", "atomic_load", "crc32", "stdc_count_ones")
    text = written(f"void f(void)\n{{\n{''.join(f'    {name}(1);\n' for name in calls)}}}\n")
    headers = "stdatomic.h stdbit.h stdbool.h stdint.h stdio.h jpeglib.h zlib.h"
    assert text.startswith("".join(f"#include <{name}>\n" for name in headers.split()) + "\n")


CPLUSPLUS = """\
uint32_t f(void)
{
    return std::popcount(1u) + std::max(1u, 2u);
}
"""


def test_a_file_of_cplusplus_has_the_headers_of_what_it_names(tmp_path: Path) -> None:
    text = written(CPLUSPLUS)
    assert text.startswith("#include <algorithm>\n#include <bit>\n#include <stdbool.h>\n")
    # What is the library's own is not defined once more.
    assert text.count("max") == text.count("popcount") == 1
    if shutil.which("g++"):
        (tmp_path / "f.cpp").write_text(text)
        checked = ["g++", "-std=c++20", "-fsyntax-only", "-Wall", "-Werror", tmp_path / "f.cpp"]
        subprocess.run(checked, check=True)
