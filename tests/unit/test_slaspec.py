"""The SLEIGH compiler here builds what Ghidra's compiler built."""

from __future__ import annotations

import io
import zlib
from pathlib import Path

import pytest

from ouroboros.sleigh.compile_sla import languages
from ouroboros.sleigh.packed import write
from ouroboros.sleigh.slaspec import compile_events
from ouroboros.sleigh.slaspec.errors import PreprocessorError, SleighError
from ouroboros.sleigh.slaspec.lexer import lines
from ouroboros.sleigh.slaspec.patterns import Case, context_block, token_block
from ouroboros.sleigh.specs import find_language


@pytest.mark.parametrize(
    "language_id", ["x86:LE:64:default", "AARCH64:LE:64:v8A", "AARCH64:BE:64:v8A"]
)
def test_source_compiles_to_ghidras_file(language_id: str) -> None:
    """Compiled from source, a language is the `.sla` file Ghidra's compiler made,
    element for element: symbols and their scopes, operands, decision trees, context
    changes and p-code templates, down to the numbers of the temporaries. The `.psla`
    database is read from that stream, so it is the same as well."""
    folder, ldefs = find_language(language_id)
    sla = next(
        str(entry["slafile"])
        for entry in languages(folder.joinpath(ldefs))
        if entry["id"] == language_id
    )
    written = io.BytesIO()
    write(written, compile_events(folder, sla.removesuffix(".sla") + ".slaspec"))
    # Both are compressed after a four-byte header; the compressed bytes may differ.
    ours = zlib.decompress(written.getvalue()[4:])
    assert ours == zlib.decompress(folder.joinpath(sla).read_bytes()[4:])


def test_preprocessor(tmp_path: Path) -> None:
    tmp_path.joinpath("inc.sinc").write_text("included $(WIDTH)\n")
    tmp_path.joinpath("top.slaspec").write_text(
        '@define WIDTH "8"\n@ifdef WIDTH\n@include "inc.sinc"\n@else\nnever\n@endif\n'
        '@if WIDTH == "4"\nfour\n@elif WIDTH == "8"\neight\n@endif\n'
    )
    kept = [text.strip() for _, text, _ in lines(tmp_path, "top.slaspec", {}) if text.strip()]
    assert kept == ["included 8", "eight"]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("@endif\n", "top.slaspec:1: @endif with no @if before it"),
        ("@else\n", "top.slaspec:1: @else with no @if before it"),
        ('@elif A == "1"\n', "top.slaspec:1: @elif with no @if before it"),
        ("@ifdef A\n@else\n@else\n@endif\n", "top.slaspec:3: @else after the @else"),
        ('@ifdef A\n@else\n@elif A == "1"\n@endif\n', "top.slaspec:3: @elif after the @else"),
        ('\n@if B == "1"\n@endif\n', "top.slaspec:2: B is not defined"),
        ('@include "gone.sinc"\n', 'top.slaspec:1: the included file "gone.sinc" is not there'),
        ("@nonsense\n", "top.slaspec:1: bad directive: @nonsense"),
    ],
)
def test_a_bad_directive_is_refused_where_it_is(text: str, said: str, tmp_path: Path) -> None:
    tmp_path.joinpath("top.slaspec").write_text(text)
    with pytest.raises(PreprocessorError) as caught:
        list(lines(tmp_path, "top.slaspec", {}))
    assert str(caught.value) == said


def test_an_included_file_is_found_beside_the_one_that_includes_it(tmp_path: Path) -> None:
    tmp_path.joinpath("top.slaspec").write_text('@include "inc/a.sinc"\ntop\n')
    tmp_path.joinpath("inc").mkdir()
    tmp_path.joinpath("inc", "a.sinc").write_text('@include "b.sinc"\na\n')
    tmp_path.joinpath("inc", "b.sinc").write_text("b $(WHO)\n")
    kept = [(file, text) for file, text, _ in lines(tmp_path, "top.slaspec", {"WHO": "me"})]
    assert [pair for pair in kept if pair[1]] == [
        ("b.sinc", "b me"),
        ("a.sinc", "a"),
        ("top.slaspec", "top"),
    ]


def test_a_bad_specification_is_refused(tmp_path: Path) -> None:
    tmp_path.joinpath("bad.slaspec").write_text("define endian=little;\ndefine nonsense;\n")
    with pytest.raises(SleighError, match=r"bad\.slaspec:2"):
        list(compile_events(tmp_path, "bad.slaspec"))


def test_pattern_kinds() -> None:
    token = Case(instruction=token_block(1, False, 0, 3, 5))
    context = Case(context=context_block(0, 1, 2), kind="c")
    both = token.both(context)
    assert both is not None and both.kind == "b"
    # What both demand in common is nothing, and it is written as a context pattern.
    assert both.common(context).kind == "c"
    assert both.common(token).kind == "i"
    assert Case(kind="b").simplified().kind == "i"
    assert both.specializes(token) and not token.specializes(both)
