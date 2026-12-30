"""The meanings behind the maintainability score, on small sources with a known answer."""

from __future__ import annotations

from pathlib import Path

import pytest
from tools import maintain
from tools.maintain import MODEL, File, Measured, Python, Rust, Unit


def measured(language: type[File], sources: dict[str, str]) -> Measured:
    """The numbers of made-up files: `a/b` is the file `b` of the crate or package `a`."""
    texts = {}
    for name, text in sorted(sources.items()):
        crate, _, rest = name.partition("/")
        path = f"src/ouroboros/{name}.py" if language is Python else f"crates/{crate}/src/{rest}.rs"
        texts[Path(path)] = bytearray(text.encode())
    modules = {path: maintain.module_of(path, list(texts)) for path in texts}
    return maintain.measure([language(str(at), modules[at], texts[at]) for at in texts])


def only_unit(language: type[File], text: str) -> Unit:
    [unit] = measured(language, {"a/lib": text}).files[0].units
    return unit


def rust_complexity(body: str) -> int:
    return only_unit(Rust, f"fn f() {{ {body} }}").complexity


def python_complexity(body: str) -> int:
    return only_unit(
        Python, "def f():\n" + "".join(f"    {line}\n" for line in body.split("\n"))
    ).complexity


def users(found: Measured) -> dict[str, int]:
    """How many files use something of each file, where any does."""
    return {
        weight.place: weight.number for weight in found.weights[maintain.USERS] if weight.number
    }


def shares(found: Measured, of: str) -> list[tuple[int, int]]:
    return [found.share(limit) for limit in MODEL if limit.of == of]


def test_comments_documentation_and_empty_lines_are_no_code():
    rust = """\
//! A crate.

/// A function.
/* A comment
   of two lines. */
fn f() -> &'static str {
    // Nothing.
    "text

    // in a string" // and a comment
}
"""
    [file] = measured(Rust, {"a/lib": rust}).files
    assert [line for line in file.lines if line] == [
        "fn f() -> &'static str {",
        '"text',
        '// in a string"',
        "}",
    ]
    python = '''\
"""A module
of two lines."""

X = 1  # A comment.
"""Says what X is."""


def f():
    """Does nothing."""
    return """text

    # in a string"""
'''
    [file] = measured(Python, {"a": python}).files
    assert [line for line in file.lines if line] == [
        "X = 1",
        "def f():",
        'return """text',
        '# in a string"""',
    ]


def test_a_unit_is_the_outermost_function_that_has_a_body():
    rust = """\
trait T {
    fn no_body(&self, x: u8);
    #[inline]
    fn given(&self) -> u8 {
        fn inner(a: u8, b: u8) -> bool { a > 1 && b > 1 }
        let closure = |x: u8| if x > 1 { 1 } else { 2 };

        closure(1)
    }
}
"""
    unit = only_unit(Rust, rust)
    assert (unit.name, unit.first, unit.lines, unit.parameters) == ("given", 4, 5, 0)
    assert unit.complexity == 3
    python = """\
class C:
    @property
    def outer(self):
        def inner(a, b):
            return a and b
        return inner

    def other(self): ...
"""
    outer, other = measured(Python, {"a": python}).files[0].units
    assert (outer.name, outer.first, outer.lines, outer.complexity) == ("outer", 3, 4, 2)
    assert (other.name, other.lines) == ("other", 1)


@pytest.mark.parametrize(
    ("body", "complexity"),
    [
        ("", 1),
        ("if a {} else {}", 2),
        ("if a {} else if b {}", 3),
        ("if let Some(x) = a && x > 1 {}", 3),
        ("let Some(x) = a else { return };", 2),
        ("while a || b {}", 3),
        ("for x in y {}", 2),
        ("loop {}", 1),
        ("a()?; b()?;", 1),
        ("match a { 1 => 2, _ => 3 }", 2),
        ("match a { 1 | 2 if b => 2, 3 => 4, _ => 3 }", 4),
        ("match a {}", 1),
        ("assert!(a && b || c, \"&& {}\", if d { 1 } else { 2 });", 4),
        ("matches!(a, Some(x) if x);", 2),
        ("vec![match a { 1 => 2, 2 => 3, _ => 4 }];", 3),
        ("call!(|| 1, move || 2, &&a, b);", 1),
        ("g(|| 1, &&a);", 1),
        ("impl A for B {}", 1),
    ],
)  # fmt: skip
def test_the_complexity_of_rust(body: str, complexity: int):
    assert rust_complexity(body) == complexity


