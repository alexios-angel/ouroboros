"""Memory read where its value is used, and nowhere that it could be another one."""

from pathlib import Path

import pytest
from tests.support import CORPUS, analysed
from tests.unit.test_c_source import needs_clang, written
from tests.unit.test_clike_structure import in_blocks
from tests.unit.test_straighten import answers
from tests.unit.test_to_clike import high as printed
from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import SSAValue

from ouroboros.dialects import high
from ouroboros.dialects.pcode import ConstOp, LoadOp, compute, int_type
from ouroboros.passes.graph.simplify_regions import simplify_regions
from ouroboros.passes.pcode.late_reads import Stretch, read_late, stretch
from ouroboros.sleigh.types import OPCODE_NUMBERS

DOWN = {
    # Past a store to another place a load goes down to where its value ends up,
    "g = a; int v = g; h = b; return v * 3 + h;": (
        "g = param_1; h = param_2; return (int32_t)(g * 3 + h);"
    ),
    "g = a ^ 5; int v = g; h = b; if (v > 9) h += 5; return h;": (
        "g = param_1 ^ 0x5; h = param_2; if ((int32_t)g > 9) { h += 5; } return (int32_t)h;"
    ),
    # with what is worked out of it before the store,
    "g = a; int v = g * 3 + 1; h = b; return v;": (
        "g = param_1; h = param_2; return (int32_t)(g * 3 + 1);"
    ),
    "m[1] = a; int v = m[1]; m[2] = b; return v * 3;": (
        "((uint32_t *)m)[1] = param_1; ((uint32_t *)m)[2] = param_2; return "
        "(int32_t)(((uint32_t *)m)[1] * 3);"
    ),
    # and so does one of the function's own memory.
    "int p[2], *q = b > 99 ? p + 1 : p; *p = 5; *q = a; int v = *p; p[1] = b; return v * 3;": (
        "uint8_t frame_30[8]; uint32_t *local_1 = (uint32_t *)(param_2 > 99 ? "
        "(uint64_t)frame_30 + 4 : (uint64_t)frame_30); *(uint32_t *)frame_30 = 5; *local_1 = "
        "param_1; *(uint32_t *)((uint64_t)frame_30 + 4) = param_2; return "
        "(int32_t)(*(uint32_t *)frame_30 * 3);"
    ),
    # Of two that are read together it is the one that nothing changes on the way.
    "g = b; int v = g; h = a; int w = v * 3 + h; g = 4; return w + g;": (
        "g = param_2; uint32_t local_1 = g; h = param_1; g = 4; return (int32_t)(local_1 * 3 "
        "+ h + g);"
    ),
    # What is read of memory by way of what was read stays where it is,
    "m[1] = a; m[2] = 5; g = 1; long p = (long)m; int v = *(int *)(p + g * 4); m[1] = b; "
    "return v * 3;": (
        "((uint32_t *)m)[1] = param_1; ((uint32_t *)m)[2] = 5; g = 1; uint32_t local_1 = "
        "*(uint32_t *)((int64_t)(int32_t)(g * 4) + (uint64_t)m); ((uint32_t *)m)[1] = "
        "param_2; return (int32_t)(local_1 * 3);"
    ),
    # A store to the same bytes, or to some of them, is not passed,
    "g = a; int v = g; g = b; return v * 3 + g;": (
        "g = param_1; uint32_t local_1 = g; g = param_2; return (int32_t)(local_1 * 3 + g);"
    ),
    "g = a; int v = g; ((char *)&g)[1] = b; return v * 3 + g;": (
        "g = param_1; uint32_t local_1 = g; ((uint8_t *)&g)[1] = param_2; return "
        "(int32_t)(local_1 * 3 + g);"
    ),
    # nor one that may be anywhere, nor a call,
    "int *p = b > 200 ? &h : &g; g = a; int v = g; *p = 7; return v * 3 + g;": (
        "uint32_t *local_1 = (uint32_t *)(param_2 > 200 ? (uint64_t)&h : (uint64_t)&g); g = "
        "param_1; uint32_t local_2 = g; *local_1 = 7; return (int32_t)(local_2 * 3 + g);"
    ),
    "int other(int); if (a != 77) return b; g = a; int v = g; h = other(b); return v * 3 + h;": (
        "if (param_1 != 77) return param_2; g = param_1; uint32_t local_1 = g; h = "
        "other(param_2); return (int32_t)(local_1 * 3 + h);"
    ),
    # and what is not the program's own may be a device.
    "if (a != 77) return b; int v = *(int *)16; *(int *)32 = b; return v * 3;": (
        "if (param_1 != 77) return param_2; uint32_t local_1 = *(uint32_t *)16; *(uint32_t "
        "*)32 = param_2; return (int32_t)(local_1 * 3);"
    ),
}
BACK = {
    # What was stored is read from its place by what asks for it later,
    "g = a * b; h = g > 9 ? 4 : g; return g;": (
        "g = param_1 * param_2; h = (int32_t)g > 9 ? 4 : g; return (int32_t)g;"
    ),
    "int v = a * b; g = v; if (v > 9) h = 4; else h = v; return h - v;": (
        "g = param_1 * param_2; if ((int32_t)g > 9) { h = 4; } else { h = g; } return "
        "(int32_t)(h - g);"
    ),
    # by what was worked out of it before the store as well,
    "int v = a * b; long w = v * 3L; g = v; h = 1; return w;": (
        "g = param_1 * param_2; h = 1; return (int64_t)(int32_t)g * 3;"
    ),
    "int v = a * b; int w = v ^ 5; g = v; h = 1; return w * 7;": (
        "g = param_1 * param_2; h = 1; return (int32_t)((g ^ 0x5) * 7);"
    ),
    # and where it is a sum, so is what the test of a part of it asks,
    "int v = a * b; g = v + 1; h = 2; if (v == -1) h = 3; return h;": (
        "g = param_1 * param_2 + 1; h = 2; if (g == 0) { h = 3; } return (int32_t)h;"
    ),
    "int v = a * b; g = v + 1; h = 2; if (v < 5) h = 3; return h;": (
        "int32_t local_1 = param_1 * param_2; g = local_1 + 1; h = 2; if (local_1 < 5) { h = "
        "3; } return (int32_t)h;"
    ),
    # but not once the place has something else, on any way,
    "int v = a * b; g = v; if (b > 1) g = 7; return g * 5 + v;": (
        "uint32_t local_1 = param_1 * param_2; g = local_1; if (param_2 > 1) { g = 7; } "
        "return (int32_t)(g * 5 + local_1);"
    ),
    "int v = a * b, i = 0; do { h = v * i; g = v; v += h + b; } while (++i < 3); return v + g;": (
        "uint32_t local_2 = param_1 * param_2; for (int32_t local_1 = 0; local_1 < 3; "
        "local_1++) { h = local_2 * local_1; g = local_2; local_2 += h + param_2; } "
        "return (int32_t)(local_2 + g);"
    ),
    "int v = a * b; g = v; int w = v * 3; g = 7; return w + g;": (
        "uint32_t local_1 = param_1 * param_2; g = local_1; g = 7; return (int32_t)(local_1 *"
        " 3 + g);"
    ),
    "int v = a * b; g = v; if (b > 1) h = v * 3; else { g = 5; h = v * 7; } return h + g;": (
        "uint32_t local_1 = param_1 * param_2; g = local_1; if (param_2 > 1) { h = local_1 * "
        "3; } else { g = 5; h = local_1 * 7; } return (int32_t)(h + g);"
    ),
    "int v = a * b; g = v; if (b > 1) { g = 5; h = v * 7; } else h = v * 3; return h + g;": (
        "uint32_t local_1 = param_1 * param_2; g = local_1; if (param_2 > 1) { g = 5; h = "
        "local_1 * 7; } else { h = local_1 * 3; } return (int32_t)(h + g);"
    ),
    # nor before it was stored there, nor on a way that does not pass the store,
    "int v = a * b; h = 1; if (v == 3) h = 2; g = v + 1; return h;": (
        "uint32_t local_1 = param_1 * param_2; h = 1; if (local_1 == 3) { h = 2; } g = "
        "local_1 + 1; return (int32_t)h;"
    ),
    "int v = a * b; h = v * 3; g = v; return h;": (
        "uint32_t local_1 = param_1 * param_2; h = local_1 * 3; g = local_1; return (int32_t)h;"
    ),
    "int v = a * b; if (b > 1) g = v; return v * 3;": (
        "uint32_t local_1 = param_1 * param_2; if (param_2 > 1) { g = local_1; } return "
        "(int32_t)(local_1 * 3);"
    ),
    # Numbers, parameters and what a loop goes by have a name as good as the place's,
    "g = a; h = 7; m[1] = b ^ 7; return a * 3;": (
        "g = param_1; h = 7; ((uint32_t *)m)[1] = param_2 ^ 0x7; return (int32_t)(param_1 * 3);"
    ),
    "int i = 0; h = 0; do { g = i; h += i * 3; i += 2; } while (i < b); return h;": (
        "h = 0; int32_t local_1 = 0; do { g = local_1; h += local_1 * 3; local_1 += 2; } "
        "while (local_1 < param_2); return (int32_t)h;"
    ),
    # and so has what is handed on.
    "int x = 5; g = 1; if (a > 3) { int v = a * b; g = v; x = v; h = b; } return x + g;": (
        "g = 1; uint32_t local_1 = 5; if (param_1 > 3) { local_1 = param_1 * param_2; g = "
        "local_1; h = param_2; } return (int32_t)(local_1 + g);"
    ),
    # Nor is it read where a call may have changed it.
    "int other(int); if (a != 77) return b; int v = a * b; g = v; h = other(b); return v * 3;": (
        "if (param_1 != 77) return param_2; uint32_t local_1 = param_1 * param_2; g = "
        "local_1; h = other(param_2); return (int32_t)(local_1 * 3);"
    ),
}


