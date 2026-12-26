"""Tests of characters that a header wrote out as a look into a table, called by their names."""

from collections.abc import Collection
from pathlib import Path

import pytest
from tests.unit.test_c_source import needs_clang, written
from tests.unit.test_to_clike import finished
from xdsl.dialects.builtin import IntAttr, StringAttr, i64
from xdsl.ir import Block, Region

from ouroboros.dialects import high
from ouroboros.dialects.pcode import ConstOp, LoadOp, StoreOp, compute
from ouroboros.passes.pcode.characters import name_characters
from ouroboros.sleigh.types import OPCODE_NUMBERS

TABLE = "const unsigned short **__ctype_b_loc(void), **others(void);\n"
LOOK = "(*__ctype_b_loc())[a]"

NAMED = {
    f"return ({LOOK} & 2048) != 0;": "return (uint32_t)isdigit(param_1) != 0;",
    # The bit is where the function has it as well,
    f"return {LOOK} & 1024;": "return isalpha(param_1);",
    # and a part of the look that has it further down is told by the function's.
    f"return {LOOK} >> 13 & 1;": "return (uint32_t)isspace(param_1) != 0;",
    f"return ((unsigned char)({LOOK} >> 8) & 1) == 0;": "return (uint32_t)isupper(param_1) == 0;",
    f"return {LOOK} >> 8 & 2;": "return (uint32_t)islower(param_1) >> 8;",
    # Each look is a test of its own, which nothing stands before.
    f"while ({LOOK} & 8 || a == 46 && (*__ctype_b_loc())[b] & 4) a += b; return a;": (
        "while ((uint32_t)isalnum(param_1) != 0 || param_1 == 46 &&"
        " (uint32_t)ispunct(param_2) != 0) { param_1 += param_2; } return param_1;"
    ),
}
# No function tells two kinds at once, or a bit that is of none, or what is in another table.
UNNAMED = [
    f"return {LOOK} & 1028;",
    f"return {LOOK} & 16;",
    f"return {LOOK};",
    "return (*others())[a] & 2048;",
    "return ((const unsigned char *)*__ctype_b_loc())[a] & 8;",
    "return (*__ctype_b_loc() + b)[a] & 8;",
]


def written_as(folder: Path, bodies: Collection[str]) -> dict[str, str]:
    """The high-level C of each function with one of these bodies, on one line."""
    functions = (f"int f{at}(int a, int b) {{ {body} }}\n" for at, body in enumerate(bodies))
    with written(folder, TABLE + "".join(functions)) as program:
        found = [finished(program, f"f{at}")[1] for at in range(len(bodies))]
    held = [" ".join(text.partition("{")[2].rpartition("}")[0].split()) for text in found]
    return dict(zip(bodies, held, strict=True))


@needs_clang
def test_a_look_into_the_table_of_characters_is_the_function_that_tells_the_same(
    tmp_path: Path,
) -> None:
    assert written_as(tmp_path, NAMED) == NAMED


@needs_clang
def test_a_look_that_no_function_tells_stays(tmp_path: Path) -> None:
    for body, text in written_as(tmp_path, UNNAMED).items():
        assert "is" not in text and "()" in text, body


@pytest.mark.parametrize(("scale", "named"), [(2, True), (4, False)])
def test_a_look_steps_from_one_character_to_the_next(scale: int, named: bool) -> None:
    who, mask = ConstOp.of(48, 8), ConstOp.of(8, 2)
    call = high.CallOp.build(
        operands=[[]], properties={"callee": StringAttr("__ctype_b_loc")}, result_types=[[i64]]
    )
    table = LoadOp.of(call.res[0], 8)
    where = {"scale": IntAttr(scale)}
    at = high.ArrayIndexOp.build(
        operands=[table.result, who.result], properties=where, result_types=[i64]
    )
    look = LoadOp.of(at.result, 2)
    bit = compute(OPCODE_NUMBERS["INT_AND"], [look.result, mask.result], 2)
    done = StoreOp.of(who.result, bit.results[0])
    assert name_characters(Region(Block([who, mask, call, table, at, look, bit, done]))) == named
