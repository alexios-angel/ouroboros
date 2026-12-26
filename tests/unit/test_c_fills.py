"""Loops that set each element of an array to one value, as `memset`, and those near them that
are left as they are."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import pytest
from tests.unit.test_c_source import needs_clang, written

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import registry
from ouroboros.passes.pipeline import PassPipeline

SOURCE = """
typedef unsigned char u8; typedef unsigned long u64;
int g, m[40]; u8 t[40], s[40]; long w[40];
"""


def statements_of(analysis: Analysis, name: str) -> str:
    """The statements of a function in abstract C, on one line."""
    passes = registry.get("frontends", analysis.frontend).passes
    function = analysis.program.function_named(name)
    assert function is not None
    pipeline = PassPipeline(passes=passes, emitter="c-abstract")
    text = pipeline.compute(analysis, function.entry).text
    body = text.partition(f"void {name}")[2].partition("{\n")[2].rpartition("}")[0]
    return " ".join(body.split())


def abstract(folder: Path, bodies: Iterable[str]) -> dict[str, str]:
    """The abstract C of functions with these bodies."""
    bodies = list(bodies)
    head = "void f{}(int *p, u8 *q, u64 n, int c)"
    functions = [f"{head.format(at)} {{ {body} }}\n" for at, body in enumerate(bodies)]
    with written(folder, SOURCE + "".join(functions)) as program:
        analysis = Analysis(program)
        return {body: statements_of(analysis, f"f{at}") for at, body in enumerate(bodies)}


FILLED = {
    "for (int i = 0; i < 40; i++) m[i] = 0;": ("memset(m, 0, 160);"),
    "for (int i = 0; i < 40; i++) w[i] = 0;": ("memset(w, 0, 320);"),
    "for (u64 i = 0; i < n; i++) p[i] = 0;": ("memset(param_1, 0, (uint64_t)param_3 * 4);"),
    "for (u64 i = 0; i < n; i++) q[i] = 0;": ("memset((void *)param_2, 0, (uint64_t)param_3);"),
    "for (u64 i = 0; i < n; i++) q[i] = c;": (
        "memset((void *)param_2, (int)param_4, (uint64_t)param_3);"
    ),
    "for (int i = 0; i < 40; i++) t[i] = 32;": ("memset(t, 32, 40);"),
    # The count is 0 after the loop, but only once the pointer has been moved on by it.
    "for (; n; n--) *p++ = 0; g = n + *p;": (
        "memset(param_1, 0, (uint64_t)param_3 * 4); param_1 += param_3; g = *param_1;"
    ),
    "if (n) { for (;;) { *p++ = 0; if (n == 1) break; n--; } g = n; }": (
        "if (param_3 != 0) { memset(param_1, 0, (uint64_t)param_3 * 4); param_3 = 1; g = param_3; }"
    ),
    # A count that is one number is read as that, and one that is set twice is not.
    "u64 a = (u64)t; for (n = 5; n; n--) { *(long *)a = 0; a += 8; } *(u8 *)a = 1;": (
        "uint64_t local_1 = (uint64_t)t; memset((void *)local_1, 0, 40); local_1 += 40; "
        "*(uint8_t *)local_1 = 1;"
    ),
    "u64 a = 9; if (c) { a = 7; g = 2; } for (u64 i = 0; i < a; i++) q[i] = 0;": (
        "uint64_t local_1 = 9; if (param_4 != 0) { g = 2; local_1 = 7; } "
        "memset((void *)param_2, 0, (uint64_t)local_1);"
    ),
    "u64 a = (u64)p; for (u64 i = 0; i < 9; i++) *(int *)(a + i * 4) = 0;": (
        "memset(param_1, 0, 36);"
    ),
    "for (u64 i = 0; i < 9; i++) *(int *)(n * 3 + i * 4) = 0;": (
        "memset((void *)(param_3 * 3), 0, 36);"
    ),
}
COPIED = {
    "for (int i = 0; i < 40; i++) t[i] = s[i];": "memcpy(t, s, 40);",
    "for (u64 i = 0; i < n; i++) ((long *)m)[i] = w[i];": ("memcpy(m, w, (uint64_t)param_3 * 8);"),
    "for (u64 i = 0; i < n; i++) t[i] = *(u8 *)(c * 3ul + (u64)s + i);": (
        "memcpy(t, (void *)((int64_t)param_4 * 3 + (uint64_t)s), (uint64_t)param_3);"
    ),
    # The pointers and the count go on after it, and the count is a number.
    "u64 a = (u64)t, b = (u64)w; for (n = 5; n; n--) { *(long *)a = *(long *)b; a += 8; b += 8; }"
    " *(u8 *)a = *(u8 *)b;": (
        "uint64_t local_1 = (uint64_t)w; uint64_t local_2 = (uint64_t)t; "
        "memcpy((void *)local_2, (void *)local_1, 40); local_2 += 40; local_1 += 40; "
        "*(uint8_t *)local_2 = *(uint8_t *)local_1;"
    ),
    "u64 a; if (c) { a = (u64)t; g = 1; } else a = (u64)s; for (u64 i = 0; i < n; i++)"
    " *(u8 *)(a + i) = ((u8 *)w)[i];": (
        "uint8_t *local_1 = (uint8_t *)s; if (param_4 != 0) { g = 1; local_1 = (uint8_t *)t; } "
        "memcpy(local_1, w, (uint64_t)param_3);"
    ),
}
# Those of what may be one array, and of items of two sizes or steps.
UNCOPIED = [
    "for (u64 i = 0; i < n; i++) q[i] = t[i];",
    "u64 a; if (c) { a = (u64)t; g = 1; } else a = (u64)s; for (u64 i = 0; i < n; i++)"
    " *(u8 *)(a + i) = t[i];",
    "u64 a; if (c) { a = (u64)t; g = 1; } else a = n; for (u64 i = 0; i < n; i++)"
    " *(u8 *)(a + i) = s[i];",
    "for (int i = 0; i < 30; i++) t[i] = (t + 1)[i];",
    "u64 a; if (c) { a = (u64)w; g = 1; } else a = (u64)m; for (u64 i = 0; i < n; i++)"
    " t[i] = *(u8 *)((u64)s + ((u64)q - a) + i);",
    "for (u64 i = 0; i < n; i++) m[i] = w[i];",
    "for (u64 i = 0; i < n; i++) t[i] = s[i * 2];",
]
KEPT = {
    "for (u64 i = 0; i < 9; i++) *(int *)(n * 3 + i * 8) = 0;": (
        "for (uint64_t local_1 = 0; local_1 < 9; local_1++) { *(uint32_t *)(param_3 * 3 + "
        "local_1 * 8) = 0; }"
    ),
    "for (int i = 0; i < 9; i++) p[i + 3] = 0;": (
        "for (int32_t local_1 = 0; local_1 < 9; local_1++) { param_1[(int32_t)(local_1 + 3)] = 0; }"
    ),
    "for (int i = 0; i < 40; i++) m[i] = 1;": (
        "for (int32_t local_1 = 0; local_1 < 40; local_1++) { ((uint32_t *)m)[local_1] = 1; }"
    ),
    "for (int i = 0; i < 40; i++) m[i + i] = 0;": (
        "for (int32_t local_1 = 0; local_1 < 40; local_1++) { ((uint32_t "
        "*)m)[(int32_t)(local_1 + local_1)] = 0; }"
    ),
    "for (int i = 1; i < 40; i++) m[i] = 0;": (
        "for (int32_t local_1 = 1; local_1 < 40; local_1++) { ((uint32_t *)m)[local_1] = 0; }"
    ),
    "for (int i = 0; i <= 38; i += 2) m[i] = 0;": (
        "for (int32_t local_1 = 0; local_1 <= 38; local_1 += 2) { ((uint32_t *)m)[local_1] = 0; }"
    ),
    "for (int i = 0; i < c; i++) p[i] = 0;": (
        "for (int32_t local_1 = 0; local_1 < param_4; local_1++) { param_1[local_1] = 0; }"
    ),
    "for (u64 i = 0; i < n; i++) q[i] = i;": (
        "for (uint64_t local_1 = 0; local_1 < param_3; local_1++) { param_2[local_1] = local_1; }"
    ),
    "for (u64 i = 0; i < n; i++) q[i] = g;": (
        "for (uint64_t local_1 = 0; local_1 < param_3; local_1++) { *(uint8_t *)(param_2 + "
        "local_1) = g; }"
    ),
    "for (u64 i = 0; i < n; i++) p[i] = 0, g++;": (
        "for (uint64_t local_1 = 0; local_1 < param_3; local_1++) { param_1[local_1] = 0; g++; }"
    ),
    "for (u64 i = 0; i < n; i++) q[i * 4] = 0;": (
        "for (uint64_t local_1 = 0; local_1 < param_3; local_1++) { param_2[local_1].field_0 = 0; }"
    ),
    "u64 i; for (i = 0; i < 9; i++) p[i] = 0; g = i * n;": (
        "uint64_t local_1; for (local_1 = 0; local_1 < 9; local_1++) { param_1[local_1] = 0; "
        "} g = local_1 * param_3;"
    ),
    "u64 a = (u64)p; for (u64 i = 0; i < 9; i++) *(int *)(a + i * 8) = 0;": (
        "for (uint64_t local_1 = 0; local_1 < 9; local_1++) { param_1[local_1].field_0 = 0; }"
    ),
}


@needs_clang
@pytest.mark.parametrize("table", [FILLED, COPIED, KEPT], ids=["filled", "copied", "kept"])
def test_a_loop_that_sets_each_element_is_a_call(tmp_path: Path, table: dict[str, str]) -> None:
    assert abstract(tmp_path, table) == table


@needs_clang
def test_a_copy_within_what_may_be_one_array_stays_a_loop(tmp_path: Path) -> None:
    texts = abstract(tmp_path, UNCOPIED).values()
    assert all("for (" in text and "memcpy" not in text for text in texts)
