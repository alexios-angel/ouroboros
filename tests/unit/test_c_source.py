"""What the project file holds of a program that came as C source."""

import json
import os
import shutil
from pathlib import Path

import pytest
from tests.support import CORPUS, clang_tree

from ouroboros.core.io import BinaryBuffer
from ouroboros.db.program import LIBRARY, ProgramDB
from ouroboros.loaders.c_source import CSource, read_function, walk
from ouroboros.loaders.clang import CODE, GAP, TEXTS, Node, Unit
from ouroboros.loaders.common import LoaderError

needs_clang = pytest.mark.skipif(shutil.which("clang") is None, reason="needs clang")


def loaded(path: Path, flags: str = "") -> ProgramDB:
    """The project file of a program, made beside its source."""
    program = ProgramDB(path.with_suffix(".ouro"))
    program.set_meta("option.cflags", flags)
    with BinaryBuffer(path) as buf:
        CSource().load(buf, program)
    return program


MAIN = "int main(void) { return 0; }"


def written(folder: Path, source: str, flags: str = "") -> ProgramDB:
    (folder / "made.c").write_text(source)
    return loaded(folder / "made.c", flags)


def kept(folder: Path, name: str, tree: Node | None = None) -> ProgramDB:
    """A program loaded from the tree clang made of it."""
    (folder / name).write_text(json.dumps(tree or clang_tree(name)))
    return loaded(folder / name)


def bytes_of(program: ProgramDB, name: str) -> bytes:
    """The bytes of a function, which are its tree."""
    function = program.function_named(name)
    assert function is not None
    segment = program.segment_at(function.entry)
    assert segment is not None
    return program.read(function.entry, segment.size)


def nodes(tree: Node, kind: str) -> list[Node]:
    """What the nodes of a kind say, without what is inside them."""
    left_out = {"kind", "inner"}
    return [
        {key: held for key, held in node.items() if key not in left_out}
        for node, _ in walk(tree)
        if node.get("kind") == kind
    ]


def references(program: ProgramDB, name: str) -> list[tuple[str | None, str]]:
    """What a function names of the whole program, and how, in the order it does so."""
    start = program.function_named(name)
    assert start is not None
    found = program.xrefs_within(start.entry, start.entry + (1 << 24))
    return [(program.name_at(one.target), one.kind) for one in found]


@needs_clang
def test_a_function_is_its_tree_with_addresses_for_names(tmp_path: Path) -> None:
    source = "int count; int twice(int n) { return n + n; }"
    with written(tmp_path, source + " int main(void) { return twice((count)); }") as program:
        at = {symbol.name: symbol.address for symbol in program.symbols()}
        assert json.loads(bytes_of(program, "main")) == {
            "kind": "FunctionDecl",
            "name": "main",
            "type": "int (void)",
            "params": [],
            "inner": [
                {
                    "kind": "CompoundStmt",
                    "inner": [{"kind": "ReturnStmt", "inner": [called(at)]}],
                }
            ],
        }
        params = json.loads(bytes_of(program, "twice"))["params"]
        assert params == [{"kind": "ParmVarDecl", "local": 0, "name": "n", "type": "int"}]


def called(at: dict[str, int]) -> Node:
    """`twice(count)`."""
    callee = {"kind": "DeclRefExpr", "type": "int (int)", "at": at["twice"], "name": "twice"}
    count = {"kind": "DeclRefExpr", "type": "int", "at": at["count"], "name": "count"}
    return {
        "kind": "CallExpr",
        "type": "int",
        "inner": [
            {
                "kind": "ImplicitCastExpr",
                "castKind": "FunctionToPointerDecay",
                "type": "int (*)(int)",
                "inner": [callee],
            },
            {
                "kind": "ImplicitCastExpr",
                "castKind": "LValueToRValue",
                "type": "int",
                "inner": [count],
            },
        ],
    }


AROUND = """enum {{ A, B = 5 }}; struct s {{ int a, b; union {{ int c; float d; }}; }};
union u {{ int i; float f; }}; int f(int n, struct s *p) {{ {} }}"""


