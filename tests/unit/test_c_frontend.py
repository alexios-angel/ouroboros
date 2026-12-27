"""The form the front end for C source makes of a function: held to what the source says, and
to what gcc's build of it works out."""

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_c_source import needs_clang, written
from xdsl.ir import Attribute, Operation, Region

from ouroboros.codegen.c_writer import CWriter
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike
from ouroboros.loaders.c_types import Record, Types
from ouroboros.passes.c.source import (
    COMPARISONS,
    Reader,
    Unsupported,
    attribute,
    described,
    tree_of,
    types_of,
)
from ouroboros.passes.machine.evaluate import Machine, Memory

needs_gcc = pytest.mark.skipif(shutil.which("gcc") is None, reason="needs gcc")

AROUND = """union u {{ int i; float f; }};
struct p {{ int x; char name[4]; struct {{ int (*how)(int); }} in; int (*how)(int); }};
int ask(int, struct p *); struct p make(int); int one(void), two(void), *many(void);
int f(int n, struct p *p) {{ {} }}"""


def read(program: ProgramDB, name: str) -> clike.FuncOp:
    """What the front end makes of a function of a program."""
    function = program.function_named(name)
    assert function is not None
    made = Reader(types_of(program)).function(tree_of(program, function.entry))
    made.verify()
    return made


def shape(folder: Path, body: str) -> str:
    """The statements of a function as C again, on one line.

    What the writer says of a function with a `goto` is left out.
    """
    with written(folder, AROUND.format(body)) as program:
        lines = CWriter(read(program, "f")).text().splitlines()
    said = [line.strip() for line in lines[2:-1] if line]
    return " ".join(line for line in said if not line.startswith("/* not structured: "))


def steps(folder: Path, body: str) -> list[str]:
    """Each call and each assignment of a function, in the order they are made."""
    with written(folder, AROUND.format(body)) as program:
        made = read(program, "f")
        writer = CWriter(made)
        return [
            writer.expression(op.results[0])[0]
            for op in made.walk()
            if isinstance(op, clike.CallOp | clike.AssignOp)
        ]


@needs_clang
def test_a_function_has_its_name_its_parameters_and_its_type(tmp_path: Path) -> None:
    source = "unsigned short *g(const char *s, double x) { return 0; }"
    with written(tmp_path, source) as program:
        text = CWriter(read(program, "g")).text()
    assert " ".join(text.split()) == "uint16_t * g(int8_t *s, double x) { return (uint16_t *)0; }"


