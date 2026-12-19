#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.13.*"
# dependencies = [
#     "gitlint-core>=0.19,<0.20",
#     "spacy>=3.8,<3.9",
#     "en-core-web-sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl",
#     "pygit2>=1.21,<2",
#     "libcst>=1.8,<2",
#     "pytest>=8",
# ]
# ///
"""Tests of code_style.py, run in its own environment (the project's tests have neither spaCy
nor libcst): uv run --script tools/commits/test_code_style.py"""

import sys
from pathlib import Path
from textwrap import dedent

import pygit2
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import code_style as cs


def found(source: str, path: str = "m.py") -> set[tuple[str, int]]:
    """The types of problem in a module's source, each with the line it is on."""
    problems = cs.problems_in(path, dedent(source).encode())
    return {(problem.type, problem.line) for problem in problems}


def measures(source: str) -> dict[str, cs.Function]:
    return {function.name: function for function in cs.read(dedent(source).encode()).functions}


@pytest.mark.parametrize(
    ("source", "kind"),
    [
        ("# TODO: read the rest\n", "CAPITAL_LEAD_IN"),
        ('"""NOTE: the rest is read later."""\n', "CAPITAL_LEAD_IN"),
        ("# we dont read the rest\n", "CONTRACTION"),
        ('x = "it isnt there"\n', "CONTRACTION"),
        ("# the slave side answers\n", "RETIRED_TERM"),
        ('x = "a blacklist of names"\n', "RETIRED_TERM"),
        ("whitelist = []\n", "RETIRED_TERM"),
        ("black_list = []\n", "RETIRED_TERM"),
        ("# vim: set ts=4 sw=4:\n", "MODELINE"),
        ("# -*- coding: utf-8 -*-\n", "MODELINE"),
        ("# CLAUDE.md says why\n", "NOTES_REFERENCE"),
        ('"""Kept as it is (section 13)."""\n', "NOTES_REFERENCE"),
        ('x = "DEVIATIONS.md lists them"\n', "NOTES_REFERENCE"),
        ("# a milestone of its own\n", "NOTES_REFERENCE"),
        ("# hard rule 8 stands\n", "NOTES_REFERENCE"),
        ('"""It is `a`; the sketches section 17 makes (`b`)."""\n', "NOTES_REFERENCE"),
        ('"""Measured (`BENCHMARKS.md`)."""\n', "NOTES_REFERENCE"),
    ],
)
def test_prose_out_of_style_is_found(source: str, kind: str) -> None:
    assert found(source) == {(kind, 1)}


@pytest.mark.parametrize(
    "source",
    [
        'x = "TODO: read the rest"\n',  # a string a program prints may say what it likes
        "# the dont_care flag is kept\n",  # a name in a sentence is one word, of code
        "dont_care = 1\n",  # a name is held to the retired terms alone
        "# each part 32 bits wide\n",
        "# chapter 4 of the JVM specification\n",
        "# step 2 of the walk\n",
        "# the master copy\n",
        "# ex: the value 3\n",
        "# Items are kept in order.\n",
    ],
)
def test_prose_in_style_is_not_found(source: str) -> None:
    assert found(source) == set()


def test_a_problem_in_a_docstring_is_found_on_its_line() -> None:
    assert found('def f():\n    """Read it.\n\n    See CLAUDE.md.\n    """\n') == {
        ("NOTES_REFERENCE", 4)
    }


def test_the_tools_that_look_for_pointers_may_name_them() -> None:
    assert found("# CLAUDE.md\n", "tools/commits/x.py") == set()


def test_levels_count_blocks_but_not_an_elif_or_the_cases_of_a_match() -> None:
    functions = measures("""
        def chain(x):
            if x:
                return 1
            elif x > 1:
                return 2
            else:
                match x:
                    case 3:
                        return 3

        def nest(x):
            for y in x:
                if y:
                    while y:
                        y -= 1
                        def inner():
                            if y:
                                if y:
                                    return 1
    """)
    assert {name: function.levels for name, function in functions.items()} == {
        "chain": 3,
        "nest": 4,
        "nest.inner": 3,
    }


def test_lines_and_locals_leave_out_parameters_and_comprehensions() -> None:
    function = measures("""
        def f(a, b, *rest, key=None):
            total = 0
            squares = [x * x for x in rest]
            def helper():
                return total
            for index, value in enumerate(squares):
                total += value
            return helper
    """)["f"]
    assert (function.line, function.lines, function.locals) == (2, 8, 5)


def test_one_assignment_a_line_and_names_in_lower_case() -> None:
    source = """
        a = b = 0
        c, d = 0, 1
        getThing = 1
        class FooBar:
            HEX = 1
            def visit_FunctionDef(self, node):
                self.someField = node
    """
    assert found(source) == {("MULTIPLE_ASSIGNMENTS", 2), ("MIXED_CASE", 4), ("MIXED_CASE", 8)}
    # Ghidra's interface for scripts is written as Ghidra writes it.
    assert found(source, "src/ouroboros/api/flat.py") == {("MULTIPLE_ASSIGNMENTS", 2)}


def write(repo: pygit2.Repository, name: str, text: str) -> None:
    (Path(repo.workdir) / name).write_text(text)
    repo.index.add(name)
    repo.index.write()


def test_a_staged_change_is_held_to_the_style_where_it_adds(tmp_path: Path) -> None:
    repo = pygit2.init_repository(tmp_path)
    prints = "    print(0)\n"
    kept = "# Kept as DEVIATIONS.md says.\ndef long():\n" + prints * 50
    write(repo, "m.py", kept + "def grows():\n" + prints * 47)
    signature = pygit2.Signature("Test", "test@example.com")
    repo.create_commit("HEAD", signature, signature, "add m", repo.index.write_tree(), [])
    deep = "def deep(x):\n for y in x:\n  if y:\n   while y:\n    y -= 1\n"
    write(repo, "m.py", "# See CLAUDE.md.\n" + kept + "def grows():\n" + prints * 50 + deep)
    # The pointer the change adds, the function it takes past the limit and the one it adds;
    # not the pointer and the long function that were there before it.
    problems = {(problem.type, problem.line) for problem in cs.found_in(repo, True, [])}
    assert problems == {("NOTES_REFERENCE", 1), ("LONG_FUNCTION", 54), ("DEEP_INDENTATION", 105)}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
