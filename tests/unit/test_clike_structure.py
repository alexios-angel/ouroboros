"""Blocks and branches written as the statements of C: which statements those are, and that
the function gives what its blocks gave."""

from collections.abc import Callable, Iterable
from pathlib import Path

import pytest
from tests.unit.test_c_frontend import GIVEN, read
from tests.unit.test_c_source import needs_clang, written
from tests.unit.test_straighten import answers
from xdsl.dialects import cf, func
from xdsl.dialects.builtin import ArrayAttr, IntegerAttr, ModuleOp
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.analysis.session import Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike
from ouroboros.dialects.pcode import BranchIndOp, ConstOp, InputOp, LoadOp, ReturnOp, constant
from ouroboros.passes.c.lower import LowerC
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.graph.edges import predecessors, successor_edges
from ouroboros.passes.graph.simplify_regions import simplify_regions
from ouroboros.passes.machine.evaluate import Machine, Memory
from ouroboros.passes.pcode.straighten import lift_numbers, straighten
from ouroboros.passes.pcode.to_clike import shaped


def asked(value: SSAValue) -> str:
    """The `&&` and `||` of a test, with a `t` for whatever they join."""
    op = value.owner
    if isinstance(op, clike.BinaryOp) and op.op.data in ("&&", "||"):
        assert value.type == clike.BOOL
        return f"({asked(op.lhs)} {op.op.data} {asked(op.rhs)})"
    return "t"


def choice(op: clike.IfOp) -> str:
    test = clike.expression_of(op.cond)
    assert test is not None
    otherwise = form(op.otherwise.block)
    said = f"if {asked(test)} {{{form(op.then.block)}}}"
    return f"{said} else {{{otherwise}}}" if otherwise else said


def loop(op: clike.WhileOp) -> str:
    test = clike.expression_of(op.cond)
    assert test is not None
    endless = isinstance(test.owner, clike.ConstOp)
    return f"while {'' if endless else f'{asked(test)} '}{{{form(op.body.block)}}}"


def several(op: clike.SwitchOp) -> str:
    numbers = [str(number.data) for number in op.values]
    cases = [*zip(numbers, op.cases, strict=True), ("else", op.default)]
    return f"switch {{{'; '.join(f'{number}: {form(case.block)}' for number, case in cases)}}}"


JUMPS = {clike.ReturnOp: "return", clike.BreakOp: "break", clike.ContinueOp: "continue"}


def form(block: Block) -> str:
    """The choices, loops and jumps of a block of statements, with a `.` for any others."""
    parts: list[str] = []
    for op in block.ops:
        label = op.label.data if isinstance(op, clike.BreakOp) and op.label else ""
        if isinstance(op, clike.IfOp):
            parts.append(choice(op))
        elif isinstance(op, clike.WhileOp):
            parts.append(loop(op))
        elif isinstance(op, clike.SwitchOp):
            parts.append(several(op))
        elif type(op) in JUMPS:
            parts.append(f"{JUMPS[type(op)]} {label}".strip())
        elif isinstance(op, clike.LabelledOp):
            parts.append(f"{op.label.data}: {{{form(op.body.block)}}}")
        elif isinstance(op, clike.GotoOp | clike.LabelOp):
            name = op.label.data
            parts.append(f"goto {name}" if isinstance(op, clike.GotoOp) else f"{name}:")
        elif isinstance(op, clike.ExprOp) and parts[-1:] != ["."]:
            parts.append(".")
    return " ".join(parts)


def in_blocks(program: ProgramDB, name: str) -> tuple[func.FuncOp, FunctionContext]:
    function = program.function_named(name)
    assert function is not None
    module = ModuleOp([read(program, name)])
    context = FunctionContext(Analysis(program), function.entry)
    LowerC().apply(module, context)
    return next(op for op in module.ops if isinstance(op, func.FuncOp)), context


def goes_on(jump: clike.GotoOp) -> bool:
    """Whether the label of `jump` stands further down in a block around it."""
    at: Operation | None = jump
    while at is not None and not (isinstance(at, clike.LabelOp) and at.label == jump.label):
        at = at.next_op or at.parent_op()
    return at is not None


def made_of(
    program: ProgramDB, name: str, change: Callable[[Region], object] = lambda _: None
) -> clike.FuncOp | None:
    """The statements of a function, which must give what its blocks gave after `change`."""
    lowered, context = in_blocks(program, name)
    change(lowered.body)
    before = answers(program, lowered.body)
    made = shaped(lowered, context)
    if made is None:
        return None
    made.verify()
    labels = [op.label for op in made.walk() if isinstance(op, clike.LabelOp)]
    assert len(labels) == len(set(labels))
    assert all(goes_on(op) for op in made.walk() if isinstance(op, clike.GotoOp))
    machine = Machine(made, program, 8, {})
    for pair, (wanted, _) in zip(GIVEN, before, strict=True):
        ran = machine.run(lambda key, _, pair=pair: pair[key[1]], Memory(program, False, 0))
        assert ran.finished, ran.why
        assert ran.value % 2**64 == wanted, (name, pair)
    return made


def said(made: clike.FuncOp | None) -> str:
    return "-" if made is None else form(made.body.block)


def forms(folder: Path, bodies: Iterable[str]) -> dict[str, str]:
    """The form of each function with one of these bodies, `-` where it is not written."""
    bodies = list(bodies)
    functions = (f"long f{at}(int a, int b) {{ {body} }}\n" for at, body in enumerate(bodies))
    found = {}
    with written(folder, "".join(functions)) as program:
        for at, body in enumerate(bodies):
            found[body] = said(made_of(program, f"f{at}"))
    return found