SHAPES = {
    # As `assert` is written, and alone.
    "((void)sizeof(n), __extension__ ({ if (n) ; else one(); }));": (
        "(void)4; if (n != 0) { } else { one(); }"
    ),
    "({ while (n) n = n - 1; });": "while (n != 0) { n = n - 1; }",
    "if (n) return 1; ; return 2;": "if (n != 0) return 1; return 2;",
    "if (n > 1) n = 2; else { n = 3; n = 4; }": "if (n > 1) { n = 2; } else { n = 3; n = 4; }",
    "while (n) n = n - 1;": "while (n != 0) { n = n - 1; }",
    "do n = n / 2; while (n > 9);": "do { n = n / 2; } while (n > 9);",
    "for (int i = 0; i < n; i = i + 2) n = n - i;": (
        "int32_t i; i = 0; for (; i < n; i = i + 2) { n = n - i; }"
    ),
    "for (;;) { if (n) break; continue; }": "for (; ; ) { if (n != 0) break; continue; }",
    # A case may stand anywhere in the body, so each is a label there.
    "switch (n) { case 1: n = 2; break; default: n = 3; case 4 ... 5: n = 5; } return n;": (
        "switch (n) { case 1: goto case_2; case 4: goto case_4; case 5: goto case_4; "
        "default: goto case_3; } "
        "case_2: n = 2; goto case_1; case_3: n = 3; case_4: n = 5; case_1: return n;"
    ),
    "switch (n) { case 1: n = 2; }": (
        "switch (n) { case 1: goto case_2; default: goto case_1; } case_2: n = 2; case_1:;"
    ),
    "switch (n) { case 0: do { n = 1; case 1: n = 2; } while (n > 5); }": (
        "switch (n) { case 0: goto case_2; case 1: goto case_3; default: goto case_1; } "
        "case_2: do { n = 1; case_3: n = 2; } while (n > 5); case_1:;"
    ),
    # A `break` leaves the innermost of the two, a `continue` the loop alone.
    "switch (n) { case 0: for (;;) { if (n) continue; break; } break; }": (
        "switch (n) { case 0: goto case_2; default: goto case_1; } "
        "case_2: for (; ; ) { if (n != 0) continue; break; } goto case_1; case_1:;"
    ),
    "for (;;) switch (n) { case 1: continue; case 2: switch (p->x) { case 3: break; } break; }": (
        "for (; ; ) { switch (n) { case 1: goto case_2; case 2: goto case_3; default: goto case_1; "
        "} case_2: continue; case_3: switch (p->x) { case 3: goto case_5; default: goto case_4; } "
        "case_5: goto case_4; case_4: goto case_1; case_1:; }"
    ),
    "on: if (n) goto out; n = 1; goto on; out: return n;": (
        "label_0: if (n != 0) goto label_1; n = 1; goto label_0; label_1: return n;"
    ),
    "return ask(n, p) + (ask)(n, p);": "return ask(n, p) + ask(n, p);",
    "int (*how)(int, struct p *) = ask; return how(n, p) + (*how)(n, p);": (
        "int32_t (*how)(int32_t, struct struct p *); how = &ask; return how(n, p) + (&*how)(n, p);"
    ),
    "return p->how(n) + p->in.how(n);": "return p->how(n) + p->in.how(n);",
    # The compiler's own version of a function of the library's is that function.
    "return __builtin_abs(n) + __builtin_ctz(1u) + __builtin_expect(n, 1);": (
        "return (int32_t)((int64_t)(abs(n) + __builtin_ctz(1)) + (int64_t)n);"
    ),
    "make(n); return make(n).x;": "make(n); return (struct struct p){make(n)}.x;",
    "p->x = (*p).name[1]; *p = make(n); p[2] = *p;": (
        "p->x = (int32_t)p->name[1]; *p = make(n); p[2] = *p;"
    ),
    "return n[p->name] + *p->name;": "return (int32_t)p->name[n] + (int32_t)*p->name;",
    "int *q = &n, *t[2]; t[1] = q; return *t[n] == **t;": (
        "int32_t *q; q = &n; int32_t *t[2]; t[1] = q; return *t[n] == **t;"
    ),
    "void *q = p; int (*t)[3] = q; return t[1][2];": (
        "void *q; q = (void *)p; int32_t[3] *t; t = (int32_t[3] *)q; return t[1][2];"
    ),
}


@needs_clang
@pytest.mark.parametrize("body", SHAPES)
def test_the_statements_are_those_of_the_source(tmp_path: Path, body: str) -> None:
    assert shape(tmp_path, body) == SHAPES[body]


STEPS = {
    # Clang works out the right side of an assignment first, and sides of others in order.
    "many()[one()] = two();": ["two()", "many()", "one()", "many()[one()] = two()"],
    "many()[0] += two() + one();": [
        "two()",
        "one()",
        "many()",
        "many()[0] = many()[0] + (two() + one())",
    ],
    # What an initializer in braces leaves out starts as zero.
    'struct p q = {1, "ab", {0}, 0}, r = {2};': [
        "q.x = 1",
        "memcpy(&q.name, a_string, 4)",
        "q.in.how = (int32_t (*)(int32_t))0",
        "q.how = (int32_t (*)(int32_t))0",
        "memset(&r, 0, 24)",
        "r.x = 2",
    ],
    "struct p q = *p, r = make(n);": ["q = *p", "make(n)", "r = make(n)"],
    "int v = {}, *q = {}, t[0] = {}; struct {} u = {};": [
        "v = 0",
        "q = 0",
        "memset(&t, 0, 0)",
        "memset(&u, 0, 0)",
    ],
    "int t[2][2] = {{1}, {2, 3}}, u[3] = {[1] = 5}, v = {n};": [
        "memset(&t[0], 0, 8)",
        "t[0][0] = 1",
        "t[1][0] = 2",
        "t[1][1] = 3",
        "memset(&u, 0, 12)",
        "u[1] = 5",
        "v = n",
    ],
    "union u u = {.f = 1}, v = {2};": [
        "memset(&u, 0, 4)",
        "u.f = (float)1",
        "memset(&v, 0, 4)",
        "v.i = 2",
    ],
    'char s[4] = "ab", t[] = {"abc"}, *u = "ab";': [
        "memcpy(&s, a_string, 4)",
        "memcpy(&t, a_string, 4)",
        "u = a_string",
    ],
    # Something with no name is set each time it is come to.
    "p = &(struct p){n}; int *r = (int[]){1, n};": [
        "memset(&, 0, 24)",
        ".x = n",
        "p = &",
        "[0] = 1",
        "[1] = n",
        "r = ",
    ],
}


