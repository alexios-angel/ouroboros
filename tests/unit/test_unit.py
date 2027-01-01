"""A program's functions put together as one file: the headers, the operations, the structures,
the declarations and the global objects they take for granted."""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
from collections.abc import Iterator
from itertools import accumulate
from pathlib import Path

import pytest

from ouroboros.analysis.session import Analysis
from ouroboros.codegen.unit import Unit
from ouroboros.core.languages import Target
from ouroboros.core.text import Length
from ouroboros.db.program import LIBRARY, ProgramDB
from ouroboros.passes.pcode.shared import Global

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


WHO = "shared by main, work"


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
        program.add_segment(".bss", 0x3000, 0x200, 0, 0, writable=True)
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


def add_object(program: ProgramDB, name: str, address: int, held: bytes) -> None:
    program.add_symbol(address, name, "object", len(held))
    program.write(address, held)


def accepted(text: str, language: str, folder: Path) -> bool:
    """Whether a compiler takes the file, without a warning; so where there is none."""
    compiler, version = {"c": ("gcc", "gnu17"), "c++": ("g++", "c++20")}[language]
    if shutil.which(compiler) is None:
        return True
    file = folder / f"f.{language}"
    file.write_text(text)
    command = [compiler, f"-std={version}", "-x", language, "-fsyntax-only", "-Wall", "-Werror"]
    return subprocess.run([*command, file], check=False).returncode == 0


