"""Loops given their one test back: where their blocks then go to, what is worked out for the
test, and that the functions give what they gave before."""

from pathlib import Path

import pytest
from tests.unit.test_c_lower import lowered
from tests.unit.test_c_raise import high
from tests.unit.test_c_source import needs_clang, written
from tests.unit.test_straighten import answers, changed, form
from xdsl.dialects import cf
from xdsl.dialects.builtin import IntAttr, i64
from xdsl.ir import Block, Region

from ouroboros.dialects.high import ArrayIndexOp, FieldAccessOp, PtrCastOp
from ouroboros.dialects.pcode import BoolOp, ConstOp, constant
from ouroboros.passes import loop_tests
from ouroboros.passes.loop_tests import free_tests, restore, worked_out
from ouroboros.passes.straighten import straighten
from ouroboros.solver import expr as E


def restored(region: Region) -> None:
    """Give the loops of a function their one test back."""
    straighten(region)
    restore(region)


# Loops of one block behind a test, and what the one test of each is.
WHILE = {
    # Counted up to a number that is above the start, whichever variable starts at 0 as well.
    "int i = 0, n = 0; if (a > 0) do n += i; while (++i != a); return n;": "INT_SLESS",
    "int n = 0, i = 0; if (a > 0) do n += i; while (++i != a); return n;": "INT_SLESS",
    "unsigned n = b & 7, r = 1; if (n) do r *= 3; while (--n); return r;": "INT_NOTEQUAL",
    "int n = b, i = 0; if ((short)a > 0) do n += i; while (++i != (short)a); return n;": (
        "INT_SLESS"
    ),
    # Tests that only agree on the numbers that get there.
    "int x = b & 7, i = 0, n = 0; if (x / 2) do { n += x; x -= 2; i++; } while (x > 1);"
    " return n * i;": "INT_SLESS",
    # What is worked out between the test and the loop may be before the test, where it cannot
    # stop the program.
    "int i = 0, n = 0; if (a > 0) { int x = a / 3; do n += x; while (++i != a); } return n;": (
        "INT_SLESS"
    ),
    # What follows is handed what holds where the test failed.
    "int i = 0, m = a & 7, r = m; if (m) { do b += i; while (++i != m); r = i; } return r * b;": (
        "INT_NOTEQUAL"
    ),
    # Memory is what it is at each test, not what it was at the first.
    "unsigned t[2] = {a & 7}, first = *t, x = first, i = 0;"
    " if (i < first) do { t[1] += x; *t = ++i * b & 15; x = *t; } while (i < first);"
    " return t[1];": "INT_LESS",
    # The solver is told of the last of what is worked out before the loop.
    "int i = 0, x = b;" + " x = x * 3 ^ a;" * 500 + " if (x > 0) do x -= ++i; while (x > 0);"
    " return x;": "INT_SLESS",
    # The solver is not told of numbers with a fraction, but sees that both tests are one.
    "double x = a, y = b * 9; int n = 0; if (x < y) do { x += 1.5; n++; } while (x < y);"
    " return n;": "FLOAT_LESS",
}


@needs_clang
def test_a_loop_tested_before_and_at_its_end_is_tested_once(tmp_path: Path) -> None:
    forms = {body: f"1 | {test} 2 3 | 1 | return" for body, test in WHILE.items()}
    assert changed(tmp_path, WHILE, restored) == forms


