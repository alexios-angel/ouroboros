"""The types arrays are given, by what the program's text does with them."""

from __future__ import annotations

import pytest

from ouroboros.codegen.elements import settled, uses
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


def test_a_cast_to_a_number_says_nothing_of_what_an_array_holds() -> None:
    (use,) = uses(tokens("x = (uint64_t)a;"), {"a"})
    assert (use.kind, use.form) == ("", "plain")


def test_each_array_has_a_type_of_its_own() -> None:
    text = "*(uint32_t *)a = 0; *(double *)b = 0.5; *(uint32_t *)b = 1; *(double *)b = 2.5;"
    kinds = {"a": ("uint32_t", 1), "b": ("double", 2)}
    wanted = "a[0] = 0; b[0] = 0.5; *(uint32_t *)b = 1; b[0] = 2.5;"
    assert settled(text, {"a": 4, "b": 16}) == (wanted, kinds)
