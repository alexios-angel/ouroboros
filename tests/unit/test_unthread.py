"""What a compiler does where it knows what number a variable is, undone: what each way hands
on then, and that the functions give what they gave before."""

from collections.abc import Callable, Mapping
from pathlib import Path
from string import ascii_lowercase

import pytest
from tests.unit.test_c_lower import lowered
from tests.unit.test_c_source import needs_clang, written
from tests.unit.test_straighten import changed, form
from xdsl.ir import Region, SSAValue

from ouroboros.dialects.pcode import constant, opcode_of
from ouroboros.passes.cfg_to_scf import Edge, successor_edges
from ouroboros.passes.straighten import straighten
from ouroboros.passes.unthread import join_work, recall, unthread
from ouroboros.sleigh.types import OPCODES


def told(region: Region) -> str:
    """The form of a function, with what each block is handed: numbers, and a letter for each
    value that is none."""
    names: dict[SSAValue, str] = {}

    def name(value: SSAValue) -> str:
        number = constant(value)
        if number is not None:
            return str(number)
        return names.setdefault(value, ascii_lowercase[len(names)])

    def handed(edge: Edge) -> str:
        return f"({' '.join(map(name, edge.operands))})" if edge.operands else ""

    said = []
    for block, ways in zip(region.blocks, form(region).split(" | "), strict=True):
        words, edges = ways.split(), successor_edges(block)
        ends = [""] * (len(words) - len(edges)) + [handed(edge) for edge in edges]
        said.append(" ".join(word + end for word, end in zip(words, ends, strict=True)))
    return " | ".join(said)


# What is told of each function after a rule, or None where that finds nothing to do.
type Told = Mapping[str, str | None]

RECALLED: Told = {
    # Past `n == 0` the number 0 is `n`, on either side of the test it holds on,
    "int n = b & 7; if (n == 0) { b += 3; n = 0; } return n * b;": (
        "INT_EQUAL 1 2(a b) | 2(a c) | return"
    ),
    "int n = b & 7; if (n != 5) b += 3; else n = 5; return n * b;": (
        "INT_NOTEQUAL 1 2(a b) | 2(a c) | return"
    ),
    # and after further tests,
    "int n = b & 7; if (n == 0) { if (a & 1) b = 9; b += a; n = 0; } return n * b;": (
        "INT_EQUAL 1 3(a b) | INT_NOTEQUAL 2(9) 2(b) | 3(a c) | return"
    ),
    "int n = b & 7; if (n == 0) { if (a & 1) { b += 3; n = 0; } else { b ^= a; n = 5; } }"
    " return n * b;": "INT_EQUAL 1 4(a b) | INT_NOTEQUAL 2 3 | 4(a c) | 4(5 d) | return",
    "int n = b & 7; while (a > 0) { if (n == 3) { n = 3; b++; } else n--; a -= 9; }"
    " return n * b;": (
        "1(a b c) | INT_SLESS 2 6 | INT_EQUAL 3 4 | 5(d e) | 5(f g) | 1(h i j) | return"
    ),
    # but not where another way leads to as well.
    "int n = b & 7; if (a > 5 || n == 0) { b += 3; n = 0; } return n * b;": None,
    # Another number is not `n`, nor is a number for another variable, or one that no test
    # has found it to be.
    "int n = b & 7; if (n == 0) { b += 3; n = 1; } return n * b;": None,
    "int n = b & 7, m = b & 3; if (n == 0) { b += 3; m = 0; } return m * b;": None,
    "int n = b & 7, m = b & 3; if (n == 0) { b += 3; n = 0; m = 0; } return n * m * b;": (
        "INT_EQUAL 1 2(a b c) | 2(0 b d) | return"
    ),
    "int n = b & 7; if (n > 3) { b += 3; n = 0; } return n * b;": None,
    # A number that is only returned stays one.
    "long n = b & 7; if (n == 0) n = 0; return n;": None,
    "static long s; long n = b & 7; if (n == 0) n = 0; s = n; return n;": (
        "INT_EQUAL 1(a) 1(a) | return"
    ),
    "long n = b & 7; if (n == 0) { b++; n = 0; } return a > 5 ? n : b;": (
        "INT_EQUAL 1 2(a b) | 2(a c) | INT_SLESS 4(d) 3 | 4(e) | return"
    ),
}

