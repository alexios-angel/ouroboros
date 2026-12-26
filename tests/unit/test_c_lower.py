"""The p-code a function of C source is lowered to: run on numbers and held to what gcc's
build of the same functions gives, and looked at for what numbers do not show."""

import json
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from tests.unit.test_c_frontend import (
    GIVEN,
    NAMES,
    WORKED_OUT,
    WORKED_OUT_IN_C,
    by_gcc,
    needs_gcc,
    read,
)
from tests.unit.test_c_source import needs_clang, written
from xdsl.dialects import cf, func
from xdsl.dialects.builtin import ArrayAttr, IntAttr, ModuleOp, UnitAttr
from xdsl.ir import Operation, Region, SSAValue

from ouroboros.analysis.session import Analysis
from ouroboros.core import floating
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    BoolOp,
    CallIndOp,
    ConstOp,
    InputOp,
    LoadOp,
    ReturnOp,
    StoreOp,
    opcode_of,
    size_of,
)
from ouroboros.emulation.vm import evaluate
from ouroboros.passes.c.lower import ARGUMENTS, ROOM, LowerC, Lowering
from ouroboros.passes.c.source import Unsupported, types_of
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.pcode.dataflow import branch_operands
from ouroboros.sleigh.types import OPCODES


def lowered(program: ProgramDB, name: str) -> Region:
    return Lowering(program, types_of(program), read(program, name)).lowered()


