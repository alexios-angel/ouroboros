"""What a compiler does where it knows what number a variable is, undone: which tests are done
where, what each way hands on, and that the functions give what they gave before."""

from collections.abc import Callable, Mapping
from pathlib import Path
from string import ascii_lowercase

import pytest
from tests.unit.test_c_lower import lowered
from tests.unit.test_c_source import needs_clang, written
from tests.unit.test_straighten import changed, form
from xdsl.dialects import cf
from xdsl.ir import Region, SSAValue

from ouroboros.dialects.pcode import constant, opcode_of
from ouroboros.passes.graph.edges import Edge, predecessors, successor_edges
from ouroboros.passes.pcode.loop_tests import home
from ouroboros.passes.pcode.straighten import straighten
from ouroboros.passes.pcode.unthread import (
    join_work,
    move_test,
    recall,
    share_tests,
    spell_out,
    unthread,
)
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

SHARED: Told = {
    # A test that two ways end with is done where they meet,
    "if (a > 5) { b += 3; if (b & 1) goto x; } else { b -= 9; if (b & 1) goto x; } b *= 7;"
    " x: return b;": ("INT_SLESS 1 4 | 2(a) | INT_NOTEQUAL 5(b) 3(b) | 5(c) | 2(d) | return"),
    # also when it reads what each of them works out in its own way,
    "int y; if (a > 5) { y = b * 3; if (y & 1) goto x; b = y; }"
    " else { if (b & 1) goto x; b -= 9; } b *= 7; x: return b;": (
        "INT_SLESS 1 2 | 3(a) | 3(b) | INT_NOTEQUAL 5(c) 4(d) | 5(e) | return"
    ),
    # which leaves apart what they are worked out from,
    "int y; if (a > 5) { y = b * 3; if (y & 1) goto x; a--; }"
    " else { y = b * 3; if (a & 1) a ^= 9; if (y & 1) goto x; a++; } b *= a; x: return b;": (
        "INT_SLESS 1 2 | 5(a) | INT_NOTEQUAL 3 4(b) | 4(c) | 5(d) | INT_NOTEQUAL 7(e) 6(f)"
        " | 7(g) | return"
    ),
    # and when both go back to where a loop starts.
    "int n = b & 7; again: n--; if (a > 5) { b += 3; if (n > 3) goto again; }"
    " else { b -= 9; if (n > 3) goto again; } return n * b;": (
        "2(a b) | INT_SLESS 2(c d) 4(d) | INT_SLESS 3 5 | 1(e f) | return | 1(e g)"
    ),
    # There no turn before is known to have ended with the test.
    "int n = b & 7; again: n--; if (a > 5) { b += 3; if (n > 3) goto again; }"
    " else { b -= 9; if (n > 3 | n == 1) goto again; } return n * b;": None,
    # A third that goes back to both places stays apart.
    "int n = b & 7, left = 9; out: n--; if (a > 5) { b += 3; if (n > 3) goto out; }"
    " else { b -= 9; if (n > 3) goto out; } in: b ^= n; n++; if (--left < 0) return b;"
    " if (n > 3) goto out; goto in;": (
        "2(9 a b) | INT_SLESS 2(c d e) 5(c d e) | INT_SLESS 3 4 | 1(f g h) | 1(f g i)"
        " | INT_SLESS 6 7 | return | INT_SLESS 2(j k l) 5(j k l)"
    ),
    # There may be more of them.
    "if (a > 5) { b += 3; if (b & 1) goto x; } else { b -= 9; if (b & 1) goto x; } b *= 7;"
    " if (a > 1) { b += 3; if (b & 2) goto x; } else { b -= 9; if (b & 2) goto x; } b *= 5;"
    " x: return b;": (
        "INT_SLESS 1 4 | 2(a) | INT_NOTEQUAL 9(b) 3(b) | INT_SLESS 5 8 | 2(c) | 6(d)"
        " | INT_NOTEQUAL 9(e) 7(e) | 9(f) | 6(g) | return"
    ),
    # Tests of something else stay apart, as do those that go the other way,
    "if (a > 5) { b += 3; if (b & 1) goto x; } else { b -= 9; if (b & 2) goto x; } b *= 7;"
    " x: return b;": None,
    "if (a > 5) { b += 3; if (b & 1) goto x; } else { b -= 9; if (!(b & 1)) goto x; } b *= 7;"
    " x: return b;": None,
    # one that a `switch` comes after,
    "int n = b & 7; while (n > 0) { b += n; if (--n <= 0) break;"
    " switch (a & 3) { case 1: return n; case 2: return b; } } return b * 3;": None,
    # the two sides of one that both lead to one place,
    "int n = b & 7, m = n ^ 1; return (n & 1 ? n : m) * b;": None,
    # one that goes back to a loop, or past it, and one that enters it,
    "int n = b & 7; if (n > 3) goto in; return b; in: n--; b += 3; if (n > 3) goto in;"
    " return b;": None,
    "int n = b & 7; if (n > 3) goto x; do { b += n; n++; } while (n <= 3); x: return n * b;": None,
    # and those that take a division, which is not to be done where it was not before.
    "if (b == 0) return 1; if (a > 5) { b *= 3; if (90 / b > 4) goto x; }"
    " else { b *= 5; if (90 / b > 4) goto x; } b *= 7; x: return b;": None,
}

