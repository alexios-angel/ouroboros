"""The numbers for how hard a C function is to read."""

from __future__ import annotations

import math

import pytest
from tests.support import CORPUS

from ouroboros.codegen.complexity import Score, code_lines, functions, summary

ADD = """\
/* Adds two numbers. */
int add(int a, int b)
{

    // The sum.
    return a + b;
}
"""

WHILE = """\
int count(int n)
{
    int i;

    i = 0;
    while (i < n) {
        i++;
    }
    return i;
}
"""

# The same loop, as a compiler's jumps.
BACKWARD_GOTO = """\
int count(int n)
{
    int i;

    i = 0;
L1:
    if (i < n) {
        i++;
        goto L1;
    }
    return i;
}
"""

DO = """\
int count(int n)
{
    int i;

    i = 0;
    do {
        i++;
    } while (i < n);
    return i;
}
"""

DO_AS_GOTO = """\
int count(int n)
{
    int i;

    i = 0;
L1:
    i++;
    if (i < n) goto L1;
    return i;
}
"""


def only(text: str) -> Score:
    (found,) = functions(text)
    return found


def body(statements: str) -> Score:
    return only(f"void f(int a, int b, int c, int d)\n{{\n{statements}\n}}\n")


def test_lines_leave_out_blanks_and_comments() -> None:
    assert only(ADD).lines == 4
    assert code_lines(ADD) == 4
    assert only(WHILE).lines == 9


def test_cyclomatic_counts_the_decisions() -> None:
    assert only(ADD).cyclomatic == 1
    assert only(WHILE).cyclomatic == 2
    assert only(DO).cyclomatic == 2
    assert body("if (a && b || c) { g(); } else { h(a ? b : c); }").cyclomatic == 5
    switch = "switch (a) {\ncase 0:\n g();\n break;\ncase 1:\n h();\n break;\ndefault:\n k();\n}"
    assert body(switch).cyclomatic == 3


def test_deepest_nesting() -> None:
    assert only(ADD).nesting == 0
    assert only(WHILE).nesting == 1
    assert body("if (a) { for (;;) { while (b) { g(); } } }").nesting == 3
    # An else-if is as deep as the if it follows; what an else holds is one deeper.
    assert body("if (a) { g(); } else if (b) { h(); } else if (c) { k(); }").nesting == 1
    assert body("if (a) { g(); } else { if (b) { h(); } }").nesting == 2


def test_halstead_volume() -> None:
    # Operators: ( , { return + ; and operands: int add int a int b a b.
    assert only(ADD).volume == pytest.approx(14 * math.log2(10))
    assert only(WHILE).volume > only(ADD).volume


@pytest.mark.parametrize(
    ("statements", "want"),
    [
        ("g();", 0),
        ("if (a) { g(); }", 1),
        ("if (a) { g(); } else if (b) { h(); } else { k(); }", 3),
        # Each level of nesting costs one more.
        ("if (a) { for (;;) { while (b) { g(); } } }", 1 + 2 + 3),
        ("if (a) { g(); } else { if (b) { h(); } }", 1 + 1 + 2),
        # A run of one logical operator costs one, however long it is.
        ("if (a && b && c) { g(); }", 2),
        ("if (a && b && c || d) { g(); }", 3),
        ("if (a && (b || c)) { g(); }", 3),
        ("a = b ? c : d;", 1),
        ("if (a) { b = c ? 1 : 2; }", 1 + 2),
        ("switch (a) {\ncase 0:\n g();\n break;\ncase 1:\n h();\n break;\ndefault:\n k();\n}", 1),
        ("do { g(); } while (a);", 1),
        # A function that calls itself.
        ("if (a) { f(a - 1, b, c, d); }", 2),
        # A jump whose label is not in the function costs its one.
        ("goto *a;", 1),
    ],
)
def test_cognitive_complexity(statements: str, want: int) -> None:
    assert body(statements).cognitive == want


def test_a_backward_goto_scores_worse_than_the_loop() -> None:
    loop, jumps = only(WHILE), only(BACKWARD_GOTO)
    assert loop.cognitive == 1
    # The if costs one and sits between the goto and its label; the goto costs one.
    assert jumps.cognitive == 2 + 1
    assert jumps.gotos == 1 and loop.gotos == 0
    # Cyclomatic complexity cannot tell them apart, which is why this number exists.
    assert jumps.cyclomatic == loop.cyclomatic
    assert only(DO).cognitive == 1 < only(DO_AS_GOTO).cognitive == 3


def test_a_label_costs_nothing() -> None:
    assert body("L1:\n if (a) { g(); }").cognitive == body("if (a) { g(); }").cognitive == 1


def test_only_what_is_between_a_goto_and_its_label_is_deepened() -> None:
    # The first if is before the goto and the last is after the label.
    forward = "if (a) goto L1;\n if (b) { g(); }\n while (c) { h(); }\nL1:\n if (d) { k(); }"
    assert body(forward).cognitive == (1 + 1) + 2 + 2 + 1


def test_overlapping_jumps_add_up() -> None:
    both = "L1:\nL2:\n if (a) { g(); }\n if (b) goto L1;\n if (c) goto L2;"
    # The first two ifs are inside both stretches, the third inside one.
    assert body(both).cognitive == 3 + (3 + 1) + (2 + 1)


def test_every_function_of_a_file_is_scored() -> None:
    found = list(functions("int total; /* shared */\n" + ADD + WHILE))
    assert [score.name for score in found] == ["add", "count"]
    assert summary(ADD + WHILE).startswith("structure of 2 functions: cognitive 0.5 mean, 1 worst;")
    assert summary("") == "structure of 0 functions"


def test_what_stands_beside_the_functions_of_a_file_is_read() -> None:
    text = """\
#define TWICE(name, made) \\
int name(int x) \\
{ \\
    return 2 * (made); \\
}
TWICE(both, x + 1)

const uint8_t steps[2][2] = {{1, 2}, {3, 4}};
static struct pair { int a, b; } pair = {.a = 1, .b = 2};

int pick(int n, int m)
{
    return n < m ? (int)(char)n : m;
}
"""
    assert [(score.name, score.cyclomatic) for score in functions(text)] == [("pick", 2)]


def test_the_printed_c_of_the_corpus_is_read() -> None:
    goldens = sorted((CORPUS / "golden" / "c").glob("*.c"))
    assert goldens
    for path in goldens:
        text = path.read_text()
        scores = list(functions(text))
        assert scores, path.name
        assert sum(score.gotos for score in scores) == text.count("goto "), path.name
        assert sum(score.lines for score in scores) <= code_lines(text)
