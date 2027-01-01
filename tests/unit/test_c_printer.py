"""What the default C works out is what the operations it is written from work out."""

from __future__ import annotations

import itertools
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from xdsl.dialects import func
from xdsl.dialects.builtin import ArrayAttr, IntAttr, ModuleOp, StringAttr
from xdsl.ir import Block, Operation, Region

from ouroboros._ouro import evaluate
from ouroboros.codegen.c_printer import CSyntax, CxxSyntax
from ouroboros.codegen.c_spelling import c_literal, c_type
from ouroboros.codegen.printer import Printer
from ouroboros.codegen.rust_printer import RustSyntax
from ouroboros.codegen.spelling import quote
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    BranchIndOp,
    CallIndOp,
    ConstOp,
    InputOp,
    LoadOp,
    ReturnOp,
    UndefOp,
    VarnodeAttr,
    compute,
    int_type,
)
from ouroboros.passes.context import FunctionContext
from ouroboros.sleigh.types import OPCODE_NUMBERS

# A value a function works out: a parameter, by its number, a constant with how many bytes
# wide it is, or an operation, with how wide its result is and what it is worked out from.
type Tree = int | tuple[str, int] | tuple[str, int, tuple[Tree, ...]]


def width_of(tree: Tree, width: int) -> int:
    return width if isinstance(tree, int) else tree[1]


def operations(tree: Tree, width: int) -> Iterator[Operation]:
    """The operations that work a value out, the one that gives it last."""
    if isinstance(tree, int):
        place = VarnodeAttr.of("register", 8 * tree, width)
        yield InputOp.build(properties={"varnode": place}, result_types=[int_type(width)])
    elif len(tree) == 2:
        yield ConstOp.of(int(tree[0]), tree[1])
    else:
        name, size, parts = tree
        given = []
        for part in parts:
            made = list(operations(part, width))
            given.append(made[-1].results[0])
            yield from made
        yield compute(OPCODE_NUMBERS[name], given, size)


def worked(tree: Tree, width: int, values: tuple[int, int]) -> int:
    """What the operations make of the two parameters."""
    if isinstance(tree, int):
        return values[tree]
    if len(tree) == 2:
        return int(tree[0]) & (1 << 8 * tree[1]) - 1
    name, size, parts = tree
    given = [worked(part, width, values) for part in parts]
    found = evaluate(OPCODE_NUMBERS[name], given, [width_of(part, width) for part in parts], size)
    assert isinstance(found, int), name
    return found


def written(name: str, tree: Tree, width: int) -> str:
    """A function that gives the value, as the default printer writes it."""
    return printed(name, list(operations(tree, width)))


# The functions the program has, and what is known of how each is called.
OWN = {
    name: SimpleNamespace(thunk=None, signature=signature)
    for name, signature in (("own", ""), ("shaped", '{"structures": {"0": "s_1"}}'))
}


def printed(name: str, made: list[Operation], syntax: type[Printer] = CSyntax) -> str:
    """A function that gives what the last operation does, or nothing where there is none."""
    given = made[-1].results[:1] if made else []
    body = Block([*made, ReturnOp.build(operands=[given])])
    module = ModuleOp([func.FuncOp(name, ((), ()), Region(body))])
    program = SimpleNamespace(function_named=OWN.get, function_at={}.get)
    language = SimpleNamespace(spaces=())
    context = FunctionContext(cast(Any, SimpleNamespace(language=language, program=program)), 0)
    context.notes["signature"] = {"params": 2, "returns": True}
    context.notes["parameters"] = [("register", 0, 8), ("register", 8, 8)]
    return syntax(module, context).emit()


def on_two(name: str, left: Tree, right: Tree, size: int) -> Tree:
    return name, 1 if name[4:] in COMPARES else size, (left, right)


COMPARES = ("LESS", "SLESS", "LESSEQUAL", "SLESSEQUAL", "EQUAL", "NOTEQUAL")
# Operations on two numbers that both may be anything, then those whose second is a constant.
FREE = ("INT_ADD", "INT_SUB", "INT_MULT", "INT_AND", "INT_OR", "INT_XOR")
BY_CONSTANT = (
    ("INT_LEFT", 3), ("INT_RIGHT", 1), ("INT_SRIGHT", 2), ("INT_DIV", 7), ("INT_SDIV", 7),
    ("INT_REM", 5), ("INT_SREM", 5), ("INT_ADD", -3), ("INT_ADD", 100), ("INT_AND", 0x5A),
)  # fmt: skip
CONSTANT_BY = ("INT_LEFT", "INT_RIGHT", "INT_SRIGHT", "INT_SUB")


