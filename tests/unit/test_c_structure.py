"""Blocks and branches written as the statements of C: which statements those are, and that
the function gives what its blocks gave."""

from collections.abc import Callable, Iterable
from pathlib import Path

import pytest
from tests.unit.test_c_frontend import GIVEN, read
from tests.unit.test_c_source import needs_clang, written
from tests.unit.test_straighten import answers
from xdsl.dialects import func
from xdsl.dialects.builtin import ArrayAttr, IntegerAttr, ModuleOp
from xdsl.ir import Block, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.analysis.session import Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import c
from ouroboros.dialects.pcode import BranchIndOp, ConstOp, InputOp, LoadOp, ReturnOp, constant
from ouroboros.passes.c_eval import Machine, Memory
from ouroboros.passes.c_lower import LowerC
from ouroboros.passes.c_structure import shaped
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.simplify_regions import simplify_regions
from ouroboros.passes.straighten import straighten


def asked(value: SSAValue) -> str:
    """The `&&` and `||` of a test, with a `t` for whatever they join."""
    op = value.owner
    if isinstance(op, c.BinaryOp) and op.op.data in ("&&", "||"):
        assert value.type == c.BOOL
        return f"({asked(op.lhs)} {op.op.data} {asked(op.rhs)})"
    return "t"


def choice(op: c.IfOp) -> str:
    test = c.expression_of(op.cond)
    assert test is not None
    otherwise = form(op.otherwise.block)
    said = f"if {asked(test)} {{{form(op.then.block)}}}"
    return f"{said} else {{{otherwise}}}" if otherwise else said


def form(block: Block) -> str:
    """The choices and the jumps of a block of statements, with a `.` for any others."""
    parts: list[str] = []
    for op in block.ops:
        if isinstance(op, c.IfOp):
            parts.append(choice(op))
        elif isinstance(op, c.ReturnOp):
            parts.append("return")
        elif isinstance(op, c.ExprOp) and parts[-1:] != ["."]:
            parts.append(".")
    return " ".join(parts)


def in_blocks(program: ProgramDB, name: str) -> tuple[func.FuncOp, FunctionContext]:
    function = program.function_named(name)
    assert function is not None
    module = ModuleOp([read(program, name)])
    context = FunctionContext(Analysis(program), function.entry)
    LowerC().apply(module, context)
    return next(op for op in module.ops if isinstance(op, func.FuncOp)), context


def made_of(
    program: ProgramDB, name: str, change: Callable[[Region], object] = lambda _: None
) -> c.FuncOp | None:
    """The statements of a function, which must give what its blocks gave after `change`."""
    lowered, context = in_blocks(program, name)
    change(lowered.body)
    before = answers(program, lowered.body)
    made = shaped(lowered, context)
    if made is None:
        return None
    made.verify()
    machine = Machine(made, program, 8, {})
    for pair, (wanted, _) in zip(GIVEN, before, strict=True):
        ran = machine.run(lambda key, _, pair=pair: pair[key[1]], Memory(program, False, 0))
        assert ran.finished, ran.why
        assert ran.value % 2**64 == wanted, (name, pair)
    return made


def said(made: c.FuncOp | None) -> str:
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
    "if (a > 1 && !(b > 1 && a < b)) b += a; return b;": ("if (t && (t || t)) {.} else {.} return"),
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
    # One that is come to from somewhere else as well stays a test of its own.
    "static int s; if (a < -5) s = a; else if (a > 5) goto x; if (b > 1) goto x; b -= 9;"
    " x: return b;": "if t {.} else {if t {. return}} if t {.} else {.} return",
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
    # Written again, it has variables of its own, and the end of the function keeps its own.
    "if (a > 5) return 9; if (b > 1) { if (a < -5) return 3; b++; } b *= 7; return b ? 4 : 5;": (
        "if t {.} else {if t {if t {. return} else {.}} else {.} if t {.} else {.} return} return"
    ),
    "if (a > 5) { if (b > 5) goto x; b = a * 3; } b = b * 5 + a;"
    " x: b *= b; b *= b; b *= b; return b;": "if t {if t {. return} else {.}} else {.} . return",
}
# What only a jump could write, or is not written here.
LEFT = [
    "if (a > 5) { if (b > 5) goto x; b = a * 3; } b = b * 5 + a;"
    " x: b *= b; b *= b; b *= b; b *= b; return b;",
    "if (a > 5) { if (b > 5) goto x; b++; } b *= 3; x: " + LONG,
    "do b += a | 1; while (b < 90 && b > -90); return b;",
    "while (b < 90 && b > -90) { if (b & 4) b *= 3; b += a | 1; } return b;",
    "switch (a) { case 1: b = 2; break; case 5: b = 3; break; case 100: b++; } return b;",
]


@needs_clang
@pytest.mark.parametrize("wanted", [CHOICES, WAYS_OUT, dict.fromkeys(LEFT, "-")])
def test_a_function_is_written_as_its_choices(tmp_path: Path, wanted: dict[str, str]) -> None:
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


# The form of a function as it is, and after a change to its blocks.
CHANGED = {
    # Ways that hand on equal numbers are alike, whatever operations those come from.
    "int n; if (a > 1) n = 77; else n = 78; return n * b;": (
        made_equal,
        "if t {.} else {.} return",
        ". return",
    ),
    # What is handed a number has a variable to be set before its test.
    "int n; if (a > 1) { if (b > 1) goto x; n = 77; } else n = 78; if (n < b) goto x;"
    " return b * 7; x: " + LONG: (
        made_equal,
        "-",
        "if (t || t) {. if t {return}} . if t {.} else {.} return",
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
    values = [c.expression_of(op.value) for op in made.walk() if isinstance(op, c.ReturnOp)]
    reads = [value.owner for value in values if value is not None]
    assert len({read.place for read in reads if isinstance(read, c.ReadOp)}) == 2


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
    kinds = [c.held(op.result) for op in made.body.block.ops if isinstance(op, c.LocalOp)]
    assert (
        " ".join(
            f"{'' if kind.signed.data else 'u'}int{kind.bits.data}"
            for kind in kinds
            if isinstance(kind, c.IntType)
        )
        == SIGNS[body]
    )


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