@pytest.mark.parametrize(
    ("body", "complexity"),
    [
        ("pass", 1),
        ("if a:\n    pass\nelif b:\n    pass\nelse:\n    pass", 3),
        ("while a and b or c: pass", 4),
        ("for x in y: pass\nelse: pass", 2),
        ("try: pass\nexcept A: pass\nexcept* B: pass\nfinally: pass", 3),
        ("return a if b else c", 2),
        ("return [x for y in z for x in y if x if not y]", 5),
        ("return f'{a if b else c}'", 2),
        ("match a:\n    case 1 if b: pass\n    case 2: pass\n    case _: pass", 4),
        ("with a: assert b", 1),
        ("return lambda: a or b", 2),
    ],
)  # fmt: skip
def test_the_complexity_of_python(body: str, complexity: int):
    if "except*" in body:
        body = body.replace("except A: pass\n", "except* A: pass\n")
    assert python_complexity(body) == complexity


def test_self_and_cls_are_no_parameters():
    def count(language: type[File], text: str) -> int:
        return only_unit(language, text).parameters

    assert count(Rust, "impl A { fn f(&mut self, a: u8, (b, c): (u8, u8)) {} }") == 2
    assert count(Rust, "impl A { fn f(self: Box<Self>, #[cfg(x)] a: u8) {} }") == 1
    assert count(Python, "def f(self, a, /, b: int = 1, *args, c=2, **rest): ...") == 5
    assert count(Python, "def f(cls: type, *, a): ...") == 1
    assert count(Python, "def f(a, cls): ...") == 2


def test_tests_are_left_out():
    rust = """\
#[cfg(test)]
use b::Thing;
#[cfg(test)]
mod examples;
#[cfg(not(test))]
fn kept() {}
#[test]
fn a_test() {}
#[cfg(test)]
// A comment between.
#[allow(dead_code)]
mod inside {
    fn helper() {}
}
fn also_kept() {}
"""
    test = "fn a_test() {}"
    found = measured(
        Rust,
        {
            "a/lib": rust,
            "a/examples": test,
            "a/examples/more": test,
            "a/other/tests": test,
            "a/tests/one": test,
            "b/lib": "pub struct Thing;",
        },
    )
    assert [file.path for file in found.files] == ["crates/a/src/lib.rs", "crates/b/src/lib.rs"]
    assert [unit.name for unit in found.files[0].units] == ["kept", "also_kept"]
    assert found.files[0].lines[4] == "#[cfg(not(test))]"
    assert users(found) == {}


def test_a_dependency_counts_for_the_file_that_defines_the_name():
    library = """\
mod deep;
mod thing;
pub use deep::*;
pub use std::rc::Rc;
pub use thing::Thing;
"""
    found = measured(
        Rust,
        {
            "a/lib": library,
            "a/thing": "pub struct Thing;",
            "a/deep": "mod deeper;\npub use deeper::Deep;\npub(crate) fn here() {}",
            "a/deep/deeper": "pub struct Deep;",
            "b/use": "use a::Thing;\nuse a::Deep;",
            "b/path": "fn f() -> a::Thing { a::Thing }",
            "b/outside": "use a::Rc;",
            "b/all": "use a::*;\nfn f(x: Thing) {}",
        },
    )
    assert users(found) == {
        # `Rc` is from outside, so the last file of ours counts, and `*` names the crate.
        "crates/a/src/lib.rs": 2,
        # The crate that passes it on, `use`, the path, and the word behind `*`.
        "crates/a/src/thing.rs": 4,
        "crates/a/src/deep.rs": 1,
        "crates/a/src/deep/deeper.rs": 2,
    }


def test_the_ways_to_name_something_in_rust():
    one = "pub fn one() {}\npub mod inner { pub fn two() {} }"

    def names_it(text: str) -> bool:
        found = measured(Rust, {"a/lib": "mod one;\nmod user;", "a/one": one, "a/user": text})
        return "crates/a/src/one.rs" in users(found)

    assert names_it("use crate::one::one;")
    assert names_it("use super::one;")
    assert names_it("use crate::{one::{self as other}};")
    assert names_it("fn f() { crate::one::one() }")
    assert names_it("fn f() { vec![super::one::one()]; }")
    assert names_it("fn f(x: Vec<crate::one::T>) {}")
    assert names_it("mod own { use super::super::one::inner::two; }")
    assert not names_it("// crate::one::one\nfn f() { one(); self::one::one(); std::one::one() }")
    assert not names_it("fn one() {}\nfn f(one: u8) { one; }")


