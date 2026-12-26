"""Running a function of the `clike` dialect on numbers, as C would run it."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.support import CORPUS, analysed
from tests.unit.test_clike_passes import U32, Built, param
from xdsl.dialects.builtin import ArrayAttr, IntAttr, StringAttr
from xdsl.ir import Attribute, Block, Region, SSAValue

from ouroboros.analysis.session import Analysis
from ouroboros.core.floating import encode
from ouroboros.core.registry import registry
from ouroboros.dialects import clike
from ouroboros.passes.clike.numbers import INT
from ouroboros.passes.clike.signatures import callee_named
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.machine.evaluate import OWN_START, Machine, Memory, Ran, clobber
from ouroboros.passes.pipeline import PassPipeline

I8 = clike.IntType.of(8, True)
I32 = clike.IntType.of(32, True)
I64 = clike.IntType.of(64, True)
U8 = clike.IntType.of(8)
U64 = clike.IntType.of(64)
SINGLE = clike.FloatType.of(32)
DOUBLE = clike.FloatType.of(64)
POINTER = clike.PointerType(U32)
STRUCT = clike.StructType(StringAttr("s"))


@pytest.fixture(scope="module")
def basic(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Analysis]:
    with analysed(tmp_path_factory.mktemp("eval"), CORPUS / "elf-x86_64" / "basic.O2") as found:
        yield found


def ran(f: Built, analysis: Analysis, answer: Callable[..., Any] = lambda key, kind: None) -> Ran:
    machine = Machine(f.function, analysis.program, analysis.pointer_size, {})
    return machine.run(answer, Memory(analysis.program, False, 1), budget=200)


def number(f: Built, value: int, kind: Attribute = I32) -> SSAValue:
    return f.add(clike.ConstOp(properties={"value": IntAttr(value)}, result_types=[kind]))


def operation(f: Built, symbol: str, a: SSAValue, b: SSAValue, kind: Attribute = U32) -> SSAValue:
    properties = {"op": StringAttr(symbol)}
    return f.add(clike.BinaryOp(operands=[a, b], properties=properties, result_types=[kind]))


def changed(f: Built, symbol: str, a: SSAValue, kind: Attribute) -> SSAValue:
    properties = {"op": StringAttr(symbol)}
    return f.add(clike.UnaryOp(operands=[a], properties=properties, result_types=[kind]))


def negated(f: Built, a: SSAValue) -> SSAValue:
    return changed(f, "!", a, clike.BOOL)


def unknown(f: Built) -> SSAValue:
    return f.add(clike.UndefinedOp(result_types=[I32]))


def name(f: Built, text: str, kind: Attribute) -> SSAValue:
    return f.add(clike.NameOp(properties={"text": StringAttr(text)}, result_types=[kind]))


def field(f: Built, address: int, offset: int) -> SSAValue:
    """`&((struct s *)address)->field_<offset>`."""
    pointer = number(f, address, clike.PointerType(STRUCT))
    place = f.add(clike.DerefOp(operands=[pointer], result_types=[clike.LValueType(STRUCT)]))
    properties = {"field": StringAttr(f"field_{offset:x}")}
    member = clike.MemberOp(
        operands=[place], properties=properties, result_types=[clike.LValueType(U32)]
    )
    return f.add(clike.AddrOp(operands=[f.add(member)], result_types=[POINTER]))


def below_zero(f: Built, kind: Attribute) -> SSAValue:
    """`-8 + 2` as a `kind`: below zero where that has a sign, and past 2^31 where it has none."""
    return operation(f, "+", number(f, -8), number(f, 2), kind)


def carried(f: Built, a: SSAValue, b: SSAValue) -> SSAValue:
    properties = {"callee": StringAttr("INT_CARRY")}
    return f.add(
        clike.IntrinsicOp(operands=[[a, b]], properties=properties, result_types=[clike.BOOL])
    )


WORKED = [
    # Narrow numbers are promoted to `int` before they are added.
    (lambda f: operation(f, "+", number(f, 200, U8), number(f, 100, U8)), 300),
    # A signed side meets an unsigned one of its width as unsigned.
    (lambda f: operation(f, "<", number(f, -1), number(f, 1, U32)), 0),
    (lambda f: operation(f, "<", number(f, -1), number(f, 1)), 1),
    (lambda f: operation(f, "+", number(f, 1 << 40, I64), number(f, 1), I64), (1 << 40) + 1),
    (lambda f: operation(f, "-", negated(f, number(f, 5, U64)), number(f, 1), I32), -1),
    (lambda f: f.select(number(f, 1), number(f, -1, U32), number(f, 0)), 0xFFFF_FFFF),
    (lambda f: f.select(number(f, 1), number(f, -1, I8), number(f, 0)), 0xFFFF_FFFF),
    (lambda f: f.select(unknown(f), number(f, 4), number(f, 4)), 4),
    (lambda f: f.select(unknown(f), number(f, 4), number(f, 5)), None),
    (lambda f: changed(f, "-", number(f, 5), I32), -5),
    # What an operator gives is of the operator's own type, whatever C would make of it:
    # what goes past a narrow one is lost, and a wide one keeps what an `int` would lose.
    (lambda f: operation(f, "+", number(f, 200, U8), number(f, 100, U8), U8), 44),
    (lambda f: changed(f, "~", number(f, 5, U8), U8), 250),
    (lambda f: changed(f, "-", number(f, 5, U8), U8), 251),
    (lambda f: operation(f, "+", number(f, -1, U32), number(f, 1), U64), 1 << 32),
    (lambda f: operation(f, "<<", number(f, 1), number(f, 40), U64), 1 << 40),
    # It is read as one of that type too: a sum taken for unsigned shifts in no sign.
    (lambda f: operation(f, ">>", below_zero(f, U32), number(f, 1)), 0x7FFF_FFFD),
    (lambda f: operation(f, ">>", below_zero(f, I32), number(f, 1), I32), -3),
    (lambda f: operation(f, "/", below_zero(f, U32), number(f, 2)), 0x7FFF_FFFD),
    (lambda f: operation(f, "<", below_zero(f, U32), number(f, 0, I64)), 0),
    # A side nobody knows does not matter where the other decides.
    (lambda f: operation(f, "&&", number(f, 0), unknown(f)), 0),
    (lambda f: operation(f, "||", unknown(f), number(f, 1)), 1),
    # Division rounds towards zero, and the remainder takes the sign of what is divided.
    (lambda f: operation(f, "/", number(f, -7), number(f, 2), I32), -3),
    (lambda f: operation(f, "%", number(f, -7), number(f, 2), I32), -1),
    (lambda f: operation(f, "/", number(f, -7), number(f, 2, U32)), 0x7FFF_FFFC),
    (lambda f: operation(f, "/", number(f, -7), number(f, 2, U32), I32), 0x7FFF_FFFC),
    (lambda f: operation(f, "/", number(f, -128, I8), number(f, -1, I8), I8), -128),
    (lambda f: operation(f, "/", number(f, 7), number(f, 0)), None),
    # A signed number shifts in its sign, and a shift by its width or more is not known.
    (lambda f: operation(f, ">>", number(f, -8), number(f, 1), I32), -4),
    (lambda f: operation(f, ">>", number(f, -8, U32), number(f, 1)), 0x7FFF_FFFC),
    (lambda f: operation(f, "<<", number(f, 1), number(f, 32)), None),
    (lambda f: operation(f, "<<", number(f, 1), number(f, 40, I64)), None),
    (lambda f: operation(f, "<<", number(f, 1), number(f, -1)), None),
    (lambda f: operation(f, "<<", number(f, 3, U8), number(f, 9), U8), 0),
    # A pointer moves in steps of what it points at.
    (lambda f: operation(f, "+", number(f, 0x1000, POINTER), number(f, 3), POINTER), 0x100C),
    (lambda f: operation(f, "+", number(f, 3), number(f, 0x1000, POINTER), POINTER), 0x100C),
    (lambda f: operation(f, "+", number(f, 0x1000, U64), number(f, 3), POINTER), 0x100C),
    (lambda f: operation(f, "-", number(f, 0, POINTER), number(f, 1), POINTER), (1 << 64) - 4),
    (lambda f: operation(f, "-", number(f, 0x100C, POINTER), number(f, 0x1000, POINTER)), 3),
    (lambda f: operation(f, "-", number(f, 0, POINTER), number(f, 12, POINTER), I64), -3),
    (lambda f: operation(f, "-", number(f, 0, POINTER), number(f, 12, POINTER)), (1 << 32) - 3),
    (lambda f: operation(f, ">", number(f, -0x10000, POINTER), number(f, 0x1000, POINTER)), 1),
    (lambda f: field(f, 0x2000, 8), 0x2008),
    # Names: a function or a datum by its address, and inputs as the test gives them.
    (lambda f: name(f, "FUN_00001234", POINTER), 0x1234),
    (lambda f: name(f, "in_RDI", I32), 9),
    (lambda f: f.read(name(f, "stack_8", clike.LValueType(I32))), 9),
    # An operation of p-code C has no operator for works on numbers of its width.
    (lambda f: carried(f, number(f, -1, U32), number(f, 1, U32)), 1),
    # A truth of a number is whether it is other than zero.
    (lambda f: f.add(clike.CastOp(operands=[number(f, 2)], result_types=[clike.BOOL])), 1),
    (lambda f: negated(f, number(f, 2)), 0),
]


@pytest.mark.parametrize(("build", "value"), WORKED)
def test_numbers_are_worked_out_as_c_works_them_out(
    basic: Analysis, build: Callable[[Built], SSAValue], value: int | None
) -> None:
    f = Built(I32)
    f.returning(build(f))
    found = ran(f, basic, lambda key, kind: 9)
    assert found.finished and found.value == value


def switched(value: int | None) -> Built:
    """`switch (value) { case 1: x = 10; case 2: x += 5; break; default: x = 99; }`, then
    `return x`, with `x` set to 1 first."""
    f = Built(U32)
    x = f.local("x")
    f.statement(f.assign(x, number(f, 1, U32)))
    test = f.region(unknown(f) if value is None else number(f, value, U32))
    one, two, default = Block(), Block(), Block()
    with f.inside(one):
        f.statement(f.assign(x, number(f, 10, U32)))
    with f.inside(two):
        f.statement(f.assign(x, operation(f, "+", f.read(x), number(f, 5, U32))))
        f.jump(clike.BreakOp)
    with f.inside(default):
        f.statement(f.assign(x, number(f, 99, U32)))
    values = {"values": ArrayAttr([IntAttr(1), IntAttr(2)])}
    arms = [test, Region(default), [Region(one), Region(two)]]
    f.block.add_op(clike.SwitchOp(properties=values, regions=arms))
    f.returning(f.read(x))
    return f


def test_a_switch_runs_from_its_case_on_to_a_break(basic: Analysis) -> None:
    assert [ran(switched(value), basic).value for value in (1, 2, 3)] == [15, 6, 99]


def test_what_a_call_is_handed_is_unknown_however_large_it_is(basic: Analysis) -> None:
    memory = Memory(basic.program, False, 1)
    large, other = (OWN_START, 1 << 40), (OWN_START + (1 << 40), 8)
    for start in (large[0], large[0] + 4096, other[0]):
        memory.store(start, 4, 7)
    # A pointer to the middle of an array reaches all of it, and a number is no pointer.
    clobber(memory, [large, other], [OWN_START + 64, None, 5])
    assert [memory.load(at, 4) for at in (large[0], large[0] + 4096, other[0])] == [None, None, 7]


def test_a_test_of_an_unknown_value_ends_the_run(basic: Analysis) -> None:
    f = Built(U32)
    with f.branch(unknown(f)):
        f.returning(number(f, 1))
    f.returning(number(f, 2))
    assert ran(f, basic).why == "a test of an unknown value"
    assert ran(switched(None), basic).why == "a switch on an unknown value"


def test_a_do_loop_runs_once_before_its_test_and_goes_on_from_a_continue(
    basic: Analysis,
) -> None:
    """`do { i += 1; if (i == 2) continue; s += i; } while (i < 5 && s > 0); return s;`"""
    f = Built(U32)
    i, s = f.local("i"), f.local("s")
    for place in (i, s):
        f.statement(f.assign(place, number(f, 0)))
    body = Block()
    with f.inside(body):
        f.statement(f.assign(i, operation(f, "+", f.read(i), number(f, 1))))
        with f.branch(operation(f, "==", f.read(i), number(f, 2))):
            f.jump(clike.ContinueOp)
        f.statement(f.assign(s, operation(f, "+", f.read(s), f.read(i))))
    below = operation(f, "<", f.read(i), number(f, 5))
    test = f.region(operation(f, "&&", below, operation(f, ">", f.read(s), number(f, 0))))
    f.block.add_op(clike.DoOp(regions=[Region(body), test]))
    f.returning(f.read(s))
    found = ran(f, basic)
    assert found.value == 1 + 3 + 4 + 5
    statements = list(body.ops)
    counted = (found.counts[statements[0]], found.counts[statements[2]])
    assert counted == (5, 4), "each statement is counted"


@pytest.mark.parametrize("declared", [False, True])
def test_a_for_loop_starts_then_steps_after_each_time_round_and_after_a_continue(
    basic: Analysis, declared: bool
) -> None:
    """`s = 0; for (i = 0; i < 5; i += 1) { if (i == 2) continue; s += i; } return s;`, and
    with `i` declared there."""
    f = Built(U32)
    i, s = f.local("i"), f.local("s")
    f.statement(f.assign(s, number(f, 0)))
    start = f.region(number(f, 0) if declared else f.assign(i, number(f, 0)))
    if declared:
        local = i.owner
        assert isinstance(local, clike.LocalOp)
        start.move_blocks(local.init)
        local.detach()
        start.add_block(Block([local]))
    test = f.region(operation(f, "<", f.read(i), number(f, 5)))
    step = f.region(f.assign(i, operation(f, "+", f.read(i), number(f, 1))))
    body = Block()
    with f.inside(body):
        with f.branch(operation(f, "==", f.read(i), number(f, 2))):
            f.jump(clike.ContinueOp)
        f.statement(f.assign(s, operation(f, "+", f.read(s), f.read(i))))
    f.block.add_op(clike.ForOp(regions=[start, test, step, Region(body)]))
    f.returning(f.read(s))
    assert ran(f, basic).value == 1 + 3 + 4


@pytest.mark.parametrize("tested", [True, False], ids=["while", "for"])
def test_a_loop_with_nothing_in_it_goes_round_until_its_budget_is_spent(
    tested: bool, basic: Analysis
) -> None:
    """`while (1) {}`, and `for (;;) {}`, which has no test to spend a step on."""
    f = Built(U32)
    if tested:
        with f.loop(number(f, 1)):
            pass
    else:
        f.block.add_op(clike.ForOp(regions=[Region(), Region(), Region(), Region(Block())]))
    f.returning(number(f, 0))
    assert ran(f, basic).why == "its step budget is spent"


@pytest.mark.parametrize(
    ("kind", "symbol", "start", "by", "value"),
    [
        (U8, "", 0, (300, I32), 44),
        (I32, "", 0, (encode(2.5, 8), DOUBLE), 2),
        (I32, "/", -7, (2, I64), -3),
        (I32, "/", -7, (2, U32), 0x7FFF_FFFC),
        (U8, "-", 3, (5, I64), 254),
        (U8, "<<", 200, (1, I64), 144),
        (I32, "<<", 1, (40, I64), None),
        (I32, "*", 3, (encode(2.5, 8), DOUBLE), 7),
        (DOUBLE, "*", encode(3.0, 8), (2, I32), encode(6.0, 8)),
        (SINGLE, "+", encode(0.5, 4), (encode(0.25, 8), DOUBLE), encode(0.75, 4)),
        (POINTER, "+", 0x1000, (3, I32), 0x100C),
    ],
)
def test_an_assignment_leaves_a_value_of_the_variables_type(
    basic: Analysis, kind: Attribute, symbol: str, start: int, by: tuple[Any, Any], value: Any
) -> None:
    """`x = start; x op= by; return x;`, or `x = by;` for no operator."""
    f = Built(kind)
    x = f.local("x", kind)
    f.statement(f.assign(x, number(f, start, kind)))
    properties = {"op": StringAttr(symbol)}
    worked = clike.AssignOp(
        operands=[x, number(f, *by)], properties=properties, result_types=[kind]
    )
    f.statement(f.add(worked))
    f.returning(f.read(x))
    assert ran(f, basic).value == value


@pytest.mark.parametrize("taken", [False, True])
def test_a_variable_declared_with_a_value_has_it_in_its_type(basic: Analysis, taken: bool) -> None:
    """`uint8_t x = 508; return x * 1000;`, where `x` may have its address taken."""
    f = Built(I32)
    x = f.local("x", U8)
    declared = x.owner
    assert isinstance(declared, clike.LocalOp)
    f.region(number(f, 508)).move_blocks(declared.init)
    if taken:
        f.statement(
            f.call("g", f.add(clike.AddrOp(operands=[x], result_types=[clike.PointerType(U8)])))
        )
    f.returning(operation(f, "*", f.read(x), number(f, 1000)))
    assert ran(f, basic).value == (None if taken else 252 * 1000)


def test_assignments_and_steps_keep_to_their_variables_type(basic: Analysis) -> None:
    """`x = 508; x += 3; return x++ * 1000 + x;` for an 8-bit `x`."""
    f = Built(I32)
    x = f.local("x", U8)
    f.statement(f.assign(x, number(f, 508)))
    plus = {"op": StringAttr("+")}
    added = clike.AssignOp(operands=[x, number(f, 3)], properties=plus, result_types=[U8])
    f.statement(f.add(added))
    post = {"op": StringAttr("+"), "post": IntAttr(1)}
    stepped = f.add(clike.StepOp(operands=[x], properties=post, result_types=[U8]))
    f.returning(operation(f, "+", operation(f, "*", stepped, number(f, 1000)), f.read(x)))
    assert ran(f, basic).value == 255 * 1000 + 0


def test_a_truth_is_handed_to_a_call_as_an_int(basic: Analysis) -> None:
    f = Built(U32)
    f.statement(f.call("g", f.binary("<", number(f, 1), number(f, 2))))
    assert ran(f, basic).events[0][2] == [(1, INT, None)]


def test_parameters_are_given_in_order_and_converted(basic: Analysis) -> None:
    f = Built(I32)
    places = []
    for text, kind in (("a", clike.IntType.of(8, True)), ("b", I32)):
        made = clike.ParamOp(
            properties={"sym_name": StringAttr(text)}, result_types=[clike.LValueType(kind)]
        )
        f.body.add_op(made)
        places.append(made.result)
    f.returning(operation(f, "+", f.read(places[0]), f.read(places[1])))
    given = {("param", 0): 300, ("param", 1): 7}
    assert ran(f, basic, lambda key, kind: given[key]).value == 44 + 7


def test_a_function_named_is_where_it_starts(basic: Analysis) -> None:
    main = basic.program.function_named("main")
    assert main is not None
    f = Built(U64)
    f.returning(name(f, "main", POINTER))
    assert ran(f, basic).value == main.entry


def test_a_global_is_where_the_program_keeps_it_whatever_its_name_says(basic: Analysis) -> None:
    f = Built(U64)
    properties = {"text": StringAttr("DAT_00001000"), "address": IntAttr(0x2000)}
    place = f.add(clike.NameOp(properties=properties, result_types=[clike.LValueType(U32)]))
    f.returning(f.add(clike.AddrOp(operands=[place], result_types=[POINTER])))
    assert ran(f, basic).value == 0x2000


def leap_out(f: Built, x: SSAValue) -> None:
    """`while (1) { while (1) { x = 2; goto L1; } x = 3; } x = 4; L1:`"""
    with f.loop(number(f, 1)):
        with f.loop(number(f, 1)):
            f.statement(f.assign(x, number(f, 2)))
            f.leap("L1")
        f.statement(f.assign(x, number(f, 3)))
    f.statement(f.assign(x, number(f, 4)))
    f.label("L1")


def leap_past(f: Built, x: SSAValue) -> None:
    """`if (1) { if (1) goto L1; x = 3; L1: x += 1; } x += 1;`, with `x` 1 at first."""
    with f.branch(number(f, 1)):
        with f.branch(number(f, 1)):
            f.leap("L1")
        f.statement(f.assign(x, number(f, 3)))
        f.label("L1")
        f.statement(f.assign(x, number(f, 1), "+"))
    f.statement(f.assign(x, number(f, 1), "+"))


def leap_to_the_next_turn(f: Built, x: SSAValue) -> None:
    """`while (x < 5) { x += 1; while (1) goto L1; x = 9; L1: }`"""
    with f.loop(operation(f, "<", f.read(x), number(f, 5))):
        f.statement(f.assign(x, number(f, 1), "+"))
        with f.loop(number(f, 1)):
            f.leap("L1")
        f.statement(f.assign(x, number(f, 9)))
        f.label("L1")


def leap_past_a_label(f: Built, x: SSAValue) -> None:
    """`goto L2; L1: x = 3; L2:`"""
    f.leap("L2")
    f.label("L1")
    f.statement(f.assign(x, number(f, 3)))
    f.label("L2")


def leap_into(f: Built, x: SSAValue) -> None:
    f.leap("L1")
    with f.branch(f.read(x)):
        f.label("L1")


@pytest.mark.parametrize(
    ("build", "value"),
    [
        (leap_out, 2),
        (leap_past, 3),
        (leap_to_the_next_turn, 5),
        (leap_past_a_label, 1),
        (leap_into, None),
    ],
)
def test_a_jump_goes_on_from_its_label(
    basic: Analysis, build: Callable[[Built, SSAValue], None], value: int | None
) -> None:
    f = Built(U32)
    x = f.local("x")
    f.statement(f.assign(x, number(f, 1)))
    build(f, x)
    f.returning(f.read(x))
    found = ran(f, basic)
    assert (found.finished, found.value) == (value is not None, value)


def test_a_run_spends_a_step_on_each_statement_and_operation(basic: Analysis) -> None:
    """Five steps come before the last statement: two statements, two operations and the
    `return` itself."""
    f = Built(U32)
    x = f.local("x")
    f.statement(f.assign(x, number(f, 5, U32)))
    f.returning(number(f, 1, U32))
    machine = Machine(f.function, basic.program, basic.pointer_size, {})
    runs = [
        machine.run(lambda key, kind: None, Memory(basic.program, False, 1), budget)
        for budget in (4, 5)
    ]
    assert [found.finished for found in runs] == [False, True]


def test_a_store_outside_the_run_is_an_event_and_a_call_makes_it_up_again(
    basic: Analysis,
) -> None:
    f = Built(U32)
    f.statement(f.assign(name(f, "DAT_00002000", clike.LValueType(U32)), number(f, 7, U32)))
    f.statement(f.call("g"))
    f.returning(f.read(name(f, "DAT_00002000", clike.LValueType(U32))))
    found = ran(f, basic)
    assert found.events[0] == ("store", 0x2000, 4, 7) and found.value not in (7, None)
    f = Built(U32)
    place = f.add(clike.DerefOp(operands=[unknown(f)], result_types=[clike.LValueType(U32)]))
    f.statement(f.assign(place, number(f, 1, U32)))
    assert ran(f, basic).why == "a store to an unknown address"


def test_a_watched_operation_is_seen_with_the_variables_and_memory_it_met(
    basic: Analysis,
) -> None:
    f = Built(U32)
    x = f.local("x")
    f.statement(f.assign(x, number(f, 5, U32)))
    loaded = f.read(name(f, "DAT_00002000", clike.LValueType(U32)))
    total = operation(f, "+", f.read(x), loaded)
    f.returning(total)
    machine = Machine(f.function, basic.program, basic.pointer_size, {})
    memory = Memory(basic.program, False, 1)
    found = machine.run(lambda key, kind: None, memory, watched=frozenset([total.owner]))
    value, variables, seen = found.seen[total.owner]
    assert value == found.value and variables == {x: 5}
    assert seen.load(0x2000, 4) == value - 5 and found.reads == [(loaded.owner, 0x2000, 4)]


def summed() -> tuple[Built, SSAValue, SSAValue]:
    """`x = DAT_00003000; return DAT_00002000 + x;`, with `x` and the sum."""
    f = Built(U32)
    x = f.local("x")
    f.statement(f.assign(x, f.read(name(f, "DAT_00003000", clike.LValueType(U32)))))
    total = operation(f, "+", f.read(name(f, "DAT_00002000", clike.LValueType(U32))), f.read(x))
    f.returning(total)
    return f, x, total


def test_an_expression_is_worked_out_again_with_what_a_run_noted(basic: Analysis) -> None:
    """The sum with an `x` and a memory of another run, and the four bytes it reads; no
    number where `x` is not known, where the expression holds an operation a run does not
    follow, or where it calls something."""
    f, x, total = summed()
    machine = Machine(f.function, basic.program, basic.pointer_size, {})
    machine.run(lambda key, kind: 7, Memory(basic.program, False, 1))
    ops = list(total.owner.parent_block().ops)[:-1]
    memory, read = Memory(basic.program, False, 1), set(range(0x2000, 0x2004))
    memory.store(0x2000, 4, 1000)
    assert machine.again(ops, {x: 5}, memory) == (1005, read)
    assert machine.again(ops, {x: None}, memory) == (None, read)
    for kind in (clike.IntrinsicOp, clike.CallOp):
        made = kind(operands=[[total]], properties={"callee": StringAttr("g")}, result_types=[U32])
        assert machine.again([*ops, made], {x: 5}, memory) == (None, read), kind.name


def loaded(f: Built, address: int) -> SSAValue:
    pointer = number(f, address, POINTER)
    return f.read(f.add(clike.DerefOp(operands=[pointer], result_types=[clike.LValueType(U32)])))


ONE, TWO = 0x2000, 0x3000
# What is worked out from a test and two reads of memory, and which of them C does where the
# test is 1, 0, or not known, when both sides count.
LAZY: list[tuple[Callable[[Built, SSAValue], SSAValue], list[list[int]]]] = [
    (lambda f, t: f.select(t, loaded(f, ONE), loaded(f, TWO)), [[ONE], [TWO], [ONE, TWO]]),
    (
        lambda f, t: f.select(t, number(f, 3), f.binary("+", loaded(f, ONE), loaded(f, TWO))),
        [[], [ONE, TWO], [ONE, TWO]],
    ),
    (lambda f, t: f.binary("&&", t, loaded(f, ONE)), [[ONE], [], [ONE]]),
    (lambda f, t: f.binary("||", t, loaded(f, ONE)), [[], [ONE], [ONE]]),
    # The right side is worked out where it settles the left as well.
    (
        lambda f, t: f.binary("||", f.binary("&&", t, loaded(f, ONE)), loaded(f, TWO)),
        [[ONE], [TWO], [ONE, TWO]],
    ),
]


@pytest.mark.parametrize("build, wanted", LAZY)
def test_what_c_leaves_out_is_not_worked_out(
    basic: Analysis, build: Callable[[Built, SSAValue], SSAValue], wanted: list[list[int]]
) -> None:
    f = Built(U32)
    x = param(f, "x")
    f.returning(build(f, f.read(x)))
    machine = Machine(f.function, basic.program, basic.pointer_size, {})
    memory = Memory(basic.program, False, 1)
    ops = list(f.body.last_op.value.block.ops)[:-1]
    for value, addresses in zip((1, 0, None), wanted, strict=True):
        found = machine.run(lambda key, kind, value=value: value, memory, watched=frozenset(ops))
        assert [at for _, at, _ in found.reads] == addresses, value
        # Nothing that a side left out is made of is worked out either.
        numbers = [op.value.data for op in found.seen if isinstance(op, clike.ConstOp)]
        assert set(numbers) & {ONE, TWO} == set(addresses), value
        read = {at + byte for at in addresses for byte in range(4)}
        assert machine.again(ops, {x: value}, memory)[1] == read, value


def test_a_watched_statement_or_block_is_marked_where_it_is_first_come_to(
    basic: Analysis,
) -> None:
    """`x = 0; while (x < 3) x = x + 1; return x;`, the step and the end of the loop's
    body watched: each is marked with the variables it met the first time."""
    f = Built(U32)
    x = f.local("x")
    f.statement(f.assign(x, number(f, 0, U32)))
    with f.loop(operation(f, "<", f.read(x), number(f, 3, U32))):
        f.statement(f.assign(x, operation(f, "+", f.read(x), number(f, 1, U32))))
    f.returning(f.read(x))
    body = next(op for op in f.body.ops if isinstance(op, clike.WhileOp)).body.block
    step = body.first_op
    assert step is not None
    machine = Machine(f.function, basic.program, basic.pointer_size, {})
    memory = Memory(basic.program, False, 1)
    found = machine.run(lambda key, kind: None, memory, watched=frozenset([step, body]))
    assert found.value == 3
    assert (found.marks[step].variables, found.marks[body].variables) == ({x: 0}, {x: 1})


def test_a_run_notes_which_ways_each_comparison_came_out(basic: Analysis) -> None:
    """`x = 0; while (x < 2) x = x + 1; z = x == 2;`: the loop's test came out both ways, and
    the other comparison is noted though nothing asks for its truth."""
    f = Built(U32)
    x = f.local("x")
    f.statement(f.assign(x, number(f, 0, U32)))
    below = operation(f, "<", f.read(x), number(f, 2, U32))
    with f.loop(below):
        f.statement(f.assign(x, operation(f, "+", f.read(x), number(f, 1, U32))))
    same = operation(f, "==", f.read(x), number(f, 2, U32))
    f.statement(f.assign(f.local("z", same.type), same))
    f.returning(f.read(x))
    assert ran(f, basic).ways == {below: {True, False}, same: {True}}


def test_a_run_notes_which_way_each_value_asked_for_its_truth_came_out(basic: Analysis) -> None:
    """`x = 2; if (3) return !x ? x : x && y || x;` with nothing known of `y`: each is noted
    where it is known, and one that only counts is not."""
    f = Built(U32)
    x, y = f.local("x"), f.local("y")
    f.statement(f.assign(x, number(f, 2, U32)))
    first, second, last = (f.read(x) for _ in range(3))
    denied, three = negated(f, first), number(f, 3, U32)
    either = operation(f, "||", operation(f, "&&", second, f.read(y)), last)
    with f.branch(three):
        f.returning(f.select(denied, f.read(x), either))
    true = {value: {True} for value in (three, first, second, last)}
    assert ran(f, basic).ways == true | {denied: {False}}


def element(f: Built, array: SSAValue, index: int) -> SSAValue:
    """`array[index]`, as a place."""
    operands = [f.read(array), number(f, index)]
    return f.add(clike.SubscriptOp(operands=operands, result_types=[clike.LValueType(U32)]))


def stored_then_called(pure: bool) -> Built:
    """`frame[0] = 7; g(&frame[2]); return frame[0];` for an array kept in memory."""
    f = Built(U32)
    frame = f.local("frame", clike.ArrayType(U32, IntAttr(4)))
    f.statement(f.assign(element(f, frame, 0), number(f, 7, U32)))
    properties: dict[str, Attribute] = {"callee": StringAttr("g")}
    if pure:
        properties["pure"] = IntAttr(1)
    arguments = [f.add(clike.AddrOp(operands=[element(f, frame, 2)], result_types=[POINTER]))]
    f.statement(
        f.add(clike.CallOp(operands=[arguments], properties=properties, result_types=[U32]))
    )
    f.returning(f.read(element(f, frame, 0)))
    return f


def test_a_call_that_changes_memory_forgets_what_it_is_handed(basic: Analysis) -> None:
    kept = ran(stored_then_called(pure=True), basic, lambda key, kind: 5)
    lost = ran(stored_then_called(pure=False), basic, lambda key, kind: 5)
    assert (kept.value, lost.value) == (7, None)
    assert lost.finished and lost.events[0][:2] == ("call", "g")
    assert lost.events[0][2][0][0] >= OWN_START and lost.events[0][3] == 5


def handed(read: str) -> Built:
    """`frame[3] = 7; other[0] = 9; g(&frame[2]); return frame[3];`, or `other[0]`, for
    two arrays kept in memory."""
    f = Built(U32)
    frame, other = (f.local(name, clike.ArrayType(U32, IntAttr(4))) for name in ("frame", "other"))
    f.statement(f.assign(element(f, frame, 3), number(f, 7, U32)))
    f.statement(f.assign(element(f, other, 0), number(f, 9, U32)))
    pointer = f.add(clike.AddrOp(operands=[element(f, frame, 2)], result_types=[POINTER]))
    f.statement(f.call("g", pointer))
    f.returning(f.read(element(f, frame, 3) if read == "frame" else element(f, other, 0)))
    return f


def test_a_call_forgets_all_it_is_handed_a_pointer_into_and_nothing_more(basic: Analysis) -> None:
    found = [ran(handed(read), basic, lambda key, kind: 5).value for read in ("frame", "other")]
    assert found == [None, 9], "all of `frame` may have changed, and none of `other`"


def test_a_call_is_asked_for_with_the_values_it_is_handed(basic: Analysis) -> None:
    asked: list[tuple[Any, ...]] = []
    ran(stored_then_called(pure=True), basic, lambda key, kind: asked.append(key))
    assert asked[0][:3] == ("call", "g", 0) and asked[0][3][0] >= OWN_START


def test_memory_is_the_runs_the_files_or_made_up(basic: Analysis) -> None:
    program = basic.program
    memory = Memory(program, False, 3)
    assert memory.load(OWN_START, 4) is None and OWN_START not in memory
    memory.store(OWN_START, 4, 0x0102_0304)
    assert memory.load(OWN_START + 1, 2) == 0x0203
    memory.store(OWN_START + 8, 4, 1)
    memory.store(OWN_START + 8, 2, None)
    assert memory.load(OWN_START + 8, 4) is None
    fixed = next(s for s in program.segments() if not s.writable and s.file_size >= 8)
    assert memory.load(fixed.start, 8) == int.from_bytes(program.read(fixed.start, 8), "little")
    assert fixed.start not in memory
    elsewhere = 0x10_0000_0000
    before = memory.load(elsewhere, 8)
    assert elsewhere in memory and before == Memory(program, False, 3).load(elsewhere, 8)
    memory.forget()
    assert memory.load(elsewhere, 8) != before and memory.load(OWN_START, 4) == 0x0102_0304
    assert memory.copied().load(elsewhere, 8) == memory.load(elsewhere, 8)


def called_through(f: Built, target: SSAValue) -> None:
    """`(*(code *)target)(1);`"""
    arguments = [target, number(f, 1)]
    f.statement(f.add(clike.CallOp(operands=[arguments], result_types=[U32])))


def test_a_call_through_a_pointer_is_of_the_function_there_or_of_the_address(
    basic: Analysis,
) -> None:
    found = []
    for target in (basic.program.function_named("gcd"), None):
        f = Built(U32)
        called_through(f, number(f, target.entry if target else 0x1234, POINTER))
        f.returning(number(f, 0))
        found.append(ran(f, basic, lambda key, kind: 5).events[0])
    assert [event[:2] for event in found] == [("call", "gcd"), ("call", 0x1234)]
    assert [value for value, _, _ in found[0][2]] == [1], "the pointer is not handed to it"
    f = Built(U32)
    called_through(f, unknown(f))
    assert ran(f, basic).why == "a call through a pointer nothing gave"


def test_a_call_is_of_a_function_by_the_name_its_c_is_written_under(
    basic: Analysis, tmp_path: Path
) -> None:
    program = basic.program
    gcd = program.function_named("gcd")
    assert gcd is not None and callee_named(program, gcd.entry) == "gcd"
    assert callee_named(program, gcd.entry + 1) == gcd.entry + 1, "no function starts there"
    with analysed(tmp_path, CORPUS / "lang-elf-x86_64" / "shapes.cpp.O1") as shapes:
        stub = next(f for f in shapes.program.functions() if f.thunk not in (None, f.name))
        assert callee_named(shapes.program, stub.entry) == stub.name, "a mangled import's stub"
    with analysed(tmp_path, CORPUS / "tramp-elf-x86_64" / "stubs.O1") as stubs:
        named = {f.name: callee_named(stubs.program, f.entry) for f in stubs.program.functions()}
        assert named["mov_stub"] == "triple", "a stub that passes control on, by where it goes"
        assert named["slot_triple"] == "slot_triple", "a jump with a symbol of its own is itself"


def test_a_call_says_whether_the_run_took_it_to_change_memory(basic: Analysis) -> None:
    found = []
    for callee, pure in (("g", False), ("g", True), ("strlen", False)):
        f = Built(U32)
        properties: dict[str, Attribute] = {"callee": StringAttr(callee)}
        if pure:
            properties["pure"] = IntAttr(1)
        f.statement(f.add(clike.CallOp(operands=[[]], properties=properties, result_types=[U32])))
        f.returning(number(f, 0))
        found.append(ran(f, basic).events[0][4])
    assert found == [True, False, False], "a pure call and one of the C library's searches"


def gcd(a: int, b: int) -> int:
    while b:
        a, b = b, a % b
    return a


def collatz(n: int) -> int:
    steps = 0
    while n != 1:
        n = n // 2 if n % 2 == 0 else 3 * n + 1
        steps += 1
    return steps


def printed(n: int) -> list[int]:
    """What `basic.c`'s `main` prints for `n`, but `fib`'s value, which a call gives."""
    table = {0: 10, 1: 21, 2: 32, 3: 43, 4: 54, 5: 65, 7: 87}
    fold = n % 8 if n >= 0 else -(-n % 8)
    return [gcd(n * 12 % 2**32, 18), table.get(fold, -1) % 2**32, n * (n + 1) // 2 if n > 0 else 0,
            collatz((n + 1) % 2**64)]  # fmt: skip


def raised(analysis: Analysis, name: str, last: str, emitter: str = "c-high") -> clike.FuncOp:
    """The function `name` of a program, raised to C as far as the pass `last` of the
    output `emitter`."""
    pipeline = PassPipeline(emitter=emitter)
    steps = pipeline.steps()
    function = analysis.program.function_named(name)
    assert function is not None
    context = FunctionContext(analysis, function.entry, pipeline.given())
    module = pipeline.begin(context)
    for step in steps[: steps.index(last) + 1]:
        registry.get("passes", step).apply(module, context)
    return next(op for op in module.ops if isinstance(op, clike.FuncOp))


def main_given(argc: int, n: int) -> Callable[[tuple[Any, ...], Any], int]:
    """Answers for `main`: `argc`, a made-up `argv`, `n` from `strtol`, and for every
    other call 1000 and the number of calls before it."""

    def answer(key: tuple[Any, ...], kind: Any) -> int:
        if key[0] != "call":
            return argc if key == ("param", 0) else 0x5000_0000
        return n if key[1] == "strtol" else 1000 + key[2]

    return answer


def test_a_corpus_main_prints_what_its_source_works_out(basic: Analysis) -> None:
    function = raised(basic, "main", "copies")
    machine = Machine(function, basic.program, basic.pointer_size, {})
    for argc, n in [(1, 10), (2, 0), (2, 1), (2, 5), (2, 7), (2, 12), (2, 100), (2, -1)]:
        found = machine.run(main_given(argc, n), Memory(basic.program, False, 7))
        if n == -1:
            # `collatz(0)` never ends.
            assert found.why == "its step budget is spent"
            continue
        calls = [event for event in found.events if event[0] == "call"]
        values = [value for value, _, _ in calls[-1][2][2:]]
        fib = 1000 + (argc > 1)
        assert found.finished and values == [*printed(n)[:1], fib, *printed(n)[1:]], (argc, n)
