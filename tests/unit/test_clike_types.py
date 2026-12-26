"""The types of C as clang writes them, with sizes and layouts held to what gcc says."""

import random
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from ouroboros.loaders.c_types import (
    INT,
    VOID,
    Array,
    CTypeError,
    Function,
    Number,
    Pointer,
    Record,
    Type,
    Types,
)

needs_gcc = pytest.mark.skipif(shutil.which("gcc") is None, reason="needs gcc")
Members = list[tuple[str, str, int | None]]

CHAR, SHORT, DOUBLE = Number(1, signed=True), Number(2, signed=True), Number(8, real=True)
NAMES = {"word": "unsigned short", "words": "word[4]", "enum sign": "int"}
RECORDS: dict[str, Members] = {
    "struct point": [("x", "short", None), ("y", "long", None)],
    "struct flags": [
        ("kind", "unsigned int", 3),
        ("level", "int", 6),
        ("id", "unsigned long", 40),
        ("set", "_Bool", 1),
    ],
    # Bits that would cross the end of a number of their type begin the next one.
    "struct crossing": [("a", "int", 30), ("b", "int", 3), ("c", "char", 5), ("d", "char", 4)],
    # A width of nothing ends the number, and bits with no name do not align the whole.
    "struct ended": [("a", "char", 3), ("", "int", 0), ("b", "char", 2)],
    "struct unnamed": [("a", "char", None), ("", "int", 7), ("b", "char", 1)],
    "union mixed": [("whole", "int", None), ("low", "unsigned int", 5), ("text", "char[7]", None)],
    "struct held": [
        ("tag", "char", None),
        ("at", "struct point", None),
        ("one", "union mixed", None),
        ("next", "struct held *", None),
        ("last", "short[]", None),
    ],
    "struct wide": [("a", "char", None), ("b", "long double", None), ("c", "__int128", None)],
}
READ: list[tuple[str, Type]] = [
    ("unsigned char", Number(1)),
    ("signed char", CHAR),
    ("char", CHAR),
    ("_Bool", Number(1, truth=True)),
    ("unsigned long long", Number(8)),
    ("__int128", Number(16, signed=True)),
    ("float", Number(4, real=True)),
    ("long double", Number(10, real=True)),
    ("void *", Pointer(VOID)),
    ("const char *const *", Pointer(Pointer(CHAR))),
    ("volatile int *restrict", Pointer(INT)),
    ("short[2][3]", Array(Array(SHORT, 3), 2)),
    ("char *[8]", Array(Pointer(CHAR), 8)),
    ("char *(*)[8]", Pointer(Array(Pointer(CHAR), 8))),
    ("char *(*(*)[3])(void)", Pointer(Array(Pointer(Function(Pointer(CHAR), ())), 3))),
    ("int (*)(const char *, ...)", Pointer(Function(INT, (Pointer(CHAR),), more=True))),
    ("int (*)()", Pointer(Function(INT, (), more=True))),
    ("void (*)(int) __attribute__((noreturn))", Pointer(Function(VOID, (INT,)))),
    (
        "void (*(*)(int, void (*)(int)))(int)",
        Pointer(
            Function(
                Pointer(Function(VOID, (INT,))),
                (INT, Pointer(Function(VOID, (INT,)))),
            )
        ),
    ),
    ("word", Number(2)),
    ("words *[2]", Array(Pointer(Array(Number(2), 4)), 2)),
    ("enum sign", INT),
    ("const struct point", Record("struct point")),
    ("union mixed *", Pointer(Record("union mixed"))),
]


@pytest.fixture
def types() -> Types:
    return Types(names=dict(NAMES), records=dict(RECORDS))


def declared(name: str, members: Members) -> str:
    """The C that declares a structure."""
    held = "".join(
        f"__typeof__({text}) {member}{'' if width is None else f' : {width}'}; "
        for member, text, width in members
    )
    return f"{name} {{ {held}}};"


def asked(name: str, members: Members) -> Iterator[str]:
    """The C that prints what `known` says of a structure."""
    yield f'printf("\\n%zx %zx", sizeof({name}), _Alignof({name}));'
    for member, _, width in members:
        if width is None:
            yield f'printf(" %zx", offsetof({name}, {member}));'
        elif member:
            yield f"{{ union {{ {name} x; unsigned char b[sizeof({name})]; }} u;"
            yield f"memset(&u, 0, sizeof u); u.x.{member} = -1; shown(u.b, sizeof u.b); }}"


def known(types: Types, name: str) -> list[int]:
    """The size and the alignment of a structure, and for each member where it begins or,
    for a bit-field, the bits that are its own, as a number."""
    layout = types.layout(Record(name))
    said = [layout.size, layout.align]
    for held in layout.fields.values():
        bits = ((1 << held.width) - 1) << (8 * held.offset + held.start)
        said.append(bits if held.width else held.offset)
    return said


def said_by_gcc(folder: Path, records: dict[str, Members], asks: list[str]) -> list[list[int]]:
    """What a program with these structures prints: each line as its numbers."""
    named = [f"typedef {NAMES['word']} word;", "typedef word words[4];"]
    text = "\n".join(
        [
            "#include <stddef.h>\n#include <stdio.h>\n#include <string.h>",
            "enum sign { LESS = -1, MORE };",
            *named,
            *(declared(*one) for one in records.items()),
            "void shown(unsigned char *b, int n) {",
            'printf(" "); while (n--) printf("%02x", b[n]); }',
            "int main(void) {",
            *asks,
            "return 0; }",
        ]
    )
    (folder / "asks.c").write_text(text)
    subprocess.run(["gcc", "-w", "-o", "asks", "asks.c"], cwd=folder, check=True, timeout=120)
    ran = subprocess.run([folder / "asks"], capture_output=True, text=True, check=True, timeout=20)
    return [[int(one, 16) for one in line.split()] for line in ran.stdout.split("\n")[1:]]