@needs_clang
@pytest.mark.parametrize(
    ("body", "kind", "held"),
    [
        ("return 7;", "IntegerLiteral", [{"type": "int", "value": 7}]),
        ("return '\\377';", "IntegerLiteral", [{"type": "int", "value": -1}]),
        ("return B;", "IntegerLiteral", [{"type": "int", "value": 5}]),
        ("return sizeof(long[3]);", "IntegerLiteral", [{"type": "unsigned long", "value": 24}]),
        ("return n > .1f;", "FloatingLiteral", [{"type": "float", "value": 0.10000000149011612}]),
        ("return ((n));", "ParenExpr", []),
        ("const int *q = &n;", "ImplicitCastExpr", []),
        (
            "char c = n; c *= 2;",
            "CompoundAssignOperator",
            [{"type": "char", "opcode": "*=", "done": "int"}],
        ),
        (
            "return p->b + (*p).c;",
            "MemberExpr",
            [
                {"type": "int", "isArrow": True, "name": "b"},
                {"type": "int", "isArrow": False, "name": "c"},
                {"type": "union s::(anonymous at ./made.c:1:41)", "isArrow": False}
                | {"name": "unnamed_2"},
            ],
        ),
        ("union u x = {.f = 1};", "InitListExpr", [{"type": "union u", "name": "f"}]),
        ("struct s x = {1};", "InitListExpr", [{"type": "struct s"}]),
        ('int x = {n}; char t[4] = {"abc"};', "InitListExpr", []),
        ("return n ?: 3;", "OpaqueValueExpr", [{"type": "int"}, {"type": "int"}]),
        ("return n ?: 3;", "DeclRefExpr", [{"type": "int", "local": 0}]),
        ("switch (n) { case 1: __attribute__((fallthrough)); case 2: ; }", "NullStmt", [{}, {}]),
        (
            'const char *a = "one", *b = "a long text by itself", *c = "one";',
            "StringLiteral",
            [
                {"type": "char[4]", "at": TEXTS},
                {"type": "char[22]", "at": TEXTS + GAP + 16},
                {"type": "char[4]", "at": TEXTS},
            ],
        ),
        ("return n++ + --n;", "UnaryOperator", [
            {"type": "int", "opcode": "++", "isPostfix": True},
            {"type": "int", "opcode": "--", "isPostfix": False},
        ]),
        (
            "switch (n) { case -1: case 2 ... 4: case B: ; }",
            "CaseStmt",
            [{"first": -1, "last": -1}, {"first": 2, "last": 4}, {"first": 5, "last": 5}],
        ),
        ("on: if (n) goto out; goto on; out: ;", "GotoStmt", [{"label": 1}, {"label": 0}]),
        ("on: if (n) goto out; goto on; out: ;", "LabelStmt", [{"label": 0}, {"label": 1}]),
    ],
)  # fmt: skip
def test_what_a_piece_of_a_tree_keeps(
    tmp_path: Path, body: str, kind: str, held: list[Node]
) -> None:
    with written(tmp_path, AROUND.format(body)) as program:
        assert nodes(json.loads(bytes_of(program, "f")), kind) == held


@needs_clang
def test_a_function_needs_no_declaration_to_be_called(tmp_path: Path) -> None:
    source = "f(n) { return __builtin_abs(n) + getpid(); } g() { return getpid(); }"
    with written(tmp_path, source) as program:
        assert references(program, "f") == [("__builtin_abs", "call"), ("getpid", "call")]
        assert references(program, "g") == [("getpid", "call")]
        given = {one.name: json.loads(one.signature or "") for one in program.functions()}
        assert given["__builtin_abs"]["param_sizes"] == {"0": 4}
        assert (given["getpid"]["params"], given["getpid"]["return_size"]) == (0, 4)


@needs_clang
def test_a_parameter_needs_no_name(tmp_path: Path) -> None:
    with written(tmp_path, "int f(int, int b) { return b; }") as program:
        params = json.loads(bytes_of(program, "f"))["params"]
        assert [(one["local"], one["name"]) for one in params] == [(0, ""), (1, "b")]


@needs_clang
def test_each_variable_of_a_function_has_a_number(tmp_path: Path) -> None:
    body = "int a = 1, b; { int a = n; b = a; } p = &(struct s){b}; return a + p->a;"
    with written(tmp_path, AROUND.format(body)) as program:
        tree = json.loads(bytes_of(program, "f"))
        assert [one["local"] for one in nodes(tree, "VarDecl")] == [2, 3, 4]
        assert [one["local"] for one in nodes(tree, "CompoundLiteralExpr")] == [5]
        assert [one["local"] for one in nodes(tree, "DeclRefExpr")] == [0, 3, 4, 1, 3, 2, 1]


