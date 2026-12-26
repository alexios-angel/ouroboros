"""Values followed through globals past calls of the C library, which knows of none."""

from collections.abc import Iterable
from pathlib import Path

import pytest
from tests.unit.test_c_source import needs_clang, written
from tests.unit.test_to_clike import finished

from ouroboros.abi.prototypes import asked, reaches

HEAD = """
typedef void handler(int); handler *signal(int, handler *);
int getchar(void); int puts(const char *); int printf(const char *, ...);
int g, h; int putchar(int c) { g++; return c; }
"""


def printed(folder: Path, bodies: Iterable[str], head: str = HEAD) -> dict[str, str]:
    """The high-level C of what functions with these bodies do, on one line each."""
    bodies = list(bodies)
    made = (f"void f{at}(int a, int b) {{ {body} }}\n" for at, body in enumerate(bodies))
    with written(folder, head + "".join(made)) as program:
        texts = [finished(program, f"f{at}")[1] for at in range(len(bodies))]
    inside = (text.partition("{\n")[2].rpartition("}")[0] for text in texts)
    return {body: " ".join(text.split()) for body, text in zip(bodies, inside, strict=True)}


FOLLOWED = {
    # What a load gives after a call, and a store that nothing reads before the next,
    "g = 0; int c = getchar(); g += c; h = getchar();": ("g = getchar(); h = getchar();"),
    'g = a * b; puts("x"); h = g * 3 + g;': ('g = param_1 * param_2; puts("x"); h = g * 3 + g;'),
    # which is one on every way,
    "g = a; if (b) { getchar(); g = 1; } else { getchar(); g = 2; }": (
        "uint32_t local_1 = param_2 != 0 ? 1 : 2; getchar(); g = local_1;"
    ),
    # also where what is stored later is more than that.
    "((char *)&g)[1] = a; getchar(); g = b;": ("getchar(); g = param_2;"),
    # A text may be the global,
    "g = a; puts((char *)&g); g = b;": ("g = param_1; puts((const char *)&g); g = param_2;"),
    # and `%n` writes, as an own function may that has a library's name.
    'g = a; printf("%d", b); h = g + 1;': ('g = param_1; printf("%d", param_2); h = param_1 + 1;'),
    'g = a; printf("%d%n", b, &g); h = g + 1;': (
        'g = param_1; printf("%d%n", param_2, &g); h = g + 1;'
    ),
    "g = a; printf((char *)&h, b); h = g + 1;": (
        "g = param_1; printf((const char *)&h, param_2); h = g + 1;"
    ),
    "g = a; putchar(b); h = g + 1;": ("g = param_1; putchar(param_2); h = g + 1;"),
    # A store stays that a load or the end of the function comes after on some way,
    "g = a; getchar(); if (b) g = 1;": ("g = param_1; getchar(); if (param_2 != 0) { g = 1; }"),
    "g = a; getchar(); h = g ^ b; g = 1;": ("getchar(); h = param_1 ^ param_2; g = 1;"),
    # or that another writes over in part.
    "g = a; getchar(); ((char *)&g)[1] = b;": (
        "g = param_1; getchar(); ((uint8_t *)&g)[1] = param_2;"
    ),
    # The variable has the next value by the time the last is asked for.
    "int v = a; do { g = v; v += getchar(); h = g; } while (v < b);": (
        "do { g = param_1; uint32_t local_1 = getchar(); h = g; param_1 += local_1; } "
        "while (param_1 < param_2);"
    ),
    # A global that goes on from what it held is a variable of its own, not one that is told.
    "int v = 1; g += a; getchar(); if (b) v = g; h = v;": (
        "g += param_1; getchar(); h = param_2 != 0 ? g : 1;"
    ),
    # What no call stands before is read as the program does.
    "g = a; h = g;": ("g = param_1; h = g;"),
    "g = a; g = b;": ("g = param_1; g = param_2;"),
}


@needs_clang
def test_a_global_is_followed_past_what_cannot_reach_it(tmp_path: Path) -> None:
    assert printed(tmp_path, FOLLOWED) == FOLLOWED


HANDLED = f"{HEAD}void caught(int n) {{ g = n; }}\nvoid set(void) {{ signal(2, caught); }}\n"


@needs_clang
@pytest.mark.parametrize(
    ("head", "wanted"),
    [
        (HEAD, "getchar(); g = param_1 + param_2;"),
        (HANDLED, "g = param_1; getchar(); g += param_2;"),
    ],
    ids=["settled", "handled"],
)
def test_a_signal_handler_may_change_a_global_in_any_call(
    tmp_path: Path, head: str, wanted: str
) -> None:
    body = "g = a; getchar(); g = g + b;"
    assert printed(tmp_path, [body], head)[body] == wanted


@pytest.mark.parametrize(
    ("names", "reached"),
    [
        ("getchar putc putchar isalpha sqrt malloc", (False, False)),
        ("puts strlen atoi write fprintf", (True, False)),
        ("scanf vprintf gets strcpy fread qsort exit time getenv nobody", (True, True)),
    ],
    ids=["nothing", "read", "write"],
)
def test_what_a_library_function_may_do_is_what_it_is_told_of(
    names: str, reached: tuple[bool, bool]
) -> None:
    assert {name: reaches(name) for name in names.split()} == dict.fromkeys(names.split(), reached)


def test_what_a_format_asks_for() -> None:
    assert asked("%d%% %-*.*lf%5n%") == "d**fn?"
