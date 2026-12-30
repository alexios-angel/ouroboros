"""The meanings behind the maintainability score, on small sources with a known answer."""

from __future__ import annotations

from pathlib import Path

import pygit2
import pytest
from tools import maintain
from tools.maintain import MODEL, File, Measured, Python, Rust, Unit


def measured(language: type[File], sources: dict[str, str]) -> Measured:
    """The numbers of made-up files: `a/b` is the file `b` of the crate or package `a`."""
    texts = {}
    for name, text in sorted(sources.items()):
        crate, _, rest = name.partition("/")
        path = f"src/ouroboros/{name}.py" if language is Python else f"crates/{crate}/src/{rest}.rs"
        texts[Path(path)] = text.encode()
    return maintain.measure(maintain.files_of(texts, language))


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


@pytest.mark.parametrize(
    ("path", "language"),
    [
        ("crates/a/src/lib.rs", Rust),
        ("crates/a/src/b/c.rs", Rust),
        ("crates/a/src/b.py", None),
        ("crates/a/tests/b.rs", None),
        ("crates/a/b/src/c.rs", None),
        ("src/ouroboros/a.py", Python),
        ("src/ouroboros/a/b.pyi", Python),
        ("src/ouroboros/a.rs", None),
        ("src/other/a.py", None),
        ("tools/a.py", None),
    ],
)
def test_a_file_is_of_the_language_whose_folder_it_is_in(path: str, language: type[File] | None):
    assert [one for one in (Rust, Python) if one.owns(Path(path))] == [language] * bool(language)


def functions(**lines: int) -> str:
    """Functions in Rust, each with its number of lines. No line but the last is there twice."""
    texts = []
    for name, count in lines.items():
        body = "".join(f"{name}({number});\n" for number in range(count - 2))
        texts.append(f"fn {name}() {{\n{body}}}\n")
    return "".join(texts)


def commit(tree: Path, files: dict[str, str]) -> None:
    """Write some files and commit all that is in `tree`."""
    for name, text in files.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text)
    repository = pygit2.init_repository(str(tree))
    repository.index.add_all()
    somebody = pygit2.Signature("Somebody", "nobody@example.com")
    has = repository.index.write_tree()
    before = [] if repository.head_is_unborn else [repository.head.target]
    repository.create_commit("HEAD", somebody, somebody, "a tree", has, before)


def told(tree: Path, capsys: pytest.CaptureFixture[str], *since: str) -> tuple[int, str]:
    """What the program says of the changes since a commit, and how it ends."""
    ended = maintain.main(["--root", str(tree), "--since", *since])
    return ended, capsys.readouterr().out


def test_what_a_change_makes_worse_is_told(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """The function is in a file of its own that nobody has told git of."""
    commit(tmp_path, {"crates/a/src/lib.rs": functions(old=16, one=3, two=3)})
    (tmp_path / "crates/a/src/new.rs").write_text(functions(new=16))
    said = """\
Rust: lines of a unit over 15: 72.73 % -> 84.21 %, at most 48.0 %, WORSE
     +16  crates/a/src/new.rs new: 16
WORSE than at HEAD
"""
    assert told(tmp_path, capsys) == (1, said)


@pytest.mark.parametrize(
    ("lines", "said"),
    [
        ({"old": 16, "one": 3, "two": 3}, ""),
        # Another place in the file.
        ({"one": 3, "two": 3, "old": 16}, ""),
        ({"old": 16, "one": 3, "two": 3, "three": 3, "four": 3}, "72.73 % -> 57.14 %"),
        # As many lines are too many as before, and there are less of the others.
        ({"old": 16, "one": 3}, "72.73 % -> 84.21 %"),
        # More are, and there are more of the others too.
        ({"old": 16, "new": 16, "one": 10, "two": 10, "three": 10}, "72.73 % -> 51.61 %"),
    ],
)
def test_what_a_change_does_not_make_worse(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], lines: dict[str, int], said: str
):
    commit(tmp_path, {"crates/a/src/lib.rs": functions(old=16, one=3, two=3)})
    (tmp_path / "crates/a/src/lib.rs").write_text(functions(**lines))
    before = f"Rust: lines of a unit over 15: {said}, at most 48.0 %\n" if said else ""
    assert told(tmp_path, capsys) == (0, f"{before}NOT WORSE than at HEAD\n")


def test_a_change_is_what_came_after_the_commit(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    commit(tmp_path, {"crates/a/src/lib.rs": functions(one=3)})
    commit(tmp_path, {"crates/a/src/lib.rs": functions(one=3, new=16)})
    assert told(tmp_path, capsys) == (0, "NOT WORSE than at HEAD\n")
    ended, said = told(tmp_path, capsys, "HEAD~1")
    assert (ended, said.splitlines()[-1]) == (1, "WORSE than at HEAD~1")


def test_a_number_that_is_printed_as_before_is_no_worse():
    def measured_with(over: int) -> Measured:
        weights = [maintain.Weight(over, 16, "a"), maintain.Weight(5000, 1, "b")]
        return Measured([], [], {maintain.SIZE: weights})

    limit = next(limit for limit in MODEL if limit.of == maintain.SIZE)
    worse = [
        maintain.Change(Rust, measured_with(5000), measured_with(over)).is_worse(limit)
        for over in (5001, 5010)
    ]
    assert worse == [False, True]


def test_a_file_that_two_trees_have_is_read_once():
    paths = [Path("crates/a/src/b.rs"), Path("crates/a/src/a.rs")]
    before = maintain.files_of({paths[0]: b"fn b() {}"}, Rust)
    after = maintain.files_of({paths[0]: b"fn b() {}", paths[1]: b"fn a() {}"}, Rust)
    assert [file.path for file in after] == ["crates/a/src/a.rs", "crates/a/src/b.rs"]
    assert after[1] is before[0]


def test_who_uses_a_file_now_is_told(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    users = {f"crates/a/src/user{number}.rs": "use super::Thing;" for number in range(10)}
    library = "pub struct Thing;\nstruct Other;\nstruct Third;"
    commit(tmp_path, {"crates/a/src/lib.rs": library, **users})
    (tmp_path / "crates/a/src/another.rs").write_text("use super::Thing;")
    said = """\
Rust: users of a module over 10: 0.00 % -> 21.43 %, at most 9.7 %, WORSE
      +3  crates/a/src/lib.rs: 11, now also by crates/a/src/another.rs
WORSE than at HEAD
"""
    assert told(tmp_path, capsys) == (1, said)


def test_of_the_python_every_number_matters(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """Of the Rust only those that miss their limit do."""
    python, rust = "def short(a): ...\n" * 9, "fn short(a: A) {}\n" * 9
    commit(tmp_path, {"src/ouroboros/a.py": python, "crates/a/src/lib.rs": rust})
    (tmp_path / "crates/a/src/lib.rs").write_text(f"{rust}fn wide(a: A, b: B, c: C) {{}}\n")
    assert told(tmp_path, capsys) == (0, "NOT WORSE than at HEAD\n")
    (tmp_path / "src/ouroboros/a.py").write_text(f"{python}def wide(a, b, c): ...\n")
    said = """\
Python: parameters of a unit over 2: 0.00 % -> 10.00 %, at most 15.4 %, WORSE
      +1  src/ouroboros/a.py wide: 3
WORSE than at HEAD
"""
    assert told(tmp_path, capsys) == (1, said)