CHOICES = {
    "if (a > 5) b++; else b--; return b;": "if t {.} else {.} return",
    # A test that changes nothing is none.
    "int n; if (a) n = 1; else n = 1; return n * b;": "return",
    "if (a > 1) { if (b > 1) ; } return b;": "return",
    "int n = a; if (a > b) n = b; return n * 7;": "if t {.} else {.} return",
    # Tests that share a way on are one, where nothing stands between them.
    "if (a > 1 && b > 1) b += a; return b;": "if (t && t) {.} else {.} return",
    "if (a > 1 || b > 1) b += a; return b;": "if (t || t) {.} else {.} return",
    "if (a > 1) { if (b > 1) goto x; } else goto x; b *= 5; x: return b;": (
        "if (t && t) {.} else {.} return"
    ),
    "if (!(a > 1 && (b > 1 || a < b))) b += a; return b;": (
        "if (t && (t || t)) {.} else {.} return"
    ),
    "if (a > 1 && !(b > 1 && (a & 1))) b += a; return b;": (
        "if (t && (t || t)) {.} else {.} return"
    ),
    # One that the others settle is not done.
    "if (a > 1 && !(b > 1 && a < b)) b += a; return b;": "if (t && t) {.} else {.} return",
    "if (a > 1 && b > 1 || a < b) b += a; return b;": "if ((t && t) || t) {.} else {.} return",
    "if ((a > 1 || b > 1) && (a < 9 || b < 7) && a != b) b += a; return b;": (
        "if (((t || t) && (t || t)) && t) {.} else {.} return"
    ),
    "if (a > 1) { b *= 3; if (b > 1) b += a; } return b;": (
        "if t {. if t {.} else {.}} else {.} return"
    ),
    "if (a > 1) if (b > 1) b += a; else b -= a; return b;": (
        "if t {if t {.} else {.}} else {.} return"
    ),
    # One that is come to from somewhere else as well stays a test of its own,
    "static int s; if (a < -5) s = a; else if (b & 4) goto x; if (b > 1) goto x; b -= 9;"
    " x: return b;": "if t {.} else {if t {. return}} if t {.} else {.} return",
    # but where the one before it is known to come out one way there.
    "static int s; if (a < -5) s = a; else if (a > 5) goto x; if (b > 1) goto x; b -= 9;"
    " x: return b;": "if t {.} if (t || t) {.} else {.} return",
}
# A test that is left to one way, as its outcome is known on the other, is done after both.
KNOWN = {
    "int n; if (a > 5) { n = b & 7; if (n == 0) b += 3; } else n = 10; return n * b;": (
        "if t {.} else {.} if t {.} else {.} return"
    ),
    # Of some in a row the last is moved first, and the one before it once that is out of the way.
    "int n; if (a > 5) { n = b & 7; if (n == 1) b += 3; if (n == 2) b ^= 9; if (n == 4) b -= a; }"
    " else n = 10; return n * b;": (
        "if t {.} else {.} if t {.} else {.} if t {.} else {.} if t {.} else {.} return"
    ),
}
# What is too much to be written again at each jump to it.
LONG = "b = b * 3 + a; b ^= b >> 3; b *= b; if (b > 9) b += 5; return b;"
WAYS_OUT = {
    "if (a > 5) return 1; if (b > 1) return 2; return 3;": (
        "if t {.} else {if t {.} else {.}} return"
    ),
    "if (a > 1) { int x = a * b; if (x > b) return x; } return b - 1;": (
        "if t {. if t {return}} return"
    ),
    "if (a > 5) return 1; if (b > 1) { if (a < -5) return 2; b += a; } return b;": (
        "if t {.} else {if t {if t {. return} else {.}} else {.} return} return"
    ),
    # A short one is written again wherever something else would come next.
    "if (a > 1) { if (b > 9) return 1; if (b < 1) return 2; b++; } " + LONG: (
        "if t {if t {. return} else {if t {. return} else {.}}} else {.} . if t {.} else {.} return"
    ),
    "if (a > 1) { if (b > 9) { if (a & 1) return 1; b += 3; } else { if (a & 2) return 2; b -= 4; }"
    " b *= 5; } " + LONG: (
        "if t {if t {if t {. return} else {.}} else {if t {. return} else {.}} .} else {.}"
        " . if t {.} else {.} return"
    ),
    # Here nothing goes on to it, so that it is not written at the end as well.
    "if (a > 5) { if (b > 5) return 7; b = a; } else { if (b < 5) return 7; b -= a; } " + LONG: (
        "if t {if t {. return} else {.}} else {if t {. return} else {.}} . if t {.} else {.} return"
    ),
    "if (a > 5) { if (b <= 5) b = a; else return 7; } else { if (b >= 5) b -= a; else return 7; }"
    + LONG: (
        "if t {if t {.} else {. return}} else {if t {.} else {. return}} . if t {.} else {.} return"
    ),
    # Nothing goes on from a call that never comes back, so that no loop is entered there.
    "void exit(int); if (a == 77) goto x; while (a < b) { if (b == 1234) x: exit(1); a += 3; }"
    " return a * 5;": "if t {. while t {if t {. return} else {.}} return} . return",
    # Written again, it has variables of its own, and the end of the function keeps its own.
    "if (a > 5) return 9; if (b > 1) { if (a < -5) return 3; b++; } b *= 7; return b ? 4 : 5;": (
        "if t {.} else {if t {if t {. return} else {.}} else {.} if t {.} else {.} return} return"
    ),
    "if (a > 5) { if (b > 5) goto x; b = a * 3; } b = b * 5 + a;"
    " x: b *= b; b *= b; b *= b; return b;": "if t {if t {. return} else {.}} else {.} . return",
    # What it is handed counts as well, as each jump to it sets that: here three values,
    "int p = a, q = b, r = 3; if (a > 5) { if (b > 5) { p = b; q = a; r = 7; goto x; } b = a * 3; }"
    " b = b * 5 + a; p = b * 3; q = b ^ a; r = b & a; x: return p * q + r;": (
        "if t {if t {. return} else {.}} else {.} . return"
    ),
    # and here four.
    "int p = a, q = b, r = 3, s = 4; if (a > 5) { if (b > 5) { p = b; q = a; r = 7; s = 9;"
    " goto x; } b = a * 3; } b = b * 5 + a; p = b * 3; q = b ^ a; r = b & a; s = b | a;"
    " x: return p * q + r * s;": "if t {if t {. goto L1} else {.}} else {.} . L1: return",
}
LOOPS = {
    "while (a < b) a += 3; return a * 5;": ". while t {.} return",
    "while (!(a < b)) a -= 40; return a * 5;": ". while t {.} return",
    "while (b < 90 && b > -90) { if (b & 4) b *= 3; b += a | 1; } return b;": (
        ". while (t && t) {if t {.} else {.} .} return"
    ),
    "do { a++; b += 3; } while (a & 7); return b;": ". while {. if t {.} else {break}} return",
    # The test before a loop and the one at its end are one.
    "if (a < b) do a += 3; while (a < b); return a * 5;": ". while t {.} . return",
    # Neither side of the first test leaves the loop.
    "for (;;) { if (b & 1) a += 3; else a += 5; b = b * 3 + 1; if (a > 50) break; } return b;": (
        ". while {if t {.} else {.} . if t {break} else {.}} return"
    ),
    "while (a < b) { a++; if (a & 1) { if (b & 2) continue; b -= 3; } b += a & 3; } return b;": (
        ". while t {. if t {if t {. continue} else {.}} else {.} .} return"
    ),
    "while (a < 50) { a++; if (a & 1) { b += 9; if (b & 4) { b ^= 3; continue; } b *= 3; }"
    " b += a & 3; } return b;": (
        ". while t {. if t {. if t {. continue} else {.}} else {.} .} return"
    ),
    "while (a < 50) { b += a; a += 7; } while (b > 100) b -= a | 1; return b;": (
        ". while t {.} . while t {.} return"
    ),
    "for (int i = 0; i < 5; i++) for (int j = i; j < 5; j++) if (i * j == a) return i * 10 + j;"
    " return b;": ". while t {. while t {if t {return} else {.}} .} return",
    "for (int i = 0; i < 5; i++) { for (int j = i; j < 5; j++) { if (i * j == a) goto x; b += j; }"
    " b *= 3; x: b++; } return b;": (
        ". while t {. while {if t {if t {. break} else {.}} else {. break}} .} return"
    ),
    # What every way out hands on is set once, after the loop.
    "long x = b; if (a > 1) { while (a < 50) { x += a; a += 7; } } else x = 7; return x * 3;": (
        "if t {. while t {.} .} else {.} return"
    ),
    "long x = b; if (a > 1) { for (;;) { x += a; if (x > 90) break; a++; } } else x = 7;"
    " return x * 3;": "if t {. while {. if t {break} else {.}} .} else {.} return",
    # Nothing is set after a loop that is only left by returning from the one in it.
    "long x = a; for (;;) { while (x < 10) { if (x == b) return x; x++; } x -= 7;"
    " b = x / 2 + 3; }": ". while {. while t {if t {. return} else {.}} .}",
}
# What comes after a loop, and what is written where the loop is left.
# Loops that begin with work for their test, which something after the test reads as well.
ALONE = {
    # It is worked out again where the loop goes on, all of it at once,
    "int x = a & 7; for (;;) { int y = x + 1; if (y > 5) break; b += y * y; x = y; } return b;": (
        ". while t {.} return"
    ),
    "static const int t[] = {3, 1, 4, 0}; int i = 0;"
    " for (;;) { int v = t[i]; if (!v) break; b += v * v; i++; } return b;": ". while t {.} return",
    "int x = a & 7;"
    " for (;;) { int y = x * 3; if (y > 9) break; if (b & 1) b += y; else b -= y * y; x++; }"
    " return b;": ". while t {. if t {.} else {.} .} return",
    "int x = a & 7; for (;;) { int y = x + 1; if (y > 9) break;"
    " for (int j = y; j < 5; j++) b += j * y; x = y; } return b;": (
        ". while t {. while t {.} .} return"
    ),
    # and where the loop is left,
    "int t[] = {3, 1, 4, 0}, i = a & 3, v;"
    " for (;;) { v = t[i]; if (v < 2) break; i = (i + 1) & 3; }"
    " t[i] = 9; if (b & 1) b += t[0]; return v * v + b;": (
        ". while t {.} . if t {.} else {.} return"
    ),
    "int x = a & 7, y; for (;;) { y = x * 3; if (y > 9) break; b += y * y; x++; }"
    " if (b & 1) return y; b *= 3; return y * y + b;": (
        ". while t {.} . if t {return} else {return}"
    ),
    # or where its ways out meet.
    "int x = a & 7, y;"
    " for (;;) { y = x * 3; if (y > 9) break; b += y * y; if (b > 60) break; x++; }"
    " if (a & 1) b++; return y * y + b;": (
        ". while {if t {. break} else {. if t {. break} else {.}}} if t {.} else {.} . return"
    ),
    # What the test does not need is no part of it,
    "int x = a & 7;"
    " for (;;) { int y = x + 1, z = y * y + 3; if (y > 5) break; b += z; x = y; } return b;": (
        ". while t {.} return"
    ),
    # and it may read a name twice.
    "signed char x = a & 7;"
    " for (;;) { int y = x, z = y * y; if (z > 90) break; b += z; x++; } return b;": (
        ". while t {.} return"
    ),
    # A loop may be nothing but its tests.
    "int t[] = {1, 0}; if (a == 77) while (t[b & 1]) ;"
    " if (a == 78) while (t[b & 1] && t[a & 1]) ; return b;": (
        ". if t {while t {}} if t {while (t && t) {}} return"
    ),
    # A second test is the loop's too where it leaves for the same place.
    "static const int t[] = {3, 1, 4, 0}; int i = 0;"
    " while (i < 4) { int v = t[i]; if (v == b) break; a += v * v; i++; } return a;": (
        ". while (t && t) {.} return"
    ),
}
AFTER = {
    # A loop is left to where its ways out meet,
    "while (a < b) { a += 3; if (a == 7) break; b -= 2; } return b * a;": (
        ". while {if t {. if t {. break} else {.}} else {. break}} return"
    ),
    "while (a < b) { a += 3; if (a == 7) break; b -= 2; } " + LONG: (
        ". while {if t {. if t {. break} else {.}} else {. break}} . if t {.} else {.} return"
    ),
    "if (b > 3) { while (a < 50) { a += 3; if (b == a) { b *= 3; break; } b += a & 1; } } "
    + LONG: (
        "if t {. while {if t {. if t {. break} else {.}} else {. break}}} else {.}"
        " . if t {.} else {.} return"
    ),
    # however much there is to do elsewhere,
    "while (a < 50) { a += 3; if (b == a) { b *= 3; if (b & 1) b++; b ^= a; if (b & 4) b *= 5;"
    " b += 77; return b; } if (b & 64) break; b += a & 1; } " + LONG: (
        ". while {if t {. if t {. if t {.} else {.} . if t {.} else {.} return}"
        " else {if t {. break} else {.}}} else {. break}} . if t {.} else {.} return"
    ),
    # or else to the way out with the most to follow,
    "while (a < 50) { a += 3; if (b == a) { " + LONG + " } b += a & 1; } return b * a;": (
        ". while {if t {. if t {break} else {.}} else {return}} . if t {.} else {.} return"
    ),
    # or the one the loop's own test has,
    "while (!(a > 50)) { a += 3; if (b == a) return b * 7; b += a & 1; } return b * a;": (
        ". while t {. if t {return} else {.}} return"
    ),
    "while (a < 50) { a += 3; if (b == a) { if (b & 1) b ^= 3; else b *= 5; return b + 1; }"
    " b += a & 1; } if (b & 2) b++; return b * a;": (
        ". while t {. if t {if t {.} else {.} return} else {.}} if t {.} else {.} return"
    ),
    # or the last.
    "for (;;) { if (b & 1) a += 3; else a += 5; if (b == a) return b * 7; b += a & 1;"
    " if (a > 50) return b * a; }": (
        ". while {if t {.} else {.} if t {return} else {. if t {break} else {.}}} return"
    ),
    # One that goes on somewhere else comes after it all the same.
    "while (a < 50) { a += 7; if (b & 2) { if (b & 8) { while (b < a) { if (b == 77) { b ^= 9;"
    " goto again; } b += 3; } return b * a; } b++; } b -= 9; again: ; } return b;": (
        ". while t {. if t {if t {. while {if t {if t {break} else {.}} else {return}} . continue}"
        " else {.}} else {.} .} return"
    ),
    # What a case alone leads to is written there and not once more, even if it is a loop.
    "int n = b & 7, i = 0, k = 0; while (i < n) { b += 3; switch (a & 3) { case 2: while (k < 4)"
    " { b ^= k; k++; } b += 7; case 1: return b; case 3: b++; break; } i++; } return a;": (
        ". while {if t {. switch {2: . while t {.} . return; 1: . return; 3: . break; else: .} .}"
        " else {return}}"
    ),
    # One that only a jump out of two loops leads to is written where that jump is.
    "for (;;) { a += 3; while (b < a) { if (b & 1) goto x; b += 5; } b -= 40; } x: " + LONG: (
        ". while {. while t {if t {. if t {.} else {.} return} else {.}} .}"
    ),
    # A short one with several ways to it is no end of the loop's own statements.
    "for (;;) { a += 3; if (a > 50) goto x; b++; if (b > 90) goto x; if (b == a) { " + LONG + " }"
    " b += a & 1; } x: return b * a;": (
        ". while {. if t {. return} else {. if t {. return} else {if t {break} else {.}}}}"
        " . if t {.} else {.} return"
    ),
}
# A choice of several, each case with its numbers.
SWITCHES = {
    "switch (a) { case 1: b = 2; break; case 5: b = 3; break; case 100: b++; } return b;": (
        "switch {1: . break; 5: . break; 100: . break; else: .} return"
    ),
    "switch (a) { case 1: case 5: b = 7; break; case 100: b = 3; } return b;": (
        "switch {1: ; 5: . break; 100: . break; else: .} return"
    ),
    "switch (a) { case 1: case 5: default: b += 3; } return b;": "return",
    "switch (a) { case 1: b = 2; break; default: b = 2; } return b;": ". return",
    "switch (a & 3) { case 0: b += 5; break; case 1: b++; break; case 2: b *= 9; break;"
    " case 3: b ^= 5; } return b;": (
        "switch {0: . break; 1: . break; 2: . break; 3: . break; else: .} return"
    ),
    # A case leaves the function, or a `switch` it holds, by itself.
    "switch (a) { case 0: return b * 3; case 1: return b * 5; case 5: b++; } return b;": (
        "switch {0: return; 1: return; 5: . break; else: .} return"
    ),
    "switch (a) { case 0: b += 5; break; case 1: if (b > 3) break; b *= 7; break; default: b--; }"
    " return b;": "switch {0: . break; 1: if t {.} else {.} break; else: .} return",
    "switch (a) { case 0: switch (b) { case 1: b = 9; break; case 2: b = 11; } b++; break;"
    " case 1: b = 3; } return b;": (
        "switch {0: switch {1: . break; 2: . break; else: .} . break; 1: . break; else: .} return"
    ),
    # Cases go on into one another, and what the most of them come to stands after it.
    "switch (a) { case 0: b += 5; case 1: b++; case 5: b *= 3; break; case 100: b = 9; break;"
    " default: return a; } return b;": (
        ". switch {0: .; 1: . break; 5: . break; 100: . return; else: return} . return"
    ),
    "switch (a) { case 0: b += 5; if (b & 1) break; case 1: b++; } return b;": (
        "switch {0: . if t {. return} else {.} break; 1: . break; else: . return} . return"
    ),
    "switch (a) { case 0: b += 5; break; case 1: b *= 3; default: b -= 4; } return b;": (
        "switch {0: . return; 1: . break; else: .} . return"
    ),
    "switch (a) { case 0: b += 5; goto x; case 1: b += 7; goto x; case 5: b = 2; break; default:"
    " b = 3; break; x: b *= 9; b ^= 5; b *= b; b++; } b += 4; return b;": (
        "switch {0: . break; 1: . break; 5: . return; else: . return} . return"
    ),
    "switch (a) { case 0: b += 5; case 1: b *= 3; case 5: b -= 7; break; default: b = 9; } "
    + LONG: ". switch {0: .; 1: .; 5: . break; else: .} . if t {.} else {.} return",
    # One that others go on into need not come to what stands after it,
    "switch (a) { case 1: b += 5; case 5: b *= 3; b ^= b >> 3; b *= b; b ^= b >> 5; b *= b;"
    " return b; case 0: b += 4; break; default: b ^= 5; } " + LONG: (
        ". switch {1: .; 5: . return; 0: . break; else: .} . if t {.} else {.} return"
    ),
    # and what stands after it is not the first of them where a case goes on into two others,
    "switch (a) { case 0: b++; if (b & 1) goto x; case 1: b ^= b >> 7; b *= b; b ^= b >> 5;"
    " b *= b; return b; case 5: b += 5; case 100: b ^= b >> 3; b *= b; b ^= b >> 5; b *= b;"
    " return b; default: x: b ^= b >> 9; b *= b; b ^= b >> 5; b *= b; return b; }": (
        ". switch {1: . break; 5: .; 100: . return; 0: . if t {.} else {. break}; else: . return}"
        " . return"
    ),
    # and a short way out that some come to by themselves is written once at the end.
    "switch (a) { case 0: b += 5; break; case 1: b++; break; case 100: goto out; default: b ^= 1;"
    " goto out; } b *= 3; if (b & 1) b += 7; out: return b;": (
        "switch {0: . break; 1: . break; 100: . return; else: . return} . if t {.} else {.} return"
    ),
    # In a loop, a case goes on with it or leaves it.
    "while (b < 90) { switch (a) { case 0: b += 5; break; case 1: b += 7; continue; case 5:"
    " goto out; default: b += 50; } b += 9; } out: return b;": (
        ". while t {switch {0: . break; 1: . continue; 5: return; else: .} .} return"
    ),
    "while (b < 90) { switch (a) { case 0: b += 50; break; case 1: b += 7; default: b += 9;"
    " continue; } b += 9; } return b;": (
        ". while t {switch {0: . continue; 1: . break; else: .} .} return"
    ),
    "for (;;) { switch (a) { case 0: b += 5; break; case 1: b += 7; break; default: return b; }"
    " a++; }": ". while {switch {0: . break; 1: . break; else: return} .}",
    # What comes after an `if` around one is no jump away from its cases.
    "if (b > 3) { switch (a) { case 0: b += 5; case 1: b += 7; break; default: b = 3; } } "
    + LONG: "if t {. switch {0: .; 1: . break; else: .}} else {.} . if t {.} else {.} return",
}
# What only a `goto` can write.
LEAPS = {
    # One that passes what comes next goes to where that is over,
    "if (a > 5) { if (b > 5) goto x; b = a * 3; } b = b * 5 + a;"
    " x: b *= b; b *= b; b *= b; b *= b; return b;": (
        "if t {if t {. goto L1} else {.}} else {.} . L1: . return"
    ),
    "if (a > 5) { if (b > 5) goto x; b++; } b *= 3; x: " + LONG: (
        "if t {if t {. goto L1} else {.}} else {.} . L1: . if t {.} else {.} return"
    ),
    # or to the end of a loop's statements, where the next turn begins,
    "for (int i = 0; i < 9; i++) { if (i & 1) { if (b & 2) continue; b--; } b += i; } return b;": (
        ". while t {if t {if t {. goto L1} else {.}} else {.} . L1: .} return"
    ),
    "for (int i = 0; i < 9; i++) { switch (a) { case 0: b += 5; break; case 1: b += 7; continue;"
    " default: b += 50; } b += 9; } return b;": (
        ". while t {switch {0: . break; 1: . goto L1; else: .} . L1: .} return"
    ),
    # out of a loop within it too.
    "while (a < 50) { a += 7; if (b & 1) { while (b < a) { if (b & 4) goto again; b += 3; } }"
    " b -= 9; again: ; } return b;": (
        ". while t {. if t {. while t {if t {. goto L1} else {.}} .} else {.} . L1:} return"
    ),
    # One out of two loops, or out of a loop and a `switch`, goes to what follows both.
    "while (a < 90) { a += 7; while (b < a) { b += 3; if (b & 4) goto out; } b -= 9; } b += 5;"
    " out: " + LONG: (
        ". while {if t {. while t {. if t {. goto L1} else {.}} .} else {. break}}"
        " L1: . if t {.} else {.} return"
    ),
    "while (a < 90) { a += 7; switch (b & 3) { case 0: goto out; case 1: b += 3; break; default:"
    " b++; } } b += 5; out: " + LONG: (
        ". while {if t {. switch {0: . goto L1; 1: . break; else: .}} else {. break}}"
        " L1: . if t {.} else {.} return"
    ),
    # though a short one is written where it leaves.
    "if (a > 5) { while (b < a) { b += 3; if (b & 4) goto far; } b ^= 9; goto end; far:"
    " return b * 7 ^ a; } b -= 5; end: " + LONG: (
        "if t {. while t {. if t {return} else {.}} .} else {.} . if t {.} else {.} return"
    ),
    # Each place that is jumped to has a label of its own.
    "if (a > 5) { if (b > 5) goto x; b = a * 3; } b = b * 5 + a; x: b *= b; b ^= b >> 3; b *= b;"
    " b++; if (a > 1) { if (b & 1) goto y; b = a * 5; } b = b * 7 + a; y: " + LONG: (
        "if t {if t {. goto L1} else {.}} else {.} . L1: . if t {if t {. goto L2} else {.}}"
        " else {.} . L2: . if t {.} else {.} return"
    ),
    # What a loop around has after it is not what the loop in it goes on to.
    "int i = 0, j = 0, n = b & 7; do { do { while (n-- > 0) { switch (a & 3) { case 1: goto x; }"
    " } } while (++i < 2); x: ; } while (++j < 3); return b + i * 9 + n;": (
        ". while {. while {. while t {switch {1: . goto L1; else: .}} . if t {.} else {. break}}"
        " L1: . if t {.} else {break}} return"
    ),
    # A way out of a loop that another comes to in the end stands after it with that one.
    "while (a < 90) { a += 7; while (b < a) { b += 3; if (b & 4) goto far; } b ^= 9;"
    " if (b & 8) continue; b *= 3; if (b & 16) continue; far: b -= 5; b ^= b >> 2; b *= 3; b++;"
    " if (b & 32) break; } " + LONG: (
        ". while {if t {. while t {. if t {. goto L1} else {.}} . if t {. continue}"
        " else {. if t {. continue} else {.}} L1: . if t {. break} else {.}} else {. break}}"
        " . if t {.} else {.} return"
    ),
    # Cases that go on into one another in no order go to what they share, after the `switch`.
    "switch (a) { default: b += 5; if (b > 9) break; case 1: b *= 3; break; case 5: b = 2; } "
    + LONG: (
        "switch {1: . break; 5: . goto L1; else: . if t {. goto L1} else {.}}"
        " . L1: . if t {.} else {.} return"
    ),
    "switch (a) { case 0: b += 5; goto x; case 1: b += 7; goto x; case 5: b = 2; break; default:"
    " b = 3; break; x: b *= 9; b ^= 5; b *= b; b++; } " + LONG: (
        "switch {0: . break; 1: . break; 5: . goto L1; else: . goto L1}"
        " . L1: . if t {.} else {.} return"
    ),
    "switch (a) { case 0: b += 5; goto x; case 1: b += 7; case 5: x: b *= 9; b ^= 5; b *= b; b++;"
    " break; default: b = 3; } " + LONG: (
        "switch {0: . break; 1: . break; 5: . break; else: . goto L1}"
        " . L1: . if t {.} else {.} return"
    ),
    "switch (a) { case 0: b += 5; goto x; case 1: b++; goto x; case 5: x: b ^= b >> 3; b *= b;"
    " b ^= b >> 5; b *= b; return b; case 100: b += 4; break; default: b ^= 5; } " + LONG: (
        "switch {0: . break; 1: . break; 5: . break; 100: . goto L1; else: . goto L1}"
        " . return L1: . if t {.} else {.} return"
    ),
    # Of the ways to write one the way with the fewest jumps is taken: a case goes on into the
    # next though another leaves for elsewhere,
    "if (b > 3) { switch (a & 7) { case 0: b += 5; goto out; case 1: b ^= 3; case 2: b += 7;"
    " break; default: b++; } b ^= a; if (b & 1) b += 3; else b *= 5; } b++; out: " + LONG: (
        "if t {. switch {0: . goto L1; 1: .; 2: . break; else: .} . if t {.} else {.}} else {.}"
        " . L1: . if t {.} else {.} return"
    ),
    "for (;;) { switch (a & 7) { case 0: b = 5; goto out; case 1: b = 7; goto out; case 5: b += 3;"
    " case 6: b += 50; break; default: b += 9; } a += 3; } out: " + LONG: (
        ". while {. switch {0: . goto L1; 1: . goto L1; 5: .; 6: . break; else: .} .}"
        " L1: . if t {.} else {.} return"
    ),
    # and what two cases share is in one of them.
    "switch (a & 7) { case 0: b += 5; if (b & 1) goto two; b ^= a; break; case 1: b ^= 3; case 2:"
    " b += 7; two: b *= 3; break; case 3: b -= 9; default: b++; } " + LONG: (
        ". switch {0: . if t {.} else {. goto L1} break; 1: .; 2: . break; 3: .; else: . goto L1}"
        " . L1: . if t {.} else {.} return"
    ),
}
# A loop that is entered in more than one place is entered in one after what is left of the
# first turn, where that leaves less to follow than a test that says where to go on.
ENTERED = {
    "if (a & 1) goto in; while (a < 50) { b += 3; in: a += 7; } return b;": (
        "if t {.} else {.} while t {.} return"
    ),
    "x: if (a & 1) goto y; z: b += 3; y: a += 7; if (b & 4) goto x; if (a < 50) goto z;"
    " return b;": (
        ". while {if t {.} else {.} while {. if t {break} else {if t {.} else {return}}} .}"
    ),
    # In three places, handed something else in each.
    "int i = b & 15; if (a == 1) { i += 2; goto one; } if (a == 2) { b *= 5; goto two; }"
    " for (;;) { b += i; one: b ^= 9; i++; two: b += 3; if (++i > 40) break; } return b + i;": (
        ". if t {.} else {if t {.} else {. goto L1}} . L1: while t {.} return"
    ),
    # One such loop in another.
    "int i = 0, j = 0; if (a & 1) goto out; for (; i < 5; i++) { b += 3; if (b & 2) goto in;"
    " for (j = 0; j < 4; j++) { b ^= j; in: b += 7; } out: b *= 3; } return b;": (
        "if t {.} else {.} while t {. if t {.} else {.} while t {.} .} return"
    ),
}