@needs_clang
def test_what_a_function_declares_for_the_whole_file_is_not_its_own(tmp_path: Path) -> None:
    body = '__label__ on; struct s; enum { C = 7 }; _Static_assert(C == 7, ""); typedef int T;'
    body += " static T kept = 3; extern int far; extern int ask(T); on: ; T x = C;"
    with written(tmp_path, AROUND.format(body + " return kept + far + ask(x);")) as program:
        tree = json.loads(bytes_of(program, "f"))
        assert nodes(tree, "VarDecl") == [{"local": 2, "name": "x", "type": "int"}]
        assert nodes(tree, "IntegerLiteral") == [{"type": "int", "value": 7}]
        named = [("kept", "data"), ("far", "data"), ("ask", "call")]
        assert references(program, "f") == named
        ((kept,), (far,)) = (program.symbols_at(symbol.address) for symbol in program.symbols()
                             if symbol.name in ("kept", "far"))  # fmt: skip
        assert program.read_int(kept.address, 4) == 3
        assert (kept.source, far.source) == ("loader", LIBRARY)


@needs_clang
def test_a_static_variable_of_a_function_may_share_its_name(tmp_path: Path) -> None:
    source = "int kept = 1; int f(void) { static int kept = 2; return kept; }"
    with written(tmp_path, source) as program:
        at = {symbol.name: symbol.address for symbol in program.symbols()}
        assert [program.read_int(at[name], 4) for name in ("kept", "f_kept")] == [1, 2]
        assert references(program, "f") == [("f_kept", "data")]


@needs_clang
def test_a_part_of_a_loop_that_is_left_out_is_empty(tmp_path: Path) -> None:
    with written(tmp_path, AROUND.format("for (; n; ) n--;")) as program:
        parts = json.loads(bytes_of(program, "f"))["inner"][0]["inner"][0]["inner"]
        assert [bool(part) for part in parts] == [False, False, True, False, True]


@needs_clang
def test_what_the_text_alone_needs_changes_no_byte(tmp_path: Path) -> None:
    plain = AROUND.format('return n + sizeof "abc";')
    noted = AROUND.format('\n\n/* Four more. */ return (n) + (sizeof("a" "bc"));')
    (tmp_path / "noted").mkdir()
    with written(tmp_path, plain) as one, written(tmp_path / "noted", noted) as other:
        assert bytes_of(one, "f") == bytes_of(other, "f")


@needs_clang
def test_a_call_is_told_from_other_uses_of_a_name(tmp_path: Path) -> None:
    source = """int count; int twice(int n) { return n + n; }
    int ask(int (*how)(int), int n) { return how(n); }
    int main(void) { return (twice)(count) + ask(twice, (*twice)(1)); }"""
    with written(tmp_path, source) as program:
        assert references(program, "ask") == []
        assert references(program, "main") == [
            ("twice", "call"),
            ("count", "data"),
            ("ask", "call"),
            ("twice", "data"),
            ("twice", "data"),
        ]


TAKES = {
    "int f(void) { return 1; }": {"params": 0, "return_size": 4, "return_signed": True},
    "unsigned char f(void *p) { return !p; }": {
        "params": 1,
        "param_sizes": {"0": 8},
        "return_size": 1,
        "return_signed": False,
    },
    "float f(double x, char c, float y) { return x; }": {
        "params": 3,
        "param_sizes": {"0": 8, "1": 1, "2": 4},
        "reals": [0, 2],
        "return_size": 4,
        "return_signed": False,
        "returns_real": True,
    },
    "long double f(long double x) { return x; }": {
        "params": 1,
        "param_sizes": {"0": 10},
        "reals": [0],
        "return_size": 10,
        "return_signed": False,
        "returns_real": True,
    },
    # A structure goes by the address of a copy, and comes back where the first argument says.
    "struct s { long a, b, c; } f(struct s x) { return x; }": {
        "params": 2,
        "returns": False,
        "param_sizes": {"0": 8, "1": 8},
    },
    # With no prototype, a value is passed as C widens it.
    "f(a, b, c) char a; float b; long c; { return a; }": {
        "params": 3,
        "param_sizes": {"0": 4, "1": 8, "2": 8},
        "reals": [1],
        "return_size": 4,
        "return_signed": True,
    },
    # Before C had `void`, this was how a function was written that gives nothing.
    "f(n) { n = 1; }": {"params": 1, "returns": False, "param_sizes": {"0": 4}},
    "main() { }": {"params": 0, "return_size": 4, "return_signed": True},
}