def simple(width: int) -> Iterator[Tree]:
    """One operation on the two parameters or on one and a constant."""
    for name in FREE:
        yield on_two(name, 0, 1, width)
    for name, number in BY_CONSTANT:
        yield on_two(name, 0, (str(number), width), width)
    for name in CONSTANT_BY:
        # How far to shift is less than the number has bits.
        by: Tree = ("INT_AND", width, (1, ("7", width)))
        yield on_two(name, (str(-7 << (8 * width - 9) if width > 1 else -7), width), by, width)
    for name in ("INT_2COMP", "INT_NEGATE"):
        yield name, width, (0,)


def trees(width: int) -> Iterator[Tree]:
    """Values worked out in two steps, where C may keep more bits than the machine does or
    take a number for a signed one, and one that is widened, cut or compared last."""
    for inner in simple(width):
        yield inner
        for name in (*FREE, *(f"INT_{name}" for name in COMPARES)):
            yield on_two(name, inner, 1, width)
        for name, number in BY_CONSTANT:
            yield on_two(name, inner, (str(number), width), width)
        for name in ("INT_2COMP", "INT_NEGATE"):
            yield name, width, (inner,)
        if width < 8:
            wide: Tree = ("INT_SEXT", 2 * width, (inner,))
            yield wide
            yield "INT_ZEXT", 2 * width, (inner,)
            yield on_two("INT_RIGHT", wide, ("3", 2 * width), 2 * width)
            yield on_two("INT_SRIGHT", wide, ("3", 2 * width), 2 * width)
        if width > 1:
            yield "SUBPIECE", width // 2, (inner, ("0", 4))
            yield "SUBPIECE", width // 2, (inner, (str(width // 2), 4))


def test_every_whole_number_has_a_type_c_can_be_told_of() -> None:
    kinds = [c_type(bits) for bits in (1, 8, 24, 32, 48, 80, 128)]
    assert kinds == [
        "bool", "uint8_t", "uint32_t", "uint32_t", "uint64_t", "uint128_t", "uint128_t",
    ]  # fmt: skip
    assert c_type(128, signed=True) == "int128_t"
    assert c_literal(5 << 64 | 7, 128) == "((uint128_t)5 << 64 | 7)"


def test_an_operation_c_has_no_sign_for_is_named_after_the_width_it_works_on() -> None:
    assert "return carry32(param_1, param_2);" in written("f", ("INT_CARRY", 1, (0, 1)), 4)
    assert "return popcount16(param_1);" in written("f", ("POPCOUNT", 1, (0,)), 2)


def test_a_value_the_program_never_set_is_a_number_that_says_so() -> None:
    unset, one = UndefOp.build(result_types=[int_type(4)]), ConstOp.of(1, 4)
    total = compute(OPCODE_NUMBERS["INT_ADD"], [unset.result, one.result], 4)
    assert "return 0 /* undefined */ + 1;" in printed("f", [unset, one, total])


@pytest.mark.parametrize(
    ("syntax", "used", "unused"),
    [
        (
            CSyntax,
            "((uint32_t (*)(uint64_t, uint16_t))param_1)(",
            "((void (*)(void))param_1)();",
        ),
        (
            CxxSyntax,
            "reinterpret_cast<uint32_t (*)(uint64_t, uint16_t)>(param_1)(",
            "reinterpret_cast<void (*)()>(param_1)();",
        ),
        (
            RustSyntax,
            'transmute::<u64, unsafe extern "C" fn(u64, u16) -> u32>(param_1)(',
            'transmute::<u64, unsafe extern "C" fn()>(param_1)();',
        ),
    ],
)
def test_an_address_is_called_as_a_function_of_the_types_it_is_given(
    syntax: type[Printer], used: str, unused: str
) -> None:
    address, first = [*operations(0, 8)], [*operations(1, 8)]
    second, target = ConstOp.of(5, 2), address[0].results[0]
    given = [first[0].results[0], second.result]
    called = CallIndOp.build(operands=[target, given], result_types=[[int_type(4)]])
    alone = CallIndOp.build(operands=[target, []], result_types=[[int_type(4)]])
    text = printed("f", [*address, *first, second, alone, called], syntax)
    assert used in text and unused in text


