"""What is read of the tree clang makes of a C file: its types, its objects, its functions."""

import json
import math
import random
import shutil
import struct
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest
from tests.support import C_FIXTURES, clang_tree

from ouroboros.loaders.c_types import CTypeError
from ouroboros.loaders.clang import (
    GAP,
    Node,
    Unit,
    characters,
    children,
    fill_places,
    place_of,
    tree_of,
)
from ouroboros.loaders.common import LoaderError

needs_clang = pytest.mark.skipif(shutil.which("clang") is None, reason="needs clang")
needs_gcc = pytest.mark.skipif(shutil.which("gcc") is None, reason="needs gcc")


def laid_out(tree: Node) -> Unit:
    """A program with everything its objects hold when it starts."""
    fill_places(tree)
    unit = Unit()
    for node in children(tree):
        unit.declare(node)
    unit.lay_out()
    unit.fill_in()
    return unit


def written(folder: Path, source: str, flags: str = "", name: str = "made.c") -> Unit:
    (folder / name).write_text(source)
    return laid_out(tree_of(folder / name, flags))


@pytest.fixture(scope="module")
def unit() -> Unit:
    return laid_out(clang_tree("objects"))


def whole(size: int, *values: int) -> bytes:
    """Numbers of `size` bytes, one after the other."""
    return b"".join((value % (1 << 8 * size)).to_bytes(size, "little") for value in values)


def ten(held: str) -> bytes:
    """A `long double` in memory: ten bytes, with room for sixteen."""
    return bytes.fromhex(held).ljust(16, b"\0")


STARTS = {
    "count": b"",
    "limit": whole(4, 17),
    "under": whole(4, -6),
    "asked": whole(4, 4),
    "bytes": whole(1, 1, 0, 0, 255, 44),
    "word": b'a\tbAA"\\\0',
    "room": b"abc\0\0\0\0\0",
    "exact": b"xyz",
    "halves": struct.pack("<4d", 0.5, 0, 1000, -2),
    "third": struct.pack("<f", 1 / 3),
    "numbers": whole(8, 0, 0, 7, 8, 9),
    "apart": whole(8, 5),
    "between": whole(8, 3),
    "made": whole(4, ord("m"), 10),
    "one": whole(4, 1),
    "half": struct.pack("<f", 0.5),
    # Each member begins where the last one ends, but for a width of nothing, which ends an `int`.
    "packed": whole(4, 5 | 17 << 3, 13),
    "cut": whole(2, 70000),
    "truth": b"\1",
    "wide": whole(4, 0x68, 0xE9, 0x4E2D, 0x61, 0x62, 0x63, 0),
    "pair": whole(2, 0xD83D, 0xDE00, 0x78, 0),
    "far": whole(8, 5_000_000_000),
    "below": whole(8, -1),
    "noted": whole(4, 1),
    "shared": whole(8, 0xFFFFD | 5 << 20 | 0x1FE << 32 | 7 << 48),
    "endless": struct.pack("<d", math.inf),
    "tenth": struct.pack("<d", 0.1),
    "least": struct.pack("<d", 5e-324),
    "over": struct.pack("<f", math.inf),
    "shifted": whole(4, 52),
    "later": whole(4, 5),
}


def test_an_object_holds_what_its_initializer_says(unit: Unit) -> None:
    assert {name: unit.objects[name].data for name in STARTS} == STARTS


def test_a_pointer_holds_the_address_of_what_its_initializer_names(unit: Unit) -> None:
    at = {name: held.address for name, held in unit.objects.items()}
    text = unit.texts[b"text and more\0"]
    given = {
        "text": [text],
        "part": [text + 5],
        "middle": [at["numbers"] + 16],
        "past": [at["numbers"] + 40],
        "counted": [at["numbers"] - 8],
        "turned": [at["numbers"] + 8],
        "forward": [at["numbers"] + 24],
        "arrow": [at["first"] + 8],
        "around": [at["last"] + 8],
        "third_of_wide": [at["wide"] + 8],
        "last": [0, 4, -5, unit.texts[b"last\0"]],
        "first": [at["last"], 0, 1 << 40, unit.texts[b"first\0"]],
        "list": [at["first"]],
        "where": [at["first"]],
        "inside": [at["first"] + 16],
        "steps": [unit.places[name] for name in ("doubled", "squared", "doubled")],
    }
    held = {name: unit.objects[name].data for name in given}
    assert held == {name: whole(8, *values) for name, values in given.items()}
    ((unnamed,),) = [struct.unpack("<Q", unit.objects["unnamed"].data or b"")]
    assert [one.data for one in unit.objects.values() if one.address == unnamed] == [
        whole(4, 4, 5, 6)
    ]