JOINED: Told = {
    # 11 is 10 + 1, so `m` is `n + 1` on both ways, and 33 is that times 3.
    "int n, m; if (a > 5) { n = b & 7; m = n + 1; } else { n = 10; m = 11; } return n * m;": (
        "INT_SLESS 1 2(10) | 2(a) | return"
    ),
    "int n, m, k; if (a > 5) { n = b & 7; m = n + 1; k = m * 3; }"
    " else { n = 10; m = 11; k = 33; } return n * m + k;": "INT_SLESS 1 2(10) | 2(a) | return",
    "int n, m; if (a > 5) { n = b & 7; m = n + 1; } else if (a > 1) { n = 10; m = 11; }"
    " else { n = 3; m = 4; } return n * m;": (
        "INT_SLESS 1 2 | 3(a) | INT_SLESS 3(10) 3(3) | return"
    ),
    "int n, m; if (a > 5) { n = b & 7; m = n; } else { n = 10; m = 10; } return n * m;": (
        "INT_SLESS 1 2(10) | 2(a) | return"
    ),
    "int n, m, k; if (a > 5) { n = b & 7; m = n + 1; k = 1; } else { n = 10; m = 11; k = 5; }"
    " return n * m * k;": "INT_SLESS 1 2(5 10) | 2(1 a) | return",
    # Every way has to hand on the number it comes to,
    "int n, m; if (a > 5) { n = b & 7; m = n; } else { n = 10; m = 11; } return n * m;": None,
    "int n, m; if (a > 5) { n = b & 7; m = n + 1; } else if (a > 1) { n = 10; m = 11; }"
    " else { n = 3; m = 5; } return n * m;": None,
    "int n, m; if (a > 5) { n = b & 7; m = n + 1; } else { n = a; m = 11; } return n * m;": None,
    "int n, m; if (a > 5) { n = b & 7; m = n + 1; } else { n = a; m = b; } return n * m;": None,
    # what is worked out may read nothing else, nor what memory holds,
    "int n, m; if (a > 5) { n = b & 7; m = n + a; } else { n = 10; m = 11; } return n * m;": None,
    "static const int t[] = {0, 3, 1, 4, 5, 6, 7, 8}; int n, m;"
    " if (a > 5) { n = b & 7; m = t[n]; } else { n = 1; m = 3; } return n * m;": None,
    # and a number that all of them hand on is not worked out.
    "int n; if (a > 5) { b ^= a; n = 3; } else n = 3; return n * b;": None,
}

UNDONE: Told = {
    "return a > 5 ? b : 3;": None,
    # It does both.
    "int n, m; if (a > 5) { n = b & 7; m = n + 1; } else { n = 10; m = 11; } return n * m;": (
        "INT_SLESS 1 2(10) | 2(a) | return"
    ),
    # What every way hands on alike is not handed on, which may take the sum of it as well.
    "int n = b & 7; if (n == 0) { b += 3; n = 0; } return n * b;": (
        "INT_EQUAL 1 2(a) | 2(b) | return"
    ),
    # A block before a loop that has come to do the same as one in it stays where it is, as
    # the loop would be entered in two places else.
    "int n = b & 7; if (n == 0) { b += 3; n = 0; }"
    " while (a > 0) { a -= 9; if (a & 1) { b += 3; continue; } n ^= 5; } return n * b;": (
        "INT_EQUAL 1 2(a b c) | 2(a d c) | INT_SLESS 3 6 | INT_NOTEQUAL 4 5 | 2(e f g)"
        " | 2(h i g) | return"
    ),
}


@needs_clang
@pytest.mark.parametrize(
    "rule, functions",
    [
        (recall, RECALLED),
        (join_work, JOINED),
        (unthread, UNDONE),
    ],
)
def test_what_a_compiler_did_is_undone(
    tmp_path: Path, rule: Callable[[Region], bool], functions: Told
) -> None:
    found: list[str | None] = []

    def change(region: Region) -> None:
        straighten(region)
        before = told(region)
        said = rule(region)
        after = told(region)
        assert said == (after != before)
        found.append(after if said else None)

    changed(tmp_path, functions, change)
    assert dict(zip(functions, found, strict=True)) == functions


@needs_clang
@pytest.mark.parametrize("order", ["n, m, k", "k, m, n"])
def test_a_sum_is_worked_out_once_in_any_order(tmp_path: Path, order: str) -> None:
    """`m` is `n + 1` and `k` is `m * 3`, whichever of them is handed on first."""
    body = (
        f"int {order}; if (a > 5) {{ n = b & 7; m = n + 1; k = m * 3; }}"
        " else { n = 10; m = 11; k = 33; } return n * m + k;"
    )
    with written(tmp_path, f"long f(int a, int b) {{ {body} }}") as program:
        region = lowered(program, "f")
    straighten(region)
    assert unthread(region)
    names = [OPCODES[opcode_of(op) or 0] for op in region.walk()]
    assert (names.count("INT_ADD"), names.count("INT_MULT")) == (2, 2)
