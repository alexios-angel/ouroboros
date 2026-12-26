from __future__ import annotations

import json
import random
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from tests.support import CORPUS, analysed
from tests.unit.test_ssa_twin import call_of, call_through, machine
from xdsl.dialects import cf, func, scf
from xdsl.dialects.builtin import ArrayAttr, IntAttr, ModuleOp, StringAttr, i1
from xdsl.ir import Attribute, Block, BlockArgument, Operation, Region, SSAValue
from xdsl.traits import IsTerminator, SymbolOpInterface, is_side_effect_free

from ouroboros.core import native
from ouroboros.core.registry import registry
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    COMPUTE,
    NO_PCODE,
    BoolOp,
    BranchIndOp,
    CallOp,
    CallOtherOp,
    ConstOp,
    LoadOp,
    ReturnOp,
    StoreOp,
    UndefOp,
    VarnodeAttr,
    WriteOp,
    compute,
    constant,
    int_type,
    size_of,
)
from ouroboros.loaders.common import load_binary
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.graph import simplify_regions
from ouroboros.passes.graph.simplify_regions import (
    clean_regions,
    drop_redundant_arguments,
    fed_argument,
    post_order,
    successor_operands,
)
from ouroboros.passes.pcode import double_prec, known_bits, mba
from ouroboros.passes.pcode.known_bits import known_bits as bits
from ouroboros.passes.pcode.prototype import (
    EXACTLY,
    FORMATTED,
    Called,
    Calls,
    Stacked,
    pass_reals,
    pass_whole,
    stacked_of,
)
from ouroboros.passes.pcode.reals import Reals
from ouroboros.passes.pcode.rules import Builder, any_fits, match, name_of, rules_in
from ouroboros.passes.pcode.simplify import GROUP as SIMPLIFY
from ouroboros.passes.pcode.simplify import simplify
from ouroboros.passes.pcode.ssa import call_effects, clobber, overwritten, register_key
from ouroboros.passes.pcode.types import narrow_calls, narrow_returns
from ouroboros.passes.pipeline import PassPipeline, callee_first
from ouroboros.passes.roads import DEFAULT_PASSES
from ouroboros.sleigh.types import OPCODE_NUMBERS, OPCODES


def unknown(size: int = 4) -> SSAValue:
    """A value nothing is known about."""
    return LoadOp.build(operands=[ConstOp.of(0, 8).result], result_types=[int_type(size)]).result


def const(value: int, size: int = 4) -> SSAValue:
    return ConstOp.of(value, size).result


def op(name: str, *inputs: SSAValue, size: int = 4) -> SSAValue:
    return compute(OPCODE_NUMBERS[name], inputs, size).result


def test_rule_groups_are_registered() -> None:
    assert "linear_combination" in rules_in(mba.GROUP)
    assert "every_bit_is_known" in rules_in(known_bits.GROUP)
    assert "high_half_of_a_sum" in rules_in(double_prec.GROUP)


def test_known_bits_of_masks_and_shifts() -> None:
    x = unknown()
    assert bits(op("INT_AND", x, const(0xF0))) == (0xFFFFFF0F, 0)
    assert bits(op("INT_OR", x, const(0x3))) == (0, 0x3)
    assert bits(op("INT_LEFT", x, const(4))) == (0xF, 0)
    assert bits(op("INT_ZEXT", unknown(1), size=4)) == (0xFFFFFF00, 0)
    # Low bits survive addition: (x << 2 | 1) + 2 ends in binary 11.
    low = op("INT_OR", op("INT_LEFT", x, const(2)), const(1))
    assert bits(op("INT_ADD", low, const(2)))[1] == 0b11


def test_known_bits_of_products() -> None:
    x = unknown()
    neighbours = op("INT_MULT", x, op("INT_ADD", x, const(1)))
    assert bits(neighbours)[0] & 1, "a product of neighbours is even"
    assert bits(op("INT_MULT", x, x))[0] & 2, "a square is 0 or 1 modulo 4"
    assert bits(op("INT_MULT", x, op("INT_ADD", x, const(2)))) == (0, 0)


def test_known_bits_kept_are_those_followed_back() -> None:
    chooser = random.Random(7)
    values = [unknown(), unknown(), const(0), const(1), const(3), const(0xF0), const(0x80000000)]
    names = [OPCODES[number] for number in COMPUTE]
    for _ in range(400):
        # The first input is a recent value, so that chains grow longer than is followed.
        inputs = (chooser.choice(values[-6:]), chooser.choice(values))
        values.append(op(chooser.choice(names), *inputs))
    kept: dict[SSAValue, known_bits.Depths] = {}
    for value in values:
        assert bits(value, kept=kept) == bits(value)
    for depth in (0, 1, 3, known_bits.DEPTH, known_bits.DEPTH + 3):
        kept = {}
        for value in reversed(values):
            assert bits(value, depth, kept) == bits(value, depth)
    kept = {}
    for value in values:
        depth = chooser.randrange(known_bits.DEPTH + 1)
        assert bits(value, depth, kept) == bits(value, depth)
    assert any(set(row) != {known_bits.NOTHING} for row in kept.values())


def test_opaque_test_folds() -> None:
    x = unknown()
    parity = op("INT_AND", op("INT_MULT", x, op("INT_ADD", x, const(1))), const(1))
    owner = parity.owner
    answer = known_bits.every_bit_is_known(owner, Builder(4))  # ty: ignore[invalid-argument-type]
    assert answer is not None and constant(answer) == 0


def test_coefficients() -> None:
    mask = 0xFF
    # x + y on (0,0), (-1,0), (0,-1), (-1,-1).
    assert mba.coefficients([0, mask, mask, (2 * mask) & mask], mask) == [0, 1, 1, 0]
    # x ^ y is x + y - 2 (x & y).
    assert mba.coefficients([0, mask, mask, 0], mask) == [0, 1, 1, mask - 1]
    # not x is -x - 1.
    assert mba.coefficients([mask, 0], mask) == [mask, mask]


