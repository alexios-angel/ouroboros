"""A program's functions put together as one file: the headers, the operations, the structures
and the declarations they take for granted."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from ouroboros.codegen.unit import Unit
from ouroboros.core.languages import Target


def written(*texts: str, language: str = "c") -> str:
    """One file of the functions `texts`."""
    parts, functions = Unit(dict(enumerate(texts)), Target.of(language)).write()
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


def test_a_file_has_what_its_functions_need(tmp_path: Path) -> None:
    text = written(PAIR + SUM, PAIR + READS)
    assert text.startswith(
        "#define _GNU_SOURCE\n#include <stdbool.h>\n#include <stdint.h>\n#include <stdlib.h>\n"
        "#include <string.h>\n#include <unistd.h>\n\ntypedef unsigned __int128 uint128_t"
    )
    # A structure is declared once, before the first function.
    assert text.count("struct pair {") == 1
    assert text.index("struct pair {") < text.index("uint32_t sum(")
    assert accepted(text, "c", tmp_path)


def test_a_function_of_the_programs_own_needs_nothing_else() -> None:
    own = [f"uint64_t {name}(uint64_t param_1)\n{{\n}}\n" for name in ("close", "gcd")]
    calls = "void f(void)\n{\n    close(3);\n    gcd(6, 4);\n    __printf_chk(1, 2);\n}\n"
    text = written(calls)
    assert "#include <unistd.h>" in text and "static inline uint64_t gcd(" in text
    # The checked form of a function is one no header declares.
    assert "#include <stdio.h>" not in text
    declared = "extern int __printf_chk(int flag, const char *format, ...);\n"
    text = written(*own, calls)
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
    language: str, outside: str, tmp_path: Path
) -> None:
    first = "uint64_t e(void)\n{\n    return 1;\n}\n"
    later = [
        "uint32_t g(uint32_t param_1, uint32_t param_2) /* a note */\n{\n    return e();\n}\n",
        "void h(void)\n{\n}\n",
    ]
    text = written(first, CALLS, *later, language=language)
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
    text = written(CPLUSPLUS, language="c++")
    assert text.startswith("#include <algorithm>\n#include <bit>\n#include <stdbool.h>\n")
    # What is the library's own is not declared or defined once more.
    assert text.count("max") == text.count("popcount") == 1
    assert accepted(text, "c++", tmp_path)