def test_a_jump_to_an_address_worked_out_goes_through_a_pointer() -> None:
    address = [*operations(0, 8)]
    jump = BranchIndOp.build(
        operands=[address[0].results[0]], properties={"targets": ArrayAttr([])}, successors=[[]]
    )
    assert "    goto *(void *)param_1;\n" in printed("f", [*address, jump])


@pytest.mark.parametrize(
    ("given", "written"),
    [("rt.divmod.func_18", "rt_divmod_func_18"), ("2nd", "_2nd"), ("switch", "switch_")],
)
def test_a_name_c_has_no_letters_for_is_written_as_near_as_it_can(given: str, written: str) -> None:
    named = {"callee": StringAttr(given)}
    called = high.CallOp.build(operands=[[]], properties=named, result_types=[[int_type(8)]])
    text = printed(given, [called])
    assert text.startswith(f"uint64_t {written}(") and f" = {written}();\n" in text


def test_what_nobody_set_before_the_function_reads_it_is_declared() -> None:
    place = VarnodeAttr.of("stack", 16, 4)
    unset = InputOp.build(properties={"varnode": place}, result_types=[int_type(4)])
    text = printed("f", [unset])
    assert "{\n    uint32_t stack_10;\n\n    return stack_10;\n}\n" in text


def test_main_is_given_the_types_the_standard_has_for_it() -> None:
    text = printed("main", [*operations(0, 4)])
    assert text == "int main(int param_1, char **param_2)\n{\n    return param_1;\n}\n"
    assert "    return 0;\n" in printed("main", []) and "    return;\n" in printed("f", [])


@pytest.mark.parametrize(
    ("callee", "shown"),
    [
        # A function of the program's own is taken to want numbers.
        ("own", "= own((uint64_t)&frame_8);"),
        ("shaped", "= shaped((struct s_1 *)&frame_8);"),
        ("strlen", "= strlen((char *)&frame_8);"),
        ("free", "free(&frame_8);"),
        ("strdup", "= (uint64_t)strdup((char *)&frame_8);"),
    ],
)
def test_an_address_is_passed_as_the_pointer_the_header_says_and_else_as_a_number(
    callee: str, shown: str
) -> None:
    place = {"offset": IntAttr(-8), "size": IntAttr(8)}
    frame = high.VarOp.build(properties=place, result_types=[int_type(8)])
    named = {"callee": StringAttr(callee)}
    called = high.CallOp.build(
        operands=[[frame.result]], properties=named, result_types=[[int_type(8)]]
    )
    assert shown in printed("f", [frame, called])


def test_what_is_read_so_far_into_an_array_is_one_of_its_elements() -> None:
    place = {"offset": IntAttr(-16), "size": IntAttr(16)}
    frame = high.VarOp.build(properties=place, result_types=[int_type(8)])
    for offset, shown, held in (
        (4, "frame_10[1];", "uint32_t frame_10[4];"),
        (6, "*(uint32_t *)((uint64_t)frame_10 + 6);", "uint8_t frame_10[16];"),
        (16, "*(uint32_t *)((uint64_t)frame_10 + 16);", "uint8_t frame_10[16];"),
    ):
        far = ConstOp.of(offset, 8)
        address = compute(OPCODE_NUMBERS["INT_ADD"], [frame.result, far.result], 8)
        made = [frame.clone(), far, address, LoadOp.of(address.result, 4)]
        address.operands[0] = made[0].results[0]
        text = printed("f", made)
        assert f"return {shown}" in text and f"    {held}\n" in text


def test_a_local_array_that_is_only_used_as_a_lock_is_one() -> None:
    place = {"offset": IntAttr(-40), "size": IntAttr(40)}
    frame = high.VarOp.build(properties=place, result_types=[int_type(8)])
    named = {"callee": StringAttr("pthread_mutex_lock")}
    called = high.CallOp.build(operands=[[frame.result]], properties=named, result_types=[[]])
    text = printed("f", [frame, called])
    assert "{\n    pthread_mutex_t frame_28;\n\n    pthread_mutex_lock(&frame_28);\n" in text


# How far into a global of how many bytes an address is, how many bytes are read there (none
# where the address itself is given back), and how that is written. Where nothing says how
# long the global is, it is as long as what is read.
GLOBALS = (
    ((0, 64), 4, "*(uint32_t *)table"),
    ((8, 64), 4, "((uint32_t *)table)[2]"),
    ((6, 64), 4, "*(uint32_t *)((uint64_t)table + 6)"),
    ((0, 4), 4, "table"),
    ((0, 16), 16, "*(uint128_t *)table"),
    ((0, 8), 4, "*(uint32_t *)&table"),
    ((4, 8), 4, "((uint32_t *)&table)[1]"),
    (None, 4, "table"),
    ((0, 64), None, "table"),
    ((8, 64), None, "(uint64_t)table + 8"),
    ((0, 4), None, "&table"),
    ((2, 4), None, "(uint64_t)&table + 2"),
    (None, None, "&table"),
)