def test_a_name_may_be_that_of_a_crate_or_module_too():
    found = measured(
        Rust,
        {
            "a/lib": "mod same;\npub use same::same;\nuse map::map;\nfn f() { map::x(); }",
            "a/same": "pub fn same() {}",
            "b/lib": "use a::same;",
        },
    )
    assert users(found) == {"crates/a/src/same.rs": 2}


def test_a_program_next_to_a_library_uses_it_from_outside():
    files = {"a/main": "mod thing;\nuse thing::Thing;", "a/thing": "pub struct Thing;"}
    assert users(measured(Rust, files)) == {"crates/a/src/thing.rs": 1}
    files = {**files, "a/lib": "mod thing;\npub use thing::Thing;", "a/main": "use a::Thing;"}
    assert users(measured(Rust, files)) == {"crates/a/src/thing.rs": 2}


def test_the_ways_to_import_something_in_python():
    found = measured(
        Python,
        {
            "__init__": "",
            "a/__init__": "from .one import One\nfrom ouroboros.a.two import *\n",
            "a/one": "class One: ...",
            "a/two": "class Two: ...",
            "b": "from ouroboros.a import One, Two",
            "c": "from ouroboros import a\nimport os.path",
            "d": "def f():\n    import ouroboros.a.one as x",
            "e/f": "from ..a.one import (  # Why.\n    One as Other,\n)\nfrom .. import b",
        },
    )
    assert users(found) == {
        "src/ouroboros/a/__init__.py": 1,
        "src/ouroboros/a/one.py": 4,
        "src/ouroboros/a/two.py": 2,
        "src/ouroboros/b.py": 1,
    }


def test_a_block_of_seven_lines_is_redundant_from_its_second_place_on():
    block = [f"const A{number}: u8 = {number};" for number in range(8)]
    six, seven = "\n".join(block[:6]), "\n\n    // Why.\n    ".join(block[:7])
    assert shares(measured(Rust, {"a/lib": six, "b/lib": six}), maintain.COPIED) == [(0, 12)]
    found = measured(Rust, {"a/lib": "\n".join(block), "b/lib": "use x::y;\n" + seven})
    assert shares(found, maintain.COPIED) == [(7, 16)]
    [copy] = found.copies
    assert (copy.path, copy.rows[0], copy.first) == (
        "crates/b/src/lib.rs",
        2,
        "crates/a/src/lib.rs:1",
    )


@pytest.mark.parametrize(("equal", "redundant"), [(13, 0), (14, 7), (15, 8), (21, 14)])
def test_no_line_is_in_both_places_of_a_block(equal: int, redundant: int):
    assert shares(measured(Rust, {"a/lib": "f!();\n" * equal}), maintain.COPIED) == [
        (redundant, equal)
    ]


def test_the_shares_of_units_are_of_the_lines_in_units():
    """Sixteen lines of one function and four of another; the constants are in none."""
    long = "fn long(a: u8, b: u8, c: u8) {\n" + "f();\n" * 14 + "}\n"
    short = "fn short() {\nif a {}\nif b {}\n}\n"
    found = measured(Rust, {"a/lib": "const A: u8 = 1;\n" * 5 + long + short})
    assert shares(found, maintain.SIZE) == [(16, 20), (0, 20), (0, 20)]
    assert shares(found, maintain.PARAMETERS) == [(16, 20), (0, 20), (0, 20)]
    assert shares(found, maintain.COMPLEXITY) == [(0, 20)] * 3
    assert shares(found, maintain.USERS) == [(0, 25)] * 3


def test_a_limit_is_missed_only_above_its_share():
    limit = next(limit for limit in MODEL if limit.of == maintain.COPIED)

    def missed(over: int) -> bool:
        weights = [maintain.Weight(over, 1, ""), maintain.Weight(1000 - over, 0, "")]
        return Measured([], [], {maintain.COPIED: weights}).missed(limit)

    assert not missed(58)
    assert missed(59)