SHAPES = {
    # The loop is on the side of the test where it fails.
    "int i = 0, m = a & 7; if (m == 0) goto out;"
    " for (;;) { b += i; if (++i == m) break; } out: return b;": ("2 | return | INT_EQUAL 1 3 | 2"),
    # Each of two tests before the loop finds its own at the end.
    "int t[6] = {3, 1, 4, 1, 5}, i = b & 3, m = a & 7, n = 0;"
    " if (i < m && t[i]) do n += t[i]; while (++i < m && t[i]); return n;": (
        "1 | INT_SLESS 2 4 | INT_NOTEQUAL 3 4 | 1 | return"
    ),
    # A loop with two ends, and one with two ways in.
    "int i = 0, n = 0; if (i < a) again: { n += i++;"
    " if (i == 5) { n *= 3; if (i < a) goto again; goto out; } if (i < a) goto again; }"
    " out: return n;": "1 | INT_SLESS 2 5 | INT_EQUAL 3 4 | 1 | 1 | return",
    "int i = 0, n = 0; if (b) { if (i < a) goto in; goto out; } i = 2;"
    " if (i < a) in: do n += i; while (++i < a); out: return n;": (
        "INT_NOTEQUAL 1 2 | 3 | 3 | INT_SLESS 4 5 | 3 | return"
    ),
    # What is tested at the end is worked out in the middle of the loop, of nothing that
    # changes there.
    "int i = 0, n = 0; unsigned m; if (i < (b & 63)) do { n += i; if (n > 99) return n;"
    " m = (unsigned)b % 64; if (n & 1) n++; } while (++i < (int)m); return n;": (
        "1 | INT_SLESS 2 7 | INT_SLESS 3 4 | return | INT_NOTEQUAL 5 6 | 6 | 1 | return"
    ),
    # A loop in a loop.
    "int i, j, n = 0; if (0 < a) for (i = 0;;) {"
    " if (0 < b) for (j = 0;;) { n += i ^ j; if (++j == b) break; }"
    " if (++i == a) break; } return n;": ("1 | INT_SLESS 2 6 | 3 | INT_SLESS 4 5 | 3 | 1 | return"),
}


@needs_clang
def test_loops_of_other_shapes_are_tested_once(tmp_path: Path) -> None:
    assert changed(tmp_path, SHAPES, restored) == SHAPES


# Loops whose two tests are not one. The one at the end is still made after the next turn's
# values are set, where those are read.
TWICE = {
    # The end has another test, or what follows is handed something else, or somewhere else.
    "int i = 0, n = 0; if (a > 0) do n += i; while (++i < a - 1); return n;": (
        "INT_SLESS 2 3 | INT_SLESS 2 3 | 1 | return"
    ),
    "int i = 0, n = 0; if (a > 0) do n += i; while (++i != b); return n;": (
        "INT_SLESS 2 3 | INT_NOTEQUAL 2 3 | 1 | return"
    ),
    "int i = 0, n = 7; if (a > 0) { n = 0; do n += i; while (++i != a); } return n;": (
        "INT_SLESS 2 3 | INT_NOTEQUAL 2 3 | 1 | return"
    ),
    "int i = 0, n = 5; if (i < a) { do n += i; while (++i < a); n *= 3; } return n;": (
        "INT_SLESS 2 4 | INT_SLESS 2 3 | 1 | 4 | return"
    ),
    "double x = a, y = b * 9; int n = 0; if (x < y) do { x += 1.5; n++; } while (x + 2 < y);"
    " return n;": "FLOAT_LESS 2 3 | FLOAT_LESS 2 3 | 1 | return",
    # A test at the end that never holds says nothing of the way in.
    "int i = b, n = 0; if (a > 1) do n += i++; while ((i & 1) > 3); return n;": (
        "INT_SLESS 2 3 | INT_SLESS 2 3 | 1 | return"
    ),
    # Memory is written after it is read for the test, holds something else once a turn is
    # over, or is read in another place.
    "int t[4] = {a & 3, b & 3, 2}, i = 0, x = t[0];"
    " if (x) do { x = t[++i]; t[i] = 9; } while (x); return i;": (
        "INT_NOTEQUAL 2 3 | INT_NOTEQUAL 2 3 | 1 | return"
    ),
    "int t[2] = {a & 15, 3}, n = 7; if (*t) { n = 0; do { n += *t; *t /= 2; } while (*t); }"
    " return n;": "INT_NOTEQUAL 2 3 | INT_NOTEQUAL 2 3 | 1 | return",
    "int t[2] = {a, b & 7}, n = 0; if (t[0] > 0) do n += t[1]--; while (t[1] > 0); return n;": (
        "INT_SLESS 2 3 | INT_SLESS 2 3 | 1 | return"
    ),
    # A division that could stop the program is not made before the test.
    "int i = 0, n = 0; if (a > 0) { int x = 100 / a; do n += x; while (++i != a); } return n;": (
        "INT_SLESS 1 4 | 3 | INT_NOTEQUAL 3 4 | 2 | return"
    ),
    "int i = 0, n = 0; if (a > 0) { int x = a / -1; do n += x; while (++i != a); } return n;": (
        "INT_SLESS 1 4 | 3 | INT_NOTEQUAL 3 4 | 2 | return"
    ),
    "int n = a & 7, i = 0; if (90 / (n + 1)) do n = (n + 5) * i;"
    " while (++i < 9 && 90 / (n + 1)); return n;": (
        "INT_NOTEQUAL 1 3 | INT_SLESS 2 3 | INT_NOTEQUAL 1 3 | return"
    ),
    # One way in has no test.
    "int i = 1, n = 0; if (b & 1) { n = b / a; goto in; } if (i < a) in: do n += i;"
    " while (++i < a); return n;": (
        "INT_NOTEQUAL 1 2 | 4 | INT_SLESS 4 5 | INT_SLESS 4 5 | 3 | return"
    ),
}