@needs_clang
@pytest.mark.parametrize(
    "wanted",
    [CHOICES, KNOWN, WAYS_OUT, LOOPS, ALONE, AFTER, SWITCHES, LEAPS, ENTERED],
)
def test_a_function_is_written_as_statements(tmp_path: Path, wanted: dict[str, str]) -> None:
    assert forms(tmp_path, wanted) == wanted


def made_equal(region: Region) -> None:
    """Turn each 78 into a 77 that is an operation of its own."""
    simplify_regions([region])
    straighten(region)
    for op in region.walk():
        if isinstance(op, ConstOp) and constant(op.result) == 78:
            op.properties["value"] = IntegerAttr(77, 32)


def unread(region: Region) -> None:
    """Have nothing read what is loaded."""
    (load,) = (op for op in region.walk() if isinstance(op, LoadOp))
    number = next(op for op in region.walk() if isinstance(op, InputOp))
    load.result.replace_all_uses_with(number.result)


def handed_on(region: Region) -> None:
    """Have every way to the last block hand it the first number, which it may read itself."""
    simplify_regions([region])
    straighten(region)
    last = region.blocks.last
    number = next(op for op in region.walk() if isinstance(op, InputOp)).result
    assert last is not None
    for edge in predecessors(last):
        edge.append(number)
    given = last.insert_arg(number.type, len(last.args))
    number.replace_uses_with_if(given, lambda use: use.operation.parent is last)