class Runner:
    """Runs functions as they are lowered, over the memory of their program."""

    def __init__(self, program: ProgramDB) -> None:
        self.program = program
        self.wrote: dict[int, int] = {}
        # Where the stack of the function that runs begins; it grows down.
        self.stack = 1 << 40
        # How many blocks may still run, so that a wrong loop ends.
        self.left = 10_000
        self.regions: dict[str, Region] = {}

    def load(self, address: int, size: int) -> int:
        # What a function never set of its own memory is zero here.
        held = (
            self.wrote[at] if at in self.wrote else int.from_bytes(self.program.read(at, 1))
            for at in range(address, address + size)
        )
        return int.from_bytes(held, "little")

    def store(self, address: int, size: int, value: int) -> None:
        self.wrote.update(enumerate(value.to_bytes(size, "little"), address))

    def call(self, name: str, given: Sequence[int]) -> int | None:
        if name in LIBRARY:
            return LIBRARY[name](self, *given)
        if name not in self.regions:
            self.regions[name] = lowered(self.program, name)
        self.stack -= 1 << 12
        value = self.run(self.regions[name], given)
        self.stack += 1 << 12
        return value

    def run(self, region: Region, given: Sequence[int]) -> int | None:
        at: dict[SSAValue, int | None] = {}
        block = region.block if len(region.blocks) == 1 else region.blocks[0]
        while self.left:
            self.left -= 1
            *ops, last = block.ops
            for op in ops:
                value = self.worked(op, [at[one] for one in op.operands], given)
                at.update(dict.fromkeys(op.results, value))
            if isinstance(last, ReturnOp):
                return at[last.values[0]] if last.values else None
            index = way(last, at)
            taken = [at[one] for one in branch_operands(last, index) or ()]
            block = last.successors[index]
            at.update(zip(block.args, taken, strict=True))
        raise RuntimeError("it does not end")

    def worked(self, op: Operation, inputs: list[int], given: Sequence[int]) -> int | None:
        match op:
            case ConstOp():
                return op.number
            case BoolOp():
                return inputs[0]
            case InputOp():
                return given[(op.varnode.offset.data - ARGUMENTS) // ROOM]
            case high.VarOp():
                return self.stack + op.offset.data
            case LoadOp():
                return self.load(inputs[0], size_of(op.result))
            case StoreOp():
                return self.store(inputs[0], size_of(op.value), inputs[1])
            case high.CallOp():
                return self.call(op.callee.data, inputs)
            case CallIndOp():
                function = self.program.function_at(inputs[0])
                return self.call(function.name, inputs[1:])
        code, sizes = opcode_of(op), [size_of(one) for one in op.operands]
        made = evaluate(code, inputs, sizes, size_of(op.results[0]))
        return (
            floating.operate(OPCODES[code], inputs, sizes, size_of(op.results[0]))
            if made is None
            else made
        )


def way(last: Operation, at: dict[SSAValue, int | None]) -> int:
    """Which of its successors a block goes on to."""
    if isinstance(last, cf.BranchOp):
        return 0
    if isinstance(last, cf.ConditionalBranchOp):
        return 0 if at[last.cond] else 1
    assert isinstance(last, cf.SwitchOp)
    mask = (1 << 8 * size_of(last.flag)) - 1
    values = [one & mask for one in last.case_values.get_values()]
    return values.index(at[last.flag]) + 1 if at[last.flag] in values else 0


def copied(runner: Runner, to: int, source: int, size: int) -> int:
    runner.store(to, size, runner.load(source, size))
    return to


def filled(runner: Runner, to: int, value: int, size: int) -> int:
    runner.store(to, size, int.from_bytes(bytes([value & 0xFF]) * size))
    return to


LIBRARY: dict[str, Callable[..., int]] = {"memcpy": copied, "memset": filled}

HELPERS = """
struct small { char a; int b; short c; };
struct big { int v[9]; struct small s; union { long whole; float part; } u; };
struct bits { unsigned a : 3; int b : 5; unsigned c : 8; long d : 40; };
union mixed { int i; unsigned char c[4]; struct { short lo, hi; } half; };
struct small make(int a, int b) { struct small s = {a, b, a - b}; return s; }
int sum(struct small s) { s.b++; return s.a + s.b * 2 + s.c * 3; }
struct big filled(int n) {
    struct big x; for (int i = 0; i < 9; i++) x.v[i] = n * i;
    x.s = make(n, 2); x.u.part = n; return x;
}
int twice(int x) { return 2 * x; }
int negated(int x) { return -x; }
double half(double x) { return x / 2; }
int apply(int (*how)(int), int x) { return how(x); }
struct small built(struct small (*how)(int, int), int x) { return how(x, 1); }
int factorial(int n) { return n < 2 ? 1 : n * factorial(n - 1); }
int old(c, x, u, f) char c; double x; unsigned short u; float f; { return c + x + u + f; }
int one(x) int x; { return x; }
int counter = 3, table[3] = {5, 6, 7};
int counted(int n) { counter += n; int x = counter; counter = 3; return x; }
int nothing(int x) { counter = x; }
void reset(int x) { counter = x; }
"""

LOWERED = [
    # A structure is handed over, and given back, as a copy.
    "return sum(make(a, b));",
    "struct small s = make(a, b), t = s; t.a++; return sum(s) * 3 + sum(s) + sum(t);",
    "struct big x = filled(a), y = x; y.v[3]++; y.s = make(b, 1);"
    " return x.v[3] + y.v[3] * 2 + y.s.b + x.s.b + y.u.part;",
    "struct small s = built(make, a); return sum(s) + make(b, 1).c;",
    "struct small s = a > 1 ? make(a, b) : make(b, a); return s.a * 2 + s.b;",
    "struct small t[3] = {{1, 2, 3}, {4}}, *p = t; p++; p->c = a;"
    " return sum(*p) + sum(t[0]) + (p - t) + (&t[2] - p) * 8 + sizeof *p;",
    "union mixed u, v; u.i = a; u.c[1] = b; v = u; return v.half.lo + v.half.hi * 3 + v.i;",
    # A part of a number is cut to its width, with its sign, and leaves the others alone.
    "struct bits x = {a, b, a * b, a}; x.a += 3; x.b--; x.d *= b;"
    " return x.a + x.b * 10 + x.c * 100 + x.d * 100000;",
    "struct bits x = {0}; return (x.b = a) + (x.a = b) * 100 + x.c++ + (++x.c) + x.d;",
    "union mixed u = {a}; return ((union mixed)u).half.lo + sum((struct small)make(a, b));",
    # A test only jumps, with what stands in its parts.
    "int n = 0; if (a && (b || ++n)) n += 10; if (!(a > 0 && b > 0)) n += 100;"
    " while (n > 50 && n != 101) n -= 3; return n + (!(a || b) ? 7 : 0);",
    "int n = (a && b) + 2 * !(a || b); return n ? n * 5 : 6;",
    "int n = 0; do if (n == 3) break; while (n++ < 10 || a > 5 && n < 12); return n;",
    "return (a ? b : a - 1) ? 1 : 2;",
    # A `break` or `continue` is of the innermost loop, and after that loop of the one around.
    "int n = 0; for (int i = 0; i < 6; i++) {"
    " for (int j = 0; j < 4; j++) { if (j == (b & 3)) break; if (j == 1) continue; n += j + 1; }"
    " if (i == (a & 3)) continue; if (i == 4) break; n += 10; } return n;",
    # A number is a case by all its bits, in the width it is tested in.
    "switch (a & 3) { case 0: a++; case 1: b += 2; break; case 2: return -1; default: b = 9; }"
    " return a + b;",
    "switch (a) { case -7: return 1; case 100: return 2; case 0x7fffffff: return 3; } return 4;",
    "switch ((long)a << 32) { case 5l << 32: return 1; case 0: return 2; } return 3;",
    "switch (b) { default: return a; }",
    "int n = 0; again: if (n < (a & 7)) { n += 2; goto again; } return n;",
    # What is passed arrives in the way the function says it takes it.
    "return old(a, 2.5, b, 1.5);",
    "return half(a) * 4 + (float)half(b);",
    "return apply(twice, a) + (b ? twice : negated)(b) + (*negated)(a);",
    "return one(a, b) + one(b);",
    "nothing(a); int x = counter; counter = 3; return x + factorial(a & 7);",
    "int x = (reset(a), (void)b, (void)reset(b), counter); reset(3); return x;",
    # Numbers without a sign are as large as they look, as floating-point ones too.
    "unsigned long x = a; double d = x; return d / 1e9;",
    "unsigned x = b; float f = x; return f / 2;",
    "return (unsigned)((a & 1023) * 4e6) + (unsigned char)(a & 255 ? 7.9 : 200.0);",
    "unsigned char c = a; signed char d = a; return c * 1.5 + d * 2.0;",
    "return (long)-(a * 0.5) + (-0.0 ? 1 : 2) + (a * 0.5 && b);",
    "_Bool f = a; f |= b & 1; f = f * 0.5; return f;",
    "return ((unsigned)a >> 3) + ((unsigned)a / 3) + (unsigned)a % 7 + (a / 3) + a % 7;",
    "return ((unsigned)a <= b) + ((unsigned)b >= a) * 2 + ((a & 1) * 0.5 <= (b & 1) * 0.5) * 4;",
    "return (a | b) * 3 + (a ^ b) * 5 + (a & b);",
    # A floating-point number is rounded to its width, and false where it is 0 of either sign.
    "return (float)(a * 0.1) * 1e9;",
    "_Bool x = a * -0.0, y = b * 0.5; return x + y * 2;",
    "char t[4] = {1, 2, 3, 4}; t[1] = (a & 63) * 0.5;"
    " return t[0] + t[1] * 2 + t[2] * 3 + t[3] * 5;",
    # Something whose address is taken is in memory, and what is of the program stays there.
    "int i = b, *p = &i; *p += a; i++; return *p;",
    "int t[4] = {a, b, 7, 9}, *p = 2 + t; return *p + (t - p) * 3 + *(1 + t);",
    "return counted(a) + counter + table[b & 1] + *(table + 2);",
    "static int kept = 4; kept += a; int x = kept; kept = 4; return x;",
    'const char *names[] = {"ab", "cd"}; return names[a & 1][b & 1] + sizeof names;',
    "void *p = table; return *((int *)(p + 4) - (a & 1)) + ((char *)&table[2] - (char *)p);",
]
LOWERED_NAMES = [f"g{index}" for index in range(len(LOWERED))]


def signed(value: int | None) -> int | None:
    """What a function gave, as the `long` it is."""
    return None if value is None else (value ^ 1 << 63) - (1 << 63)


@needs_clang
@needs_gcc
@pytest.mark.parametrize("first", ["the front end's", "the lowering's"])
def test_p_code_works_out_what_gcc_makes_it_work_out(tmp_path: Path, first: str) -> None:
    bodies, names, source = WORKED_OUT, NAMES, WORKED_OUT_IN_C
    if first == "the lowering's":
        bodies, names = LOWERED, LOWERED_NAMES
        source = HELPERS + "".join(
            f"long {name}(int a, int b) {{ {body} }}\n"
            for name, body in zip(names, bodies, strict=True)
        )
    expected = by_gcc(tmp_path, source, names)
    with written(tmp_path, source) as program:
        found = [
            [
                signed(Runner(program).call(name, [one & 0xFFFFFFFF for one in pair]))
                for pair in GIVEN
            ]
            for name in names
        ]
    assert dict(zip(bodies, found, strict=True)) == dict(zip(bodies, expected, strict=True))


def operations(program: ProgramDB, name: str) -> list[Operation]:
    return [op for block in lowered(program, name).blocks for op in block.ops]


@needs_clang
@pytest.mark.parametrize(
    ("body", "blocks", "jumps", "handed", "kept"),
    [
        # A variable is memory only where something takes its address.
        ("int x = a; x += b; return x;", 2, 0, 0, 0),
        ("int x = a, *p = &x; return x + *p;", 2, 0, 0, 1),
        ("int t[2] = {a, b}; return *t;", 2, 0, 0, 1),
        # A test of several parts is a jump for each, and no value.
        ("if (a && !(b || !a)) return 1; return 2;", 7, 3, 0, 0),
        ("return a && b ? 1 : 2;", 7, 2, 1, 0),
        ("return !(a && b) ? 1 : 2;", 7, 2, 1, 0),
        ("return a && b;", 5, 1, 1, 0),
        # What is not there is no block.
        ("if (a) b++; return b;", 4, 1, 1, 0),
    ],
)
def test_the_form_of_a_lowered_function(
    tmp_path: Path, body: str, blocks: int, jumps: int, handed: int, kept: int
) -> None:
    with written(tmp_path, f"long f(int a, int b) {{ {body} }}") as program:
        made = lowered(program, "f").blocks
    ops = Counter(op.name for block in made for op in block.ops)
    given = sum(len(block.args) for block in made)
    assert (len(made), ops["cf.cond_br"], given, ops["high.var"]) == (blocks, jumps, handed, kept)


@needs_clang
@pytest.mark.parametrize(
    ("kind", "parts", "calls"),
    [
        ("struct small", 3, 0),
        ("struct big", 0, 1),
        # A union is one number, or each of its bytes where no number is as wide.
        ("union mixed", 1, 0),
        ("union { char c[6]; short s; }", 6, 0),
        ("struct { union { char c[3]; } u; }", 3, 0),
    ],
)
def test_a_structure_is_copied_by_its_parts_or_by_a_call(
    tmp_path: Path, kind: str, parts: int, calls: int
) -> None:
    with written(tmp_path, f"{HELPERS} void f({kind} *p) {{ *p = p[1]; }}") as program:
        ops = Counter(op.name for op in operations(program, "f"))
    assert (ops["pcode.store"], ops["high.call"]) == (parts, calls)


@needs_clang
@pytest.mark.parametrize(
    ("apart", "names"),
    [
        # Where the things of a program lie is not known before it is compiled again.
        ("(char *)f - (char *)g", ["f", "g"]),
        ("many - few", ["many", "few"]),
        ("(char *)&one - (char *)many", ["one", "many"]),
        # How far two items of one array are apart is, and so are those of the same name.
        ("&many[3] - &many[1]", []),
        ("many - many", []),
        # A pointer holds an address that is asked for when the program runs.
        ("moving - few", []),
        ("few - &one + (moving - many)", ["few", "one"]),
    ],
)
def test_how_far_two_things_are_apart_is_left_to_the_compiler(
    tmp_path: Path, apart: str, names: list[str]
) -> None:
    things = "int one, few[3], many[9], *moving = few; void g(void) {}\n"
    with written(tmp_path, f"{things} long f(void) {{ return {apart}; }}") as program:
        made = [op for op in operations(program, "f") if isinstance(op, high.SymbolOp)]
        assert [op.symbol.data for op in made] == names
        assert [program.name_at(op.address.data) for op in made] == names


@needs_clang
@pytest.mark.parametrize(
    ("kind", "wide"),
    [("signed char", 4), ("unsigned char", 4), ("int", 4), ("unsigned", 8), ("unsigned long", 16)],
)
def test_a_real_is_cut_to_a_number_that_holds_all_of_the_type(
    tmp_path: Path, kind: str, wide: int
) -> None:
    with written(tmp_path, f"{kind} f(double x) {{ return x; }}") as program:
        ops = operations(program, "f")
    assert [size_of(op.results[0]) for op in ops if op.name == "pcode.trunc"] == [wide]


@needs_clang
def test_a_call_hands_over_what_the_function_takes(tmp_path: Path) -> None:
    source = """int counter; int one(x) int x; { return x; } int none(int x) { counter = x; }
    int f(int a, int b) { return one(a, b) * 10 + one() + none(b); }"""
    with written(tmp_path, source) as program:
        calls = [op for op in operations(program, "f") if isinstance(op, high.CallOp)]
        # What is not handed over is 0, and so is what a function does not give.
        assert Runner(program).call("f", [5, 7]) == 50
    made = [(op.callee.data, len(op.arguments), len(op.results)) for op in calls]
    assert made == [("one", 1, 1), ("one", 1, 1), ("none", 1, 0)]


@needs_clang
def test_a_call_of_a_library_hands_over_what_its_header_says(tmp_path: Path) -> None:
    source = """int read(), getpid(), printf(), one(int x);
    int f(int a) { return read(a) + getpid(a) + printf("%d", a) + one(a); }"""
    with written(tmp_path, source) as program:
        calls = [op for op in operations(program, "f") if isinstance(op, high.CallOp)]
    made = [(op.callee.data, len(op.arguments)) for op in calls]
    assert made == [("read", 3), ("getpid", 0), ("printf", 2), ("one", 1)]


@needs_clang
def test_a_function_gives_what_is_said_of_it_on_every_way_out(tmp_path: Path) -> None:
    source = "int x; int none(int a) { x = a; } int some(int a) { if (a) return 1; }"
    with written(tmp_path, source) as program:
        found = {
            name: [len(op.values) for op in operations(program, name) if isinstance(op, ReturnOp)]
            for name in ("none", "some")
        }
    assert found == {"none": [0], "some": [1, 1]}


@needs_clang
@pytest.mark.parametrize(
    ("source", "way_out"),
    [
        ("void abort(void); int f(int a) { abort(); return g(a); }", ["abort", 1]),
        ("void abort(void); void f(int a) { abort(); g(a); }", ["abort", 0]),
        (
            "void abort(void); int f(int a) { return a ? g(a) : (abort(), 5); }",
            ["g", "abort", 1, 1],
        ),
        # One of the program's own that has a library function's name does come back.
        ("int err(int x) { return x; } int f(int a) { err(a); return g(a); }", ["err", "g", 1]),
    ],
)
def test_nothing_goes_on_from_a_call_that_never_comes_back(
    tmp_path: Path, source: str, way_out: list[str | int]
) -> None:
    with written(tmp_path, f"int g(int x) {{ return x; }} {source}") as program:
        ops = operations(program, "f")
    assert [
        op.callee.data if isinstance(op, high.CallOp) else len(op.values)
        for op in ops
        if isinstance(op, high.CallOp | ReturnOp)
    ] == way_out


@needs_clang
@pytest.mark.parametrize(
    ("source", "name"),
    [
        ("#include <stdlib.h>\nint f(int a) { return div(a, 3).quot; }", "div"),
        (
            "struct pair { int a, b; }; int outside(struct pair);"
            " int f(int a) { struct pair p = {a}; return outside(p); }",
            "outside",
        ),
    ],
)
def test_a_structure_does_not_go_to_or_from_a_function_of_a_library(
    tmp_path: Path, source: str, name: str
) -> None:
    with (
        written(tmp_path, source) as program,
        pytest.raises(Unsupported, match=f"`{name}`, which is not its own"),
    ):
        lowered(program, "f")


@needs_clang
def test_the_pass_says_what_the_later_ones_ask(tmp_path: Path) -> None:
    source = """double half(double x) { return x / 2; }
    double f(char *s, double x) { char t[20]; t[0] = *s; return half(x) + *t; }"""
    with written(tmp_path, source) as program:
        function = program.function_named("f")
        assert function is not None
        module = ModuleOp([read(program, "f")])
        context = FunctionContext(Analysis(program), function.entry)
        LowerC().apply(module, context)
        module.verify()
    (made,) = module.body.block.ops
    assert isinstance(made, func.FuncOp)
    assert made.sym_name.data == "f"
    ops = list(made.walk())
    assert context.notes == {
        "pairs": [],
        "signature": json.loads(function.signature or ""),
        "parameters": [("register", ARGUMENTS, 8), ("register", ARGUMENTS + ROOM, 8)],
        "frame": [(op.offset.data, op.size.data) for op in ops if isinstance(op, high.VarOp)],
    }
    assert [size for _, size in context.notes["frame"]] == [20]
    ((given, gives),) = ((op.reals, op.returns_real) for op in ops if isinstance(op, high.CallOp))
    assert (given, gives) == (ArrayAttr([IntAttr(0)]), UnitAttr())
    assert [op.returns_real for op in ops if isinstance(op, ReturnOp)] == [UnitAttr()]
