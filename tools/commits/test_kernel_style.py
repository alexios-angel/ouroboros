#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.13.*"
# dependencies = [
#     "gitlint-core>=0.19,<0.20",
#     "spacy>=3.8,<3.9",
#     "en-core-web-sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl",
#     "pygit2>=1.21,<2",
#     "pytest>=8",
# ]
# ///
"""Tests of kernel_style.py's language work, run in its own environment (the project's tests
do not have spaCy): uv run --script tools/commits/test_kernel_style.py"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import kernel_style as ks


def ids(message: str) -> list[str]:
    """The rule ids the checks find in a message."""
    return [problem.split()[1] for problem in ks.problems_of(message)]


@pytest.mark.parametrize(
    ("prose", "kept"),
    [
        (
            "They rank the same on every machine (section 12 item 16).",
            "They rank the same on every machine.",
        ),
        (
            "The fixtures stay harmless (hard rule 9) and are never run.",
            "The fixtures stay harmless and are never run.",
        ),
        ("A rewrite is proved (items 17 to 22, see section 7).", "A rewrite is proved."),
        ("It is measured as before (`BENCHMARKS.md`).", "It is measured as before."),
        ("It runs in one step (as Ghidra does).", "It runs in one step (as Ghidra does)."),
    ],
)
def test_a_parenthesis_that_only_points_into_the_notes_is_dropped(prose: str, kept: str) -> None:
    assert ks.without_references(prose) == kept
    assert ks.body_in_style(prose) == kept


@pytest.mark.parametrize(
    "body",
    ["Feed section 15.16's scoring.", "Keep to Part E.", "Close milestone 32.", "Pass gate 2."],
)
def test_a_place_in_the_notes_named_in_running_text_is_banned(body: str) -> None:
    assert "UC1" in ids(f"passes: add a pass\n\n{body}\n")


@pytest.mark.parametrize(
    "body",
    [
        "Decode at every offset of a code section.",
        "Record the access rules a program reads.",
        "Undo an analysis item that fails.",
        "Split a line into parts at each comma.",
    ],
)
def test_words_that_look_like_places_are_not_banned(body: str) -> None:
    assert ids(f"passes: add a pass\n\n{body}\n") == []


def test_a_fixes_line_is_kept_whole_however_long() -> None:
    fixes = 'Fixes: 0123456789ab ("passes: add a pass that does a great many things at once")'
    assert ids(f"passes: fix the pass\n\nMake it do one thing.\n\n{fixes}\n") == []
    assert "B1" not in ids(f"passes: fix the pass\n\n{'word ' * 20}\n")
    assert "UB1" in ids(f"passes: fix the pass\n\n{'word ' * 20}\n")


def test_a_line_that_begins_with_fixes_is_a_tag() -> None:
    prose = "The body's width (a\nFixes: line is kept whole) is checked."
    assert "UC2" in ids(f"passes: check the width\n\n{prose}\n")
    assert ids(f"passes: check the width\n\n{prose.replace(chr(10), ' ')}\n") == []


def test_the_summary_is_in_the_imperative() -> None:
    body = "Add the pass to the pipeline."
    assert ids(f"passes: add a pass\n\n{body}\n") == []
    assert "UT2" in ids(f"passes: added a pass\n\n{body}\n")
    assert "UT2" in ids(f"passes: adds a pass\n\n{body}\n")


def test_an_old_id_is_cited_by_its_new_id_and_subject() -> None:
    citations = {"1234567": 'commit 89abcdef0123 ("passes: add a pass")'}
    assert (
        ks.cite("Since commit 1234567f broke it, mend it.", citations)
        == 'Since commit 89abcdef0123 ("passes: add a pass") broke it, mend it.'
    )


def test_a_backtick_after_a_word_closes_a_quotation() -> None:
    doc = ks.english()("Run `ouro bsim`; then read the file (`x.py`) once.")
    assert [token.text for token in doc if ks.is_code(token)] == ["`ouro bsim`", "`x.py`"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