def test_an_array_that_starts_as_a_text_needs_no_text_beside_it(unit: Unit) -> None:
    assert b"abc\0" not in unit.texts
    assert unit.used == {"doubled", "squared"}


def test_an_object_of_another_file_has_a_name_and_nothing_else(unit: Unit) -> None:
    environ = unit.objects["environ"]
    assert (environ.outside, environ.address, environ.data) == (True, 0, None)
    assert not unit.objects["later"].outside
    assert unit.address_named("environ") == environ.address != 0
    assert "printf" in unit.outside
    assert "main" not in unit.outside


@needs_clang
def test_only_what_never_changes_cannot_be_written(tmp_path: Path) -> None:
    unit = written(
        tmp_path,
        "const int number = 1, list[2]; typedef const int K; K named = 1;"
        " const struct s { char *text; } kept; const char *text, *texts[2];"
        " const volatile int seen = 1; extern const int elsewhere, later; const int later = 1;"
        " extern const int later;",
    )
    fixed = {name for name, held in unit.objects.items() if not held.writable}
    assert fixed == {"number", "list", "named", "kept", "later"}


def assert_apart(unit: Unit) -> None:
    """That what lies before an object and past its end is no other object's."""
    held = sorted((one.address, one.size) for one in unit.objects.values() if one.address)
    assert all(start % 16 == 0 and size for start, size in held)
    room = [(after - start - size, size) for (start, size), (after, _) in pairwise(held)]
    assert all(left >= max(GAP, size) for left, size in room)
    texts = sorted((start, len(data)) for data, start in unit.texts.items())
    assert all(after - start - size >= GAP for (start, size), (after, _) in pairwise(texts))


def test_objects_lie_apart(unit: Unit) -> None:
    assert sum(1 for one in unit.objects.values() if one.address) > len(STARTS)
    assert_apart(unit)


@needs_clang
def test_a_big_object_and_one_of_no_size_lie_apart_too(tmp_path: Path) -> None:
    source = 'char big[1 << 20], *one = "fifteen letters", *two = "x"; extern int none[];'
    unit = written(tmp_path, source + " int *to = none; struct {} empty; int after;")
    assert_apart(unit)


@needs_clang
def test_each_function_has_a_place_of_its_own(tmp_path: Path) -> None:
    unit = written(
        tmp_path,
        "int a(void), b(void), a(void), e(void); int c(void) { return 1; }"
        " int d(void) { return 2; } int c(void); int e(void) { return 3; }",
    )
    assert len(set(unit.places.values())) == len("abcde")
    assert (unit.outside.keys(), unit.functions.keys()) == ({"a", "b"}, {"c", "d", "e"})


def test_a_declaration_is_known_by_the_file_and_the_line_it_is_on() -> None:
    functions = laid_out(clang_tree("old")).functions
    lines = C_FIXTURES["old"].read_text().splitlines()
    assert len(functions) == 6
    for name, node in functions.items():
        place = place_of(node)
        assert place["file"] == "./old.c"
        assert lines[place["line"] - 1].startswith(f"{name}(")


@pytest.mark.parametrize(
    ("quoted", "held"),
    [
        ('""', []),
        ('"a\\tb\\001\\351\\"\\\\"', [97, 9, 98, 1, 233, 34, 92]),
        ('"\\a\\b\\f\\v\\r\\n"', [7, 8, 12, 11, 13, 10]),
        ('"\\0011"', [1, 49]),
        ('L"\\x4E2D""abc"', [0x4E2D, 97, 98, 99]),
        ('u"\\u00E9\\U0001F600x"', [0xE9, 0x1F600, 120]),
        ('u8"\\303\\251"', [195, 169]),
        ('U"\\U0001F600"', [0x1F600]),
        ('L"\\x1F600x"', [0x1F600, 120]),
    ],
)
def test_the_characters_of_a_text(quoted: str, held: list[int]) -> None:
    assert characters(quoted) == held


