"""JavaScript: the tree as IR and back, folding, editions in and out, and the two parsers."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import main
from ouroboros.codegen.js_lower import lower
from ouroboros.codegen.js_printer import print_tree
from ouroboros.core.languages import Target
from ouroboros.core.registry import PluginError, registry
from ouroboros.dialects.jsir import to_ir, to_tree
from ouroboros.loaders import js_acorn
from ouroboros.loaders.common import LoaderError
from ouroboros.loaders.javascript import concurrency, constructs, edition, parse
from ouroboros.passes.js import primitives as js

FIXTURES = sorted((CORPUS / "js").glob("*.js"))
ES5 = Target.parse("es5")


def folded(source: str) -> str:
    """`source` after the folding pass, as text."""
    module = to_ir(parse(source))
    registry.get("passes", "js_fold").apply(module, None)
    module.verify()
    return print_tree(to_tree(module))


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.name)
def test_the_ir_lifts_back_to_the_same_tree(path: Path) -> None:
    tree = parse(path.read_text())
    module = to_ir(tree)
    module.verify()
    assert to_tree(module) == tree


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.name)
def test_printed_text_reads_back_as_the_same_tree(path: Path) -> None:
    tree = parse(path.read_text())
    assert parse(print_tree(tree)) == tree


def test_a_place_and_a_value_are_different_operations() -> None:
    names = [op.name for op in to_ir(parse("a = b;")).walk()]
    assert "jsir.identifier_ref" in names and "jsir.identifier" in names


def test_what_may_not_run_is_a_region() -> None:
    ops = to_ir(parse("a && b();")).walk()
    (logical,) = [op for op in ops if op.name == "jsir.logical_expression"]
    # The left side is a value; the right side runs only if the left is true.
    assert len(logical.operands) == 1 and len(logical.regions) == 1
    assert logical.regions[0].block.last_op.name == "jsir.expr_region_end"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('x = "ev" + "al";', 'x = "eval";'),
        ("x = 3 * 7 + 2;", "x = 23;"),
        ("x = !0;", "x = true;"),
        ('x = "1" - -1;', "x = 2;"),
        ("x = 0.1 + 0.2;", "x = 0.30000000000000004;"),
        ("x = 5 - 9;", "x = -4;"),
        ('x = "a" + 1 + null;', 'x = "a1null";'),
        ("x = 0x10 << 2 | 1;", "x = 65;"),
        ('x = "5" * "4" === 20;', "x = true;"),
        ("x = ~5 >>> 28;", "x = 15;"),
        ('x = typeof "s";', 'x = "string";'),
        ("x = 1e21 + 1;", "x = 1e+21;"),
        # A name may be anything; `NaN`, `Infinity` and `undefined` are names.
        ("x = y + 1 + 2;", "x = y + 1 + 2;"),
        ("x = 1 / 0;", "x = 1 / 0;"),
        ("x = void 0;", "x = void 0;"),
        ("x = /a/ + 1;", "x = /a/ + 1;"),
    ],
)
def test_constants_fold_as_javascript_computes_them(source: str, expected: str) -> None:
    assert folded(source) == expected + "\n"


def test_numbers_are_written_as_javascript_writes_them() -> None:
    cases = {1e21: "1e+21", 123456789012345680000.0: "123456789012345680000", 1e-7: "1e-7"}
    cases |= {0.000001: "0.000001", -0.0: "0", 1.5: "1.5", float("inf"): "Infinity"}
    assert {value: js.number_to_string(value) for value in cases} == cases
    assert js.string_to_number(" 0x1F ") == 31 and js.string_to_number("") == 0
    assert js.string_to_number("1_0") != js.string_to_number("1_0")  # not a number


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("var a = 1;", "es5"),
        ("let a = 1;", "es2015"),
        ("a = b ** 2;", "es2016"),
        ("async function f() {}", "es2017"),
        ("a = {...b};", "es2018"),
    ],
)
def test_the_edition_a_file_needs_is_found(source: str, expected: str) -> None:
    assert edition(parse(source)) == expected


def test_an_older_edition_is_printed_with_older_spellings() -> None:
    source = "var f = (a) => `v${a ** 2}`, o = {f, g() { return 1; }};"
    printed = print_tree(lower(parse(source), ES5))
    assert "function (a)" in printed and '"v" + Math.pow(a, 2)' in printed
    assert "f: f" in printed and "g: function ()" in printed
    assert edition(parse(printed)) == "es5"


@pytest.mark.parametrize(
    ("source", "named"),
    [
        ("const a = 1;", "a const declaration"),
        ("class A {}", "a class"),
        ("var f = () => this.x;", "an arrow function"),
        ("for (var a of b) c();", "for-of"),
    ],
)
def test_what_has_no_lowering_is_refused_by_name(source: str, named: str) -> None:
    with pytest.raises(PluginError, match=f"{named} .es2015. has no lowering to es5 yet"):
        lower(parse(source), ES5)


def test_a_newer_edition_is_left_as_it_is() -> None:
    tree = parse("const f = (a) => a ** 2;")
    assert lower(tree, Target.parse("javascript")) == tree


def test_concurrency_is_read_from_what_the_program_names() -> None:
    told = concurrency(parse('setTimeout(f, 1); new Worker("w.js"); require("child_process");'))
    assert len(told) == 3 and any("setTimeout" in line for line in told)
    assert concurrency(parse("var a = 1;")) == []


def test_a_file_loads_prints_and_keeps_what_the_loader_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    here = shutil.copy(CORPUS / "js" / "shapes.js", tmp_path)
    assert main(["decompile", here, "--to", "js:es2022"]) == 0
    assert 'return "many";' in capsys.readouterr().out
    assert main(["report", here]) == 0
    report = capsys.readouterr().out
    assert "JavaScript source (script), ES2017 syntax" in report
    # Decompiling forgets what decompiling found, not what the loader did.
    assert "concurrency: schedules work for a later turn" in report
    assert main(["decompile", here, "--to", "c"]) == 1
    assert "javascript code cannot be printed as c yet" in capsys.readouterr().err


def test_text_that_is_not_javascript_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.js"
    bad.write_text("var = ;")
    assert main(["decompile", str(bad)]) == 1
    assert "not JavaScript" in capsys.readouterr().err
    with pytest.raises(LoaderError):
        parse("var = ;")


# The optional parser: `uv sync` installs it for development; nothing above needs it.
NEWER = "var n = a?.b ?? 0; try { n ||= 5n; } catch { n = class { #p = 1; static { n = 2; } }; }"


def test_newer_syntax_reads_with_the_optional_parser() -> None:
    pytest.importorskip("quickjs")
    tree = parse(NEWER)
    assert edition(tree) == "es2022"
    assert parse(print_tree(tree)) == tree
    module = to_ir(tree)
    module.verify()
    assert to_tree(module) == tree
    named = {name for _, name in constructs(tree)}
    assert {"optional chaining", "the ?? operator", "a private name"} <= named


def test_newer_spellings_lower_too() -> None:
    pytest.importorskip("quickjs")
    printed = print_tree(lower(parse("try { n ||= 5; } catch { f(); }"), ES5))
    assert "n || (n = 5);" in printed and "catch (_unused)" in printed


def _same(a: object, b: object) -> bool:
    """Whether two parsers' trees agree, a field one of them leaves out counting as empty."""
    if isinstance(a, dict) and isinstance(b, dict):
        return all(_same(a.get(k), b.get(k)) for k in a.keys() | b.keys() if k != "raw")
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(_same, a, b))
    return a == b or {str(a), str(b)} <= {"None", "False", "[]"}


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.name)
def test_the_two_parsers_give_the_same_tree(path: Path) -> None:
    pytest.importorskip("quickjs")
    text = path.read_text()
    theirs = js_acorn.parse(text, "script")
    for field in ("start", "end"):
        assert field in theirs
    from ouroboros.loaders.javascript import _plain

    assert _same(parse(text), _plain(theirs))