@pytest.mark.parametrize(("text", "kind"), READ)
def test_a_type_is_read_out_of_its_text(types: Types, text: str, kind: Type) -> None:
    assert types.read(text) == kind


@needs_gcc
def test_a_type_takes_as_many_bytes_as_gcc_gives_it(types: Types, tmp_path: Path) -> None:
    # An attribute after a type is how clang writes one, and no compiler reads it there.
    texts = [text for text, _ in READ if "__attribute__" not in text]
    asks = [f'printf("\\n%zx %zx", sizeof({one}), _Alignof({one}));' for one in texts]
    given = said_by_gcc(tmp_path, RECORDS, asks)
    kinds = [types.read(text) for text in texts]
    assert [[types.size(kind), types.align(kind)] for kind in kinds] == given


def test_a_structure_without_a_name_goes_by_where_it_is(types: Types) -> None:
    types.names["enum at f.c:4:1"] = "unsigned int"
    for text in (
        "struct (unnamed at f.c:2:1)",
        "struct outer::(anonymous at f.c:2:1)",
        "struct (unnamed struct)::inner::(unnamed at f.c:2:1)",
    ):
        assert types.read(text) == Record("struct at f.c:2:1")
    assert types.read("enum (unnamed at f.c:4:1)") == Number(4)


@pytest.mark.parametrize(
    "text",
    [
        "_Atomic(int)",
        "_Complex double",
        "_BitInt(7)",
        "int[n]",
        "enum other",
        "__attribute__((__vector_size__(4 * sizeof(int)))) int",
        "__attribute__((__other__)) int",
    ],
)
def test_a_type_that_is_not_known_is_refused_by_name(types: Types, text: str) -> None:
    with pytest.raises(CTypeError, match=text.split("(")[0].split("[")[0]):
        types.read(text)


def test_a_structure_nothing_declares_has_no_size(types: Types) -> None:
    gone = types.read("struct gone *")
    assert isinstance(gone, Pointer)
    assert types.size(gone) == 8
    with pytest.raises(CTypeError, match="struct gone"):
        types.size(gone.to)


def test_an_x87_number_is_ten_bytes_in_a_register_and_sixteen_in_memory(types: Types) -> None:
    kind = types.read("long double")
    assert (types.width(kind), types.size(kind)) == (10, 16)
    assert types.width(Record("struct point")) == 16


def test_a_pointer_steps_over_a_byte_where_what_it_points_to_has_no_size(types: Types) -> None:
    steps = [types.step(types.read(text)) for text in ("void", "int (void)", "int", "words")]
    assert steps == [1, 1, 4, 8]


def test_a_structure_is_handed_over_by_its_address(types: Types) -> None:
    point = Record("struct point")
    taken = types.passed(Function(point, (INT, point), more=True))
    assert taken == Function(VOID, (Pointer(point), INT, Pointer(point)), more=True)
    plain = Function(DOUBLE, (Pointer(point), INT))
    assert types.passed(plain) == plain


@needs_gcc
def test_members_lie_where_gcc_puts_them(types: Types, tmp_path: Path) -> None:
    asks = [line for one in RECORDS.items() for line in asked(*one)]
    given = said_by_gcc(tmp_path, RECORDS, asks)
    assert [known(types, name) for name in RECORDS] == given


# The whole numbers a bit-field may be of, each with the most bits it may have.
WHOLE = {"char": 8, "unsigned short": 16, "int": 32, "unsigned int": 32, "long": 64, "_Bool": 1}
PLAIN = [*WHOLE, "double", "long double", "__int128", "char *", "int[3]", "short[2][5]"]


def made_up_member(
    rng: random.Random, index: int, others: list[str]
) -> tuple[str, str, int | None]:
    """A plain member, one that is a structure from before, or bits, which may have no name."""
    if rng.random() < 0.3:
        return f"m{index}", rng.choice([*PLAIN, *others]), None
    text = rng.choice([*WHOLE])
    width = rng.randint(1, WHOLE[text])
    return (f"b{index}", text, width) if rng.random() < 0.8 else ("", text, width % 9)


def made_up(seed: int, count: int) -> dict[str, Members]:
    """Structures and unions with members taken at random."""
    rng = random.Random(seed)
    records: dict[str, Members] = {}
    for number in range(count):
        members = [made_up_member(rng, index, [*records]) for index in range(rng.randint(1, 7))]
        members.append(("last", rng.choice(PLAIN), None))
        records[f"{rng.choice(('struct', 'union'))} r{number}"] = members
    return records


@needs_gcc
def test_members_of_made_up_structures_lie_where_gcc_puts_them(tmp_path: Path) -> None:
    records = made_up(seed=5, count=300)
    types = Types(records=dict(records))
    asks = [line for one in records.items() for line in asked(*one)]
    given = said_by_gcc(tmp_path, records, asks)
    assert {name: known(types, name) for name in records} == dict(zip(records, given, strict=True))