@needs_clang
@pytest.mark.parametrize("body", STEPS)
def test_the_steps_are_in_the_order_clang_takes_them(tmp_path: Path, body: str) -> None:
    assert steps(tmp_path, body) == STEPS[body]


class Runner(Machine):
    """Runs the form the front end makes: a side of `?:` is a region of its own there, and a
    member has the name the source gives it."""

    def __init__(self, function: clike.FuncOp, program: ProgramDB) -> None:
        self.types = types_of(program)
        sizes = {name: [(0, self.types.size(Record(name)))] for name in self.types.records}
        super().__init__(function, program, 8, sizes)

    def chosen(self, op: clike.ChooseOp) -> int | None:
        return self.worked(op.then if self.at[op.cond] else op.otherwise)

    def named_member(self, op: clike.MemberOp) -> tuple[int, Any]:
        start, held = self.at[op.base]
        record = described(held)
        assert isinstance(record, Record)
        place = self.types.layout(record).fields[op.field.data]
        return start + place.offset, clike.held(op.result)

    def filled(self, op: clike.CallOp) -> int:
        """`memcpy` or `memset`, which start an object as a text or as zeros."""
        assert op.callee is not None
        to, given, size = (self.at[one] for one in op.arguments)
        for index in range(size):
            copied = op.callee.data == "memcpy"
            self.memory.store(to + index, 1, self.memory.byte(given + index) if copied else given)
        return to

    OPS = Machine.OPS | {clike.ChooseOp: chosen, clike.MemberOp: named_member, clike.CallOp: filled}