@needs_clang
@pytest.mark.parametrize(
    ("source", "held"),
    [
        ("extern int x = 5;", whole(4, 5)),
        ("int x = 5; extern int x;", whole(4, 5)),
        ("int x[2] = {1, 2}; extern int x[];", whole(4, 1, 2)),
        ('char x[2] = "xyz";', b"xy"),
        ('char x[8] = ("abc");', b"abc\0\0\0\0\0"),
        ('char x[8] = {"abc"};', b"abc\0\0\0\0\0"),
        ('char x[2][3] = {{"p"}, "qr"};', b"p\0\0qr\0"),
        ("struct s { int a, b; } x = (struct s){1, 2};", whole(4, 1, 2)),
        ("int x[] = (int[]){1, 2};", whole(4, 1, 2)),
        ("int x = {3};", whole(4, 3)),
        ("int x = {};", whole(4, 0)),
        ("union { int i; float f; } x = {};", whole(4, 0)),
        ("enum { A = 3 }; int x = A;", whole(4, 3)),
        ("int x = (int){3};", whole(4, 3)),
        ("int x = _Generic(1.0, int: 1, double: 2, default: 3);", whole(4, 2)),
        ("double x = (float)0.1;", struct.pack("<d", *struct.unpack("<f", b"\xcd\xcc\xcc\x3d"))),
        ("long double x = 0.1L;", ten("cdccccccccccccccfb3f")),
        ("long double x = 0.1L + 0.0L;", ten("cdccccccccccccccfb3f")),
        (
            "long double x = 1 / 3.0L * -1e4000L / 1e4000L;",
            ten("abaaaaaaaaaaaaaafdbf"),
        ),
        ("double x = 0.1L;", struct.pack("<d", 0.1)),
        ("int x = (1, 2);", whole(4, 2)),
        ("int a[3]; long x = (a, 3);", whole(8, 3)),
        ("unsigned long x = sizeof(struct {}) + sizeof(void) + sizeof(int (void));", whole(8, 2)),
        (
            "struct { int k; union { int i; char c; }; union { int j; char d; }; }"
            " x = {1, {2}, {3}};",
            whole(4, 1, 2, 3),
        ),
        ("typedef struct a { int n; } b; struct b { long n; } x = {7};", whole(8, 7)),
    ],
)
def test_the_less_common_ways_to_say_what_an_object_holds(
    tmp_path: Path, source: str, held: bytes
) -> None:
    assert written(tmp_path, source).objects["x"].data == held


@needs_clang
def test_an_address_may_stand_in_brackets(tmp_path: Path) -> None:
    unit = written(tmp_path, "int a[3], *x = &(a[1]), *y = (a) + 2;")
    at = unit.objects["a"].address
    assert [unit.objects[name].data for name in "xy"] == [whole(8, at + 4), whole(8, at + 8)]


@needs_clang
@pytest.mark.parametrize(
    ("source", "why"),
    [
        ("struct s { char a; int b; } __attribute__((packed)) x;", "`struct s` lie"),
        ("struct s { char a; int b __attribute__((aligned(16))); } x;", "`struct s` lie"),
        ("typedef int far __attribute__((aligned(16))); struct s { far a; } x;", "`struct s` lie"),
        ("#pragma pack(1)\nstruct s { char a; int b; } x;", "`struct s` lie"),
        ('struct s { int n; char text[]; } x = {3, "abc"};', "`x` starts as: .* length"),
        ("int x = 1 << 200;", "`x` starts as: a shift by 200"),
        ("int x = 1 << -1;", "`x` starts as: a shift by -1"),
        ("const int n = 3; int x = n;", "`x` starts as: the value of a DeclRefExpr"),
        ("int x = 0 && 1 / 0;", "`x` starts as: a division by zero"),
        ("long x = 1.0 / 0;", "`x` starts as: inf as a whole number"),
        ("union u { float f; } x = (union u)2.5f;", "`x` starts as: a structure"),
        ("int f(int n) { return n; }\nenum { A = __builtin_popcount(3) };", "a CallExpr"),
    ],
)
def test_what_cannot_be_laid_out_is_refused_by_name(tmp_path: Path, source: str, why: str) -> None:
    with pytest.raises(CTypeError, match=why):
        written(tmp_path, source)