@needs_clang
@pytest.mark.parametrize("source", TAKES)
def test_what_a_function_takes_and_gives(tmp_path: Path, source: str) -> None:
    with written(tmp_path, source) as program:
        (function,) = program.functions()
        assert (
            json.loads(function.signature or "")
            == {
                "returns": True,
                "param_sizes": {},
            }
            | TAKES[source]
        )


@needs_clang
def test_a_function_of_another_file_has_a_name_and_a_signature(tmp_path: Path) -> None:
    source = "int printf(const char *, ...); int unused(void); extern int left;"
    with written(tmp_path, source + ' int main(void) { return printf("hi"); }') as program:
        assert {symbol.name for symbol in program.symbols()} == {"main", "printf", "text_0"}
        said = {function.name: function for function in program.functions()}
        assert said.keys() == {"main", "printf"}
        assert (said["printf"].thunk, said["main"].thunk) == ("printf", None)
        taken = json.loads(said["printf"].signature or "")
        assert (taken["params"], taken["param_sizes"]) == (1, {"0": 8})
        segment = program.segment_at(said["printf"].entry)
        assert segment is not None
        assert segment.executable


TIGHT = "struct s { char a; int b; } __attribute__((packed));"


REFUSED = {
    "int f(int n) { int a[n][n]; return a[0][0]; }": "the type `int[n][n]` is not read",
    "int g(void); int f(int n) { int a[g()]; return a[0]; }": "the type `int[g()]` is not read",
    "int h(int n, ...) { return n; } int (*f(void))(int, ...) { return h; }": (
        "`h`, which takes varying arguments, is not only called"
    ),
    "int h(int n, ...) { return n; } long double q; int f(void) { return h(1, q); }": (
        "a `long double` among varying arguments"
    ),
}


@needs_clang
@pytest.mark.parametrize("source", REFUSED)
def test_what_would_be_read_wrong_is_refused(tmp_path: Path, source: str) -> None:
    with written(tmp_path, source) as program:
        assert json.loads(bytes_of(program, "f")).get("why") == REFUSED[source]


@needs_clang
def test_a_function_that_cannot_be_read_says_why_and_stops_no_other(tmp_path: Path) -> None:
    source = TIGHT + " int f(void) { return sizeof(struct s); } int g(void) { return f(); }"
    with written(tmp_path, source) as program:
        why = "where the members of `struct s` lie is not known"
        assert json.loads(bytes_of(program, "f")) == {"kind": "Unread", "name": "f", "why": why}
        assert [function.signature is None for function in program.functions()] == [True, False]
        assert references(program, "g") == [("f", "call")]


def test_a_function_nested_too_deeply_says_so() -> None:
    held: Node = {"kind": "NullStmt"}
    for _ in range(20_000):
        held = {"kind": "CompoundStmt", "inner": [held]}
    node = {"kind": "FunctionDecl", "type": {"qualType": "void (void)"}, "inner": [held]}
    tree = read_function(Unit(functions={"f": node}), "f")
    assert tree == {"kind": "Unread", "name": "f", "why": "it is nested too deeply to follow"}


HEADER = """static int called(int n) { return n; }
static int used(int n) { return called(n); }
static int named(int n) { return n; }
static int unused(int n) { return called(n); }
"""


@needs_clang
@pytest.mark.parametrize("kind", ["c", "i"])
@pytest.mark.parametrize(
    "name", ["../other/text", "{}/other/text", "link", "marked.h", ".kept/text"]
)
def test_no_private_file_becomes_part_of_a_program(tmp_path: Path, name: str, kind: str) -> None:
    folder = tmp_path / "program"
    for place in (tmp_path / "other", folder / ".kept"):
        place.mkdir(parents=True)
        (place / "text").write_text('"private"')
    (folder / "link").symlink_to("../other/text")
    # Clang itself takes what this one includes for a header of the system.
    (folder / "marked.h").write_text('#pragma GCC system_header\n#include "../other/text"\n')
    source = folder / f"made.{kind}"
    source.write_text(f'const char *kept =\n#include "{name.format(tmp_path)}"\n;{MAIN}')
    with pytest.raises(LoaderError, match="hidden or outside its folder"):
        loaded(source)