def into_a_global(place: tuple[int, int] | None, width: int | None) -> list[Operation]:
    """The operations that take an address in the global `table`, and read there."""
    properties = {"symbol": StringAttr("table"), "address": IntAttr(0x2000)}
    if place is not None:
        far, size = place
        properties |= {"offset": IntAttr(far), "size": IntAttr(size)}
        properties["address"] = IntAttr(0x2000 + far)
    known = high.SymbolOp.build(properties=properties, result_types=[int_type(8)])
    return [known] if width is None else [known, LoadOp.of(known.result, width)]


@pytest.mark.parametrize(("place", "width", "shown"), GLOBALS)
def test_what_lies_in_a_global_is_counted_from_its_start(
    place: tuple[int, int] | None, width: int | None, shown: str
) -> None:
    # An address alone is given back as the number it is.
    cast = "" if width or " + " in shown else "(uint64_t)"
    assert f"    return {cast}{shown};\n" in printed("f", into_a_global(place, width))


def turned_over() -> list[Operation]:
    """The operations that read a floating-point number in a global and change its sign."""
    known, load = into_a_global((0, 8), 8)
    return [known, load, compute(OPCODE_NUMBERS["FLOAT_NEG"], [load.results[0]], 8)]


def test_a_floating_point_number_in_a_global_is_read_as_one() -> None:
    """The global itself is declared as a whole number."""
    assert "-(*(double *)&table)" in printed("f", turned_over())


def test_a_string_is_written_so_that_the_language_reads_its_bytes_back() -> None:
    assert quote('say "a\\b"\n\t') == '"say \\"a\\\\b\\"\\n\\t"'
    assert quote("\x01go\xff") == '"\\x01go\\xff"'
    # C takes every digit that follows for one of the number.
    assert quote("\x01add") == '"\\001add"'
    assert quote("\x01add", greedy=False) == '"\\x01add"'
    # Three signs that some compilers of C read as one.
    assert quote("??/ ???( ?/ ??") == '"?\\?/ ??\\?( ?/ ??"'
    assert quote("??/", greedy=False) == '"??/"'


def worked_by_c(functions: list[str], pairs: list[tuple[int, int]], folder: Path) -> list[int]:
    """What the functions `f0`, `f1` and so on give for each pair: all of them for the first."""
    given = ", ".join(f"{{{first}ull, {second}ull}}" for first, second in pairs)
    calls = "\n".join(
        f'        printf("%llu\\n", (unsigned long long)f{index}(given[i][0], given[i][1]));'
        for index in range(len(functions))
    )
    source = folder / "works.c"
    source.write_text(f"""#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
{"".join(functions)}
static const uint64_t given[][2] = {{{given}}};
int main(void)
{{
    for (int i = 0; i < {len(pairs)}; i++) {{
{calls}
    }}
}}
""")
    options = ["-fno-strict-overflow", "-fno-strict-aliasing", "-w"]
    subprocess.run(["gcc", *options, "-o", folder / "works", source], check=True)
    ran = subprocess.run([folder / "works"], capture_output=True, text=True, check=True)
    return [int(line) for line in ran.stdout.split()]


@pytest.mark.skipif(shutil.which("gcc") is None, reason="needs gcc")
@pytest.mark.parametrize("width", [1, 2, 4, 8])
def test_the_c_works_out_what_the_operations_do(width: int, tmp_path: Path) -> None:
    top = 1 << 8 * width - 1
    edges = (0, 1, 0x53 & top - 1, top - 1, top, 2 * top - 2, 2 * top - 1)
    pairs = list(itertools.product(edges, repeat=2))
    made = [(tree, written(f"f{at}", tree, width)) for at, tree in enumerate(trees(width))]
    found = worked_by_c([text for _, text in made], pairs, tmp_path)
    wrong = {}
    for (pair, (tree, text)), number in zip(itertools.product(pairs, made), found, strict=True):
        if number != worked(tree, width, pair):
            wrong.setdefault(text, f"{pair}: {number}\n{text}")
    assert not wrong, f"{len(wrong)} of {len(made)}\n" + "\n".join([*wrong.values()][:5])