@needs_clang
def test_tests_that_differ_stay_two(tmp_path: Path) -> None:
    assert changed(tmp_path, TWICE, restored) == TWICE


# Loops left where a counter is some number, which is stepped after that, with the number a
# loop is left at instead: the counter then has its next step.
STEPPED = {
    "unsigned i = 1, n = 0; for (;;) { n += i * b; if (i == 6) break; i++; } return n;": 7,
    "unsigned i = 9, n = 0; for (;;) { n += i * b; if (i == 1) break; i -= 1; } return n;": 0,
    "unsigned i = 3, n = 0; for (;;) { n += i * b; if (i == 0) break; i -= 1; } return n;": (
        0xFFFFFFFF
    ),
    "unsigned i = 0, n = 0; for (;;) { n ^= i + b; if (i == 12) break; i += 3; } return n;": 15,
    # The counter is read after the loop as well, or the step is by no number or of another.
    "unsigned i = 1, n = 0; for (;;) { n += i * b; if (i == 6) break; i++; } return n + i;": 6,
    "unsigned i = 0, n = b & 1, j = n + 1; for (;;) { n ^= i + b; if (i == j * 4) break;"
    " i += j; } return n;": None,
    "unsigned i = 1, j = 3, n = 0; for (;;) { n += i * b; if (i == 6) break; i = j + 1; j++; }"
    " return n;": 6,
    "unsigned i = 1, n = 0; for (;;) { n += b; if (i == 6) break; i = n * 2 + 6; if (n > 40)"
    " i = 6; } return n;": 6,
}


@needs_clang
def test_a_counter_is_tested_after_its_step(tmp_path: Path) -> None:
    found = []

    def change(region: Region) -> None:
        restored(region)
        asked = [op for op in region.walk() if op.name in ("pcode.int_equal", "pcode.int_notequal")]
        numbers = [constant(op.operands[1]) for op in asked]
        found.append(numbers[-1])

    changed(tmp_path, STEPPED, change)
    assert dict(zip(STEPPED, found, strict=True)) == STEPPED


# Loops whose test stays where it is, but for the last one's inner loop.
KEPT = {
    # Neither the test nor what follows reads what the next turn starts with.
    "int i = 0, x; do { x = i * i; i++; } while (x < (a & 63)); return x;": (
        "1 | INT_SLESS 1 2 | return"
    ),
    # The last block sets nothing.
    "int i = 0, n = 0; do { n += i; i++; if (n > 99) break; } while (a * b > i); return n * i;": (
        "1 | INT_SLESS 3 2 | INT_SLESS 1 3 | return"
    ),
    # The loop goes round two ways.
    "int i = 0, n = 0; for (;;) { n++; if (i & 1) { i += 3; continue; } i++;"
    " if (i >= (a & 63)) break; } return n + i;": (
        "1 | INT_NOTEQUAL 2 3 | 1 | INT_SLESSEQUAL 4 1 | return"
    ),
    # It goes round from a `switch`, whose cases leave it.
    "int i = b & 7; if (i > 0) for (;;) { b += i; if (--i <= 0) break;"
    " switch (a & 3) { case 1: return i; case 2: return b; } } return b * 3;": (
        "INT_SLESS 1 5 | INT_SLESSEQUAL 5 2 | switch 1 3 4 | return | return | return"
    ),
    # A jump into its middle makes it no loop with one start.
    "int i = 0, n = 0; if (b) goto in; while (i < a) { n += i; in: i++; } return n * i;": (
        "INT_NOTEQUAL 3 1 | INT_SLESS 2 4 | 3 | 1 | return"
    ),
    # The loop around another ends with that one's test.
    "int i = 1, n = 0;"
    " for (;;) { n += 2; do { if (n > 50) return i; n += i; i++; } while (i % 3); }": (
        "1 | 3 | INT_NOTEQUAL 3 1 | INT_SLESS 4 5 | return | 2"
    ),
}


