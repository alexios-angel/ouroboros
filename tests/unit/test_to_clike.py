"""The high-level C of small functions: the order in which the variables that are read where
control goes on are set."""

from collections.abc import Iterable
from pathlib import Path
from textwrap import dedent

import pytest
from tests.unit.test_c_frontend import GIVEN
from tests.unit.test_c_source import needs_clang, written
from tests.unit.test_clike_structure import in_blocks
from tests.unit.test_reals import back, function, store
from tests.unit.test_straighten import answers
from xdsl.dialects.func import FuncOp

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import registry
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.machine.evaluate import Machine, Memory
from ouroboros.passes.pcode.to_clike import PcodeRaiser, tangle
from ouroboros.passes.pipeline import PassPipeline


def finished(program: ProgramDB, name: str) -> tuple[clike.FuncOp, str]:
    """What the passes make of a function, and its high-level C."""
    analysis = Analysis(program)
    passes = registry.get("frontends", analysis.frontend).passes
    pipeline = PassPipeline(passes=passes, emitter="c-high")
    function = program.function_named(name)
    assert function is not None
    context = FunctionContext(analysis, function.entry, pipeline.given())
    module = pipeline.begin(context)
    pipeline.run_passes(module, context)
    text = registry.get("emitters", "c-high").emit(module, context)
    return next(op for op in module.ops if isinstance(op, clike.FuncOp)), text


def statements_of(program: ProgramDB, name: str) -> str:
    """The high-level C of a function, which gives what the blocks it was made of gave,
    wherever those come to an end."""
    made, text = finished(program, name)
    machine = Machine(made, program, 8, {})
    blocks = answers(program, in_blocks(program, name)[0].body)
    for pair, gave in zip(GIVEN, blocks, strict=True):
        ran = machine.run(lambda key, _, pair=pair: pair[key[1]], Memory(program, False, 0))
        assert ran.finished == (gave is not None), ran.why
        assert gave is None or ran.value % 2**64 == gave[0], (text, pair)
    return dedent(text.partition("{\n")[2].rpartition("}")[0])


def high(folder: Path, bodies: Iterable[str]) -> dict[str, str]:
    """The high-level C of each function with one of these bodies, on one line. They share
    the globals `g`, `h` and `m`."""
    bodies = list(bodies)
    functions = (f"long f{at}(int a, int b) {{ {body} }}\n" for at, body in enumerate(bodies))
    with written(folder, f"int g, h, m[4];\n{''.join(functions)}") as program:
        found = [statements_of(program, f"f{at}") for at in range(len(bodies))]
    return {body: " ".join(text.split()) for body, text in zip(bodies, found, strict=True)}


# The statements of a function that takes two numbers, and those of its high-level C.
LOOPS = {
    # What the next turn reads as `b` is set after the last read of this turn's, so that
    # both are one variable.
    "do { a += b; b++; } while (b < 50); return a;": """\
        do {
            param_1 += param_2;
            param_2++;
        } while (param_2 < 50);
        return param_1;
    """,
    "int c = 0; do { c += a * b; a += b; b++; } while (b < 50); return c - a;": """\
        uint32_t local_1 = 0;
        do {
            local_1 += param_1 * param_2;
            param_1 += param_2;
            param_2++;
        } while (param_2 < 50);
        return (int32_t)(local_1 - param_1);
    """,
    # Where each is read by the other there is no such order.
    "do { int t = a; a = b; b = t + b; } while (b < 50 && b > -50); return a;": """\
        while ((int32_t)(param_1 + param_2) < 50 && (int32_t)(param_1 + param_2) > -50) {
            uint32_t local_1 = param_1 + param_2;
            param_1 = param_2;
            param_2 = local_1;
        }
        return param_2;
    """,
}