@needs_clang
def test_a_structure_that_cannot_be_laid_out_stops_nothing_that_does_not_need_it(
    tmp_path: Path,
) -> None:
    unit = written(
        tmp_path,
        "typedef struct { char a; int b; } __attribute__((packed)) tight;"
        " struct holds { struct { int c; } in; tight *to; } x = {{5}};",
    )
    assert unit.objects["x"].data == whole(8, 5, 0)


def test_one_name_for_two_types_is_refused() -> None:
    """Each of two functions can have a type of one name, and clang writes only that name."""
    unit = Unit()
    named = {"kind": "TypedefDecl", "id": "1", "name": "T", "type": {"qualType": "int"}}
    record = {"kind": "RecordDecl", "id": "2", "name": "s", "tagUsed": "struct"}
    member = {"kind": "FieldDecl", "id": "3", "name": "n", "type": {"qualType": "int"}}
    record |= {"completeDefinition": True, "inner": [member]}
    for one in (named, record, named, record):
        unit.declare(one, "f")
    with pytest.raises(CTypeError, match="two types are called `T`"):
        unit.declare(named | {"type": {"qualType": "long"}}, "g")
    with pytest.raises(CTypeError, match="two structures are called `struct s`"):
        unit.declare(record | {"inner": []}, "g")


@needs_clang
def test_a_variable_inside_a_function_has_a_name_of_its_own(tmp_path: Path) -> None:
    unit = written(tmp_path, "int index(int); int times; void f(void) {}")
    declared = {"kind": "VarDecl", "type": {"qualType": "int"}, "storageClass": "static"}
    for number, name in enumerate(("times", "times", "index", "other", "times")):
        unit.declare(declared | {"id": f"static{number}", "name": name}, "f")
    unit.declare(declared | {"id": "shared", "name": "times", "storageClass": "extern"}, "f")
    named = [unit.called[f"static{number}"] for number in range(5)]
    assert named == ["f_times", "f_f_times", "f_index", "other", "f_f_f_times"]
    assert unit.called["shared"] == "times"


def test_a_declaration_may_say_less_than_one_before_it() -> None:
    unit = Unit()
    for number, spelled in enumerate(("int[]", "int[3]", "int[]")):
        said = {"kind": "VarDecl", "id": f"{number}", "type": {"qualType": spelled}}
        unit.declare(said | {"name": "list", "storageClass": "extern"}, "f")
    assert unit.types.size(unit.objects["list"].kind) == 12


@needs_clang
def test_an_enumeration_is_as_wide_as_its_numbers(tmp_path: Path) -> None:
    source = "enum a { A, Z = 2 }; enum b { B = -1, G = 0 }; enum c { C = 1L << 40 };"
    source += " enum d { D = 3000000000 }; enum e { E = -1, F = 3000000000 };"
    unit = written(tmp_path, source)
    names = {name: unit.types.names[f"enum {name}"] for name in "abcde"}
    assert names == {
        "a": "unsigned int",
        "b": "int",
        "c": "unsigned long",
        "d": "unsigned int",
        "e": "long",
    }


@needs_clang
def test_a_file_named_like_an_option_is_a_file_all_the_same(tmp_path: Path) -> None:
    unit = written(tmp_path, "int x = N, y = M;", "-DN=7 '-DM=3 - 1'", name="-include.c")
    assert [unit.objects[name].data for name in "xy"] == [whole(4, 7), whole(4, 2)]


@needs_clang
def test_what_kind_a_letter_is_is_asked_by_a_call(tmp_path: Path) -> None:
    unit = written(tmp_path, "#include <ctype.h>\nint f(int c) { return isalpha(c); }")
    said = json.dumps(unit.functions["f"])
    assert '"isalpha"' in said
    assert "__ctype_b_loc" not in said