def handed_straight(region: Region) -> None:
    """Have each case that only hands on a number go straight to where that goes."""
    simplify_regions([region])
    lift_numbers(region)
    (switch,) = (block for block in region.blocks if isinstance(block.last_op, cf.SwitchOp))
    for edge in successor_edges(switch):
        if isinstance(edge.successor.first_op, cf.BranchOp):
            (way,) = successor_edges(edge.successor)
            edge.set_successor(way.successor)
            edge.assign(way.operands)


# The form of a function as it is, and after a change to its blocks.
CHANGED = {
    # What every way hands on alike is not set on any.
    "static int s; if (a > 1) s = b; return a * b;": (
        handed_on,
        "if t {.} return",
        "if t {.} return",
    ),
    # Ways that hand on equal numbers are alike, whatever operations those come from.
    "int n; if (a > 1) n = 77; else n = 78; return n * b;": (
        made_equal,
        "if t {.} else {.} return",
        "return",
    ),
    # What is handed a number has a variable to be set before its test.
    "int n; if (a > 1) { if (b > 1) goto x; n = 77; } else n = 78; if (n < b) goto x;"
    " return b * 7; x: " + LONG: (
        made_equal,
        "if t {if t {goto L1} else {.}} else {.} if t {return} L1: . if t {.} else {.} return",
        "if (t || t) {. if t {return}} . if t {.} else {.} return",
    ),
    # Ways that hand numbers of their own to what comes after a `switch` are not one,
    "switch (a) { case 1: b = 2; break; case 5: b = 3; break; case 100: b++; break; default:"
    " b = 4; } " + LONG: (
        handed_straight,
        "switch {1: . break; 5: . break; 100: . break; else: .} . if t {.} else {.} return",
        "switch {1: . break; 5: . break; 100: . break; else: .} . if t {.} else {.} return",
    ),
    # so that where they go to is what comes after it.
    "switch (a) { case 1: b = 2; goto x; case 5: b = 3; break; case 100: b++; break; default:"
    " b = 4; goto x; } " + LONG + " x: b ^= b >> 5; b *= b; b ^= b >> 7; b *= b; return b;": (
        handed_straight,
        ". switch {5: . break; 100: . break; 1: .; else: . return} . if t {.} else {.} return",
        ". switch {1: . break; 100: .; 5: . if t {.} else {.} return; else: .} . return",
    ),
    # Nor do such ways make a case one that others go on into.
    "if (b > 3) { switch (a) { case 0: b += 5; case 1: b += 7; break; case 2: b = 5; goto out;"
    " case 3: b = 9; goto out; default: b = 3; } } " + LONG + " out: return b * 7 ^ a;": (
        handed_straight,
        "if t {. switch {0: .; 1: . break; 2: . return; 3: . return; else: .}} else {.}"
        " . if t {.} else {.} return",
        "if t {. switch {0: .; 1: . break; 2: . return; 3: . return; else: .}} else {.}"
        " . if t {.} else {.} return",
    ),
    # A short way out is no longer for being handed what nothing there reads.
    "int p = a, q = b, r = 3; if (a > 5) { switch (b) { case 7: goto x; case 8: a++; break;"
    " default: a += 7; } b = a * 3; } b = b * 5 + a; p = b * 3; q = b ^ a; r = b & a;"
    " x: return p * q + r;": (
        handed_on,
        "if t {switch {7: . return; 8: . break; else: .} .} else {.} . return",
        "if t {switch {7: . return; 8: . break; else: .} .} else {.} . return",
    ),
    # A number nothing reads is no statement.
    "static const int s = 3; if (a > 1) { int n = s; if (b > 1) b += n; } return b;": (
        unread,
        "if t {. if t {.} else {.}} else {.} return",
        "if (t && t) {.} else {.} return",
    ),
}