WORKED_OUT = [
    "return a + b * 2 - a / 3 % 5;",
    "return -a + ~b + !a + +b;",
    "unsigned char x = a; x += 200; return x;",
    "return a < (unsigned)b;",
    "return (unsigned char)a < (signed char)b;",
    "return a == b | (a != b) << 1 | (a <= b) << 2 | (a >= b) << 3 | (a > b) << 4;",
    "return (unsigned long)a << 33 >> 2 ^ (b & 7);",
    "unsigned x = a; return x >> 28;",
    "return a >> 1;",
    # The right side is worked out only where the left leaves it open.
    "int n = 0; (a && ++n) || (b && (n += 2)); return n * 10 + (a && b) + (a || b);",
    "int n = 0; a ? n++ : (n -= 3); return n;",
    "int n = a; return (n++ ?: b * 10) + n * 100;",
    "return a ? b ? 1 : 2 : (b ?: a ?: 3);",
    "return (b ?: a ?: 3) - !a;",
    "return (!a ?: b) + ((a && b) ?: 3) * 10 + ((_Bool)(b & 6) ?: 5) * 100;",
    # A number is kept as one of its place, and an assignment gives what is kept.
    "char x; int y = x = a * 3; return y;",
    "char x = a; x *= 3; x >>= 1; return x;",
    "unsigned char x = 255; return ++x == 0;",
    "unsigned char x = 255; return (x++ == 255) + !x;",
    "int x = a; x *= 2.5; return x;",
    "short x = a; unsigned short y = b; return x * y;",
    "_Bool x = a; x++; return x;",
    "_Bool x = a; x--; return x * 2 + (x ? 1 : 0);",
    "_Bool x = a * 0.25; return x + (_Bool)(b & 6);",
    "int x = a, y; y = x = b; return x + y;",
    "int n = a; return (n++, n + b);",
    "float x = a; x++; return x * 2;",
    "double x = a, y = --x; return y * 4 + x--;",
    "double x = a; float y = b; x /= 4; return x * y > a && x != y;",
    "return (int)(a * 0.5 + b) + (unsigned char)(a & 1 ? 2.9 : 3.1);",
    "return (a + 0.1f) * 1000 + (b + 0.1) * 1000 + !(a * 0.5);",
    "float x = 0.1f; return x == 0.1;",
    # Pointers go in steps of what they point at.
    "static const int t[] = {3, 1, 4, 1, 5}; const int *p = t + (a & 1); int x = *p++;"
    " x = x * 10 + *p; x = x * 10 + *++p; p -= 2; return x * 10 + *p + (p - t) + (p > t);",
    "int t[4] = {1, 2}; t[3] = a; return t[a & 3] * 10 + (b & 3)[t];",
    "int t[2][3] = {{1, 2}, {3}}; return t[a & 1][b & 1] + sizeof t + sizeof *t;",
    "int t[2][2] = {{1, 2}, {3, 4}}, (*p)[2] = t; p++; return (*p)[a & 1] + p[-1][b & 1];",
    "int t[5]; return &t[4] - &t[a & 3];",
    'char s[6] = "abc"; return s[a & 5];',
    'const char *s = "hello"; return s[a & 3] - *"h" + "xyz"[b & 1];',
    "int n = a, *p = &n; *p += b; (*p)--; return n;",
    "void *p = &a; return *(int *)p + (p != 0) * 2 + !p;",
    "int *p = (int[]){a, b, 7}; p[1]++; return p[0] + p[1] * p[2];",
    "struct s { char a; int b[2]; } x = {1, {a, b}}, *p = &x;"
    " p->b[1] += p->a; x.a = p->b[0]; return x.a + p->b[1];",
    "union { int i; unsigned char c[4]; } u = {.c = {1, 2}}; return u.i + a;",
    "enum { A = 4, B } e = B; return e + A;",
    "return __builtin_expect(a, 1) + sizeof(long) + 'a' + __extension__ b;",
    "int n = 0; if (a > 0) { n = 1; } else if (a < 0) n = 2; else { n = 3; } return n;",
    "int i = 3; for (;;) { if (i-- < a) break; if (i < 0) return -1; } return i;",
    "int n = 0; do { if (n == 2) continue; n += b; } while (++n < 5 && n > -5); return n;",
    "int n = 0; for (int i = 0; i < 5; i++) { if (i == (a & 3)) continue; n += i; } return n;",
    "int n = a; while (n > 9) n /= 2; return n;",
    'char *s = _Generic(b, int: "int", default: "?"); return s[a & 3];',
    "return a + _Generic(a++, char: 1, default: a);",
    "int n = ({ int x = a, y = b; ; x > y ? x : y; }); return n * 2 + (a && ({ n++; b; })) * n;",
    "long double x = 0.1L; x = x * 3 + (a + 1e18L) / 7; return x * 8 > 1142857142857142859.5L;",
    "long double x = a; x /= 3; x *= 1e4000L; return (long)(x / 1e3990L * 0.3L);",
]
GIVEN = [(0, 0), (1, 0), (0, 1), (5, 3), (-7, 2), (100, -3), (300, 255), (-128, 127)]


NAMES = [f"f{index}" for index in range(len(WORKED_OUT))]
WORKED_OUT_IN_C = "".join(
    f"long {name}(int a, int b) {{ {body} }}\n"
    for name, body in zip(NAMES, WORKED_OUT, strict=True)
)


def worth(region: Region) -> Attribute | None:
    """The type of what an expression gives."""
    return region.block.ops.last.operands[0].type if region.blocks else None


def is_alike(op: clike.BinaryOp) -> bool:
    """Whether both sides are of one type, and it is one that C works the operator out in."""
    left, right, given = op.lhs.type, op.rhs.type, op.result.type
    if op.op.data in COMPARISONS:
        marked = op.floating is not None
        return left == right and given == clike.BOOL and marked == isinstance(left, clike.FloatType)
    if isinstance(left, clike.PointerType) or isinstance(right, clike.PointerType):
        return True
    return given == left != clike.BOOL and (left == right or op.op.data in ("<<", ">>"))