@needs_clang
def test_other_loops_stay_as_they_are(tmp_path: Path) -> None:
    assert changed(tmp_path, KEPT, restored) == KEPT


# Loops of one block, with all that the block of the test works out.
WORK = {
    # Tested at the end alone, the loop starts at its block, and the test comes after that.
    "int i = 0, n = 0; do { n += i; i++; } while (i < b); return n * i;": (
        "2 | int_sless 2 3 | 1 | return"
    ),
    "int i = 0, n = 0; for (;;) { n += i; i++; if (i > (a & 15)) break; } return n * i;": (
        "2 | int_and int_sless 3 2 | 1 | return"
    ),
    # What only the test reads is worked out there, and a load where it still gives the same.
    "int t[4] = {5, 4, 3}, i = 0; do i++; while (t[i & 3]); return i;": (
        "2 | int_and int_sext int_mult int_add load int_notequal 2 3 | 1 | return"
    ),
    "int t[4] = {5, 4, 3}, i = 0, x; do { x = t[i & 3]; t[i & 3] = 0; i++; } while (x);"
    " return i;": "2 | int_notequal 2 3 | 1 | return",
    "int i = 0, n = 0; do { n += i; i++; } while (90 / i > 7); return n;": (
        "2 | int_sdiv int_sless 2 3 | 1 | return"
    ),
    # What the loop reads as well is worked out once.
    "int i = 0, n = 0, x; do { x = (b & 3) * a; n += x; i++; } while (x + i < 40); return n;": (
        "2 | int_add int_sless 2 3 | 1 | return"
    ),
    # What is worked out before a loop is not again at each test.
    "int i = 0, n = 0, m = a * b; if (m > 0) do n += i; while (++i != m); return n;": (
        "1 | int_sless 2 3 | 1 | return"
    ),
    "int i = 0, n = 0; if (i < a / (b | 1)) do n += i; while (++i < a / (b | 1)); return n;": (
        "1 | int_sless 2 3 | 1 | return"
    ),
    # What is worked out in the loop is, of what the loop goes round with.
    "int i = 0, n = 0; if (i < (b & 63)) do n += i; while (++i < (int)((unsigned)b % 64));"
    " return n;": "1 | int_rem int_sless 2 3 | 1 | return",
    "int i = 0, n = 0; if (a > 0) do n = ++i * 3; while (i != a); return n;": (
        "1 | int_sless int_mult 2 3 | 1 | return"
    ),
    # What cannot be had there is not read, though the test comes out the same.
    "int t[4] = {5, 4, 3}, i = 0, n = 0, x;"
    " if (i < a) do { x = t[i & 3]; t[i & 3] = 0; n += x; i++; } while (i + ((x & 1) >> 1) < a);"
    " return n;": "1 | int_sless 2 3 | 1 | return",
    # A number tested narrow may be handed on wide.
    "unsigned char t[4] = {a, b, 3}, x = t[0]; int i = 0, c = x, n = 0; t[0] = 1;"
    " if (x) do { n += c; x = t[++i & 3]; c = x; t[i & 3] = 0; } while (x); return n;": (
        "1 | subpiece int_notequal 2 3 | 1 | return"
    ),
    "signed char t[4] = {a, b, 3}, x = t[0]; int i = 0, c = x, n = 0; t[0] = 1;"
    " if (x) do { n += c; x = t[++i & 3]; c = x; t[i & 3] = 0; } while (x); return n;": (
        "1 | subpiece int_notequal 2 3 | 1 | return"
    ),
}