def test_a_table_that_says_one_long_name_again_and_again_has_an_end(
    program: ProgramDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    program.add_function(0x1000, "f" * 4000)
    add_object(program, "calls", 0x3000, struct.pack("<Q", 0x1000) * 32)
    text = "uint64_t one(void)\n{\n    return ((uint64_t *)calls)[1];\n}\n"
    assert written(program, text).count("f" * 4000) >= 32
    monkeypatch.setattr(Length, "SPARE", 0)
    with pytest.raises(ValueError, match="longer than 32,768 letters"):
        written(program, text)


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
    # The checked form of a function is one its header does not declare.
    declared = "extern int __printf_chk(int flag, const char *format, ...);\n"
    text = written(program, *own, calls)
    first = "#include <stdbool.h>\n#include <stdint.h>\n#include <stdio.h>\n"
    assert text == "\n".join([first, declared, *own, calls])


# Calls of functions whose declarations name a structure, a number of the header's and `size_t`.
CHECKED = [
    '__fprintf_chk((FILE *)param_1, 1, "a")', "__poll_chk(0, 0, 1, 8)", "__fdelt_chk(1)",
    '__snprintf_chk((char *)param_1, 4, 1, 8, "a")',
]  # fmt: skip


@pytest.mark.parametrize("call", CHECKED)
def test_the_declaration_of_a_checked_function_has_its_types(
    call: str, program: ProgramDB, tmp_path: Path
) -> None:
    text = written(program, f"void f(void *param_1)\n{{\n    {call};\n}}\n")
    assert accepted(text, "c", tmp_path)


OWN_NAMES = """\
uint64_t f(void)
{
    puts("time");
    clock();
    return index + strlen("index") + regcomp(time(2)) + f();
}
"""
# Functions of a library, each with some that its header shows of other headers.
SHOWN = [
    ("inet_addr", "htons", "bind"), ("getifaddrs", "connect"), ("mq_open", "creat"),
    ("if_nameindex", "listen"), ("gai_strerror", "ntohs", "accept"), ("malloc", "select"),
    ("pthread_join", "sched_yield", "clock"), ("kill", "close"), ("memcpy", "index"),
    ("posix_spawn_file_actions_init", "sched_yield"), ("flock", "creat"), ("mount", "open"),
    ("timerfd_create", "time"), ("wait", "raise", "access"),
]  # fmt: skip


@pytest.mark.parametrize("language", ["c", "c++"])
def test_a_name_that_a_header_takes_is_given_up(
    language: str, program: ProgramDB, tmp_path: Path
) -> None:
    add_object(program, "index", 0x3000, struct.pack("<Q", 5))
    own = [
        f"uint64_t {name}(uint64_t param_1)\n{{\n    return param_1;\n}}\n"
        for name in ("time", "regcomp")
    ]
    text = written(program, OWN_NAMES, *own, language=language)
    assert "#include <time.h>\n" in text and "\nuint64_t own_index = 5;\n" in text
    # The header that says what `regcomp` is is not one of these.
    for kept in (
        'puts("time");',
        'return own_index + strlen("index") + regcomp(own_time(2)) + f();',
    ):
        assert f"    {kept}\n" in text
    assert text.count("own_time(uint64_t param_1)") == text.count("regcomp(uint64_t param_1)") == 2
    assert accepted(text, language, tmp_path)


# Where the program has its copies of a library's variables, with how many bytes each is.
VARIABLES = {
    "stdin": (0x3000, 8), "optind": (0x3010, 4), "__environ": (0x3018, 8), "environ": (0x3018, 8),
    "in6addr_any": (0x3020, 16), "tzname": (0x3030, 16), "own": (0x3040, 8), "far": (0x3050, 3),
    "stdout": (0x3058, 8),
}  # fmt: skip
READING = """\
uint64_t f(void)
{
    optind = 0;
    __environ = (uint64_t)far;
    puts(*(char **)tzname);
    memcpy((void *)optarg, in6addr_any, 16);
    return getc((FILE *)stdin) + optind + own + *(uint64_t *)out;
}
"""
BORROWING = """\
#define _GNU_SOURCE
#include <netinet/in.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

extern uint8_t far[3];
extern uint64_t own;

uint64_t out = (uint64_t)&stdout;
uint64_t own_optarg;

uint64_t f(void)
{
    optind = 0;
    (*(uint64_t *)&environ) = (uint64_t)far;
    puts(*(char **)tzname);
    memcpy((void *)own_optarg, &in6addr_any, 16);
    return getc(stdin) + (uint32_t)optind + own + *(uint64_t *)out;
}
"""


@pytest.mark.parametrize("language", ["c", "c++"])
def test_a_variable_of_a_library_is_the_one_its_header_declares(
    language: str, program: ProgramDB, tmp_path: Path
) -> None:
    for name, (address, size) in VARIABLES.items():
        program.add_symbol(address, name, "object", size, LIBRARY)
    add_object(program, "out", 0x3060, struct.pack("<Q", 0x3058))
    # The program's own, though a header has a variable of that name.
    add_object(program, "optarg", 0x3068, bytes(8))
    text = written(program, READING, language=language)
    if language == "c":
        assert text == BORROWING
    assert accepted(text, language, tmp_path)


def test_an_array_larger_than_memory_is_written_by_what_it_starts_with(
    program: ProgramDB,
) -> None:
    size = 1 << 44
    program.add_segment(".big", 1 << 45, size, 0, 0, writable=True)
    program.add_segment(".none", 1 << 46, size, 0, 0, writable=True)
    add_object(program, "big", 1 << 45, struct.pack("<2Q", 7, (1 << 45) + 24))
    program.add_symbol(1 << 45, "big", "object", size)
    program.add_symbol(1 << 46, "none", "object", size)
    text = written(program, "uint64_t f(void)\n{\n    return *big + *none;\n}\n")
    assert f"uint64_t big[{size // 8}] = {{7, (uint64_t)big + 24}};\n" in text
    assert f" none[{size}];\n" in text


SYMBOLS = """\
uint64_t f(void)
{
    __isoc99_scanf("%lu", &total);
    return __isoc23_strtol((char *)numbers, 0, 10) + scanf(hook) + __isoc99_fscanf(1);
}
"""


@pytest.mark.parametrize("language", ["c", "c++"])
def test_a_library_function_has_the_name_its_header_gives_it(
    language: str, program: ProgramDB, tmp_path: Path
) -> None:
    add_object(program, "hook", 0x3000, bytes(8))
    program.add_import(0x3000, "__isoc23_sscanf", "libc.so.6")
    own = [
        f"uint64_t {name}(uint64_t param_1)\n{{\n    return param_1;\n}}\n"
        for name in ("scanf", "__isoc99_fscanf")
    ]
    text = written(program, SYMBOLS, *own, language=language)
    assert "\nuint64_t hook = (uint64_t)sscanf;\n" in text
    assert '    scanf("%lu", &total);\n' in text
    # What the program has of its own is not the library's, by whatever name it goes.
    own_calls = "own_scanf(hook) + own___isoc99_fscanf(1)"
    assert f"    return strtol(numbers, 0, 10) + {own_calls};\n" in text
    assert accepted(text, language, tmp_path)


def test_a_function_that_is_only_pointed_at_is_declared(program: ProgramDB, tmp_path: Path) -> None:
    program.add_function(0x5000, "of_another_file")
    user = "uint64_t f(void)\n{\n    return (uint64_t)of_another_file + (uint64_t)param_1;\n}\n"
    text = written(program, user.replace("(void)", "(uint64_t param_1)"))
    assert "\nextern uint64_t of_another_file(void);\n" in text
    assert "extern uint64_t param_1" not in text
    assert accepted(text, "c", tmp_path)


def test_a_header_shows_what_other_headers_say(program: ProgramDB, tmp_path: Path) -> None:
    for called, *names in SHOWN:
        own = [f"uint64_t {name}(void)\n{{\n    return 1;\n}}\n" for name in names]
        user = f"uint64_t f(void)\n{{\n    return (uint64_t){called};\n}}\n"
        text = written(program, user, *own)
        assert all(f"\nuint64_t own_{name}(void)\n" in text for name in names), called
        assert accepted(text, "c", tmp_path), called


# First lines `main` may have of its own, and the lines that then call it.
STARTS = {
    "int main(int argc, char **argv)": None,
    "int main(int param_1)": None,
    "int main(void)": None,
    "uint32_t main(void)": ("int main(void)", "return own_main();"),
    "int main(int a, uint64_t b)": (
        "int main(int argc, char **argv)", "return own_main((int)argc, (uint64_t)argv);"
    ),
    "void main(double x, uint64_t a, uint8_t *b, char **c, int d)": (
        "int main(int argc, char **argv, char **envp)",
        "own_main(0, (uint64_t)argc, (uint8_t *)argv, (char **)envp, 0);\n    return 0;",
    ),
}  # fmt: skip


@pytest.mark.parametrize("language", ["c", "c++"])
@pytest.mark.parametrize("first", STARTS)
def test_main_is_called_by_one_the_language_allows(
    first: str, language: str, program: ProgramDB, tmp_path: Path
) -> None:
    returned = "" if first.startswith("void") else "    return 1;\n"
    # A function of the program's own may come before the call or after it.
    user = "void f(void)\n{\n    g((uint64_t)main);\n}\n"
    text = written(
        program,
        user,
        f"{first}\n{{\n    f();\n{returned}}}\n",
        user.replace("f(", "h("),
        language=language,
    )
    if STARTS[first] is None:
        assert text.endswith(
            f"\n{first}\n{{\n    f();\n    return 1;\n}}\n\n{user.replace('f(', 'h(')}"
        )
        return
    heading, call = STARTS[first]
    own = first.replace("main", "own_main")
    assert f"{own}\n{{\n    f();\n{returned}}}\n\n{heading}\n{{\n    {call}\n}}\n" in text
    assert f"\n{own};\n" in text and text.count("g((uint64_t)own_main);") == 2
    assert accepted(text, language, tmp_path)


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


def test_what_was_taken_out_of_a_function_stands_before_it(
    program: ProgramDB, tmp_path: Path
) -> None:
    """It may call the function it was taken out of, which is declared then."""
    texts = [
        PAIR + "static uint32_t f_part_1(struct pair *a)\n{\n    return a->low ? f(a) : 1;\n}\n\n"
        "uint32_t f(struct pair *a)\n{\n    return f_part_1(a) + g(2);\n}\n",
        "static uint32_t g_part_1(uint32_t a)\n{\n    return a;\n}\n\n"
        "uint32_t g(uint32_t a)\n{\n    return g_part_1(a);\n}\n",
        "static void main_part_1(void)\n{\n}\n\nint main(void)\n{\n    main_part_1();\n}\n",
        "static void h_part_1(void)\n{\n}\n\nvoid h(void)\n{\n    h_part_1();\n}\n",
    ]
    text = written(program, *texts)
    declared = "uint32_t f(struct pair *a);\nuint32_t g(uint32_t a);\n"
    parts = [texts[0].removeprefix(PAIR), *texts[1:]]
    assert text.endswith("\n".join([PAIR.rstrip("\n") + "\n", declared, *parts]))
    assert accepted(text, "c", tmp_path)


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
uint32_t f(int *param_1)
{
    return std::popcount(1u) + std::max(1u, 2u) + (uint32_t)pipe2(param_1, 0);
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


LINKS = """\
uint64_t f(void)
{
    return ((uint64_t *)links)[2] + (uint64_t)*(double *)mixed + odd[0] + hook;
}
"""
PART = "uint64_t g_part_0(void)\n{\n    return 1;\n}\n"
LINKED = """\
uint64_t f(void);
uint64_t g_part_0(void);

extern volatile uint64_t later[2];
extern uint8_t label[5];
extern uint8_t DAT_00004020[16];
uint8_t numbers[12] = {1, 0, 0, 0, 2, 0, 0, 0, 3};
uint64_t total = 7;
uint8_t tiny_0 = 65;
uint64_t links[13] = {
    (uint64_t)numbers + 4, (uint64_t)&total, (uint64_t)&tiny_0, 5, (uint64_t)f,
    (uint64_t)g_part_0, (uint64_t)strcmp, (uint64_t)f, (uint64_t)"some text", (uint64_t)label,
    (uint64_t)DAT_00004020, (uint64_t)links, (uint64_t)later + 8
};
volatile uint64_t later[2] = {(uint64_t)links, 9}; /* shared by main; written without a lock */
uint64_t mixed[2] = {0x3ff8000000000000, (uint64_t)&total};
uint64_t hook = (uint64_t)puts;
uint8_t odd[16] = {64, 33, 0, 0, 0, 0, 0, 0, 64, 33};
uint8_t label[5] = "abcd";
uint8_t DAT_00004020[16] = {65, 0, 0, 0, 5};
"""


@pytest.fixture
def linked(program: ProgramDB, monkeypatch: pytest.MonkeyPatch) -> ProgramDB:
    """The program with objects that hold the addresses of others."""
    functions = {"f": 0x1000, "g.part.0": 0x1010, "strcmp": 0x1020, "jump_to_f": 0x1030}
    for name, entry in functions.items():
        program.add_function(entry, name)
    jump = (functions["jump_to_f"], functions["f"], functions["f"])
    stored = "INSERT INTO trampolines (entry, kind, target, final) VALUES (?, 'jump', ?, ?)"
    program.execute(stored, jump)
    program.add_segment(".rodata", 0x4000, 0x30, 0, 0)
    program.write(0x4000, b"some text\0")
    add_object(program, "label", 0x4010, b"abcd\0")
    # A table without a name, the start of which reads as a text.
    program.add_xref(0x1000, 0x4020, "read")
    program.write(0x4020, struct.pack("<2I", 65, 5))
    at = {symbol.name: symbol.address for symbol in program.symbols()}
    links, later = 0x3080, 0x30F0
    held = [at["numbers"] + 4, at["total"], at["tiny.0"], 5, *functions.values()]
    held += [0x4000, at["label"], 0x4020, links, later + 8]
    add_object(program, "links", links, struct.pack("<13Q", *held))
    add_object(program, "later", later, struct.pack("<2Q", links, 9))
    add_object(program, "mixed", 0x3100, struct.pack("<dQ", 1.5, at["total"]))
    add_object(program, "hook", 0x3110, bytes(8))
    program.add_import(0x3110, "puts", "libc.so.6")
    add_object(program, "odd", 0x3119, struct.pack("<2Q", at["total"], at["total"]))
    shared = [Global(later, "later", 8, "", ["main"], [])]
    monkeypatch.setattr("ouroboros.codegen.unit.shared_globals", lambda _: shared)
    return program


@pytest.mark.parametrize("language", ["c", "c++"])
def test_an_address_in_an_object_is_that_of_what_is_there(
    language: str, linked: ProgramDB, tmp_path: Path
) -> None:
    text = written(linked, LINKS, PART, language=language)
    headers = [f"#include <{name}.h>\n" for name in ("stdbool", "stdint", "stdio", "string")]
    assert text == "\n".join(
        ["".join(headers), LINKED, LINKS.replace("((uint64_t *)links)", "links"), PART]
    )
    assert accepted(text, language, tmp_path)


@pytest.mark.parametrize(
    ("target", "wanted"),
    [
        # Where a stack that grows down starts: at the end of memory, or before a gap.
        (0x3200, "stack + 80"),
        (0x2060, "ratios + 32"),
        # Another object begins right after the array.
        (0x31B0, "stack"),
        # One number is no array.
        (0x2148, "DAT_00002148"),
        # Code reads what is there, so it is something of its own.
        (0x20B0, "DAT_000020b0"),
        # Code makes the addresses of two things without a name, one right after the other.
        (0x3080, "DAT_00003080"),
        # What is only read holds constants without a name.
        (0x4020, "DAT_00004020"),
    ],
)
def test_the_end_of_an_array_is_counted_from_its_start(
    program: ProgramDB, target: int, wanted: str
) -> None:
    add_object(program, "queue", 0x3190, bytes(0x20))
    add_object(program, "stack", 0x31B0, bytes(80))
    add_object(program, "top", 0x3000, struct.pack("<Q", target))
    program.add_symbol(0x2090, "row", "object", 0x20)
    program.add_segment(".rodata", 0x4000, 0x30, 0, 0)
    add_object(program, "keys", 0x4000, bytes(range(1, 33)))
    program.write(0x4020, struct.pack("<2I", 1, 2))
    # `mov eax, [0x20b0]`, and `mov eax, 0x3040` and the same with 0x3080.
    code = {0x20B0: "8b0425b0200000", 0x3040: "b840300000", 0x3080: "b880300000"}
    for at, (place, held) in enumerate(code.items()):
        program.write(0x1000 + 16 * at, bytes.fromhex(held))
        program.add_xref(0x1000 + 16 * at, place, "data")
    text = written(program, "uint64_t f(void)\n{\n    return top;\n}\n")
    assert f"uint64_t top = (uint64_t){wanted};" in text
    # What is counted from an array needs no variable of its own.
    assert ("DAT_" in text) == wanted.startswith("DAT_")


def test_a_program_that_can_be_put_anywhere_lists_its_addresses(linked: ProgramDB) -> None:
    linked.set_meta("base", 0x1000)
    assert LINKED in written(linked, LINKS, PART)
    linked.set_meta("format", "elf")
    # What loading changed is known by where each change, here of 16 bytes, begins.
    words = " ".join(written(linked, LINKS, PART).split())
    assert "links[13] = { (uint64_t)numbers + 4, 0x2140, (uint64_t)&tiny_0, 5," in words
    linked.set_meta("base", 0)
    assert LINKED in written(linked, LINKS, PART)


def test_addresses_are_as_wide_as_the_processors(linked: ProgramDB) -> None:
    linked.set_meta("language", "x86:LE:32:default")
    linked.set_meta("pointer_size", 4)
    add_object(linked, "both", 0x3020, struct.pack("<2I", 0x2000, 0x2000))
    add_object(linked, "three", 0x3030, struct.pack("<3I", 0x2000, 0x2004, 3))
    text = written(linked, "uint64_t g(void)\n{\n    return both + three[0];\n}\n")
    assert "uint32_t three[3] = {(uint32_t)numbers, (uint32_t)numbers + 4, 3};\n" in text
    # One number cannot be two addresses.
    assert "uint64_t both = 0x200000002000;\n" in text


@pytest.mark.parametrize(
    ("language", "held", "last"),
    [
        ("x86:LE:64:default", struct.pack("<QI", 0x2000, 0x2000), "0x2000"),
        ("AARCH64:BE:64:v8A", struct.pack(">QI", 0x2000, 3), "0x300000000"),
    ],
)
def test_what_follows_the_last_address_keeps_its_place(
    language: str, held: bytes, last: str, linked: ProgramDB
) -> None:
    linked.set_meta("language", language)
    add_object(linked, "half", 0x3020, held)
    text = written(linked, "uint64_t g(void)\n{\n    return half[0];\n}\n")
    assert f"uint64_t half[2] = {{(uint64_t)numbers, {last}}};\n" in text


TYPED = """\
double f(uint64_t param_1)
{
    strcpy(*(char **)&name, *(char **)&title);
    pthread_create((pthread_t *)&worker, 0, (void *(*)(void *))param_1, 0);
    pthread_create((pthread_t *)&other, 0, (void *(*)(void *))param_1, 0);
    atomic_fetch_add((_Atomic uint64_t *)&total, 1);
    pthread_mutex_lock((pthread_mutex_t *)gate);
    pthread_mutex_lock((pthread_mutex_t *)strict);
    return *(double *)&ratio + *(double *)&endless;
}
"""
TYPES = f"""\
uint8_t numbers[12] = {{1, 0, 0, 0, 2, 0, 0, 0, 3}};
_Atomic uint64_t total = 7;
char *volatile name; /* {WHO}; written without a lock */
uint64_t title = (uint64_t)numbers;
pthread_t worker;
uint64_t other = 5;
double ratio = 1.5;
uint64_t endless = 0x7ff0000000000000;
pthread_mutex_t gate;
uint8_t strict[40] = {{0, 0, 0, 0, 2}};

double f(uint64_t param_1)
{{
    strcpy(name, *(char **)&title);
    pthread_create(&worker, 0, (void *(*)(void *))param_1, 0);
    pthread_create((pthread_t *)&other, 0, (void *(*)(void *))param_1, 0);
    atomic_fetch_add(&total, 1);
    pthread_mutex_lock(&gate);
    pthread_mutex_lock((pthread_mutex_t *)strict);
    return ratio + *(double *)&endless;
}}
"""


def test_a_number_has_a_type_its_first_value_can_be_written_in(
    program: ProgramDB, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = {"name": 0, "title": 0x2000, "worker": 0, "other": 5}
    data = {name: struct.pack("<Q", value) for name, value in held.items()}
    data |= {"ratio": struct.pack("<d", 1.5), "endless": struct.pack("<d", math.inf)}
    for at, (name, value) in enumerate(data.items()):
        add_object(program, name, 0x3000 + 8 * at, value)
    add_object(program, "gate", 0x3080, bytes(40))
    add_object(program, "strict", 0x30C0, struct.pack("<2I", 0, 2).ljust(40, b"\0"))
    shared = [Global(0x3000, "name", 8, "", ["main", "work"], [])]
    monkeypatch.setattr("ouroboros.codegen.unit.shared_globals", lambda _: shared)
    text = written(program, TYPED)
    assert text.endswith(f"\n\n{TYPES}")
    assert accepted(text, "c", tmp_path)


def test_a_long_double_starts_as_a_number(program: ProgramDB, tmp_path: Path) -> None:
    held = {"tenth": "cdccccccccccccccfb3f", "endless": "0000000000000080ff7f"}
    for at, (name, value) in enumerate(held.items()):
        add_object(program, name, 0x3000 + 32 * at, bytes.fromhex(value).ljust(16, b"\0"))
    add_object(program, "pair", 0x3080, bytes.fromhex(held["tenth"]).ljust(32, b"\0"))
    body = " + ".join(f"*(long double *)&{name}" for name in (*held, "pair"))
    text = written(program, f"long double f(void)\n{{\n    return {body};\n}}\n")
    assert "long double tenth[1] = {0.1L};" in text
    assert "long double pair[2] = {0.1L};" in text
    # C has no word for an infinity.
    assert "uint8_t endless[16] = {0, 0, 0, 0, 0, 0, 0, 128, 255, 127};" in text
    assert accepted(text, "c", tmp_path)


SHARED = """\
uint64_t f(void)
{
    own_1 = greeting[0] + ((uint64_t *)steps)[1] + tiny_0;
    return total + ((uint32_t *)numbers)[1];
}
"""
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


OWN = """\
uint64_t f(void)
{
    *(uint128_t *)&both = step + tail;
    seen_1 = last + ((uint64_t (*)(void))how)();
    return (uint64_t)*(double *)&share + *(uint8_t *)at;
}
"""
COPIES = """\
_Thread_local uint64_t seen_1;
_Thread_local uint64_t last;
uint8_t numbers[12] = {1, 0, 0, 0, 2, 0, 0, 0, 3};
_Thread_local uint64_t at = (uint64_t)numbers + 4;
_Thread_local double share = 1.5;
_Thread_local uint64_t how = (uint64_t)f;
_Thread_local uint32_t step = 0xfffffffe;
_Thread_local uint32_t tail = 9;
_Thread_local uint128_t both = ((uint128_t)2 << 64 | 1);
"""


@pytest.mark.parametrize("language", ["c", "c++"])
def test_each_threads_own_copy_starts_with_what_the_program_keeps_for_it(
    language: str, linked: ProgramDB, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = struct.pack("<Qd", 0x2004, 1.5) + struct.pack("<QiI2Q", 0x1000, -2, 9, 1, 2)
    linked.set_meta("tls_start", 0x3140)
    linked.set_meta("tls_held", len(kept))
    # What is there after them has nothing to do with the threads.
    linked.write(0x3140, kept + b"\xcc" * 24)
    sizes = {"at": 8, "share": 8, "how": 8, "step": 4, "tail": 4, "both": 16}
    sizes |= {"seen.1": 8, "last": 8, "unseen": 8}
    shared = [
        Global(at, name, size, "thread local", [], [])
        for at, (name, size) in zip(accumulate([0, *sizes.values()]), sizes.items(), strict=False)
    ]
    monkeypatch.setattr("ouroboros.codegen.unit.shared_globals", lambda _: shared)
    text = written(linked, OWN, language=language)
    copies = COPIES if language == "c" else COPIES.replace("_Thread_local", "thread_local")
    assert (
        f"\n\nuint64_t f(void);\n\n{copies}\nuint64_t f(void)\n{{\n    both = step + tail;" in text
    )
    assert accepted(text, language, tmp_path)