@needs_clang
def test_a_program_may_include_all_that_lies_below_its_folder(tmp_path: Path) -> None:
    names = ["a b.h", "#.h", "$(a).h", "deep/er.h", "deep/../last.h"]
    (tmp_path / "deep").mkdir()
    for name in names:
        (tmp_path / name).write_text("")
    source = "".join(f'#include "{name}"\n' for name in names)
    with written(tmp_path, f"{source}#include <stddef.h>\n{MAIN}") as program:
        assert program.function_named("main") is not None


@needs_clang
@pytest.mark.skipif(os.sep == "\\", reason="no name of a file can have a backslash there")
@pytest.mark.parametrize("name", ['"a\\b/../../text"', '<R"(a:\nb)"/text>'])
def test_a_file_that_clang_gives_another_name_is_not_taken(tmp_path: Path, name: str) -> None:
    """It says of the first `a/b/../../text`, and of the second `a` and `b)"/text`."""
    folder = tmp_path / "program"
    for place in ("a\\b", "a/b", 'b)"', 'R"(a:\nb)"'):
        (folder / place).mkdir(parents=True)
    for file in (tmp_path / "text", folder / "text", folder / 'b)"/text', folder / 'R"(a'):
        file.write_text('"which one?"')
    (folder / 'R"(a:\nb)"/text').symlink_to("../../text")
    with pytest.raises(LoaderError, match="hidden or outside its folder"):
        written(folder, f"const char *kept =\n#include {name}\n;{MAIN}", "-I.")


@needs_clang
def test_of_a_header_only_what_is_used_is_read(tmp_path: Path) -> None:
    (tmp_path / "headers").mkdir()
    (tmp_path / "headers" / "made.h").write_text(HEADER)
    source = "#include <made.h>\nint (*how)(int) = named; static int own(void) { return 1; }"
    source += " int main(void) { return used(1); }"
    with written(tmp_path, source, f"-I'{tmp_path / 'headers'}'") as program:
        assert {one.name for one in program.functions()} == {
            "called", "used", "named", "own", "main",
        }  # fmt: skip