# Loops that begin with work their test needs, which stays before it.
STAY = [
    # A way out is handed it.
    "int x = a & 7, r = 0; for (;;) { int y = x * 3; if (y > 9) { r = y; break; }"
    " b += y * y; if (b > 60) break; x++; } return r + b;",
    # The test reads it twice.
    "int x = a & 7; for (;;) { int y = x * 3; if (y * y > 90) break; b += y; x++; } return b;",
    # It is not all there is.
    "int t[] = {3, 1, 4, 0}, x = a & 3;"
    " for (;;) { t[x] = b; int y = x * 3; if (y > 5) break; b += y * y; x++; } return b + t[1];",
    # It would be too much to do again.
    "int x = a & 7; for (;;) {"
    " int y = (((((((x * 3 + b) ^ 5) * 7 + b) ^ 9) * 11 - b) ^ 3) * 5 + b) & 255;"
    " if (y > 90) break; b += y * y; if (++x > 99) return 1; } return b;",
    # Memory may have changed by the time that what was loaded is read.
    "int t[] = {3, 1, 4, 0}, i = a & 3, v; for (;;) { v = t[i]; if (v < 2) break; t[i] = v / 2;"
    " if (v == b) break; i = (i + 1) & 3; } return v * v + t[0];",
    # Something else has more to follow.
    "for (;;) { a += 3; if (a > 50) return b * a; b++; if (b == a) break; b += a & 1; }"
    " if (b & 2) b ^= 9; return b;",
    # After the loop's own test, another leaves for elsewhere, or with something else.
    "static const int t[] = {3, 1, 4, 0}; int i = 0;"
    " while (i < 4) { int v = t[i]; if (v == b) return i; a += v * v; i++; } return a;",
    "static const int t[] = {3, 1, 4, 0}; int i = 0, r = 9;"
    " while (i < 4) { int v = t[i]; if (v == b) { r = i; break; } a += v * v; i++; } return a + r;",
]


@needs_clang
def test_a_test_that_cannot_stand_alone_stays(tmp_path: Path) -> None:
    def change(region: Region) -> None:
        restored(region)
        before = region.clone()
        free_tests(region)
        assert region.is_structurally_equivalent(before)

    changed(tmp_path, STAY, change)


def spelled(region: Region) -> str:
    """The form of a function, with all that the second of its blocks works out."""
    told = [op for op in region.blocks[1].ops if not isinstance(op, BoolOp | ConstOp)]
    assert isinstance(told.pop(), cf.ConditionalBranchOp)
    start, test, *rest = form(region).split(" | ")
    names = [op.name.removeprefix("pcode.") for op in told]
    return " | ".join([start, " ".join([*names, *test.split()[1:]]), *rest])


@needs_clang
def test_only_what_a_test_needs_is_worked_out_for_it(tmp_path: Path) -> None:
    found = []

    def change(region: Region) -> None:
        restored(region)
        found.append(spelled(region))

    changed(tmp_path, WORK, change)
    assert dict(zip(WORK, found, strict=True)) == WORK


@needs_clang
@pytest.mark.parametrize(
    ("body", "read"),
    [
        ("do { n += i; i++; } while (i < b); return n * i;", 2),
        # What does not come from the loop is read where it is.
        ("do { n += i; i = b; } while (n < (a & 63)); return n + b;", 1),
        # The way out in the middle comes before the next turn's values are set.
        ("do { i++; if (i * a > 40) return i * 5; n += i; } while (n < b); return n + i;", 2),
    ],
)
def test_what_follows_a_loop_reads_what_it_goes_round_with(
    tmp_path: Path, body: str, read: int
) -> None:
    def change(region: Region) -> None:
        restored(region)
        gate, last = region.blocks[1], region.blocks[-1]
        operands = {operand for op in last.ops for operand in op.operands}
        assert len(operands.intersection(gate.args)) == read

    changed(tmp_path, ["int i = 0, n = 0; " + body], change)


