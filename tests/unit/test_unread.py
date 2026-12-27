"""What a register held above the byte that is set and read, in small programs of x86
instructions, and which low bytes of a value a computation reads."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.unit.test_results import BASE, loaded
from xdsl.dialects.test import TestOp as AnyOp
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.dialects.pcode import ConstOp, compute
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.pcode.lanes import demands
from ouroboros.passes.pcode.unread import Unread
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.sleigh.types import OPCODE_NUMBERS

# `for (; *p != 0; p++) *p = -(*p == 5);`, which keeps the answer in the low byte of `esi`:
# mov al, [rdi]; cmp al, 5; sete sil; mov edx, esi; neg edx; mov [rdi], dl; inc rdi;
# test al, al; jne; ret
BYTE = "8a073c05400f94c689f2f7da881748ffc784c075ebc3"
# The same, but for `mov [rdi], edx`, which writes all of what `esi` holds.
WHOLE = "8a073c05400f94c689f2f7da891748ffc784c075ebc3"


def needs_of(*ops: Operation) -> dict[SSAValue, int]:
    """How many low bytes are read of each value `ops` make, where only the lowest byte of
    the last one's result is read."""
    start = ConstOp.of(0, 4)
    low = compute(OPCODE_NUMBERS["SUBPIECE"], [ops[-1].results[0], start.result], 1)
    reader = AnyOp(operands=[low.results[0]])
    return demands(Region(Block([*ops, start, low, reader])))


# push rcx; mov rax, [rdi]; pop rdx; ret: `rcx` is pushed for the room it takes.
PUSHED = "51488b075ac3"


@pytest.mark.parametrize(("code", "count"), [(BYTE, 1), (WHOLE, 2), (PUSHED, 1)])
def test_a_register_nothing_reads_all_of_is_no_parameter(
    tmp_path: Path, code: str, count: int
) -> None:
    with loaded(tmp_path, code, entry=BASE) as analysis:
        texts = dict(PassPipeline(emitter="c-high").run(analysis))
        function = analysis.program.function_at(BASE)
        assert function is not None and function.signature is not None
        assert json.loads(function.signature)["params"] == count, texts[BASE]


@pytest.mark.parametrize(
    ("name", "first", "second"),
    [
        ("INT_ADD", 1, 1),
        ("INT_SUB", 1, 1),
        ("INT_MULT", 1, 1),
        ("INT_AND", 1, 1),
        ("INT_OR", 1, 1),
        ("INT_XOR", 1, 1),
        ("INT_LEFT", 1, 8),
        ("INT_RIGHT", 8, 8),
        ("INT_DIV", 8, 8),
    ],
)
def test_the_low_byte_of_a_result_is_made_of_low_bytes(name: str, first: int, second: int) -> None:
    left, right = ConstOp.of(1, 8), ConstOp.of(2, 8)
    made = compute(OPCODE_NUMBERS[name], [left.result, right.result], 8)
    need = needs_of(left, right, made)
    assert (need[left.result], need[right.result]) == (first, second)


@pytest.mark.parametrize("name", ["INT_2COMP", "INT_NEGATE", "INT_SEXT", "INT_ZEXT"])
def test_the_low_byte_of_what_is_made_of_one_value_is_too(name: str) -> None:
    given = ConstOp.of(1, 4)
    made = compute(OPCODE_NUMBERS[name], [given.result], 8 if name.endswith("EXT") else 4)
    assert needs_of(given, made)[given.result] == 1


def test_a_floating_point_parameter_nothing_reads_keeps_its_place(tmp_path: Path) -> None:
    with loaded(tmp_path, BYTE, entry=BASE) as analysis:
        context = FunctionContext(analysis, BASE, {}, "")
        passes = PassPipeline(("heritage",))
        module = passes.begin(context)
        passes.run_passes(module, context)
        signature = context.notes["signature"]
        assert signature["params"] == 2
        signature["reals"] = [1]
        Unread().apply(module, context)
        assert signature["params"] == 2