@needs_clang
@pytest.mark.parametrize("body", CHANGED)
def test_a_change_to_the_blocks_is_seen(tmp_path: Path, body: str) -> None:
    change, before, after = CHANGED[body]
    with written(tmp_path, f"long f(int a, int b) {{ {body} }}") as program:
        assert said(made_of(program, "f")) == before
        assert said(made_of(program, "f", change)) == after


@needs_clang
def test_a_way_out_written_again_has_variables_of_its_own(tmp_path: Path) -> None:
    """The first way to it only goes on to it, and what that sets is read at the end."""
    body = (
        "if (a > 5) return 9; if (b > 1) { if (a < -5) return 3; b++; } b *= 7; return b ? 4 : 5;"
    )
    with written(tmp_path, f"long f(int a, int b) {{ {body} }}") as program:
        made = made_of(program, "f")
    assert made is not None
    values = [clike.expression_of(op.value) for op in made.walk() if isinstance(op, clike.ReturnOp)]
    reads = [value.owner for value in values if value is not None]
    assert len({read.place for read in reads if isinstance(read, clike.ReadOp)}) == 2


SIGNS = {
    # What is divided as a signed number is signed, and so is what is handed on to it.
    "int n = a; if (b) n = b * 2; if (a > b) n++; return n / 3;": "int32 int32",
    "unsigned n = a; if (b) n = b * 2; if (a > b) n++; return n / 3;": "uint32 uint32",
    # One number handed to two variables says nothing of either.
    "int n = 0; unsigned m = 0; if (a > 5) { n = a * 2; m = b * 3; } return n / 3 + m / 5;": (
        "uint32 int32"
    ),
}