@needs_clang
@pytest.mark.parametrize("body", LOOPS)
def test_a_variable_is_set_after_its_last_read(tmp_path: Path, body: str) -> None:
    with written(tmp_path, f"long f(int a, int b) {{ {body} }}") as program:
        assert statements_of(program, "f") == dedent(LOOPS[body])


@pytest.mark.parametrize("nested", [False, True])
def test_a_way_out_with_a_value_nobody_set_is_a_way_out(tmp_path: Path, nested: bool) -> None:
    """Without it, what comes after it in the text would be done as well."""
    region = function(
        store("rdi", "rsi") + '%nothing = "pcode.undef"() : () -> i64\n'
        '%low = "pcode.subpiece"(%rsi, %zero) : (i64, i32) -> i8\n'
        '%test = "pcode.bool"(%low) : (i8) -> i1\n'
        "cf.cond_br %test, ^early, ^late\n^early:\n"
        + store("rsi", "rdi") + back("nothing") + "^late:\n" + store("rdi", "rdi") + back("rsi")
    )  # fmt: skip
    whole = region.parent_op()
    assert isinstance(whole, FuncOp)
    with written(tmp_path, "int f(int a) { return a; }\n") as program:
        made = PcodeRaiser(FunctionContext(Analysis(program), 0, {}), whole, nested).raised()
    exits = [op for op in made.walk() if isinstance(op, clike.ReturnOp)]
    assert len(exits) == 2 and all(op.regions[0].blocks for op in exits)


# A function that measures a place in a text, or tells it to another, and how.
PLACES = {
    'char *p = strchr("1qaz", a); return p - "1qaz";': "- (uint64_t)text_0",
    'char *p = strchr("1qaz", a); h = p - "1qaz"; return a;': "param_1) - (uint64_t)text_0;",
    'char *p = strchr("1qaz", a); h = (int)(p - "1qaz") * b; return a;': "- (uint64_t)text_0) * ",
    # A number that is in nothing the program has stays one, whole or cut.
    "return strlen(m) - 0x5C5C5C5C0000;": "- 0x5c5c5c5c0000",
    "h = strlen(m) - 0x5C5C0000; return a;": "- 0x5c5c0000",
}


@needs_clang
@pytest.mark.parametrize(("body", "said"), PLACES.items())
def test_how_far_a_place_is_into_a_text_is_measured_from_that_text(
    tmp_path: Path, body: str, said: str
) -> None:
    source = "char *strchr(const char *, int); unsigned long strlen(const char *);"
    source += f" char m[9]; int h; long f(int a, int b) {{ {body} }}"
    with written(tmp_path, source) as program:
        text = finished(program, "f")[1]
    assert said in text, text


COUNTED = {
    "g = a;": 0,
    "if (a) getchar();": 1,
    # An `else` counts, and one that only holds another `if` goes on with the same choice.
    "if (a) getchar(); else putchar(b);": 2,
    "if (a) getchar(); else if (b) putchar(b); else putchar(7);": 3,
    # So does each run of one operator that joins tests,
    "if (a && b && g) getchar();": 2,
    "if (a && b || g) getchar();": 3,
    "g = a && b;": 1,
    # and what stands in something counts for that too.
    "g = a ? b : h;": 1,
    "while (a--) g = b > g ? b : getchar();": 3,
    "while (a--) { if (b) getchar(); else putchar(a); }": 4,
    "for (int i = 0; i < a; i++) for (int j = 0; j < b; j++) if (getchar() == i) putchar(j);": 6,
}


@needs_clang
def test_what_is_hard_to_follow_is_counted(tmp_path: Path) -> None:
    head = "int getchar(void); int putchar(int); int g, h;\n"
    made = (f"void f{at}(int a, int b) {{ {body} }}\n" for at, body in enumerate(COUNTED))
    with written(tmp_path, head + "".join(made)) as program:
        found = [tangle(finished(program, f"f{at}")[0].body)[0] for at in range(len(COUNTED))]
    assert dict(zip(COUNTED, found, strict=True)) == COUNTED