def test_a_tree_is_read_where_there_is_no_clang(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with kept(tmp_path, "old") as program:
        names = {one.name for one in program.functions() if one.thunk is None}
        assert names == {"joined", "counted", "twice", "next", "mixed", "main"}
    # Clang writes whole paths where it was given one, for what is not of a header as well.
    whole = json.loads(json.dumps(clang_tree("old")).replace('"./old.c"', '"/some/where/old.c"'))
    with kept(tmp_path, "whole", whole) as program:
        assert names == {one.name for one in program.functions() if one.thunk is None}


@needs_clang
def test_a_source_may_have_been_preprocessed(tmp_path: Path) -> None:
    (tmp_path / "made.i").write_text("int f(void) { return 1; }")
    with loaded(tmp_path / "made.i") as program:
        assert nodes(json.loads(bytes_of(program, "f")), "ReturnStmt") == [{}]


@needs_clang
def test_a_program_is_the_same_from_its_source_and_from_its_tree(tmp_path: Path) -> None:
    (tmp_path / "source").mkdir()
    shutil.copy(CORPUS / "src" / "source" / "objects.c", tmp_path / "source")
    with loaded(tmp_path / "source" / "objects.c") as source, kept(tmp_path, "objects") as tree:
        for table in ("segments", "block_bytes", "symbols", "functions", "xrefs", "strings"):
            ours = source.execute(f"SELECT * FROM {table}").fetchall()
            assert ours == tree.execute(f"SELECT * FROM {table}").fetchall()
            assert ours


@needs_clang
def test_what_is_said_of_the_program_as_a_whole(tmp_path: Path) -> None:
    source = "typedef int T; struct s { T a; }; int first(void) { return 0; }"
    (tmp_path / "part").mkdir()
    with (
        written(tmp_path, source + " int main(void) { return 0; }") as program,
        written(tmp_path / "part", source) as part,
    ):
        whole = {"format": "c", "frontend": "c", "language": "x86:LE:64:default", "os": "linux"}
        whole |= {"compiler": "gcc", "pointer_size": 8, "base": CODE}
        assert {key: program.meta(key) for key in whole} == whole
        types = json.loads(program.meta("c.types"))
        assert types["names"]["T"] == "int"
        assert types["records"] == {"struct s": [["a", "int", None]]}
        entries = [program.meta("entry"), part.meta("entry")]
        assert [program.name_at(entries[0]), part.name_at(entries[1])] == ["main", "first"]
        assert [name for _, name in program.entries()] == ["first", "main"]
        holder = program.function_containing(entries[0] + len(bytes_of(program, "main")) - 1)
        assert holder == program.function_named("main")
        assert program.function_containing(entries[0] + len(bytes_of(program, "main"))) is None


@needs_clang
def test_what_an_object_holds_is_in_the_memory_of_the_program(tmp_path: Path) -> None:
    source = """int zeros[4], count = 3; const int limit = 9;
    char *text = "caf\\351", *two = "a\\0b"; int main(void) { return count + limit; }"""
    with written(tmp_path, source) as program:
        at = {symbol.name: symbol.address for symbol in program.symbols()}
        assert [program.read_int(at[name], 4) for name in ("zeros", "count", "limit")] == [0, 3, 9]
        parts = {one.name: one for one in program.segments()}
        named = ("zeros", "count", "limit", "text", "main")
        assert [parts[name].writable for name in named] == [True, True, False, True, False]
        assert [name for name in named if parts[name].executable] == ["main"]
        texts = [program.read_int(at[name], 8) or 0 for name in ("text", "two")]
        assert [program.name_at(text) for text in texts] == ["text_0", "text_1"]
        assert [program.string_at(text) for text in texts] == ["caf\u00e9", None]
        assert program.read(texts[1], 4) == b"a\0b\0"


@pytest.mark.parametrize(
    ("name", "held", "sure"),
    [
        ("x.c", b"int x;", 80),
        ("x.i", b"int x;", 80),
        ("x.json", b'{\n  "id": "0x1",\n  "kind": "TranslationUnitDecl",', 90),
        ("x.json", b'{"kind": "FunctionDecl"}', 0),
        ("x.py", b"x = 1", 0),
    ],
)
def test_a_file_is_known_by_its_name_or_by_how_a_tree_begins(
    name: str, held: bytes, sure: int
) -> None:
    assert CSource().sniff(BinaryBuffer.from_bytes(held, name)) == sure


@needs_clang
@pytest.mark.parametrize(
    ("source", "why"),
    [
        ("int f(void);", "no function in it has a body"),
        (TIGHT + " struct s x; int f(void) { return 1; }", "`struct s` lie is not known"),
        ("int x = 0 && 1 / 0; int f(void) { return 1; }", "`x` starts as: a division by zero"),
        ("int f(void) { return y; }", "undeclared identifier 'y'"),
    ],
)
def test_a_program_that_cannot_be_loaded_says_why(tmp_path: Path, source: str, why: str) -> None:
    with pytest.raises(LoaderError, match=why):
        written(tmp_path, source)


def test_an_initializer_nested_too_deeply_says_so(tmp_path: Path) -> None:
    kind = '"type": {"qualType": "int"}'
    held = f'{{"kind": "UnaryOperator", "opcode": "-", {kind}, "inner": [' * 5_000
    held += f'{{"kind": "IntegerLiteral", "value": "1", {kind}}}' + "]}" * 5_000
    body = {"kind": "FunctionDecl", "id": "2", "name": "f", "type": {"qualType": "void (void)"}}
    body |= {"inner": [{"kind": "CompoundStmt"}]}
    declared = {"kind": "VarDecl", "id": "1", "name": "x", "init": "c", "type": {"qualType": "int"}}
    tree = json.dumps({"inner": [declared | {"inner": ["held"]}, body]})
    (tmp_path / "deep").write_text(tree.replace('"held"', held))
    with pytest.raises(LoaderError, match="nested too deeply to follow"):
        loaded(tmp_path / "deep")