@needs_clang
@pytest.mark.parametrize("body", SIGNS)
def test_variables_have_the_sign_of_what_they_are_handed_on_to(tmp_path: Path, body: str) -> None:
    with written(tmp_path, f"long f(int a, int b) {{ {body} }}") as program:
        made = made_of(program, "f")
    assert made is not None
    kinds = [clike.held(op.result) for op in made.body.block.ops if isinstance(op, clike.LocalOp)]
    assert (
        " ".join(
            f"{'' if kind.signed.data else 'u'}int{kind.bits.data}"
            for kind in kinds
            if isinstance(kind, clike.IntType)
        )
        == SIGNS[body]
    )


@needs_clang
def test_a_block_that_goes_back_to_itself_is_a_loop(tmp_path: Path) -> None:
    with written(tmp_path, "long f(int a, int b) { for (;;) b++; }") as program:
        assert said(shaped(*in_blocks(program, "f"))) == "while {}"


@needs_clang
def test_a_computed_jump_is_not_written_here(tmp_path: Path) -> None:
    with written(tmp_path, "long f(long a, int b) { return a; }") as program:
        lowered, context = in_blocks(program, "f")
        (last,) = (op for op in lowered.body.walk() if isinstance(op, ReturnOp))
        jump = BranchIndOp.build(
            operands=last.operands, successors=[[]], properties={"targets": ArrayAttr([])}
        )
        Rewriter.replace_op(last, jump)
        assert shaped(lowered, context) is None