@needs_clang
def test_a_solver_told_little_leaves_the_tests_as_they_are(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = "if (0 < m) do x = (short)(x * 3 + i); while (++i != m); return x;"
    source = f"int f(int a, int b) {{ int i = 0, x = b, m = a & 7; {body} }}"
    found = []
    with written(tmp_path, source) as program:
        wanted = answers(program, lowered(program, "f"))
        for told in range(40):
            monkeypatch.setattr(loop_tests, "FOLLOWED", told)
            region = lowered(program, "f")
            restored(region)
            assert answers(program, region) == wanted
            found.append(form(region))
    assert found[0].count("INT_") == 2 and found[-1] == "1 | INT_NOTEQUAL 2 3 | 1 | return"


def test_an_address_is_the_sum_it_stands_for() -> None:
    base, index = Block(arg_types=[i64, i64]).args
    given = [E.var("base", 64), E.var("index", 64)]
    start, count = given
    cast = PtrCastOp(operands=[base], result_types=[i64], properties={"pointee": IntAttr(12)})
    field = FieldAccessOp(operands=[base], result_types=[i64], properties={"offset": IntAttr(24)})
    element = ArrayIndexOp(
        operands=[base, index], result_types=[i64], properties={"scale": IntAttr(12)}
    )
    assert worked_out(cast, [start], 64) is start
    assert worked_out(field, [start], 64) is E.add(start, E.const(24, 64))
    assert worked_out(element, given, 64) is E.add(start, E.mul(count, E.const(12, 64)))


# Loops a compiler tests first with what it knows there: what follows reads the counter as it
# was a turn before, or gets there through blocks of its own. And ones that only look so.
ONE_TEST = {
    "int x = a, last; if (x >= b) last = a - 1; else do { g += x; last = x; x++; } while (x <"
    " b); h = last; return 0;": (
        "while (param_1 < param_2) { g += param_1; param_1++; } h = param_1 - 1; return 0;"
    ),
    "int x = a, last; if (x >= b) last = a - 2; else do { g += x; last = x; x++; } while (x <"
    " b); h = last; return 0;": (
        "uint32_t local_1; if (param_2 <= param_1) { local_1 = param_1 - 2; } else { do { g "
        "+= param_1; param_1++; } while (param_1 < param_2); local_1 = param_1 - 1; } h = "
        "local_1; return 0;"
    ),
    "int x = a, last; if (x >= b) { last = a - 1; h = 4; } else do { g += x; last = x; x++; }"
    " while (x < b); h = last; return 0;": (
        "if (param_2 <= param_1) { h = 4; } else { do { g += param_1; param_1++; } while "
        "(param_1 < param_2); } uint32_t local_1 = param_1 - 1; h = local_1; return 0;"
    ),
    "int x = a, last; if (x >= b) last = a / 7 - 1; else { do { g += x; x++; } while (x < b);"
    " last = x / 7 - 1; } h = last; return 0;": (
        "while (param_1 < param_2) { g += param_1; param_1++; } h = (uint32_t)(param_1 / 7) -"
        " 1; return 0;"
    ),
    "int *p = m, *q; if (a >= b) q = m - 1; else { int i = a; do { q = p; p++; i++; } while "
    "(i < b); } h = q == m + 2; return 0;": (
        "uint64_t local_1 = (uint64_t)m; while (param_1 < param_2) { local_1 += 4; param_1++;"
        " } h = local_1 - 4 == (uint64_t)m + 8; return 0;"
    ),
    "int *p = m, *q; if (a >= b) q = m - 2; else { int i = a; do { q = p; p++; i++; } while "
    "(i < b); } h = q == m + 2; return 0;": (
        "uint64_t local_1; if (param_2 <= param_1) { local_1 = (uint64_t)m + -8; } else { "
        "uint64_t local_2 = (uint64_t)m; do { param_1++; local_2 += 4; } while (param_1 < "
        "param_2); local_1 = local_2 - 4; } h = local_1 == (uint64_t)m + 8; return 0;"
    ),
}


@needs_clang
def test_what_follows_may_read_what_the_last_turn_began_with(tmp_path: Path) -> None:
    assert high(tmp_path, ONE_TEST) == ONE_TEST
