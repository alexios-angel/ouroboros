"""Java's operand stack followed into values, and methods printed as Java."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import main
from ouroboros.codegen.java_printer import class_name, java_type, member, new_array
from ouroboros.dialects.bytecode import JvmInstruction
from ouroboros.passes.bytecode.stack_values import (
    OBJECT,
    STRING,
    Unvalued,
    _shuffle,
    jvm_effect,
    parameters,
    returned,
)

CLASS = CORPUS / "bytecode" / "Shapes.class"


def test_descriptors() -> None:
    assert parameters("(I[JLjava/lang/String;D)V") == ["I", "[J", STRING, "D"]
    assert returned("()V") is None and returned("(I)[I") == "[I"
    assert java_type("[[Ljava/lang/String;") == "String[][]" and java_type(None) == "void"
    assert class_name("java/util/Map$Entry") == "java.util.Map.Entry"
    assert new_array("[[J", "n") == "new long[n][]"
    assert member("java/io/PrintStream.println:(I)V") == ("java/io/PrintStream", "println", "(I)V")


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
    with pytest.raises(Unvalued, match="subroutine"):
        jvm_effect("jsr", "12")
    with pytest.raises(Unvalued, match="not an instruction"):
        jvm_effect("frobnicate", "")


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
    with pytest.raises(Unvalued):
        _shuffle("dup_x1", [one])


@pytest.fixture(scope="module")
def printed(tmp_path_factory: pytest.TempPathFactory) -> str:
    folder = tmp_path_factory.mktemp("java")
    out = folder / "out.java"
    arguments = [str(CLASS), "--project", str(folder / "p.ouro"), "--to", "java"]
    assert main(["decompile", *arguments, "-o", str(out)]) == 0
    return out.read_text()


def test_values_are_written_where_they_are_used(printed: str) -> None:
    assert "local_2 = local_0 % local_1;" in printed
    assert "return this.side * this.side;" in printed
    assert "local_1 = new Shapes(Shapes.gcd(12, 18));" in printed
    assert "System.out.println(Shapes.classify(local_1.area() % 5));" in printed
    assert "dup" not in printed and "invokespecial" not in printed


def test_what_java_cannot_say_yet_is_said(printed: str) -> None:
    # A method of several blocks runs them by number, a switch keeps its cases,
    # a handler has what was thrown, and what is not read is named.
    assert "case 100000: block = 3; continue;" in printed
    assert "synchronized void bump() {" in printed
    assert "local_2 = caught;" in printed and "throw local_2;" in printed
    assert "what it guards is not read" in printed
    assert "`invokedynamic` is shown by the name it asks for" in printed
    # A value worked out before a statement that could change it gets a name.
    assert "int value_0 = this.count;" in printed


def test_a_value_left_for_another_block_is_kept_in_a_named_place() -> None:
    from xdsl.dialects import func
    from xdsl.dialects.builtin import ModuleOp
    from xdsl.ir import Block, Region

    from ouroboros.dialects.bytecode import JvmFlow
    from ouroboros.passes.bytecode.stack_values import to_values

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


def test_a_choice_used_as_an_argument_prints(tmp_path: Path) -> None:
    out = tmp_path / "out.java"
    arguments = [str(CORPUS / "bytecode" / "Choice.class"), "--project", str(tmp_path / "p.ouro")]
    assert main(["decompile", *arguments, "--to", "java", "-o", str(out)]) == 0
    text = out.read_text()
    assert "not decompiled" not in text
    assert "kept_0 = local_0;" in text and "return Math.abs(kept_0);" in text


@pytest.mark.skipif(shutil.which("javac") is None, reason="needs the Java compiler")
def test_javac_accepts_the_methods_that_stand_alone(printed: str, tmp_path: Path) -> None:
    methods = [text for text in printed.split("\n\n") if text.startswith("static ")]
    alone = [text for text in methods if text.split("(")[0].split()[-1] != "main"]
    assert len(alone) == 3
    source = tmp_path / "Shapes.java"
    source.write_text("class Shapes {\n" + "\n".join(alone) + "}\n")
    ran = subprocess.run(
        ["javac", "-d", str(tmp_path), str(source)], capture_output=True, text=True
    )
    if ran.returncode and "Could not" in ran.stderr + ran.stdout:
        pytest.skip(f"javac did not start: {ran.stderr.strip()[:80]}")
    assert ran.returncode == 0, ran.stderr