MOVED: Told = {
    # A test that only one way has left, as its outcome is known where `n` is 10, is done for
    # both where they meet. The other side of it comes there too,
    "int n; if (a > 5) { n = b & 7; if (n == 0) b += 3; } else n = 10; return n * b;": (
        "INT_SLESS 1 3(10 a) | 3(b a) | 4(c d) | INT_EQUAL 2 4(c e) | return"
    ),
    "int n; if (a > 5) { n = b & 7; if (n != 0) ; else b += 3; } else n = 10; return n * b;": (
        "INT_SLESS 1 3(10 a) | 3(b a) | 4(c d) | INT_NOTEQUAL 4(c e) 2 | return"
    ),
    # or goes somewhere else.
    "int n; if (a > 5) { n = b & 7; if (n == 0) goto x; } else n = 10; return n * b;"
    " x: return b * 9;": ("INT_SLESS 1 2(10) | 2(a) | INT_EQUAL 4 3(b) | return | return"),
    # What the test reads is worked out there as well, and may be read past it.
    "int n; if (a > 5) { n = b & 7; if (n * 3 == 9) b += 3; } else n = 10; return n * b;": (
        "INT_SLESS 1 3(10 a) | 3(b a) | 4(c d) | INT_EQUAL 2 4(c e) | return"
    ),
    "int n; if (a > 5) { n = b & 7; int m = n * 3; if (m == 9) b += m; } else n = 10;"
    " return n * b;": "INT_SLESS 1 3(10 a) | 3(b a) | 4(c d) | INT_EQUAL 2 4(c e) | return",
    # So is what the way with the test handed on as a number, unless it is another one then.
    "int n, k; if (a > 5) { n = b & 7; k = 3; if (n == 0) { b = a * 9; if (b & 1) k = 4; } }"
    " else { n = 10; k = 5; b ^= 5; } return n * b * k;": (
        "INT_SLESS 1 3 | 4(3 a b) | INT_NOTEQUAL 5(4 c d) 5(e c d) | 4(5 10 f)"
        " | INT_EQUAL 2 5(e c g) | return"
    ),
    "int n, k; if (a > 5) { n = b & 7; k = 3; if (n == 0) { a ^= 9; b = 3; } }"
    " else { n = 10; k = 5; } return n * b * k * a;": (
        "INT_SLESS 1 3(5 10 a b) | 3(3 c a b) | 4(d e 3 f) | INT_EQUAL 2 4(d e g h) | return"
    ),
    "int n, k; if (a > 5) { n = b & 7; k = 3; if (n == 4) { a ^= 9; b = 0; } }"
    " else { n = 10; k = 5; } return n * b * k * a;": (
        "INT_SLESS 1 3(5 10 a b) | 3(3 c a b) | 4(d e 0 f) | INT_EQUAL 2 4(d e g h) | return"
    ),
    "int n, k; if (a > 5) { n = b & 7; k = 3; if (n == 0) goto x; } else { n = 10; k = 5; }"
    " b ^= n; if (b & 1) goto x; return n * b * k; x: return b * k * 9;": (
        "INT_SLESS 1 3(5 10) | 3(3 a) | return | INT_EQUAL 2(b c) 4(b d)"
        " | INT_NOTEQUAL 2(e f) 5 | return"
    ),
    # So is what its other side reads.
    "int n; if (a > 5) { n = b & 7; int m = b * 3 ^ a; if (n == 0) b += m; } else n = 10;"
    " return n * b;": "INT_SLESS 1 3(10 a) | 3(b a) | 4(c d) | INT_EQUAL 2 4(c e) | return",
    "int n; if (a == 1) goto x; if (a > 5) { n = b & 7; int m = b * 3 ^ a;"
    " if (n == 0) { b = m; goto x; } } else n = 10; return n * b; x: return b * 9;": (
        "INT_EQUAL 1(a) 2 | return | INT_SLESS 3 4(10) | 4(b) | INT_EQUAL 1(c) 5(d) | return"
    ),
    # What both read from memory holds where they meet,
    "if (a > 5) { if (g == 0) b += 3; } else { b ^= 1; if (g != 4) goto x; } return b * 5;"
    " x: return b * 9;": (
        "INT_SLESS 1 3 | 4(a) | 5(b) | INT_NOTEQUAL 6 4(c) | INT_EQUAL 2 5(d) | return | return"
    ),
    "if (a > 5) { if (g == 0) goto x; } else { if (g < 3) goto x; b ^= 1; } return b * 5;"
    " x: return b * 9;": (
        "INT_SLESS 1 2 | INT_EQUAL 5 4(a) | 5 | 4(b) | return | INT_SLESS 6 3 | return"
    ),
    # unless one of them has written to it since.
    "if (a > 5) { if (g == 0) b += 3; } else { b ^= 1; if (g != 4) goto x; g = b; }"
    " return b * 5; x: return b * 9;": None,
    # How it comes out may follow from how a value is worked out,
    "int n; if (a > 5) { n = b & 7; if (n == 0) b += 3; } else n = (a & 3) + 1; return n * b;": (
        "INT_SLESS 1 3 | 4(a b) | 5(c d) | 4(e b) | INT_EQUAL 2 5(c f) | return"
    ),
    # from a test further up, or from the one before on the way itself, also where that is of
    # what was worked out from another value of what is handed on.
    "int n = b & 7; if (a > 5) { if (a & 1) goto s; if (n < 5) goto x; s: b++; }"
    " else { b--; if (n < 3) goto x; } return n * b; x: return b * 9;": (
        "INT_SLESS 1 6 | INT_NOTEQUAL 5 2 | 3(a) | INT_SLESS 4(b) 5 | return | 7(c)"
        " | INT_SLESS 3(d) 7(d) | return"
    ),
    "int n = b & 7; if (a > 5) { if (n < 5) goto x; b++; } else { b--; if (n < 3) goto x; }"
    " return n * b; x: return b * 9;": (
        "INT_SLESS 1 4 | INT_SLESS 2(a) 3 | return | 5(b) | 5(c) | INT_SLESS 2(d) 6(d) | return"
    ),
    "int n = b & 7; if (a > 5) { if (n < 5) goto x; } else { b--; if (n < 3) goto x; }"
    " return n * b; x: return b * 9;": (
        "INT_SLESS 1 5 | INT_SLESS 2(a) 3(a) | return | INT_SLESS 2(b) 4(b) | return | 3(c)"
    ),
    # A loop may be round all of it, or start after it.
    "while (a > 0) { int n; if (a & 1) { n = b & 7; if (n == 0) b += 3; } else n = 10; b += n;"
    " a -= 9; } return b;": (
        "1(a b) | INT_SLESS 2 7 | INT_NOTEQUAL 3 5(10 c) | 5(d c) | 6(e f)"
        " | INT_EQUAL 4 6(e g) | 1(h i) | return"
    ),
    "int n = 9; if (a > 5) { n = b & 7; if (n == 0) goto x; } do { b += n; n--; } while (n > 0);"
    " return b; x: return b * 9;": (
        "INT_SLESS 1 2(9 a) | 2(b a) | INT_EQUAL 5 3(c d) | INT_SLESS 3(e f) 4 | return | return"
    ),
    # It stays where nothing is known of the other way, or that it comes out otherwise there,
    "int n; if (a > 5) { n = b & 7; if (n == 0) b += 3; } else n = a; return n * b;": None,
    "int n; if (a > 5) { n = b & 7; if (n == 0) b += 3; } else n = 0; return n * b;": None,
    "int n, k; if (a > 5) { n = b & 7; k = 3; if (n == 3) b = a * 9; } else { n = 3; k = 5; }"
    " return n * b * k;": None,
    # where the test reads what was worked out before from what is another number then,
    "int m = b & 7, k = m * 3; if (a > 5) { if (k == 9) b += 3; } else m = 5; return m * b;": None,
    "int m = b & 7, k = m * 3; if (k == 9) a ^= 3; if (a > 5) { if (k == 9) b += 3; }"
    " else m = 5; return m * b;": None,
    # where the side of a test that tells is not the only way to come there,
    "int n = b & 7; if (a > 5) { if (n < 5) b ^= a; b++; } else { b--; if (n < 3) goto x; }"
    " return n * b; x: return b * 9;": None,
    # where both of its sides lead to one place,
    "int n = b & 7; if (n == 0) n = 5; return n * b;": None,
    # where it needs what is not handed on,
    "int n; if (a > 5) { int m = b * 3; if (b & 1) a++; n = b & 7; if ((n | m) == 0) b += 3; }"
    " else n = 10; return n * b * a;": None,
    # where it takes a division,
    "int n; if (a > 5) { n = b & 7; if (90 / (n + 1) == 9) b += 3; } else n = 10;"
    " return n * b;": None,
    # and in a loop that the way goes back in.
    "int n = 9; do { b += n; n--; } while (n > 0); return b;": None,
    "int n = 9; do { b += n; if (b & 1) a ^= 5; n--; } while (n > 0); return b * a;": None,
    "int n; if (a > 5) { n = 9; b++; } else n = 7; do { b += n; n--; } while (n > 0);"
    " return b;": None,
    "int n = 9; while (a > 0) { n = b & 7; a -= 9; b++; if (n == 0) n = 5; } return n * b;": None,
    "int n; if (a > 5) { n = b & 7; while (n == 0) { b++; n = b & 7; } } else n = 10;"
    " return n * b;": None,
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
    # It does all of the above.
    "if (a > 5) { b += 3; if (b & 1) goto x; } else { b -= 9; if (b & 1) goto x; } b *= 7;"
    " x: return b;": "INT_SLESS 1 4 | 2(a) | INT_NOTEQUAL 5(b) 3 | 5(c) | 2(d) | return",
    "int n; if (a > 5) { n = b & 7; if (n == 0) goto x; } else n = 10; return n * b;"
    " x: return b * 9;": "INT_SLESS 1 2(10) | 2(a) | INT_EQUAL 4 3 | return | return",
    "int n, m; if (a > 5) { n = b & 7; m = n + 1; } else { n = 10; m = 11; } return n * m;": (
        "INT_SLESS 1 2(10) | 2(a) | return"
    ),
    # What every way hands on alike is not handed on, which may take the sum of it as well.
    "int n = b & 7; if (n == 0) { b += 3; n = 0; } return n * b;": (
        "INT_EQUAL 1 2(a) | 2(b) | return"
    ),
    "int n; if (a > 5) { n = b & 7; if (n == 0) { b += 3; n = 0; } } else n = 10;"
    " return n * b;": "INT_SLESS 1 3(10) | 3(a) | 4(b) | INT_EQUAL 2 4(c) | return",
    # All tests that are left to one way are moved.
    "int n, k; if (a > 5) { n = b & 7; if (n == 0) b += 3; } else n = 10; b ^= n;"
    " if (a > 1) { k = b & 7; if (k == 0) b += 3; } else k = 10; return k * b;": (
        "INT_SLESS 1 3(10) | 3(a) | 4(b) | INT_EQUAL 2 4(c) | INT_SLESS 5 7(10) | 7(d) | 8(e)"
        " | INT_EQUAL 6 8(f) | return"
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
        (share_tests, SHARED),
        (move_test, MOVED),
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


# What each product in a function is of, where that is a number, once 0 is read for what is 0.
ZEROS = {
    "int n = b & 7; if (n == 0) b = a * n; return b;": [0],
    "int n = b & 7; while (n) { a += b; n--; } g = a * n; return a;": [0],
    # Another number is as well read as the variable, which is any number on the other side.
    "int n = b & 7; if (n == 5) b = a * n; return b;": [None],
    "int n = b & 7; if (n != 0) b = a * n; return b;": [None],
}


@needs_clang
@pytest.mark.parametrize("body", ZEROS)
def test_a_variable_that_is_zero_is_read_as_zero(tmp_path: Path, body: str) -> None:
    with written(tmp_path, f"int g; long f(int a, int b) {{ {body} }}") as program:
        region = lowered(program, "f")
    straighten(region)
    assert spell_out(region) == (0 in ZEROS[body])
    products = [op for op in region.walk() if OPCODES[opcode_of(op) or 0] == "INT_MULT"]
    assert [constant(op.operands[1]) for op in products] == ZEROS[body]


@needs_clang
def test_what_comes_after_a_test_reads_what_the_ways_to_it_hand_on(tmp_path: Path) -> None:
    """`b + 3` is worked out from the `b` that both ways hand on, not from the one before."""
    body = (
        "int n; if (a > 5) { n = b & 7; if (n == 0) b += 3; } else { n = 10; b ^= 5; }"
        " return n * b;"
    )
    with written(tmp_path, f"long f(int a, int b) {{ {body} }}") as program:
        region = lowered(program, "f")
    straighten(region)
    assert move_test(region)
    total = next(op for op in region.walk() if OPCODES[opcode_of(op) or 0] == "INT_ADD")
    meet = home(total.operands[0])
    assert meet is not None and len(predecessors(meet)) == 2
    assert isinstance(meet.last_op, cf.ConditionalBranchOp)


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


@needs_clang
def test_what_nothing_reads_any_more_goes(tmp_path: Path) -> None:
    """The product is worked out where the ways meet, and only there."""
    body = (
        "int n, m; if (a > 5) { n = b & 7; m = n * 3; if (m == 9) b ^= 3; }"
        " else { n = 10; m = 30; } return m ^ n ^ b;"
    )
    with written(tmp_path, f"long f(int a, int b) {{ {body} }}") as program:
        region = lowered(program, "f")
    straighten(region)
    assert unthread(region)
    assert form(region) == "INT_SLESS 1 3 | 3 | 4 | INT_EQUAL 2 4 | return"
    names = [OPCODES[opcode_of(op) or 0] for op in region.walk()]
    assert names.count("INT_MULT") == 1