def is_typed(op: Operation, returns: Attribute) -> bool:
    """Whether an operation takes what it takes in the type C works it out in."""
    match op:
        case clike.AssignOp():
            return op.value.type == clike.held(op.place)
        case clike.UnaryOp():
            return (op.operand.type == clike.BOOL) == (op.op.data == "!")
        case clike.CastOp():
            # One C makes by itself makes another type, for something that asks for it.
            made = op.operand.type != op.result.type and bool(op.result.uses)
            return op.implicit is None or made
        case clike.ChooseOp():
            given = op.result.type
            return (op.cond.type, worth(op.then), worth(op.otherwise)) == (clike.BOOL, given, given)
        case clike.IfOp() | clike.WhileOp() | clike.DoOp() | clike.ForOp():
            return worth(op.cond) in (clike.BOOL, None)
        case clike.ReturnOp():
            return worth(op.value) == returns
    return not isinstance(op, clike.BinaryOp) or is_alike(op)


@needs_clang
def test_each_conversion_is_an_operation(tmp_path: Path) -> None:
    with written(tmp_path, WORKED_OUT_IN_C) as program:
        for name, body in zip(NAMES, WORKED_OUT, strict=True):
            made = read(program, name)
            assert [op for op in made.walk() if not is_typed(op, made.returns)] == [], body


def by_gcc(folder: Path, source: str, names: list[str]) -> list[list[int]]:
    """What gcc's build of functions gives for each pair of numbers."""
    pairs = ", ".join(f"{{{a}, {b}}}" for a, b in GIVEN)
    asked = f"""#include <stdio.h>
    {source}
    long (*rows[])(int, int) = {{{", ".join(names)}}}; int given[][2] = {{{pairs}}};
    int main(void) {{
        for (int i = 0; i < {len(names)}; i++, puts(""))
            for (int j = 0; j < {len(GIVEN)}; j++)
                printf("%ld ", rows[i](given[j][0], given[j][1]));
    }}"""
    built = folder / "ask"
    (folder / "ask.c").write_text(asked)
    subprocess.run(["gcc", "-w", "-o", built, folder / "ask.c"], check=True)
    said = subprocess.run([built], capture_output=True, text=True, check=True).stdout
    return [[int(one) for one in line.split()] for line in said.splitlines()]


@needs_clang
@needs_gcc
def test_a_function_works_out_what_gcc_makes_it_work_out(tmp_path: Path) -> None:
    expected = by_gcc(tmp_path, WORKED_OUT_IN_C, NAMES)
    with written(tmp_path, WORKED_OUT_IN_C) as program:
        found = [answers(program, name) for name in NAMES]
    assert dict(zip(WORKED_OUT, found, strict=True)) == dict(zip(WORKED_OUT, expected, strict=True))


def answers(program: ProgramDB, name: str) -> list[int | str | None]:
    """What a function gives for each pair of numbers, or why it stops."""
    machine = Runner(read(program, name), program)
    made = []
    for pair in GIVEN:
        ran = machine.run(lambda key, _, pair=pair: pair[key[1]], Memory(program, False, 0))
        made.append(ran.value if ran.finished else ran.why)
    return made


@needs_clang
@pytest.mark.parametrize(
    ("body", "why"),
    [
        ("return ({ while (n) n--; n; });", "a WhileStmt in C source"),
        ('asm("nop");', "a GCCAsmStmt in C source"),
        ("return __real__ 2.0;", "`__real` in C source"),
        ("return ((union u)n).i;", "a value cast to a union"),
        ("switch (n) { case 0 ... 4096: ; }", "a case of 4097 numbers"),
        ("return sizeof(struct { char a; int b; } __attribute__((packed)));", "lie is not known"),
    ],
)
def test_what_is_not_read_is_refused_by_name(tmp_path: Path, body: str, why: str) -> None:
    with pytest.raises(Unsupported, match=why):
        shape(tmp_path, body)


@pytest.mark.parametrize(
    "text",
    [
        "void", "_Bool", "char", "unsigned char", "short", "long", "unsigned __int128", "float",
        "double", "long double", "void *", "char *const *", "int[3]", "int[2][3]", "int (*)[4]",
        "int (*)(int, char *)", "void (*)(void)", "struct s", "union u *", "void (*[2])(double)",
    ],
)  # fmt: skip
def test_a_type_is_the_same_there_and_back(text: str) -> None:
    kind = Types({}, {}).read(text)
    assert described(attribute(kind)) == kind