@needs_clang
def test_a_program_of_before_1989_is_read_as_one(tmp_path: Path) -> None:
    unit = written(tmp_path, "main() { return f(1); } f(n) { return n; }")
    assert unit.functions.keys() == {"main", "f"}


@needs_clang
def test_what_clang_does_not_take_is_said_in_its_words(tmp_path: Path) -> None:
    with pytest.raises(LoaderError, match="undeclared identifier 'x'"):
        written(tmp_path, "main() { return x; }")


def test_without_clang_the_need_for_it_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(LoaderError, match="needs clang on the PATH, or the tree it prints"):
        tree_of(tmp_path / "x.c", "")


LEAVES = (
    "1", "0", "-5", "7u", "300", "0x80000000", "123456789012L", "0xfffffffffffffffful", "'a'",
    "'\\377'", "sizeof(short[3])", "_Alignof(long)", "(char)200", "(int)1.9", "LESS", "2.5f",
)  # fmt: skip
KINDS = ("char", "unsigned char", "short", "int", "unsigned", "long", "unsigned long", "_Bool")


def made_up(rng: random.Random, depth: int) -> str:
    """A constant expression in C, taken at random. What C leaves open is not in it."""
    if not depth:
        leaf = rng.choice(LEAVES)
        return f"(int){leaf}" if leaf == "2.5f" else leaf
    one, other = made_up(rng, depth - 1), made_up(rng, depth - 1)
    return rng.choice(
        (
            f"({one} {rng.choice('+-*&|^')} {other})",
            f"({one} {rng.choice(('<<', '>>'))} {rng.randint(0, 31)})",
            f"({one} {rng.choice('/%')} {rng.choice(('3', '-7', '10u', '-1000L'))})",
            f"({one} {rng.choice(('<', '>', '<=', '>=', '==', '!=', '&&', '||'))} {other})",
            f"({rng.choice(KINDS)}){one}",
            f"({rng.choice('-~!+')} {one})",
            f"({one} ? {other} : {one})",
            f"(int)({rng.choice(KINDS)}){one}",
        )
    )


@needs_clang
@needs_gcc
def test_made_up_constants_are_what_gcc_works_out(tmp_path: Path) -> None:
    rng = random.Random(7)
    count = 300
    source = ["int printf(const char *, ...); enum { LESS = -3 };"]
    source += [f"long x{index} = {made_up(rng, 3)};" for index in range(count)]
    unit = written(tmp_path, "\n".join(source))
    source += ["int main(void) {"]
    source += [f'printf("%lx\\n", x{index});' for index in range(count)]
    (tmp_path / "asks.c").write_text("\n".join([*source, "return 0; }"]))
    subprocess.run(["gcc", "-w", "-o", "asks", "asks.c"], cwd=tmp_path, check=True, timeout=120)
    ran = subprocess.run([tmp_path / "asks"], capture_output=True, text=True, check=True)
    wanted = [whole(8, int(line, 16)) for line in ran.stdout.split()]
    held = [unit.objects[f"x{index}"].data for index in range(count)]
    wrong = [line for line, a, b in zip(source[1:], held, wanted, strict=False) if a != b]
    assert not wrong


@needs_clang
def test_the_trees_kept_are_those_clang_makes() -> None:
    for name, source in C_FIXTURES.items():
        fresh = laid_out(tree_of(source, ""))
        kept = laid_out(clang_tree(name))
        assert kept.types.records == fresh.types.records
        assert kept.texts == fresh.texts
        assert kept.places == fresh.places
        assert [(one.name, one.address, one.data) for one in kept.objects.values()] == [
            (one.name, one.address, one.data) for one in fresh.objects.values()
        ]


def test_a_structure_has_the_name_a_type_name_gives_it() -> None:
    types = laid_out(clang_tree("records")).types
    names = ("pair", "big", "flags", "holder", "tree")
    sizes = {name: types.size(types.read(f"struct {name}")) for name in names}
    assert sizes == {"pair": 16, "big": 92, "flags": 8, "holder": 24, "tree": 32}
    assert types.size(types.read("holder")) == 24
    assert types.size(types.read("union value")) == 4
