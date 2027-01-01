"""Python's operand stack followed into values, and functions printed as Python."""

from __future__ import annotations

import ast
import dis
import importlib.util
import marshal
import types
from pathlib import Path

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import main
from ouroboros.codegen.python_printer import identifier, spliced, variable_name
from ouroboros.loaders.pyc import LEAVES, decoded
from ouroboros.passes.bytecode.python_effects import python_effect
from ouroboros.passes.bytecode.stack_values import SHUFFLES

PYC = CORPUS / "bytecode" / "shapes.pyc"

pytestmark = pytest.mark.skipif(
    PYC.read_bytes()[:4] != importlib.util.MAGIC_NUMBER,
    reason="the fixture and the stack table are Python 3.14's",
)


def code_objects(code: types.CodeType) -> list[types.CodeType]:
    inner = [const for const in code.co_consts if isinstance(const, types.CodeType)]
    return [code, *(found for const in inner for found in code_objects(const))]


def test_the_table_agrees_with_pythons_own_count() -> None:
    """Python says only how far the stack moves; the table must add up to that."""
    whole = marshal.loads(PYC.read_bytes()[16:])
    checked = set()
    for code in code_objects(whole):
        raw = list(dis.get_instructions(code))
        for one, ours in zip(raw, decoded(code), strict=True):
            mnemonic, _, argument = ours.text.partition(" ")
            # Python counts an instruction that ends the function as moving nothing.
            if mnemonic in SHUFFLES or mnemonic in LEAVES:
                continue
            try:
                takes, gives = python_effect(mnemonic, argument)
            except LookupError:
                continue
            assert gives - takes == dis.stack_effect(one.opcode, one.arg), ours.text
            checked.add(mnemonic)
    assert {"CALL", "CALL_KW", "LOAD_ATTR", "LOAD_GLOBAL", "FOR_ITER", "BUILD_TUPLE"} <= checked


@pytest.mark.parametrize(
    ("mnemonic", "argument", "effect"),
    [
        ("LOAD_GLOBAL", "print + NULL", (0, 2)),
        ("LOAD_GLOBAL", "print", (0, 1)),
        ("LOAD_ATTR", "start + NULL|self", (1, 2)),
        ("CALL", "3", (5, 1)),
        ("CALL_KW", "2", (5, 1)),
        ("BUILD_MAP", "2", (4, 1)),
        ("UNPACK_SEQUENCE", "3", (1, 3)),
        ("UNPACK_EX", "258", (1, 4)),
        ("LIST_EXTEND", "1", (2, 1)),
        ("FOR_ITER", "40", (1, 2)),
        ("RESUME", "0", (0, 0)),
    ],
)
def test_what_an_instruction_takes_and_gives(
    mnemonic: str, argument: str, effect: tuple[int, int]
) -> None:
    assert python_effect(mnemonic, argument) == effect


def test_what_the_table_does_not_know_is_refused() -> None:
    for text in ("LIST_APPEND 2", "MATCH_KEYS", "WITH_EXCEPT_START", "LIST_EXTEND 2"):
        mnemonic, _, argument = text.partition(" ")
        with pytest.raises(LookupError, match="not an instruction"):
            python_effect(mnemonic, argument)


def test_names() -> None:
    assert identifier("total.<locals>.double") == "total_double"
    assert (
        identifier("<lambda>") == "lambda_" and identifier("Square.__init__") == "Square___init__"
    )
    assert variable_name(".0") == "implicit_0" and variable_name("side") == "side"
    assert spliced("(1, 2, 3)") == "1, 2, 3" and spliced("(a + b)") == "*(a + b)"


@pytest.fixture(scope="module")
def printed(tmp_path_factory: pytest.TempPathFactory) -> str:
    folder = tmp_path_factory.mktemp("python")
    out = folder / "out.py"
    arguments = [str(PYC), "--project", str(folder / "p.ouro"), "--to", "python"]
    assert main(["decompile", *arguments, "-o", str(out)]) == 0
    return out.read_text()


def test_values_are_written_where_they_are_used(printed: str) -> None:
    assert "import threading" in printed
    assert "b, a = a % b, b" in printed
    assert "worker = threading.Thread(target=print, args=(list(evens(6)),))" in printed
    assert "print(classify(square.area() % 5), total([1, 2, 3]))" in printed
    assert "return self.side * self.side" in printed
    assert "PUSH_NULL" not in printed and "LOAD_" not in printed


def test_a_loop_asks_the_iterator_and_a_coroutine_says_so(printed: str) -> None:
    assert "kept_1 = next(kept_0, kept_stop)" in printed and "if kept_1 is kept_stop:" in printed
    assert "yield double(value)" in printed
    assert "async def later(value):  # later" in printed
    assert "def total_genexpr(implicit_0):  # total.<locals>.<genexpr>" in printed


def test_what_is_not_followed_is_said_in_a_python_comment(printed: str) -> None:
    assert "# evens: not decompiled:" in printed and "handlers are not followed yet" in printed
    assert "/*" not in printed


def test_every_printed_function_is_python(printed: str) -> None:
    """Parsed, never run: the output is for reading."""
    parts = printed.split("\n\n")
    assert len(parts) == 11
    for part in parts:
        ast.parse(part)


def test_a_name_that_python_could_not_have_is_no_piece_of_the_program(tmp_path: Path) -> None:
    whole = compile("def f(a):\n    return a.b(c=1)\n", "x.py", "exec")
    inner = whole.co_consts[0].replace(
        co_name="f",
        co_qualname="f\nhi()",
        co_varnames=("a): hi()\ndef g(a",),
        co_names=("b; hi()",),
        co_consts=(1, ("c=hi(), c",)),
    )
    file, out = tmp_path / "x.pyc", tmp_path / "out.py"
    made = marshal.dumps(whole.replace(co_consts=(inner, None)))
    file.write_bytes(importlib.util.MAGIC_NUMBER + bytes(12) + made)
    assert main(["decompile", str(file), "--to", "python", "-o", str(out)]) == 0
    text = out.read_text()
    assert "hi()" not in text and "return" in text
    (function,) = [one for one in ast.parse(text).body if isinstance(one, ast.FunctionDef)]
    assert len(function.args.args) == len(function.body) == 1


def test_another_pythons_table_is_not_used(tmp_path: Path) -> None:
    from ouroboros.db.program import ProgramDB

    project = tmp_path / "p.ouro"
    assert main(["analyze", str(PYC), "--project", str(project)]) == 0
    with ProgramDB(project) as program:
        program.set_meta("toolchain", "CPython 3.11 (magic number 3495)")
        program.commit()
    out = tmp_path / "out.py"
    assert (
        main(["decompile", str(PYC), "--project", str(project), "--to", "python", "-o", str(out)])
        == 0
    )
    assert "the stack table is CPython 3.14's" in out.read_text()


def test_python_source_goes_in_and_comes_out(tmp_path: Path) -> None:
    source = tmp_path / "small.py"
    source.write_text("def twice(n):\n    return n * 2\n\nprint(twice(21))\n")
    out = tmp_path / "out.py"
    assert main(["decompile", str(source), "--to", "python", "-o", str(out)]) == 0
    text = out.read_text()
    assert "print(twice(21))" in text and "return n * 2" in text
