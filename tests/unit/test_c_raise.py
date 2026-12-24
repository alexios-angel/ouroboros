"""The order in which the variables that are read where control goes on are set."""

from pathlib import Path
from textwrap import dedent

import pytest
from tests.unit.test_c_source import needs_clang, written

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import registry
from ouroboros.passes.pipeline import PassPipeline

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
        analysis = Analysis(program)
        passes = registry.get("frontends", analysis.frontend).passes
        function = program.function_named("f")
        assert function is not None
        text = PassPipeline(passes=passes, emitter="c-high").compute(analysis, function.entry).text
    assert dedent(text.partition("{\n")[2].rpartition("}")[0]) == dedent(LOOPS[body])