@needs_clang
@pytest.mark.parametrize("wanted", [DOWN, BACK], ids=["down", "back"])
def test_memory_is_read_where_its_value_is_used(tmp_path: Path, wanted: dict[str, str]) -> None:
    assert printed(tmp_path, wanted) == wanted


@needs_clang
def test_the_blocks_give_what_they_gave_before(tmp_path: Path) -> None:
    bodies = [*DOWN, *BACK]
    functions = (f"long f{at}(int a, int b) {{ {body} }}\n" for at, body in enumerate(bodies))
    with written(tmp_path, f"int g, h, m[4];\n{''.join(functions)}") as program:
        for at in range(len(bodies)):
            region = in_blocks(program, f"f{at}")[0].body
            before = answers(program, region)
            simplify_regions([region])
            read_late(region, program)
            assert answers(program, region) == before


def read(base: SSAValue, past: int, size: int) -> LoadOp:
    added = compute(OPCODE_NUMBERS["INT_ADD"], [base, ConstOp.of(past, 8).result], 8)
    return LoadOp.of(added.results[0], size)


def local(offset: int) -> SSAValue:
    placed = {"offset": IntAttr(offset), "size": IntAttr(8)}
    return high.VarOp.build(properties=placed, result_types=[int_type(8)]).result


def symbol(address: int) -> SSAValue:
    named = {"address": IntAttr(address), "symbol": StringAttr("g")}
    return high.SymbolOp.build(properties=named, result_types=[int_type(8)]).result


def test_bytes_are_the_same_from_wherever_they_are_counted(tmp_path: Path) -> None:
    """What is 8 below one object of the frame is where another one starts, and a global is
    known by its name as well as by its address."""
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.O2") as basic:
        program = basic.program
        itself = stretch(read(local(-48), 0, 4), program)
        assert stretch(read(local(-40), -8, 4), program) == itself is not None
        start = next(one.start for one in program.segments() if one.writable)
        for base, past in ((symbol(start + 8), -4), (ConstOp.of(start, 8).result, 4)):
            made = stretch(read(base, past, 2), program)
            assert made == Stretch("program", start + 4, start + 6)
