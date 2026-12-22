"""The types arrays are given, by what the program's text does with them."""

from __future__ import annotations

import pytest

from ouroboros.codegen.elements import borrowed, rewritten, settle, settled, uses
from ouroboros.codegen.names import tokens

# The types arrays are given: what a function's text says, how many bytes the array has, the
# text that is made of it, and the type and number of the elements.
SETTLED = {
    "the type of every use": (
        "((uint32_t *)a)[2] = *(uint32_t *)a;", 12, "a[2] = a[0];", ("uint32_t", 3)
    ),
    "the type of most uses": (
        "*(uint32_t *)a = ((uint32_t *)a)[1]; *(uint64_t *)a = 0;", 16,
        "a[0] = a[1]; *(uint64_t *)a = 0;", ("uint32_t", 4),
    ),
    "a type that does not fill it": (
        "x = *(uint32_t *)a;", 6, "x = *(uint32_t *)a;", ("uint8_t", 6)
    ),
    "a use says more than pointers handed on": (
        "strlen((char *)a); puts((char *)a); x = ((uint8_t *)a)[1];", 4,
        "strlen((char *)a); puts((char *)a); x = a[1];", ("uint8_t", 4),
    ),
    "a pointer handed on": ("strlen((char *)a);", 4, "strlen(a);", ("char", 4)),
    "a type of two words": ("f((unsigned int *)a);", 8, "f(a);", ("unsigned int", 2)),
    "a type whose size is not known": (
        "poll((struct pollfd *)a, 2);", 16, "poll((struct pollfd *)a, 2);", ("uint8_t", 16)
    ),
    "a lock": (
        "pthread_mutex_lock((pthread_mutex_t *)a); f((pthread_mutex_t *)a);", 40,
        "pthread_mutex_lock(&a); f(&a);", ("pthread_mutex_t", 0),
    ),
    "a lock and what follows it": (
        "sem_wait((sem_t *)a); x = (uint64_t)a + 32;", 64,
        "sem_wait((sem_t *)a); x = (uint64_t)a + 32;", ("uint8_t", 64),
    ),
    "a lock with a word in it that is read": (
        "sem_wait((sem_t *)a); x = *(uint32_t *)a;", 32,
        "sem_wait((sem_t *)a); x = a[0];", ("uint32_t", 8),
    ),
    "a pointer to pointers": ("x = *(char **)a;", 8, "x = *(char **)a;", ("uint8_t", 8)),
    "what the array's name is cast to": (
        "x = (uint64_t)a + *(uint16_t *)((uint64_t)a + y);", 4,
        "x = (uint64_t)a + *(uint16_t *)((uint64_t)a + y);", ("uint8_t", 4),
    ),
    "another name, a text and a comment": (
        '*(uint16_t *)a = *(uint16_t *)b; f("*(uint16_t *)a"); /* *(uint16_t *)a */', 2,
        'a[0] = *(uint16_t *)b; f("*(uint16_t *)a"); /* *(uint16_t *)a */', ("uint16_t", 1),
    ),
}  # fmt: skip


@pytest.mark.parametrize("case", SETTLED.values(), ids=SETTLED)
def test_an_array_has_the_type_its_uses_name(case: tuple[str, int, str, tuple[str, int]]) -> None:
    text, size, wanted, kind = case
    assert settled(text, {"a": size}) == (wanted, {"a": kind})


# The types global numbers of 8 bytes are given, and the text that is made of each.
NUMBERS = {
    "x = *(double *)&n; *(double *)&n = 0; f((double *)&n);": (
        "x = n; n = 0; f(&n);", "double"
    ),
    "strcpy(*(char **)&n, x);": ("strcpy(n, x);", "char *"),
    "f((pthread_t *)&n);": ("f(&n);", "pthread_t"),
    # What the number itself is cast to says where it points.
    "x = *(double *)n; *(double *)&n = 0;": ("x = *(double *)n; *(double *)&n = 0;", "uint64_t"),
    "x = *(uint64_t *)n; f((uint64_t *)&n);": ("x = *(uint64_t *)n; f(&n);", "uint64_t"),
    # What is past the number is no part of it.
    "x = ((uint64_t *)&n)[1] + *(uint64_t *)&n;": ("x = ((uint64_t *)&n)[1] + n;", "uint64_t"),
    "x = n; *(double *)&n = 0;": ("x = n; *(double *)&n = 0;", "uint64_t"),
    "x = *(uint32_t *)&n;": ("x = *(uint32_t *)&n;", "uint64_t"),
    "memset((void *)&n, 0, 8);": ("memset((void *)&n, 0, 8);", "uint64_t"),
    "f();": ("f();", "uint64_t"),
}  # fmt: skip


@pytest.mark.parametrize("text", NUMBERS)
def test_a_number_has_the_type_all_its_uses_name(text: str) -> None:
    pieces = tokens(text)
    kinds = settle([pieces], {"n": 8}, {"n"})
    assert (rewritten(pieces, kinds), kinds["n"][0]) == NUMBERS[text]


# What is made of texts that use a library's variables `in`, a `FILE *`, `env`, a `char **`,
# and `at`, an `int`.
BORROWED = {
    "f((FILE *)in); g((char *)in);": "f(in); g((char *)in);",
    "for ((char **)env; at < 3; at++)": "for (env; (uint32_t)at < 3; at++)",
    "x = in; y = (uint32_t)in;": "x = (uint64_t)in; y = (uint32_t)in;",
    # A cast to a wider number, or to no whole one, would see the sign.
    "x = (int32_t)at; y = (uint64_t)at;": "x = (int32_t)at; y = (uint64_t)(uint32_t)at;",
    "x = (double)at;": "x = (double)(uint32_t)at;",
    "x = at == 1; y = at >= 2; z = at != 3;": (
        "x = (uint32_t)at == 1; y = (uint32_t)at >= 2; z = (uint32_t)at != 3;"
    ),
    "at = 0; at += at; ++at; at <<= 2;": "at = 0; at += (uint32_t)at; ++at; at <<= 2;",
    "at /= 2; at %= 3; at >>= 4;": (
        "(*(uint32_t *)&at) /= 2; (*(uint32_t *)&at) %= 3; (*(uint32_t *)&at) >>= 4;"
    ),
    "in = 0; in += 8; in++; --in;": (
        "(*(uint64_t *)&in) = 0; (*(uint64_t *)&in) += 8; (*(uint64_t *)&in)++;"
        " --(*(uint64_t *)&in);"
    ),
    "f(&in, (uint8_t *)&at);": "f(&in, (uint8_t *)&at);",
}


@pytest.mark.parametrize("text", BORROWED)
def test_a_variable_of_a_library_has_the_type_its_header_gives_it(text: str) -> None:
    kinds = {"in": ("FILE *", 8), "env": ("char **", 8), "at": ("int", 4)}
    assert borrowed(tokens(text), kinds) == BORROWED[text]


def test_a_cast_to_a_number_says_nothing_of_what_an_array_holds() -> None:
    (use,) = uses(tokens("x = (uint64_t)a;"), {"a"})
    assert (use.kind, use.form) == ("", "plain")


def test_each_array_has_a_type_of_its_own() -> None:
    text = "*(uint32_t *)a = 0; *(double *)b = 0.5; *(uint32_t *)b = 1; *(double *)b = 2.5;"
    kinds = {"a": ("uint32_t", 1), "b": ("double", 2)}
    wanted = "a[0] = 0; b[0] = 0.5; *(uint32_t *)b = 1; b[0] = 2.5;"
    assert settled(text, {"a": 4, "b": 16}) == (wanted, kinds)