@pytest.mark.parametrize(
    ("build", "want"),
    [
        (lambda x, y: op("INT_ADD", op("INT_XOR", x, y),
                         op("INT_MULT", op("INT_AND", x, y), const(2))), "INT_ADD"),
        (lambda x, y: op("INT_SUB", op("INT_OR", x, y), op("INT_AND", x, y)), "INT_XOR"),
        (lambda x, y: op("INT_SUB", op("INT_ADD", x, y), op("INT_AND", x, y)), "INT_OR"),
        (lambda x, y: op("INT_SUB", op("INT_ADD", x, y), op("INT_OR", x, y)), "INT_AND"),
    ],
)  # fmt: skip
def test_linear_mba_is_one_operation(build, want: str) -> None:
    x, y = unknown(), unknown()
    answer = mba.linear_combination(build(x, y).owner, Builder(4))
    assert answer is not None
    sides = match(answer, want)
    assert sides is not None and set(sides) == {x, y}


def test_mba_leaves_plain_code_alone() -> None:
    x, y = unknown(), unknown()
    plain_ones = (
        op("INT_ADD", x, y),
        op("INT_AND", x, const(0xFF)),
        op("INT_MULT", x, y),
        # Two parts, both taken away: the negation of the first is counted too.
        op("INT_SUB", op("INT_2COMP", x), y),
    )
    for plain in plain_ones:
        assert mba.linear_combination(plain.owner, Builder(4)) is None  # ty: ignore[invalid-argument-type]


def test_mba_answers_one_operation_as_the_long_way_does(monkeypatch: pytest.MonkeyPatch) -> None:
    x, y, ones = unknown(), unknown(), 0xFFFFFFFF
    pairs = ((x, y), (x, x), (x, const(0)), (x, const(1)), (x, const(ones)), (const(8), x))
    two = ("INT_ADD", "INT_SUB", "INT_MULT", "INT_AND", "INT_OR", "INT_XOR")
    shapes = [op(name, a, b) for name in two for a, b in pairs]
    shapes += [op("INT_NEGATE", x), op("INT_2COMP", x)]
    shapes += [op("INT_LEFT", x, const(0)), op("INT_LEFT", x, const(3)), op("INT_OR", x, x)]

    def answers() -> list[object]:
        found: list[object] = []
        for shape in shapes:
            answer = mba.linear_combination(shape.owner, Builder(4))  # ty: ignore[invalid-argument-type]
            # A constant is made anew each time, so it is told by its number.
            number = None if answer is None else constant(answer)
            found.append(answer if number is None else number)
        return found

    mba._alone.cache_clear()
    quick = answers()
    assert mba._alone.cache_info().misses, "no single operation was asked about"
    # Asked outright: `x ^ y` and `x + 8` take an operation to write, and `x ^ x` none.
    assert not mba._alone("INT_XOR", ones, ((True, 0), (True, 1)))
    assert not mba._alone("INT_ADD", ones, ((True, 0), (False, 8)))
    assert mba._alone("INT_XOR", ones, ((True, 0), (True, 0)))
    monkeypatch.setattr(mba, "_alone", lambda *_: True)
    assert quick == answers()
    # Both kinds of answer are among them: `x + y` stays, and `x | x` is `x`.
    assert quick[0] is None and quick[-1] is x


def test_mba_respects_the_variable_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    x, y = unknown(), unknown()
    hidden = op("INT_SUB", op("INT_OR", x, y), op("INT_AND", x, y))
    monkeypatch.setattr(mba, "variables", 1)
    assert mba.linear_combination(hidden.owner, Builder(4)) is None  # ty: ignore[invalid-argument-type]


def test_high_half_of_a_wide_sum() -> None:
    a, b, c, d = (unknown(8) for _ in range(4))
    carry = op("INT_ZEXT", op("INT_CARRY", a, b, size=1), size=8)
    high = op("INT_ADD", op("INT_ADD", c, d, size=8), carry, size=8)
    answer = double_prec.high_half_of_a_sum(high.owner, Builder(8))  # ty: ignore[invalid-argument-type]
    assert answer is not None
    top = match(answer, "SUBPIECE")
    assert top is not None and constant(top[1]) == 8
    whole = match(top[0], "INT_ADD")
    assert whole is not None
    assert [tuple(match(side, "PIECE") or ()) for side in whole] == [(c, a), (d, b)]
    # The low half joined to that top half is the wide sum itself.
    joined = op("PIECE", answer, op("INT_ADD", a, b, size=8), size=16)
    assert double_prec.halves_of_one_value(joined.owner, Builder(16)) is top[0]  # ty: ignore[invalid-argument-type]


def test_pipeline_settings_come_from_a_file(tmp_path: Path) -> None:
    path = tmp_path / "passes.toml"
    path.write_text('passes = ["heritage", "merge"]\ndebug = true\n[options.mba]\nvariables = 2\n')
    pipeline = PassPipeline.from_file(path)
    assert pipeline.passes == ("heritage", "merge") and pipeline.debug
    assert pipeline.options == {"mba": {"variables": 2}}
    path.write_text("pases = []\n")
    with pytest.raises(ValueError, match="unknown settings"):
        PassPipeline.from_file(path)


def decompiled(tmp_path: Path, binary: str, *names: str, passes=DEFAULT_PASSES) -> dict[str, str]:
    with analysed(tmp_path, CORPUS / binary) as analysis:
        program = analysis.program
        pipeline = PassPipeline(passes=passes, debug=True)
        found = {}
        for name in names:
            function = program.function_named(name)
            assert function is not None, name
            found[name] = pipeline.decompile(analysis, function.entry)
            assert program.output(function.entry, "c") == found[name]
        return found


