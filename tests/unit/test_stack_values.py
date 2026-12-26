"""Java's operand stack followed into the values its instructions name."""

from __future__ import annotations

import pytest
from tests.jvm import followed
from xdsl.dialects import func
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Region

from ouroboros.dialects.bytecode import JvmFlow, JvmInstruction
from ouroboros.passes.bytecode.jvm_effects import OBJECT, STRING, jvm_effect, parameters, returned
from ouroboros.passes.bytecode.stack_values import Unvalued, _shuffle, to_values


def test_descriptors() -> None:
    assert parameters("(I[JLjava/lang/String;D)V") == ["I", "[J", STRING, "D"]
    assert returned("()V") is None and returned("(I)[I") == "[I"


@pytest.mark.parametrize(
    ("mnemonic", "argument", "effect"),
    [
        ("iload_1", "", (0, "I")),
        ("lstore", "4", (1, None)),
        ("dadd", "", (2, "D")),
        ("i2l", "", (1, "J")),
        ("aaload", "", (2, OBJECT)),
        ("bastore", "", (3, None)),
        ("if_icmpge", "", (2, None)),
        ("ifeq", "", (1, None)),
        ("ldc", '"text"', (0, STRING)),
        ("ldc2_w", "2.5", (0, "D")),
        ("ldc", "java/lang/String", (0, "Ljava/lang/Class;")),
        ("ldc", "[I", (0, "Ljava/lang/Class;")),
        ("ldc", "(I)V", (0, OBJECT)),  # the type of a method
        ("getfield", "Shapes.side:I", (1, "I")),
        ("putfield", "Shapes.side:I", (2, None)),
        ("invokevirtual", "java/lang/String.charAt:(I)C", (2, "C")),
        ("invokestatic", "Shapes.gcd:(II)I", (2, "I")),
        ("new", "Shapes", (0, "LShapes;")),
        ("newarray", "boolean", (1, "[Z")),
        ("newarray", "long", (1, "[J")),
        ("anewarray", "Shapes", (1, "[LShapes;")),
        ("anewarray", "[I", (1, "[[I")),
        ("checkcast", "[I", (1, "[I")),
        ("checkcast", "Shapes", (1, "LShapes;")),
        ("multianewarray", "[[I 2", (2, "[[I")),
        ("areturn", "", (1, None)),
    ],
)
def test_what_an_instruction_takes_and_gives(
    mnemonic: str, argument: str, effect: tuple[int, str | None]
) -> None:
    assert jvm_effect(mnemonic, argument) == effect


def test_the_number_of_a_local_may_take_two_bytes() -> None:
    """The prefix that says so is none of the instruction's name."""
    op = JvmInstruction("wide iload 300", 0, gives="I")
    assert (op.mnemonic.data, op.argument.data, op.text) == ("iload", "300", "iload 300")


def test_subroutines_and_unknown_instructions_are_refused() -> None:
    with pytest.raises(LookupError, match="subroutine"):
        jvm_effect("jsr", "12")
    with pytest.raises(LookupError, match="not an instruction"):
        jvm_effect("frobnicate", "")


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("jsr 12", "`jsr 12` at 1: a subroutine"),
        ("iadd", "`iadd` at 1: takes 2 values where the stack holds 1"),
        ("dup_x1", "`dup_x1` at 1: needs more values"),
        ("swap", "`swap` at 1: "),
    ],
)
def test_where_a_stack_cannot_be_followed_is_said(text: str, why: str) -> None:
    with pytest.raises(Unvalued, match=why):
        followed(f"all: iconst_1\n{text}\nreturn")


def test_stack_shuffles_move_places_not_values() -> None:
    one, two, wide = (JvmInstruction("x", 0, gives=kind).outs[0] for kind in ("I", "I", "J"))
    stack = [one, two]
    _shuffle("dup_x1", stack)
    assert stack == [two, one, two]
    stack = [one, two]
    _shuffle("swap", stack)
    assert stack == [two, one]
    # A long is two places: `dup2` copies it alone, and `dup_x2` goes under it alone.
    stack = [one, wide]
    _shuffle("dup2", stack)
    assert stack == [one, wide, wide]
    stack = [wide, one]
    _shuffle("dup_x2", stack)
    assert stack == [one, wide, one]


def test_a_value_left_for_another_block_is_kept_in_a_named_place() -> None:
    last = Block([JvmFlow("ireturn", 3)])
    first = Block([JvmInstruction("iconst_1", 0), JvmFlow("goto 3", 1, [last])])
    module = ModuleOp([func.FuncOp("f", ((), ()), Region([first, last]))])
    with pytest.raises(Unvalued, match="not followed yet"):
        to_values(module, "hermes")
    to_values(module, "jvm")
    module.verify()
    assert [op.text for op in first.ops] == ["iconst_1", "keep 0", "goto 3"]
    assert [op.text for op in last.ops] == ["kept 0", "ireturn"]
    # Two ways into one block must leave the same number of values.
    end = Block([JvmFlow("return", 4)])
    one = Block([JvmInstruction("iconst_1", 0), JvmFlow("goto 4", 1, [end])])
    start = Block([JvmInstruction("iload_0", 0), JvmFlow("ifeq 4", 1, [end, one])])
    uneven = ModuleOp([func.FuncOp("g", ((), ()), Region([start, one, end]))])
    with pytest.raises(Unvalued, match="different heights"):
        to_values(uneven, "jvm")
