"""What the rules every printer goes by say of the values of a function."""

from collections.abc import Sequence
from pathlib import Path

import pytest
from tests.unit.test_c_source import needs_clang, written
from xdsl.dialects import cf, scf, ub
from xdsl.dialects.builtin import (
    DenseArrayBase,
    DenseIntElementsAttr,
    IndexType,
    IntegerType,
    UnitAttr,
    VectorType,
    i64,
)
from xdsl.ir import Block, Operation, Region

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import registry
from ouroboros.dialects.pcode import ConstOp, InputOp, UndefOp, VarnodeAttr, compute, int_type
from ouroboros.dialects.upstream import IndexCastUIOp
from ouroboros.passes.graph.edges import numbered
from ouroboros.passes.pcode.statements import Statements
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.sleigh.types import OPCODE_NUMBERS


def switch_on(bits: int, numbers: Sequence[int], structured: bool) -> list[Operation]:
    """A `switch` on an input, over blocks or over regions, and what stands before it."""
    place = VarnodeAttr.of("register", 0, bits // 8)
    given = InputOp.build(properties={"varnode": place}, result_types=[IntegerType(bits)])
    if structured:
        index = IndexCastUIOp.build(operands=[given.result], result_types=[IndexType()])
        arms = [Region(Block([scf.YieldOp()])) for _ in range(len(numbers) + 1)]
        cases = DenseArrayBase.from_list(i64, [signed(number, bits) for number in numbers])
        return [given, index, scf.IndexSwitchOp(index.result, cases, arms[0], arms[1:], [])]
    held = DenseIntElementsAttr.from_list(VectorType(IntegerType(bits), [len(numbers)]), numbers)
    ways = [Block() for _ in numbers]
    return [given, cf.SwitchOp(given.result, Block(), [], held, ways, [[] for _ in ways])]


def signed(number: int, bits: int) -> int:
    return (number + (1 << bits - 1)) % (1 << bits) - (1 << bits - 1)


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize(
    ("bits", "numbers", "keeps"),
    [
        (32, range(4), None),
        (32, range(-3, 5), True),
        (32, range(-20, -9), True),  # As far apart either way, and nearer to zero with a sign.
        (32, range(2**31 - 2, 2**31 + 2), False),
        (8, range(126, 130), False),
        (8, range(-128, -120), True),
        (8, range(256), False),
        (8, (0, 120, 140), False),
        (8, (0, -100), True),
    ],
)
def test_a_switch_reads_its_value_with_the_sign_its_cases_have(
    bits: int, numbers: Sequence[int], keeps: bool | None, structured: bool
) -> None:
    ops = switch_on(bits, numbers, structured)
    given = ops[0].results[0]
    assert numbered(ops[-1]) == (given, keeps, list(numbers))
    assert is_signed(ops) == bool(keeps), "the type of the variable goes by the cases too"


def test_a_switch_that_is_said_to_have_a_sign_reads_every_number_with_it() -> None:
    """Java's numbers all have one, so a case that is far from the others is not its own
    reading without."""
    numbers = (-(2**31), 0, 2**31 - 1)
    ops = switch_on(32, numbers, False)
    given, last = ops[0].results[0], ops[-1]
    assert numbered(last) == (given, False, [number % 2**32 for number in numbers])
    last.attributes["signed"] = UnitAttr()
    assert numbered(last) == (given, True, list(numbers))


def is_signed(ops: list[Operation]) -> bool:
    """Whether the input that the first operation gives is a signed variable."""
    rules = Statements()
    rules.find_signs(ops)
    return rules.is_signed(ops[0].results[0])


@pytest.mark.parametrize(
    ("name", "numbers", "keeps"),
    [
        ("INT_SLESS", [1, 2], True),
        ("INT_SLESS", [-1, 1], True),
        ("INT_SLESS", [127, 128], False),
        ("INT_LESS", [1, 2], False),
        ("INT_LESS", [-1, 1], False),
    ],
)
def test_a_variable_is_signed_only_where_nothing_reads_it_as_unsigned(
    name: str, numbers: list[int], keeps: bool
) -> None:
    given, switch = switch_on(8, numbers, structured=False)
    five = ConstOp.of(5, 1)
    test = compute(OPCODE_NUMBERS[name], [given.results[0], five.result], 1)
    assert is_signed([given, five, test, switch]) == keeps


def test_how_far_a_number_is_shifted_is_no_evidence() -> None:
    given, switch = switch_on(8, [-1, 1], structured=False)
    five = ConstOp.of(5, 1)
    shift = compute(OPCODE_NUMBERS["INT_RIGHT"], [five.result, given.results[0]], 1)
    assert is_signed([given, five, shift, switch])


@needs_clang
@pytest.mark.parametrize(
    ("emitter", "tested"),
    [
        ("c", "switch ((int32_t)param_1) {"),
        ("rust", "match (param_1 as i32) {"),
        ("c-high", "switch ((int32_t)param_1) {"),
    ],
)
def test_an_unsigned_variable_is_read_as_signed_where_its_cases_are(
    emitter: str, tested: str, tmp_path: Path
) -> None:
    cases = "case -3: return b; case -2: return 7; case 4: return b * 3;"
    body = f"if ((unsigned)a > 100u && b) return 1; switch (a) {{ {cases} }} return 5;"
    with written(tmp_path, f"long f(int a, int b) {{ {body} }}") as program:
        function = program.function_named("f")
        assert function is not None
        passes = registry.get("frontends", "c").passes
        pipeline = PassPipeline(passes=passes, emitter=emitter)
        text = pipeline.compute(Analysis(program), function.entry).text
    assert tested in text
    assert "-3" in text and "-2" in text


def reals_when_handed(maker: Operation) -> tuple[bool, bool]:
    """Whether each of two variables is taken for a floating-point number where one way hands
    both of them what `maker` makes, and only the first is added to as one."""
    meeting = Block(arg_types=[int_type(4), int_type(4)])
    real, whole = meeting.args
    added = compute(OPCODE_NUMBERS["FLOAT_ADD"], (real, real), 4)
    given = maker.results[0]
    before = Block([maker, cf.BranchOp(meeting, given, given)])
    statements = Statements()
    statements.find_reals([*before.ops, added], ())
    return real in statements.real_keys, whole in statements.real_keys


def test_what_nothing_sets_makes_no_two_variables_alike() -> None:
    kind = int_type(4)
    assert reals_when_handed(UndefOp.build(result_types=[kind])) == (True, False)
    assert reals_when_handed(ub.PoisonOp(kind)) == (True, False)
    assert reals_when_handed(ConstOp.of(7, 4)) == (True, False)
    # What some variable holds does.
    place = VarnodeAttr.of("register", 0, 4)
    held = InputOp.build(properties={"varnode": place}, result_types=[kind])
    assert reals_when_handed(held) == (True, True)