def test_callees_come_first(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.O0") as analysis:
        program = analysis.program
        order = callee_first(analysis)
        assert sorted(order) == sorted(f.entry for f in program.functions())
        where = {program.function_at(entry).name: i for i, entry in enumerate(order)}  # ty: ignore[possibly-missing-attribute]
        assert where["gcd"] < where["main"] and where["classify"] < where["main"]


def test_loops_and_switch(tmp_path: Path) -> None:
    text = decompiled(tmp_path, "elf-x86_64/basic.O0", "gcd", "classify", "sum_to")
    assert "while (" in text["gcd"] and "%" in text["gcd"] and "goto" not in text["gcd"]
    assert "for (local_2 = 1; local_2 <= param_1; local_2++)" in text["sum_to"]
    assert "switch (param_1)" in text["classify"]
    assert text["classify"].count("case ") == 7 and "default:" in text["classify"]
    assert "case 6:" not in text["classify"], "6 is not a case of its own in the source"


@pytest.mark.parametrize("build", ["O0", "O1"])
def test_mba_fixture(tmp_path: Path, build: str) -> None:
    names = ["mba_add", "mba_sub", "mba_xor", "mba_or", "mba_long", "opaque_even", "opaque_square"]
    text = decompiled(tmp_path, f"obf-x86_64/mba.{build}", *names)
    body = {name: " ".join(text[name].split()) for name in names}
    assert "param_1 + param_2" in body["mba_add"]
    assert "param_1 - param_2" in body["mba_sub"]
    assert "param_1 ^ param_2" in body["mba_xor"]
    assert "param_1 | param_2" in body["mba_or"]
    assert "(param_1 & param_2) * 4" in body["mba_long"]
    assert "return 1;" in body["opaque_even"] and "if" not in body["opaque_even"]
    assert "return 5;" in body["opaque_square"] and "if" not in body["opaque_square"]
    for name in names[:4]:
        assert "&" not in body[name] or name == "mba_and"


def test_without_the_mba_pass_the_obfuscation_stays(tmp_path: Path) -> None:
    passes = tuple(name for name in DEFAULT_PASSES if name != "mba")
    text = decompiled(tmp_path, "obf-x86_64/mba.O0", "mba_add", passes=passes)
    assert "^" in text["mba_add"] and "&" in text["mba_add"]


@pytest.mark.parametrize("build", ["O0", "O1"])
def test_flattened_function_reads_like_the_plain_one(tmp_path: Path, build: str) -> None:
    text = decompiled(
        tmp_path,
        f"obf-x86_64/flatten.{build}",
        "plain_gcd",
        "flat_gcd",
        "plain_steps",
        "flat_steps",
    )
    # The dispatcher and its state variable are gone: no switch, and the loop
    # count matches the plainly written version.
    assert "switch" not in text["flat_gcd"]
    assert text["flat_gcd"].count("while (") == text["plain_gcd"].count("while (") == 1
    # The straight-line flattened function collapses to one expression, like the plain one.
    assert "switch" not in text["flat_steps"] and "while" not in text["flat_steps"]
    assert "* 3" in text["flat_steps"] and "* 3" in text["plain_steps"]


def test_unflatten_leaves_ordinary_control_flow_alone(tmp_path: Path) -> None:
    # A real switch and a real loop that were never flattened are untouched.
    text = decompiled(tmp_path, "elf-x86_64/basic.O0", "classify", "gcd")
    assert "switch (param_1)" in text["classify"] and text["classify"].count("case ") == 7
    assert "while (" in text["gcd"] and "goto" not in text["gcd"]


@pytest.mark.parametrize("name", ["flat_gcd", "flat_steps"])
def test_without_the_unflatten_pass_the_dispatcher_stays(tmp_path: Path, name: str) -> None:
    passes = tuple(pass_name for pass_name in DEFAULT_PASSES if pass_name != "unflatten")
    plain = name.replace("flat", "plain")
    text = decompiled(tmp_path, "obf-x86_64/flatten.O0", name, plain, passes=passes)
    # Left flattened, the function keeps a dispatcher the plain version never had.
    assert text[name] != text[plain]
    assert "switch" in text[name] or "while" in text[name]


def swept(regions: Sequence[Region]) -> tuple[set[Operation], set[BlockArgument]]:
    """What is live, found as MLIR finds it: over the regions again until nothing is added."""
    ops: set[Operation] = set()
    arguments: set[BlockArgument] = set()

    def read(value: SSAValue) -> bool:
        # What a branch hands on is read only if the argument it goes to is live.
        return any(
            use.operation in ops and fed_argument(use) in (None, *arguments) for use in value.uses
        )

    def sweep(region: Region) -> None:
        entry = region.first_block
        if entry is None:
            return
        for block in post_order(entry):
            for op in block.ops:
                for nested in op.regions:
                    sweep(nested)
                if op.has_trait(IsTerminator):
                    ops.add(op)
                    if successor_operands(op) is None:
                        arguments.update(a for after in op.successors for a in after.args)
                elif (
                    op.has_trait(SymbolOpInterface)
                    or not is_side_effect_free(op)
                    or any(map(read, op.results))
                ):
                    ops.add(op)
            if block is not entry:
                arguments.update(argument for argument in block.args if read(argument))

    marked = -1
    while marked != len(ops) + len(arguments):
        marked = len(ops) + len(arguments)
        for region in regions:
            sweep(region)
    return ops, arguments


def test_dead_code_marks_what_going_over_it_again_marks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = {"all": 0, "an argument dropped": 0, "an argument kept": 0}

    class Checked(simplify_regions._Liveness):
        def __init__(self, regions: Sequence[Region]) -> None:
            super().__init__(regions)
            assert (self.ops, self.arguments) == swept(regions)
            seen = {
                argument
                for region in regions
                for op in region.walk()
                for argument in cast("Block", op.parent).args
            }
            runs["all"] += 1
            runs["an argument dropped"] += bool(seen - self.arguments)
            runs["an argument kept"] += bool(seen & self.arguments)

    monkeypatch.setattr(simplify_regions, "_Liveness", Checked)
    # It is the Python's marking that is checked, so the Python does all of it here.
    monkeypatch.setenv("OURO_PURE", "1")
    native.forget()
    try:
        decompiled(tmp_path, "elf-x86_64/basic.O0", "gcd", "classify", "sum_to", "main")
        decompiled(tmp_path, "obf-x86_64/flatten.O1", "flat_gcd", "flat_steps")
    finally:
        monkeypatch.undo()
        native.forget()
    # Both sides of the rule for what a branch hands on were met.
    assert runs["all"] > 50 and runs["an argument dropped"] and runs["an argument kept"], runs

    # A switch is no branch to this step: an argument after one is kept, read or not.
    five = ConstOp.of(5, 4)
    after = Block([func.ReturnOp()], arg_types=[int_type(4)])
    region = Region([Block([five, cf.SwitchOp(five.result, after, [five.result])]), after])
    assert after.args[0] in Checked([region]).arguments

    # What only a branch that cannot be reached hands on is not read.
    one, unread = ConstOp.of(1, 4), ConstOp.of(2, 4)
    after = Block(arg_types=[int_type(4)])
    after.add_op(func.ReturnOp(after.args[0]))
    unreached = Block([cf.BranchOp(after, unread.result)])
    region = Region([Block([one, unread, cf.BranchOp(after, one.result)]), after, unreached])
    live = Checked([region])
    assert one in live.ops and unread not in live.ops


def test_what_is_kept_of_a_class_is_what_its_traits_say_of_each_operation() -> None:
    def said_by_its_traits(op: Operation) -> bool:
        return (
            not op.has_trait(IsTerminator)
            and not op.has_trait(SymbolOpInterface)
            and is_side_effect_free(op)
        )

    def choice(*body: Operation) -> scf.IfOp:
        flag = BoolOp.create(operands=(const(1, 1),), result_types=(scf.i1,))
        return scf.IfOp(flag.result, [], [*body, scf.YieldOp()], [scf.YieldOp()])

    five = ConstOp.of(5, 4)
    quiet = choice()
    storing = choice(StoreOp.of(five.result, five.result))
    jump = cf.BranchOp(Block())
    # Whether a choice does anything hangs on what is inside it, so one answer cannot
    # stand for its class, whichever of the two is met first.
    for order in ((quiet, storing), (storing, quiet)):
        simplify_regions._FACTS.clear()
        for op in (*order, five, storing.true_region.block.first_op, jump, *order):
            assert op is not None
            assert simplify_regions._would_be_trivially_dead(op) == said_by_its_traits(op), op.name
        assert simplify_regions._FACTS[scf.IfOp][2] is None
    assert simplify_regions._would_be_trivially_dead(quiet)
    assert not simplify_regions._would_be_trivially_dead(storing)
    assert simplify_regions._FACTS[ConstOp] == (0, False, True)
    assert simplify_regions._FACTS[StoreOp] == (0, False, False)
    assert simplify_regions._FACTS[cf.BranchOp] == (1, True, False)
    assert successor_operands(jump) == (jump.arguments,) and successor_operands(five) is None


def test_strings_and_symbols_are_named(tmp_path: Path) -> None:
    text = decompiled(tmp_path, "elf-x86_64/basic.O2", "main")
    assert '"gcd=%u fib=%ld class=%d sum=%d collatz=%d\\n"' in text["main"]


def test_a_constant_survives_a_loop_whose_changing_path_never_runs() -> None:
    from xdsl.dialects import cf, func
    from xdsl.dialects.builtin import IntegerType
    from xdsl.ir import Block, Region

    from ouroboros.dialects.pcode import BoolOp
    from ouroboros.passes.pcode.dataflow import propagate_constants

    wide = int_type(8)
    entry, loop, change, join, leave = (
        Block(arg_types=[wide]),
        Block(arg_types=[wide, wide]),
        Block(),
        Block(arg_types=[wide]),
        Block(arg_types=[wide]),
    )
    five = ConstOp.of(5, 8)
    entry.add_ops([five, cf.BranchOp(loop, five.result, entry.args[0])])
    x, i = loop.args
    differs = compute(OPCODE_NUMBERS["INT_NOTEQUAL"], [x, ConstOp.of(5, 8).result], 1)
    asked = BoolOp.build(operands=[differs.result], result_types=[IntegerType(1)])
    loop.add_ops([differs.inputs[1].owner, differs, asked])
    loop.add_op(cf.ConditionalBranchOp(asked.result, change, [], join, [x]))
    six = ConstOp.of(6, 8)
    change.add_ops([six, cf.BranchOp(join, six.result)])
    less = compute(OPCODE_NUMBERS["INT_SUB"], [i, ConstOp.of(1, 8).result], 8)
    more = BoolOp.build(operands=[less.result], result_types=[asked.result.type])
    join.add_ops([less.inputs[1].owner, less, more])
    join.add_op(
        cf.ConditionalBranchOp(
            more.result, loop, [join.args[0], less.result], leave, [join.args[0]]
        )
    )
    leave.add_op(func.ReturnOp(leave.args[0]))
    body = Region([entry, loop, change, join, leave])
    func.FuncOp("f", ((wide,), (wide,)), body)

    assert propagate_constants(body)
    assert change.parent is None
    returned = leave.last_op
    assert isinstance(returned, func.ReturnOp)
    assert constant(returned.arguments[0]) == 5
    # Nothing more to find the second time.
    assert not propagate_constants(body)


def as_it_stands(module: ModuleOp) -> tuple[str, list[list[tuple[int, int]]]]:
    """A function as printed and, for each of its values, who reads it and in what order.

    A pass may go by either, so a function was only left alone when both are as before.
    """
    readers = [
        [(id(use.operation), use.index) for use in value.uses]
        for op in module.walk()
        for value in (
            *op.results,
            *(a for r in op.regions for block in r.blocks for a in block.args),
        )
    ]
    return str(module), readers


def with_an_unread_argument() -> tuple[ModuleOp, Region]:
    """A function whose second block is handed a value it never reads, and reads it as it is.

    Taking the argument away takes no operation with it, so it is not counted as a change.
    """
    entry = Block(arg_types=[int_type(4)])
    after = Block([func.ReturnOp(entry.args[0])], arg_types=[int_type(4)])
    entry.add_op(cf.BranchOp(after, entry.args[0]))
    region = Region([entry, after])
    return ModuleOp([func.FuncOp("f", ((int_type(4),), (int_type(4),)), region)]), region


def test_cleaning_says_when_an_unread_argument_went_uncounted() -> None:
    module, region = with_an_unread_argument()
    assert clean_regions([region]) == (False, True)
    assert not region.blocks[1].args and "bb1(" not in str(module)
    assert clean_regions([region]) == (False, False)
    # With an operation to take out as well, the change is counted and nothing is left over.
    module, region = with_an_unread_argument()
    region.blocks[0].insert_op_before(ConstOp.of(7, 4), cast("Operation", region.blocks[0].last_op))
    assert clean_regions([region]) == (True, False)
    assert clean_regions([region]) == (False, False)


def test_what_every_branch_to_a_block_hands_it_alike_is_dropped() -> None:
    wide = int_type(4)
    entry, after = Block(arg_types=[i1, wide, wide]), Block(arg_types=[wide, wide])
    test, x, y = entry.args
    branch = cf.ConditionalBranchOp(test, after, [x, x], after, [x, y])
    entry.add_op(branch)
    end = func.ReturnOp(*after.args)
    after.add_op(end)
    region = Region([entry, after])
    assert [drop_redundant_arguments(region) for _ in range(2)] == [True, False]
    assert list(branch.operands) == [test, x, y]
    assert len(after.args) == 1 and list(end.operands) == [x, after.args[0]]
    # What a `switch` hands on stays an argument.
    entry, after = Block(arg_types=[wide]), Block([func.ReturnOp()], arg_types=[wide])
    entry.add_op(cf.SwitchOp(entry.args[0], after, [entry.args[0]]))
    assert not drop_redundant_arguments(Region([entry, after])) and after.args


def test_what_blocks_hand_round_a_loop_is_dropped_where_one_value_enters() -> None:
    def looped(entering: tuple[int, int, int]) -> tuple[bool, list[int], list[SSAValue]]:
        """A loop of two blocks that changes the places of the first two values it carries and
        starts the third anew: the value each is at the end, by its place in the entry."""
        wide = int_type(4)
        entry = Block(arg_types=[i1, wide, wide])
        head, tail = Block(arg_types=[wide] * 3), Block(arg_types=[wide] * 3)
        out = Block(arg_types=[wide] * 3)
        entry.add_op(cf.BranchOp(head, *(entry.args[one] for one in entering)))
        head.add_op(cf.ConditionalBranchOp(entry.args[0], tail, head.args, out, head.args))
        tail.add_op(cf.BranchOp(head, tail.args[1], tail.args[0], entry.args[2]))
        end = func.ReturnOp(*out.args)
        out.add_op(end)
        dropped = drop_redundant_arguments(Region([entry, head, tail, out]))
        places = [entry.args.index(one) if one in entry.args else -1 for one in end.operands]
        return dropped, places, list(head.args)

    dropped, places, left = looped((1, 1, 1))
    assert dropped and places == [1, 1, -1] and len(left) == 1
    # Two values enter the circle, so each place holds now the one and now the other.
    dropped, places, left = looped((1, 2, 2))
    assert dropped and places == [-1, -1, 2] and len(left) == 2


def test_simplify_is_at_rest_only_when_its_last_round_touched_nothing() -> None:
    module, region = with_an_unread_argument()
    # The round that takes the argument away ends the rounds, yet no rule saw what it left.
    assert not simplify(region)
    left = as_it_stands(module)
    assert simplify(region)
    assert as_it_stands(module) == left
    # Settling goes by the same answer. No load, jump table or test is here to fold, so
    # the program is never asked.
    module, region = with_an_unread_argument()
    analysis = SimpleNamespace(program=None, language=SimpleNamespace(bigendian=False))
    context = FunctionContext(cast("Any", analysis), 0)
    assert not known_bits.settle(region, context, (SIMPLIFY,))
    assert known_bits.settle(region, context, (SIMPLIFY,))


def function_of(*values: SSAValue) -> ModuleOp:
    """A function of one block that computes `values`, with all they are made from."""
    ops: list[Operation] = []

    def add(value: SSAValue) -> None:
        owner = value.owner
        if isinstance(owner, Operation) and owner not in ops:
            for operand in owner.operands:
                add(operand)
            ops.append(owner)

    for value in values:
        add(value)
    return ModuleOp([func.FuncOp("f", ((), ()), Region([Block([*ops, func.ReturnOp(*values)])]))])


def test_a_pass_leaves_out_only_what_it_was_told_is_at_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[str] = []
    monkeypatch.setattr(known_bits, "settle", lambda *_: ran.append("settle") or False)
    monkeypatch.setattr(double_prec, "simplify", lambda *_: ran.append("simplify") or False)

    def runs(a_pass: Any, module: ModuleOp, told: frozenset[str]) -> bool:
        ran.clear()
        a_pass.apply(module, FunctionContext(cast("Any", None), 0, found_at_rest=told))
        return bool(ran)

    plain = function_of(op("INT_ADD", unknown(), unknown()))
    everything = frozenset((SIMPLIFY, known_bits.GROUP, mba.GROUP, known_bits.FOLDS))
    settling = known_bits.KnownBits()
    assert not runs(settling, plain, everything)
    # One name short, whichever it is, and it settles as it always did.
    for missing in (SIMPLIFY, known_bits.GROUP, known_bits.FOLDS):
        assert runs(settling, plain, everything - {missing}), missing
    assert runs(settling, plain, frozenset())

    a, b, c, d = (unknown(8) for _ in range(4))
    carry = op("INT_ZEXT", op("INT_CARRY", a, b, size=1), size=8)
    wide = function_of(op("INT_ADD", op("INT_ADD", c, d, size=8), carry, size=8))
    doubling = double_prec.DoublePrecision()
    assert not runs(doubling, plain, frozenset((SIMPLIFY,)))
    # Not told that the simplifying rules are done, or with a rule of its own that fits.
    assert runs(doubling, plain, frozenset())
    assert runs(doubling, wide, frozenset((SIMPLIFY,)))


def test_what_a_pass_left_at_rest_reaches_the_next_pass_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found: list[frozenset[str]] = []

    class Quiet:
        def apply(self, module: ModuleOp, context: FunctionContext) -> None:
            found.append(context.found_at_rest)

    class Says(Quiet):
        def apply(self, module: ModuleOp, context: FunctionContext) -> None:
            super().apply(module, context)
            context.left_at_rest = frozenset(("this",))

    passes = {"quiet": Quiet(), "says": Says()}
    get = registry.get
    monkeypatch.setattr(
        type(registry),
        "get",
        lambda self, kind, name: passes[name] if kind == "passes" else get(kind, name),
    )
    pipeline = PassPipeline(passes=("says", "quiet", "quiet", "says", "says"))
    pipeline.run_passes(function_of(), FunctionContext(cast("Any", None), 0))
    this = frozenset(("this",))
    assert found == [frozenset(), this, frozenset(), frozenset(), this]


def test_what_is_left_out_would_have_changed_nothing(tmp_path: Path) -> None:
    """On real functions, the work a pass leaves out is run all the same and changes nothing."""
    met = {"settled": 0, "nothing fits": 0, "something fits": 0}
    wanted = (
        ("elf-x86_64/wide.O2", ("main", "mul128", "add128", "muldiv")),
        ("elf-x86_64/basic.O0", ("gcd", "classify", "main")),
        ("obf-x86_64/mba.O1", ("mba_long", "opaque_even", "opaque_square")),
        ("obf-x86_64/flatten.O1", ("flat_gcd", "flat_steps")),
    )
    for binary, names in wanted:
        scratch = tmp_path / binary.replace("/", "-")
        scratch.mkdir()
        with analysed(scratch, CORPUS / binary) as analysis:
            for name in names:
                function = analysis.program.function_named(name)
                assert function is not None, (binary, name)

                def after(*passes: str, entry: int = function.entry) -> tuple[ModuleOp, Any]:
                    module = registry.get("frontends", analysis.frontend).lift(analysis, entry)
                    context = FunctionContext(analysis, entry)
                    PassPipeline(passes=passes).run_passes(module, context)
                    return module, context

                module, context = after("heritage")
                if SIMPLIFY in context.left_at_rest:
                    before = as_it_stands(module)
                    fits = any_fits(body_of(module), (double_prec.GROUP,))
                    assert as_it_stands(module) == before, (binary, name, "asking changed it")
                    met["something fits" if fits else "nothing fits"] += 1
                    if not fits:
                        simplify(body_of(module), (SIMPLIFY, double_prec.GROUP))
                        assert as_it_stands(module) == before, (binary, name)

                module, context = after("heritage", "double_prec", "mba")
                if context.left_at_rest.issuperset((SIMPLIFY, known_bits.GROUP, known_bits.FOLDS)):
                    before = as_it_stands(module)
                    known_bits.settle(body_of(module), context, (SIMPLIFY, known_bits.GROUP))
                    assert as_it_stands(module) == before, (binary, name)
                    met["settled"] += 1
    assert met["settled"] >= 8 and met["nothing fits"] >= 8 and met["something fits"], met


def test_ir_objects_hash_with_the_built_in_hash() -> None:
    from xdsl.ir import Block, SSAValue, Use
    from xdsl.irdl import IRDLOperation

    from ouroboros.dialects import hash_by_identity

    for cls in (Use, SSAValue, Block, IRDLOperation, ConstOp):
        assert cls.__hash__ is object.__hash__, cls
    one, other = Block(), Block()
    assert len({one, other, one}) == 2 and other in {other}

    class ById:
        def __hash__(self) -> int:
            return id(self)

    class ByMore:
        def __hash__(self) -> int:
            return id(self) + 1

    class ByName:
        name = "a"

        def __hash__(self) -> int:
            return hash(self.name)

    class ByLength:
        # The same steps as `id(self)`, asked of another function.
        def __hash__(self) -> int:
            return len(self)  # type: ignore[arg-type]

    class Unsaid:
        pass

    assert hash_by_identity(ById) and ById.__hash__ is object.__hash__
    for cls in (ByMore, ByName, ByLength, Unsaid):
        own = vars(cls).get("__hash__")
        assert not hash_by_identity(cls) and vars(cls).get("__hash__") is own, cls


def _read_at(load: SSAValue) -> tuple[int | None, Attribute]:
    """How far past the stack pointer `load` reads, and the type it reads."""
    address = cast(Operation, load.owner).operands[0]
    return constant(cast(Operation, address.owner).operands[1]), load.type


def _off_the_stack(
    name: str, way: int, text: bytes, stack: Stacked, registers: int = 6, reals: int = 0
) -> list[tuple[int | None, Attribute]]:
    """What a call of `name`, given its format `text` in the first of `registers` for whole
    numbers, is passed off the stack: how far past the stack pointer each value is read,
    and at what type. There are `reals` registers for floating-point numbers, and on
    Windows an argument's place decides which register it is in."""
    whole = [("register", 0x100 + 8 * at, 8) for at in range(registers)]
    real = [("register", 0x1000 + 16 * at, 16) for at in range(reals)]
    held = [*whole, *real, stack.pointer]
    given = [ConstOp.of(0x100, size) for *_, size in held]
    call = CallOp.build(
        operands=[[op.result for op in given]],
        properties={
            "target": IntAttr(0x2000),
            "inputs": ArrayAttr([VarnodeAttr.of(*key) for key in held]),
        },
        result_types=[[]],
    )
    Block([*given, call])
    calls = Calls(cast(ProgramDB, SimpleNamespace(read=lambda address, size: text)))
    called = Called(name, way, 1, 0)
    how = Reals(real, None, stack.pointer, stack.windows)
    made = pass_reals(call, calls, called, (whole, how), stack)
    passed = pass_whole(call, calls, called, whole, stack) if made is None else made[0]
    return [_read_at(value) for value in passed if isinstance(value.owner, LoadOp)]


def test_the_stack_is_read_as_the_program_and_its_language_say(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first value on the stack is past the return address, and past the room kept
    # for the four registers' values as well on Windows.
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "data.O2") as linux:
        assert stacked_of(linux) == Stacked(("register", 0x20, 8), 8, 8, False, False)
        monkeypatch.setattr(linux.language.default_space, "bigendian", True)
        flipped = stacked_of(linux)
        assert flipped is not None and flipped.bigendian
    with analysed(tmp_path, CORPUS / "pe-x86_64" / "data.O1.exe") as windows:
        assert stacked_of(windows) == Stacked(("register", 0x20, 8), 0x28, 8, True, False)


def test_an_empty_format_that_can_be_written_over_is_not_known(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "formats.ouro") as program:
        program.add_segment(".rodata", 0x1000, 8, 0, 0, data=b"\0%d\0")
        program.add_segment(".data", 0x2000, 8, 0, 0, writable=True, data=b"\0%d\0")
        calls = Calls(program)
        # An empty text that stays as it is asks for nothing. One the program can write
        # over may ask for anything by the time of the call.
        assert calls.conversions(0x1000) == 0
        assert calls.conversions(0x2000) is None
        # A text that is there from the start is taken for what it says.
        assert calls.conversions(0x1001) == calls.conversions(0x2001) == 1


def test_a_printf_call_is_given_what_its_format_asks_for_beyond_the_registers() -> None:
    linux = Stacked(("register", 0x20, 8), 8, 8, windows=False, bigendian=False)
    seven = b"%d %d %d %d %d %d %ld\0"
    # The format is in the first of six registers and five values in the others, so two
    # more are read off the stack, each at its width and a word past the one before.
    assert _off_the_stack("printf", FORMATTED, seven, linux) == [
        (8, int_type(4)),
        (16, int_type(8)),
    ]
    # A long is 32 bits on Windows, and a value narrower than its word is at the word's
    # end where memory keeps the high byte first.
    windows = linux._replace(windows=True)
    assert _off_the_stack("printf", FORMATTED, seven, windows) == [
        (8, int_type(4)),
        (16, int_type(4)),
    ]
    big = linux._replace(bigendian=True)
    assert _off_the_stack("printf", FORMATTED, seven, big) == [(12, int_type(4)), (16, int_type(8))]
    # A value wider than a word is a word at a time, as the format reads it.
    narrow = linux._replace(word=4)
    long_long = b"%d %d %d %d %d %lld\0"
    assert _off_the_stack("printf", FORMATTED, long_long, narrow) == [
        (8, int_type(4)),
        (12, int_type(4)),
    ]
    # The scanf family is passed the address of each value it reads, however wide that is.
    assert _off_the_stack("scanf", FORMATTED, seven, linux) == [
        (8, int_type(8)),
        (16, int_type(8)),
    ]
    # Nothing more is passed where the registers hold all the format asks for, nor to a
    # call of no format, one passed nothing in registers, or one that reads a value and
    # stores it nowhere.
    assert _off_the_stack("printf", FORMATTED, b"%d %s\0", linux) == []
    assert _off_the_stack("puts", EXACTLY, seven, linux) == []
    assert _off_the_stack("scanf", FORMATTED, seven[:-1] + b" %*d\0", linux) == []
    assert _off_the_stack("printf", FORMATTED, seven, linux, registers=0) == []
    # Where nobody says which registers hold floating-point numbers, none is looked for.
    assert _off_the_stack("printf", FORMATTED, b"%f %d %d %d %d %d %d\0", linux) == []


def test_a_printf_call_is_given_the_floating_point_numbers_its_format_asks_for() -> None:
    linux = Stacked(("register", 0x20, 8), 8, 8, windows=False, bigendian=False)
    windows = linux._replace(first=0x28, windows=True)
    # Each kind of number has registers of its own, and those left over of both kinds
    # follow each other on the stack.
    five = b"%d %d %f %d %f %d %f %d %d\0"
    passed = _off_the_stack("printf", FORMATTED, five, linux, reals=2)
    assert passed == [(8, int_type(8)), (16, int_type(4))]
    # On Windows the first four arguments are in registers, of whichever kind.
    passed = _off_the_stack("printf", FORMATTED, b"%f %d %f %d %f\0", windows, 4, reals=4)
    assert passed == [(0x28, int_type(4)), (0x30, int_type(8))]


ZEXT, SEXT = "INT_ZEXT", "INT_SEXT"
# What each way out of a function returns in a register of 8 bytes: a number, or a value of so
# many bytes that is widened. Then what its callers find there, if it is given a width: how
# many bytes are widened and how, and whether they are shown as a signed number.
RETURNED: list[tuple[list[int | tuple[str, int]], tuple[str, int, bool] | None]] = [
    ([(ZEXT, 1), (ZEXT, 1), 0xFE], (ZEXT, 1, False)),
    ([(SEXT, 1), -2, 0x7F], (SEXT, 1, True)),
    ([(ZEXT, 1), -2], None),
    ([(ZEXT, 4), -1], None),
    ([(SEXT, 1), 0xFE], None),
    ([(SEXT, 4), (ZEXT, 4)], None),
    ([(ZEXT, 4), 0xFFFFFFFF], (ZEXT, 4, False)),
    ([(SEXT, 4), 0xFFFFFFFF], None),
    ([(ZEXT, 1), (ZEXT, 2)], None),
    ([(ZEXT, 4), ("INT_NEGATE", 8)], None),
    ([0, 0xFFFFFFFF], (ZEXT, 4, True)),
    ([0, -1], None),
    ([0, 1], None),
]


def seen_by_a_caller(signature: dict[str, Any]) -> str | None:
    """How the result of a function with this signature is widened where it is called."""
    function = SimpleNamespace(thunk="", signature=json.dumps(signature))
    program = cast(Any, SimpleNamespace(function_named=lambda name: function))
    named = {"callee": StringAttr("f"), "address": IntAttr(0)}
    call = high.CallOp.build(operands=[[]], properties=named, result_types=[[int_type(8)]])
    caller = Block([call, ReturnOp.create(operands=call.res)])
    assert narrow_calls(Region([caller]), program)
    return name_of(caller.last_op.operands[0])


@pytest.mark.parametrize("ways, wanted", RETURNED)
def test_a_result_is_narrow_where_its_callers_can_widen_it_again(
    ways: list[int | tuple[str, int]], wanted: tuple[str, int, bool] | None
) -> None:
    given = [
        const(way, 8) if isinstance(way, int) else op(way[0], unknown(way[1]), size=8)
        for way in ways
    ]
    region = Region([Block([ReturnOp.create(operands=[value])]) for value in given])
    context = cast(Any, SimpleNamespace(notes={}))
    assert narrow_returns(region, context) == (wanted is not None)
    if wanted is not None:
        name, width, signed = wanted
        signature = context.notes["signature"]
        assert (signature["return_size"], signature["return_signed"]) == (width, signed)
        assert {size_of(block.last_op.operands[0]) for block in region.blocks} == {width}
        assert seen_by_a_caller(signature) == name


# `long f(unsigned *p, int *q)` as a compiler writes it that sees the function after it leave
# `rax` alone: `p` stays there over the call.
IN_RAX = "4889f8 bf01000000 e810000000 4885c0 7403 8b00 c3 48c7c0ffffffff c3"
# Machine code whose first function is `f` or calls itself, and what is read in that one of
# a register after its call.
OVER_CALLS = {
    # add [rsi], edi; ret
    "a callee": (IN_RAX + "013e c3", "if (param_1 == 0) {"),
    # add edi, edi; call; ret, and that function
    "what a callee calls": (IN_RAX + "01ff e801000000 c3 013e c3", "if (param_1 == 0) {"),
    # add [rsi], edi; jmp rdx
    "a callee that goes where nobody knows": (IN_RAX + "013e ffe2", "if (local_1 == 0) {"),
    # test edi, edi; je; dec edi; call itself; add dword ptr [rsi], 1; ret; ret
    "a call of itself": (
        "85ff 740b ffcf e8f5ffffff 830601 c3 c3",
        "*(uint32_t *)param_2 = *(uint32_t *)param_2 + 1;",
    ),
}


@pytest.mark.parametrize("twins", ["all", "all but the one that lifts", "none"])
@pytest.mark.parametrize("case", OVER_CALLS)
def test_a_register_nothing_called_writes_is_what_it_was(
    case: str, twins: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, read = OVER_CALLS[case]
    binary = tmp_path / "code.bin"
    binary.write_bytes(bytes.fromhex(code))
    options: dict[str, str | int] = {"language": "x86:LE:64:default", "base": 0x1000}
    options |= {"os": "linux", "compiler": "gcc"}
    load_binary(binary, tmp_path / "code.bin.ouro", loader="raw", options=options).close()
    twin = native.twin
    if twins == "none":
        monkeypatch.setattr(native, "twin", lambda name: None)
    elif twins != "all":
        monkeypatch.setattr(native, "twin", lambda name: None if name == "lift" else twin(name))
    with analysed(tmp_path, binary) as analysis:
        # Here each function comes before those it calls.
        entries = sorted((f.entry for f in analysis.program.functions()), reverse=True)
        texts = [PassPipeline().decompile(analysis, entry) for entry in entries]
    assert read in texts[-1], texts[-1]


def calling(*more: Operation) -> Region:
    """A function at 0x1000 that writes the first eight bytes of the registers in two halves,
    and a temporary, and calls the one at 0x2000, itself and that one again."""
    one = ConstOp.of(1, 4)
    places = [("register", 4), ("register", 0), ("unique", 0x100)]
    writes = [WriteOp.of(space, at, 4, one.result) for space, at in places]
    calls = [call_of(target) for target in (0x2000, 0x1000, 0x2000)]
    return Region(Block([one, *writes, *calls, *more]))


def named_only(name: str) -> CallOtherOp:
    return CallOtherOp.build(
        operands=[[]], properties={"userop": StringAttr(name)}, result_types=[[]]
    )


def test_a_function_overwrites_what_it_writes_and_what_those_it_calls_do() -> None:
    told: dict[int, Any] = {0x2000: [(8, 10), (40, 41)]}
    asked: list[int] = []

    def known(target: int) -> Any:
        asked.append(target)
        return told.get(target)

    changes = overwritten(calling(), 0x1000, known)
    # Runs that touch are one, and a temporary is no register.
    assert changes == {**told, 0x1000: [(0, 10), (40, 41)]} and asked == [0x2000]
    # Not all is known where it calls what nobody knows, goes nobody knows where, or has an
    # instruction of which only the name is known.
    to = [ConstOp.of(0, 8) for _ in range(3)]
    ways = {"properties": {"targets": ArrayAttr([IntAttr(0)])}, "successors": [[Block()]]}
    lost = {"properties": {"targets": ArrayAttr([])}, "successors": [[]]}
    for more, whole in (
        ([call_of(0x3000)], False),
        ([to[0], call_through(to[0].result)], False),
        ([to[1], BranchIndOp.build(operands=[to[1].result], **lost)], False),
        ([to[2], BranchIndOp.build(operands=[to[2].result], **ways)], True),
        ([named_only(NO_PCODE)], False),
        ([named_only("cpuid")], True),
    ):
        own = overwritten(calling(*more), 0x1000, known)[0x1000]
        assert (own is not None) == whole, more[-1]


# What a callee may leave changed; whether its result is then taken from it, the first eight
# bytes of the registers; and which registers are lost of the ones at 8, 32 and 96.
LEFT_ALONE: list[tuple[list[tuple[int, int]] | None, bool, list[int]]] = [
    (None, True, [8, 96]),
    ([], False, []),
    ([(8, 9)], False, [8]),
    ([(7, 8), (16, 96), (104, 105)], True, []),
    ([(0, 1), (103, 104)], True, [96]),
]


def test_a_register_known_as_a_function_starts_is_known_after_a_call() -> None:
    analysis = machine()
    language, conventions = analysis.language, analysis.conventions
    conventions.entered = {"r0": 5}
    held, other = register_key(language, "r0"), register_key(language, "a1")
    assert held is not None and other is not None
    region = Region(Block([call_of(0x2000)]))
    clobber(region, language, conventions, [held, other], {0x2000: None})
    left = {op.varnode.key: op.value.owner for op in region.walk() if isinstance(op, WriteOp)}
    assert isinstance(left[other], UndefOp)
    assert isinstance(known := left[held], ConstOp) and known.number == 5


@pytest.mark.parametrize("runs, taken, lost", LEFT_ALONE)
def test_a_call_loses_what_the_callee_overwrites(
    runs: list[tuple[int, int]] | None, taken: bool, lost: list[int]
) -> None:
    analysis = machine()
    language, conventions = analysis.language, analysis.conventions
    region = Region(Block([call_of(0x2000)]))
    changes = {0x2000: runs}
    call_effects(region, language, conventions.default, ("register", 32, 8), changes)
    writes = [op.varnode.key for op in region.walk() if isinstance(op, WriteOp)]
    assert (("register", 0, 8) in writes) == taken
    places = [("register", at, 8) for at in (0, 8, 32, 96)]
    clobber(region, language, conventions, places, changes)
    nothing = {op.result for op in region.walk() if isinstance(op, UndefOp)}
    writes = [op for op in region.walk() if isinstance(op, WriteOp) and op.value in nothing]
    assert [op.varnode.key[1] for op in writes] == lost
