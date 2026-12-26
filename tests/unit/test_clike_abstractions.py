"""The `cs` dialect's abstractions: found by the pass `abstractions` where C did their work, run by
the interpreter of `clike` with the same answers as that C, and named as each language and
version names them."""

from __future__ import annotations

import contextlib
import itertools
import json
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from functools import partial, reduce
from operator import eq
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tests.support import CORPUS, analysed
from tests.unit.test_clike_passes import U32, Built
from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.analysis.session import Analysis
from ouroboros.codegen.c_high import Writer
from ouroboros.core.languages import Target
from ouroboros.core.registry import registry
from ouroboros.dialects import clike, cs
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.machine.constant_tables import address_of, table_name
from ouroboros.passes.machine.evaluate import Machine, Memory
from ouroboros.passes.machine.function_tables import entries_named
from ouroboros.passes.pipeline import PassPipeline, callee_first

I64 = clike.IntType.of(64, signed=True)
I32 = clike.IntType.of(32, signed=True)
I16 = clike.IntType.of(16, signed=True)
U16 = clike.IntType.of(16)
U64 = clike.IntType.of(64)
U8 = clike.IntType.of(8)
POINTER = clike.PointerType(U32)
Answer = Callable[[tuple[Any, ...], Any], int | None]

# The passes that write abstractions, in the order they are run.
WRITING = ("tables", "abstractions", "c_fills")


@pytest.fixture(scope="module")
def basic(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Analysis]:
    with analysed(tmp_path_factory.mktemp("cs"), CORPUS / "elf-x86_64" / "basic.O2") as found:
        yield found


def param(f: Built, name: str, kind: Attribute) -> SSAValue:
    properties = {"sym_name": StringAttr(name)}
    made = clike.ParamOp(properties=properties, result_types=[clike.LValueType(kind)])
    f.body.add_op(made)
    return made.result


def number(f: Built, value: int, kind: Attribute) -> SSAValue:
    return f.add(clike.ConstOp(properties={"value": IntAttr(value)}, result_types=[kind]))


def operation(f: Built, symbol: str, a: SSAValue, b: SSAValue) -> SSAValue:
    kind = clike.BOOL if symbol in ("<", "<=", ">", ">=", "==") else a.type
    properties = {"op": StringAttr(symbol)}
    return f.add(clike.BinaryOp(operands=[a, b], properties=properties, result_types=[kind]))


def negative(f: Built, a: SSAValue) -> SSAValue:
    properties = {"op": StringAttr("-")}
    return f.add(clike.UnaryOp(operands=[a], properties=properties, result_types=[a.type]))


def cast(f: Built, value: SSAValue, kind: Attribute, implicit: bool = False) -> SSAValue:
    properties = {"implicit": IntAttr(1)} if implicit else {}
    return f.add(clike.CastOp(operands=[value], properties=properties, result_types=[kind]))


def choice(f: Built, test: SSAValue, arms: tuple[SSAValue, SSAValue], kind: Attribute) -> SSAValue:
    return f.add(clike.SelectOp(operands=[test, *arms], result_types=[kind]))


def given(values: tuple[int, ...]) -> Answer:
    """The parameters `values`, and 0 for whatever else a run asks."""
    return lambda key, kind: values[key[1]] if key[0] == "param" else 0


def unknown(event: tuple[Any, ...]) -> bool:
    """Whether a run's store or call holds a value C gives no meaning to."""
    values = [value for value, _, _ in event[2]] if event[0] == "call" else event[1:]
    return None in values


def agrees(
    before: clike.FuncOp, after: clike.FuncOp, analysis: Analysis, answers: Iterable[Answer]
) -> int:
    """How many of the runs `answers` give inputs for end with an answer before the
    change, the same answer and the same stores after it. Where C gives the function
    before no meaning, it may have any after."""
    machines = [Machine(f, analysis.program, analysis.pointer_size, {}) for f in (before, after)]
    told = 0
    for answer in answers:
        old, new = (m.run(answer, Memory(analysis.program, False, 3)) for m in machines)
        if not old.finished or old.value is None or any(map(unknown, old.events)):
            continue
        assert (new.value, new.events) == (old.value, old.events)
        told += 1
    return told


def changed(f: Built) -> tuple[clike.FuncOp, str]:
    """The function as it was, and the C of it after the passes `WRITING`."""
    before = f.function.clone()
    return before, f.printed(*WRITING)


# Choices by order

CHOICES = [
    ("<", True, "min"), ("<", False, "max"), ("<=", True, "min"), ("<=", False, "max"),
    (">", True, "max"), (">", False, "min"), (">=", True, "max"), (">=", False, "min"),
]  # fmt: skip
EDGES = [-(2**31), -7, -1, 0, 1, 7, 2**31 - 1]
PAIRS = list(itertools.product(EDGES, EDGES))


@pytest.mark.parametrize(("symbol", "left", "name"), CHOICES)
def test_a_choice_by_order_is_a_min_or_a_max(
    symbol: str, left: bool, name: str, basic: Analysis
) -> None:
    f = Built(I32)
    a, b = param(f, "a", I32), param(f, "b", I32)
    test = operation(f, symbol, f.read(a), f.read(b))
    arms = (f.read(a), f.read(b)) if left else (f.read(b), f.read(a))
    f.returning(choice(f, test, arms, I32))
    before, text = changed(f)
    assert f"return {name}(a, b);" in text
    assert agrees(before, f.function, basic, map(given, PAIRS)) == len(PAIRS)


def test_what_the_program_has_by_a_name_leaves_it_the_capitals() -> None:
    f = Built(I32)
    a, b = param(f, "a", I32), param(f, "b", I32)
    test = operation(f, "<", f.read(a), f.read(b))
    f.returning(choice(f, test, (f.read(a), f.read(b)), I32))
    changed(f)
    for name, cplusplus, shown in (
        ("min", False, "MIN(a, b)"), ("max", False, "min(a, b)"), ("min", True, "std::min(a, b)"),
    ):  # fmt: skip
        writer = Writer(f.function, cplusplus, taken=partial(eq, name))
        assert f"return {shown};" in writer.text({})
    g = Built(U32)
    exchanged(g, "")
    changed(g)
    for cplusplus, shown in ((False, "SWAP(*p, *q);"), (True, "std::swap(*p, *q);")):
        writer = Writer(g.function, cplusplus, taken=lambda name: True)
        assert shown in writer.text({})
    assert writer.abstraction("strlen") == "strlen", "the library's, which no listing defines"


@pytest.mark.parametrize("kind", ["function", "object"])
def test_a_program_with_a_gcd_of_its_own_has_the_abstraction_in_capitals(
    kind: str, tmp_path: Path
) -> None:
    """The stripped `main` has a greatest divisor written out in it."""
    with analysed(tmp_path, CORPUS / "elf-x86_64/basic.stripped") as analysis:
        program = analysis.program
        main, other = program.function_named("main"), program.function_named("FUN_001012e0")
        assert main is not None and other is not None
        if kind == "function":
            program.rename_function(other.entry, "gcd")
        else:
            program.add_symbol(other.entry, "gcd", kind)
        text = PassPipeline(emitter="c-abstract").compute(analysis, main.entry).text
    assert "GCD(local_" in text


def test_casts_both_arms_have_stay_outside_and_a_place_converts(basic: Analysis) -> None:
    f = Built(U64)
    a, b, x = param(f, "a", I32), param(f, "b", I32), f.local("x")
    smaller = operation(f, "<", f.read(a), f.read(b))
    f.statement(f.assign(x, choice(f, smaller, (f.read(a), f.read(b)), U32)))
    test = operation(f, "<=", f.read(a), f.read(b))
    arms = tuple(cast(f, cast(f, f.read(side), U32), U64) for side in (b, a))
    f.returning(choice(f, test, (arms[0], arms[1]), U64))
    before, text = changed(f)
    assert "x = min(a, b);" in text
    assert "return (uint64_t)(uint32_t)max(a, b);" in text
    assert agrees(before, f.function, basic, map(given, PAIRS)) == len(PAIRS)


@pytest.mark.parametrize(
    ("symbol", "tested", "constant", "kind", "text"),
    [
        (">", 12, 12, U8, "return (uint8_t)min(a, 12);"),
        ("<", 3, 3, U8, "return (uint8_t)max(a, 3);"),
        ("<", -1, 255, U8, "return (uint8_t)max(a, -1);"),
        ("<", -1, 0xFFFFFFFF, U32, "return (uint32_t)max(a, -1);"),
        (">", 12, 13, U8, "a > 12 ? 13 : (uint8_t)a"),
        # Cast to a wider type, the -1 of the test would be another number.
        ("<", 0xFFFFFFFF, 0xFFFFFFFF, U64, "? 0xffffffff : (uint64_t)a"),
    ],
)
@pytest.mark.parametrize("first", [True, False])
def test_a_number_beside_an_arm_that_is_cast_is_the_one_its_test_has(
    symbol: str,
    tested: int,
    constant: int,
    kind: Attribute,
    text: str,
    first: bool,
    basic: Analysis,
) -> None:
    """`a > 12 ? 12 : (uint8_t)a`, and with the arms the other way round."""
    f = Built(kind)
    a = param(f, "a", I32)
    other = {"<": ">=", ">": "<="}[symbol]
    test = operation(f, symbol if first else other, f.read(a), number(f, tested, I32))
    arms = number(f, constant, kind), cast(f, f.read(a), kind)
    f.returning(choice(f, test, arms if first else (arms[1], arms[0]), kind))
    before, shown = changed(f)
    if first or "?" not in text:
        assert text in shown
    assert ("?" in shown.partition("return")[2]) == ("?" in text)
    pairs = [(edge, 0) for edge in (*EDGES, 12, 13, 255, 256)]
    assert agrees(before, f.function, basic, map(given, pairs)) == len(pairs)


def test_casts_c_makes_anyway_on_both_arms_stay_unwritten() -> None:
    f = Built(U64)
    a, b = param(f, "a", I32), param(f, "b", I32)
    test = operation(f, "<", f.read(a), f.read(b))
    arms = (cast(f, f.read(a), U64, implicit=True), cast(f, f.read(b), U64, implicit=True))
    f.returning(choice(f, test, arms, U64))
    assert "return min(a, b);" in changed(f)[1]


def test_a_choice_whose_arms_are_cast_to_two_types_is_left() -> None:
    """`x = a < b ? (uint32_t)a : (int32_t)b;`, whose arms widen to 64 bits two ways."""
    f = Built(I64)
    a, b, x = param(f, "a", I16), param(f, "b", I16), f.local("x", I64)
    test = operation(f, "<", f.read(a), f.read(b))
    arms = (cast(f, f.read(a), U32), cast(f, f.read(b), I32))
    f.statement(f.assign(x, choice(f, test, arms, I64)))
    f.returning(f.read(x))
    assert "min(" not in changed(f)[1]


def test_a_choice_not_of_its_arms_type_is_left_where_no_place_converts_it() -> None:
    f = Built(U32)
    a, b = param(f, "a", I32), param(f, "b", I32)
    test = operation(f, "<", f.read(a), f.read(b))
    chosen = choice(f, test, (f.read(a), f.read(b)), U32)
    f.returning(operation(f, "+", chosen, number(f, 1, U32)))
    assert "a < b ? a : b" in changed(f)[1]


# What `v` is in `m = (int32_t)v < m ? v : m;`, and values of it on either side of `m`.
WIDER = [(v + high, m) for v, m in PAIRS for high in (0, 1 << 32)]


@pytest.mark.parametrize(("symbol", "left", "name"), CHOICES)
def test_a_value_the_place_it_is_set_to_casts_may_lack_the_cast_its_test_has(
    symbol: str, left: bool, name: str, basic: Analysis
) -> None:
    """`m = (int32_t)v < m ? v : m;` for a `v` of 64 bits, and with `m` first."""
    for first in (True, False):
        f = Built(I32)
        v, m = param(f, "v", U64), param(f, "m", I32)
        sides = (cast(f, f.read(v), I32), f.read(m))
        test = operation(f, symbol, *(sides if first else sides[::-1]))
        arms = (f.read(v), f.read(m)) if left == first else (f.read(m), f.read(v))
        f.statement(f.assign(m, choice(f, test, arms, U64)))
        f.returning(f.read(m))
        before, text = changed(f)
        shown = "(int32_t)v, m" if first else "m, (int32_t)v"
        assert f"m = {name}({shown});" in text
        assert agrees(before, f.function, basic, map(given, WIDER)) == len(WIDER)


@pytest.mark.parametrize("case", ["another place", "returned", "another cast", "another value"])
def test_a_value_no_place_casts_as_its_test_did_keeps_its_choice(case: str) -> None:
    f = Built(I32)
    v, m = param(f, "v", U64), param(f, "m", I32)
    n = f.local("n", U64)
    cut = cast(f, f.read(v), I16 if case == "another cast" else I32)
    test = operation(f, "<", cut, f.read(m))
    other = f.read(n) if case == "another value" else f.read(v)
    value = choice(f, test, (other, f.read(m)), U64)
    if case == "returned":
        f.returning(value)
    else:
        f.statement(f.assign(n if case == "another place" else m, value))
        f.returning(f.read(m))
    assert "min(" not in changed(f)[1]


def test_arms_cast_already_are_not_cast_as_their_test_was_first() -> None:
    """`m = (int32_t)v < (int32_t)w ? (bool)v : (bool)w;`: a `v` of `1 << 32` is true, and
    its low half is not."""
    f = Built(I32)
    v, w, m = param(f, "v", U64), param(f, "w", U64), f.local("m", I32)
    test = operation(f, "<", *(cast(f, f.read(side), I32) for side in (v, w)))
    arms = (cast(f, f.read(v), clike.BOOL), cast(f, f.read(w), clike.BOOL))
    f.statement(f.assign(m, choice(f, test, arms, clike.BOOL)))
    f.returning(f.read(m))
    assert "min(" not in changed(f)[1]


@pytest.mark.parametrize("case", ["one twice", "another", "truths", "mixed", "equal"])
def test_a_choice_of_other_values_than_its_test_compares_is_left(case: str) -> None:
    kinds = {"truths": (clike.BOOL, clike.BOOL), "mixed": (I32, U32)}.get(case, (I32, I32))
    f = Built(kinds[0])
    a, b, other = param(f, "a", kinds[0]), param(f, "b", kinds[1]), param(f, "c", kinds[0])
    test = operation(f, "==" if case == "equal" else "<", f.read(a), f.read(b))
    arms = {"one twice": (a, a), "another": (a, other)}.get(case, (a, b))
    f.returning(choice(f, test, (f.read(arms[0]), f.read(arms[1])), kinds[0]))
    text = changed(f)[1]
    assert "min(" not in text and "max(" not in text


# Absolute values


@pytest.mark.parametrize(("symbol", "minus_first"), [("<", 1), ("<=", 1), (">", 0), (">=", 0)])
def test_a_choice_by_sign_between_a_number_and_its_negation_is_its_abs(
    symbol: str, minus_first: int, basic: Analysis
) -> None:
    f = Built(I32)
    a = param(f, "a", I32)
    test = operation(f, symbol, f.read(a), number(f, 0, I32))
    arms = (negative(f, f.read(a)), f.read(a))
    f.returning(choice(f, test, arms if minus_first else (arms[1], arms[0]), I32))
    before, text = changed(f)
    assert "return abs(a);" in text
    inputs = [(value,) for value in EDGES]
    assert agrees(before, f.function, basic, map(given, inputs)) == len(EDGES)


@pytest.mark.parametrize(
    "case",
    ["unsigned", "short", "against one", "not", "wide", "other negated", "other"],
)
def test_a_choice_that_is_not_an_abs_is_left(case: str) -> None:
    """`a < 0 ? -a : a`, but for what `case` changes: `~a`, `-a` worked out in 64 bits,
    `-b` or `b`, and others."""
    kind = {"unsigned": U32, "short": I16}.get(case, I32)
    wide = I64 if case == "wide" else kind
    f = Built(wide)
    a, b = param(f, "a", kind), param(f, "b", kind)
    test = operation(f, "<", f.read(a), number(f, int(case == "against one"), kind))
    negated = f.read(b if case == "other negated" else a)
    properties = {"op": StringAttr("~" if case == "not" else "-")}
    minus = f.add(clike.UnaryOp(operands=[negated], properties=properties, result_types=[wide]))
    arms = (minus, f.read(b if case == "other" else a))
    f.returning(choice(f, test, arms, wide))
    assert "abs(" not in changed(f)[1]


@pytest.mark.parametrize("symbol", ["<", "<=", ">", ">="])
@pytest.mark.parametrize("least", [False, True])
def test_a_choice_by_the_sign_of_a_negation_that_is_kept_is_an_abs(
    symbol: str, least: bool, basic: Analysis
) -> None:
    """`t = -a; return t < 0 ? a : t;`, or `t : a`, which is `-abs(a)`."""
    f = Built(I32)
    a, t = param(f, "a", I32), f.local("t", I32)
    f.statement(f.assign(t, negative(f, f.read(a))))
    test = operation(f, symbol, f.read(t), number(f, 0, I32))
    arms = (f.read(t), f.read(a))
    f.returning(choice(f, test, arms if least is (symbol[0] == "<") else arms[::-1], I32))
    before, text = changed(f)
    assert text.endswith(f"\n    return {'-' * least}abs(a);\n}}\n")
    assert "t = " not in text
    inputs = [(value,) for value in EDGES]
    assert agrees(before, f.function, basic, map(given, inputs)) == len(EDGES)


def test_a_negation_that_a_loop_or_the_statement_itself_outdates_stays() -> None:
    f = Built(I32)
    a, t = param(f, "a", I32), f.local("t", I32)

    def picked() -> SSAValue:
        test = operation(f, "<", f.read(t), number(f, 0, I32))
        return choice(f, test, (f.read(a), f.read(t)), I32)

    f.statement(f.assign(t, negative(f, f.read(a))))
    with f.loop(operation(f, "<", picked(), number(f, 9, I32))):
        f.statement(f.assign(a, number(f, 1, I32), "+"))
    f.statement(f.assign(t, negative(f, f.read(a))))
    f.statement(f.call("g", f.assign(a, number(f, 3, I32)), picked()))
    assert "abs(" not in changed(f)[1]


@pytest.mark.parametrize("case", ["read later", "set earlier", "another"])
def test_a_negation_that_is_kept_for_more_stays(case: str) -> None:
    f = Built(I32)
    a, t = param(f, "a", I32), f.local("t", I32)
    f.statement(f.assign(t, negative(f, f.read(a))))
    if case == "set earlier":
        f.statement(f.assign(a, number(f, 3, I32)))
    chosen_by = f.local("u", I32) if case == "another" else t
    test = operation(f, "<", f.read(chosen_by), number(f, 0, I32))
    f.statement(f.assign(a, choice(f, test, (f.read(a), f.read(t)), I32)))
    f.returning(f.read(t if case == "read later" else a))
    text = changed(f)[1]
    assert "t = -a;" in text and ("a = abs(a);" in text) is (case == "read later")


# Kept the larger or the smaller


def kept(f: Built, symbol: str = ">", left: bool = True, case: str = "") -> None:
    """`if (v symbol m) m = v; return m;`, `v` on the left where `left` says. A `case`
    changes one thing: `cast` makes `v` unsigned and compares it cast to `m`'s type, and
    `narrower` compares it cast to 16 bits; `else` adds `else m = 0;`, `two statements`
    adds `w = 0;` to the arm, `added` sets `m += v`, `in memory` keeps `*p` in place of
    `m`, `another value` sets `m = w`, and `cast another` does as well as what `cast`
    does; `another test` compares `v` with `w`, `equal` tests with `==` and `truth` tests
    `w` alone."""
    v = param(f, "v", U32 if case in ("cast", "cast another") else I32)
    m, w = param(f, "m", I32), param(f, "w", I32)
    p = param(f, "p", clike.PointerType(I32))

    def kept_in() -> SSAValue:
        """`m`, or `*p` for the case `in memory`."""
        if case != "in memory":
            return m
        return f.add(clike.DerefOp(operands=[f.read(p)], result_types=[clike.LValueType(I32)]))

    if case == "truth":
        test = f.read(w)
    else:
        test = condition(
            f, v, f.read(w if case == "another test" else kept_in()), symbol, left, case
        )
    with f.branch(test):
        value = f.read(w if case in ("another value", "cast another") else v)
        f.statement(f.add(compound(kept_in(), "+" if case == "added" else "", value)))
        if case == "two statements":
            f.statement(f.add(compound(w, "", number(f, 0, I32))))
    branch = f.block.last_op
    if case == "else" and isinstance(branch, clike.IfOp):
        with f.inside(branch.otherwise.block):
            f.statement(f.add(compound(m, "", number(f, 0, I32))))
    f.returning(f.read(m))


# The values `kept` is run on, for `v` and `m`, and nothing for `w` and `p`.
KEPT = [(v, m, 0, 0) for v, m in PAIRS]


def condition(
    f: Built, v: SSAValue, other: SSAValue, symbol: str, left: bool, case: str
) -> SSAValue:
    """The test of `kept`: `v symbol other`, or `other symbol v` where not `left`, with `v`
    cast as the cases `cast`, `cast another` and `narrower` say, and by `==` for the case
    `equal`."""
    compared = f.read(v)
    if case in ("cast", "narrower", "cast another"):
        compared = cast(f, compared, I16 if case == "narrower" else I32)
    sides = (compared, other) if left else (other, compared)
    return operation(f, "==" if case == "equal" else symbol, *sides)


@pytest.mark.parametrize(("symbol", "left", "name"), CHOICES)
def test_a_variable_given_a_number_only_where_it_is_larger_or_smaller_is_given_max_or_min(
    symbol: str, left: bool, name: str, basic: Analysis
) -> None:
    f = Built(I32)
    kept(f, symbol, left)
    before, text = changed(f)
    assert f"    m = {name}(m, v);\n" in text and "if (" not in text
    assert agrees(before, f.function, basic, map(given, KEPT)) == len(KEPT)


def test_a_number_compared_cast_to_the_variables_type_is_given_cast(basic: Analysis) -> None:
    f = Built(I32)
    kept(f, case="cast")
    before, text = changed(f)
    assert "    m = max(m, (int32_t)v);\n" in text
    assert agrees(before, f.function, basic, map(given, KEPT)) == len(KEPT)


@pytest.mark.parametrize(
    "case",
    [
        "else",
        "two statements",
        "added",
        "in memory",
        "another value",
        "cast another",
        "another test",
        "equal",
        "truth",
        "narrower",
    ],
)
def test_a_variable_set_otherwise_or_by_another_test_keeps_its_if(case: str) -> None:
    f = Built(I32)
    kept(f, case=case)
    text = changed(f)[1]
    assert "if (" in text and "max(" not in text and "min(" not in text


# Rotations


def rotated(f: Built, x: SSAValue, counts: tuple[SSAValue, SSAValue], right: bool = False) -> None:
    """`return (x << counts[0]) | (x >> counts[1]);`, each shift the other way if `right`."""
    first, second = (">>", "<<") if right else ("<<", ">>")
    shifts = (operation(f, first, f.read(x), counts[0]), operation(f, second, f.read(x), counts[1]))
    f.returning(operation(f, "|", *shifts))


def masked(f: Built, value: SSAValue, mask: int) -> SSAValue:
    return operation(f, "&", value, number(f, mask, value.type))


def counts_of(f: Built, n: SSAValue, form: str, width: int) -> tuple[SSAValue, SSAValue]:
    """A count of `n` and one of minus `n` modulo `width`, as `form` writes them."""
    if form == "masked":
        return masked(f, f.read(n), width - 1), masked(f, negative(f, f.read(n)), width - 1)
    if form == "masked narrow":
        narrow = (cast(f, f.read(n), U8), cast(f, negative(f, f.read(n)), U8))
        return masked(f, narrow[0], width - 1), masked(f, narrow[1], width - 1)
    return f.read(n), operation(f, "-", number(f, width, U32), f.read(n))


@pytest.mark.parametrize("form", ["width less", "masked", "masked narrow", "right first", "64"])
def test_two_shifts_of_one_number_each_way_by_counts_that_add_to_its_width_are_a_rotation(
    form: str, basic: Analysis
) -> None:
    kind = U64 if form == "64" else U32
    bits = kind.bits.data
    f = Built(kind)
    x, n = param(f, "x", kind), param(f, "n", U32)
    rotated(f, x, counts_of(f, n, form, bits), right=form == "right first")
    before, text = changed(f)
    assert f"return {'rotr' if form == 'right first' else 'rotl'}{bits}(x, n);" in text
    inputs = itertools.product([0, 1, 0x80000001, 0xDEADBEEF, 2**bits - 1], range(-70, 70))
    assert agrees(before, f.function, basic, map(given, inputs)) >= 5 * 31


@pytest.mark.parametrize("bits", [32, 64])
@pytest.mark.parametrize("right", [False, True])
def test_two_shifts_of_one_number_each_way_by_numbers_adding_to_its_width_are_a_rotation(
    right: bool, bits: int, basic: Analysis
) -> None:
    """`(x << 13) | (x >> 19)`, as x86's `rol` and AArch64's `ror` by a number are lifted:
    a rotation the way the first shift goes, by its count."""
    kind = clike.IntType.of(bits)
    f = Built(kind)
    x = param(f, "x", kind)
    rotated(f, x, (number(f, 13, U32), number(f, bits - 13, U32)), right)
    before, text = changed(f)
    assert f"return {'rotr' if right else 'rotl'}{bits}(x, 13);" in text
    inputs = [(value % (1 << bits),) for value in (0, 1, 0x8000_0001, 0xDEAD_BEEF, -1)]
    assert agrees(before, f.function, basic, map(given, inputs)) == len(inputs)


def test_two_shifts_by_numbers_short_of_the_width_are_no_rotation() -> None:
    f = Built(U32)
    x = param(f, "x", U32)
    rotated(f, x, (number(f, 13, U32), number(f, 18, U32)))
    assert "rot" not in changed(f)[1]


@pytest.mark.parametrize(
    "case", ["signed", "short", "off by one", "added", "two numbers", "small mask"]
)
def test_shifts_that_are_not_a_rotation_are_left(case: str) -> None:
    kind = {"signed": I32, "short": U16}.get(case, U32)
    f = Built(kind)
    x, y, n = param(f, "x", kind), param(f, "y", kind), param(f, "n", U32)
    width = 31 if case == "off by one" else 32
    counts = counts_of(f, n, "masked" if case == "small mask" else "width less", width)
    if case == "small mask":
        counts = (masked(f, f.read(n), 15), masked(f, negative(f, f.read(n)), 15))
    left = operation(f, "<<", f.read(x), counts[0])
    right = operation(f, ">>", f.read(y if case == "two numbers" else x), counts[1])
    f.returning(operation(f, "+" if case == "added" else "|", left, right))
    assert "rot" not in changed(f)[1]


def shift(f: Built, symbol: str, x: SSAValue, count: SSAValue, kind: Attribute) -> SSAValue:
    properties = {"op": StringAttr(symbol)}
    return f.add(
        clike.BinaryOp(operands=[f.read(x), count], properties=properties, result_types=[kind])
    )


@pytest.mark.parametrize(
    "case", ["anded", "one way", "wide", "same counts", "other count", "truth count"]
)
def test_shifts_joined_otherwise_or_by_other_counts_are_no_rotation(case: str) -> None:
    """`(x << n) | (x >> (32 - n))`, but for what `case` changes: `&` for `|`, `<<` for
    `>>`, shifts worked out in 64 bits, `n` or `32 - m` for `32 - n`, `(bool)n` for `n`."""
    kind = U64 if case == "wide" else U32
    f = Built(kind)
    x, n, m = param(f, "x", U32), param(f, "n", U32), param(f, "m", U32)
    count = cast(f, f.read(n), clike.BOOL) if case == "truth count" else f.read(n)
    left = shift(f, "<<", x, count, kind)
    if case == "same counts":
        back = f.read(n)
    else:
        back = operation(f, "-", number(f, 32, U32), f.read(m if case == "other count" else n))
    right = shift(f, "<<" if case == "one way" else ">>", x, back, kind)
    f.returning(operation(f, "&" if case == "anded" else "|", left, right))
    assert "rot" not in changed(f)[1]


CLAMPED = {
    "": (0, 255, "max", I32, "clamp(x, 0, 255)"),
    "min first": (0, 255, "min", I32, "clamp(x, 0, 255)"),
    "negative": (-128, 127, "max", I32, "clamp(x, -128, 127)"),
    "unsigned": (16, 4096, "max", U32, "clamp_u32(x, 16, 0x1000)"),
    "one number": (7, 7, "max", I32, "clamp(x, 7, 7)"),
    "number first": (0, 255, "max", I32, "clamp(x, 0, 255)"),
}
# Cases that stay a `min` and a `max`: bounds the wrong way round, a bound that is not a
# number, and two of `max`.
UNCLAMPED = {
    "wrong way round": (255, 0, "max", I32, ""),
    "unsigned wrong way round": (0xFFFFFFFF, 1, "max", U32, ""),
    "low not a number": (None, 255, "max", I32, ""),
    "high not a number": (0, None, "max", I32, ""),
    "two of max": (255, 0, "max", I32, ""),
}
FLIPPED = {"<": ">", ">": "<"}


def compared(f: Built, symbol: str, value: SSAValue, bound: SSAValue, flipped: bool) -> SSAValue:
    """`value < bound`, or the same comparison written with the bound first."""
    if flipped:
        return operation(f, FLIPPED[symbol], bound, value)
    return operation(f, symbol, value, bound)


def bounds(f: Built, case: str) -> tuple[SSAValue, SSAValue]:
    """The bound the inner `min` or `max` keeps to, and the outer one's. A bound that is
    not a number is a parameter."""
    low, high, first, kind, _ = {**CLAMPED, **UNCLAMPED}[case]
    a = param(f, "a", kind) if None in (low, high) else None
    near, far = (f.read(a) if n is None else number(f, n, kind) for n in (low, high))
    return (far, near) if first == "min" else (near, far)


def kept_between(f: Built, case: str) -> None:
    """`t = x < lo ? lo : x; return t > hi ? hi : t;`, or the other way round."""
    first, kind = {**CLAMPED, **UNCLAMPED}[case][2:4]
    x, t = param(f, "x", kind), f.local("t", kind)
    near, far = bounds(f, case)
    flipped = case == "number first"
    inner = "<" if first == "max" else ">"
    test = compared(f, inner, f.read(x), near, flipped)
    f.statement(f.assign(t, choice(f, test, (near, f.read(x)), kind)))
    outer = inner if case == "two of max" else FLIPPED[inner]
    test = compared(f, outer, f.read(t), far, flipped)
    f.returning(choice(f, test, (far, f.read(t)), kind))


@pytest.mark.parametrize("case", CLAMPED)
def test_a_min_of_a_max_of_numbers_is_a_clamp(case: str, basic: Analysis) -> None:
    f = Built(CLAMPED[case][3])
    kept_between(f, case)
    before, text = changed(f)
    assert f"return {CLAMPED[case][4]};" in text
    # The `min` or `max` the clamp was made of is taken away, not left unread.
    left = [op.abstraction.data for op in f.function.walk() if isinstance(op, cs.ApplyOp)]
    assert left == ["clamp"]
    runs = [given((x, 0)) for x in (*EDGES, 6, 8, 15, 16, 126, 127, 128, 255, 256, 4097)]
    assert agrees(before, f.function, basic, runs) == len(runs)


@pytest.mark.parametrize("case", UNCLAMPED)
def test_a_min_and_a_max_that_keep_nothing_between_numbers_stay(case: str) -> None:
    f = Built(UNCLAMPED[case][3])
    kept_between(f, case)
    text = changed(f)[1]
    assert "clamp" not in text and "max" in text


def test_a_rotation_of_a_min_is_written_of_the_min() -> None:
    """`((a < b ? a : b) << n) | ((a < b ? a : b) >> (32 - n))`: the two `min` it holds
    are one value."""
    f = Built(U32)
    a, b, n = param(f, "a", U32), param(f, "b", U32), param(f, "n", U32)
    tests = [operation(f, "<", f.read(a), f.read(b)) for _ in range(2)]
    smaller = [choice(f, test, (f.read(a), f.read(b)), U32) for test in tests]
    left = operation(f, "<<", smaller[0], f.read(n))
    right = operation(f, ">>", smaller[1], operation(f, "-", number(f, 32, U32), f.read(n)))
    f.returning(operation(f, "|", left, right))
    assert "return rotl32(min_u32(a, b), n);" in changed(f)[1]


def test_a_rotation_by_a_masked_or_negated_count_is_by_the_count_itself() -> None:
    f = Built(U32)
    x, n, k = param(f, "x", U32), param(f, "n", U32), f.local("k")
    f.statement(f.assign(k, masked(f, negative(f, f.read(n)), 0x1F)))
    rotated(f, x, (f.read(k), operation(f, "-", number(f, 32, U32), f.read(k))), right=True)
    text = changed(f)[1]
    assert "return rotl32(x, n);" in text and "k =" not in text and "uint32_t k" not in text


# Counts of bits


# Byte swaps


def wide(f: Built, x: SSAValue, kind: clike.IntType) -> SSAValue:
    """`x`, of type `kind`, read and widened to 32 bits where it is narrower, as C and a
    machine of 32-bit registers work on it."""
    return f.read(x) if kind.bits.data >= 32 else cast(f, f.read(x), U32)


def moved_byte(f: Built, value: SSAValue, at: int, form: str, kind: clike.IntType) -> SSAValue:
    """The byte of `value`, a number of type `kind`, at bit `at` moved to the other end of
    it: masked and then shifted, as x86's `bswap` is lifted, or shifted and then masked,
    as people write it."""
    to = kind.bits.data - 8 - at
    symbol, by = ("<<", to - at) if to > at else (">>", at - to)
    if form == "masks first":
        return operation(f, symbol, masked(f, value, 0xFF << at), number(f, by, U32))
    return masked(f, operation(f, symbol, value, number(f, by, U32)), 0xFF << to)


def halves_swapped(f: Built, x: SSAValue, step: int, kind: clike.IntType) -> SSAValue:
    """`x` with its bytes in the other order as AArch64's `rev` is lifted: each two bytes
    swapped, then each two of those, up to the two halves, of `step` bits each."""
    bits = kind.bits.data
    first = wide(f, x, kind) if step == 8 else halves_swapped(f, x, step // 2, kind)
    second = wide(f, x, kind) if step == 8 else halves_swapped(f, x, step // 2, kind)
    if step * 2 != bits:
        high = sum(((1 << step) - 1) << at for at in range(step, bits, 2 * step))
        first, second = masked(f, first, high), masked(f, second, high >> step)
    right = operation(f, ">>", first, number(f, step, U32))
    return operation(f, "|", right, operation(f, "<<", second, number(f, step, U32)))


@pytest.mark.parametrize("bits", [16, 32, 64])
@pytest.mark.parametrize("form", ["masks first", "shifts first", "pairs", "added"])
def test_each_byte_of_a_number_moved_to_the_other_end_is_a_byte_swap(
    form: str, bits: int, basic: Analysis
) -> None:
    kind = clike.IntType.of(bits)
    f = Built(kind)
    x = param(f, "x", kind)
    if form == "pairs":
        swapped = halves_swapped(f, x, bits // 2, kind)
    else:
        moves = [moved_byte(f, wide(f, x, kind), at, form, kind) for at in range(0, bits, 8)]
        joined = "+" if form == "added" else "|"
        swapped = reduce(lambda a, b: operation(f, joined, a, b), moves)
    f.returning(swapped if bits > 16 else cast(f, swapped, kind))
    before, text = changed(f)
    assert f"return bswap{bits}(x);" in text
    assert "return std::byteswap(x);" in Writer(f.function, True, "c++23").text({})
    values = [0, 1, 0x80, 0x1234, 0xDEAD_BEEF, 0x0123_4567_89AB_CDEF, -1]
    inputs = [(value % (1 << bits),) for value in values]
    assert agrees(before, f.function, basic, map(given, inputs)) == len(inputs)


@pytest.mark.parametrize(
    "case",
    ["kept", "twice", "doubled", "missing", "two numbers", "signed", "halves", "subtracted", "far"],
)
def test_bytes_moved_otherwise_are_no_byte_swap(case: str) -> None:
    """The four moves of a byte swap of 32 bits, but for what `case` changes: the second
    byte left where it is, moved where the first goes, moved there as well, or not there;
    a byte of another number; a signed number; the two halves swapped, which is a
    rotation; or the last byte moved by a subtraction or by a shift past the width."""
    kind = I32 if case == "signed" else U32
    f = Built(kind)
    x, y = param(f, "x", kind), param(f, "y", kind)
    form = "shifts first" if case == "signed" else "masks first"
    if case == "halves":
        moves = [operation(f, symbol, f.read(x), number(f, 16, U32)) for symbol in (">>", "<<")]
    else:
        moves = [moved_byte(f, f.read(x), at, form, kind) for at in range(0, 32, 8)]
    if case == "kept":
        moves[1] = masked(f, f.read(x), 0xFF00)
    elif case in ("twice", "doubled"):
        first = operation(f, "<<", masked(f, f.read(x), 0xFF00), number(f, 16, U32))
        moves[1:2] = [first] if case == "twice" else [moves[1], first]
    elif case == "missing":
        del moves[1]
    elif case == "two numbers":
        moves[1] = moved_byte(f, f.read(y), 8, form, kind)
    elif case in ("subtracted", "far"):
        symbol, by = ("-", 24) if case == "subtracted" else (">>", 56)
        moves[3] = operation(f, symbol, masked(f, f.read(x), 0xFF00_0000), number(f, by, U32))
    f.returning(reduce(lambda a, b: operation(f, "|", a, b), moves))
    assert "bswap" not in changed(f)[1]


def test_a_swap_of_what_is_no_move_of_one_number_is_of_that_value(basic: Analysis) -> None:
    """The bytes of the low half of a sum of 64 bits swapped: the sum is moved from no one
    number, so it is the number swapped, cast to the 32 bits swapped."""
    f = Built(U32)
    a, b = param(f, "a", U64), param(f, "b", U64)
    low = [cast(f, operation(f, "+", f.read(a), f.read(b)), U32) for _ in range(4)]
    moves = [moved_byte(f, low[at // 8], at, "masks first", U32) for at in range(0, 32, 8)]
    f.returning(reduce(lambda x, y: operation(f, "|", x, y), moves))
    before, text = changed(f)
    assert "return bswap32((uint32_t)(a + b));" in text
    inputs = [(0x1_2345_6789, 0xFFFF_FFFF_0000_0001), (0, 0), (2**64 - 1, 2)]
    assert agrees(before, f.function, basic, map(given, inputs)) == len(inputs)


@pytest.mark.parametrize("case", ["narrow", "narrow sum", "sign widened"])
def test_two_bytes_swapped_as_c_works_them_out_otherwise_are_no_byte_swap(case: str) -> None:
    """The two bytes of 16 bits swapped, but for what C does that `case` changes: the
    shifts worked out in 16 bits, which C works out in an `int` that keeps the bits moved
    past the sixteenth; a sum of two numbers of 16 bits widened, which C works out in an
    `int` with its carry; or a signed number widened, which C fills with copies of its
    sign."""
    f = Built(U32 if case == "narrow" else U16)
    x, y = param(f, "x", I16 if case == "sign widened" else U16), param(f, "y", U16)

    def side() -> SSAValue:
        if case == "narrow":
            return f.read(x)
        sum_ = operation(f, "+", f.read(x), f.read(y)) if case == "narrow sum" else f.read(x)
        return cast(f, sum_, U32)

    right = operation(f, ">>", side(), number(f, 8, U32))
    swapped = operation(f, "|", right, operation(f, "<<", side(), number(f, 8, U32)))
    f.returning(cast(f, swapped, U32 if case == "narrow" else U16))
    assert "bswap" not in changed(f)[1]


@pytest.mark.parametrize("case", ["signed side", "signed shift", "wide mask"])
def test_bytes_moved_where_c_works_in_another_type_are_no_byte_swap(case: str) -> None:
    """A byte swap of 32 bits but for the type C works an operator out in: a right shift
    of the number cast to a signed one, given an unsigned type or a signed one, which C
    fills with copies of its sign; or a mask of 64 bits, with which C keeps the bits
    moved past the 32nd."""
    f = Built(U32)
    x = param(f, "x", U32)
    ats = range(8, 32, 8) if case == "wide mask" else range(0, 24, 8)
    moves = [moved_byte(f, f.read(x), at, "masks first", U32) for at in ats]
    if case == "wide mask":
        low = operation(f, "&", f.read(x), number(f, 0xFFFF, U64))
        moves.insert(0, operation(f, "<<", low, number(f, 24, U32)))
    else:
        signed = cast(f, masked(f, f.read(x), 0xFF00_0000), I32)
        kind = U32 if case == "signed side" else I32
        shift = {"op": StringAttr(">>")}
        made = clike.BinaryOp(
            operands=[signed, number(f, 24, U32)], properties=shift, result_types=[kind]
        )
        moves.append(f.add(made) if kind == U32 else cast(f, f.add(made), U32))
    f.returning(reduce(lambda a, b: operation(f, "|", a, b), moves))
    assert "bswap" not in changed(f)[1]


def intrinsic(f: Built, name: str, value: SSAValue, kind: Attribute) -> SSAValue:
    """p-code's operation `name` of `value`, which C has no operator for."""
    properties = {"callee": StringAttr(name)}
    return f.add(clike.IntrinsicOp(operands=[[value]], properties=properties, result_types=[kind]))


COUNTED = [
    ("POPCOUNT", U64, "popcount64(x)", "stdc_count_ones(x)", "std::popcount(x)"),
    ("LZCOUNT", U64, "clz64(x)", "stdc_leading_zeros(x)", "std::countl_zero(x)"),
    (
        "LZCOUNT",
        I32,
        "clz32((uint32_t)x)",
        "stdc_leading_zeros((uint32_t)x)",
        "std::countl_zero((uint32_t)x)",
    ),
]


@pytest.mark.parametrize(("name", "kind", "c11", "c23", "cxx20"), COUNTED)
def test_the_counts_of_bits_pcode_has_are_named_as_each_language_and_version_names_them(
    name: str, kind: clike.IntType, c11: str, c23: str, cxx20: str, basic: Analysis
) -> None:
    f = Built(U32)
    x = param(f, "x", kind)
    f.returning(intrinsic(f, name, f.read(x), U32))
    before, text = changed(f)
    assert f"return {c11};" in text
    assert f"return {c23};" in Writer(f.function, False, "c23").text({})
    assert f"return {cxx20};" in Writer(f.function, True, "c++20").text({})
    bits = kind.bits.data
    values = [0, 1, 0x80, -1, 1 << (bits - 1), (1 << bits) - 1, 0x0123_4567_89AB_CDEF]
    assert agrees(before, f.function, basic, map(given, [(v,) for v in values])) == len(values)


def counted_bytes(f: Built, x: SSAValue, shifts: Iterable[int], piece: Attribute = U8) -> SSAValue:
    """The sum of `POPCOUNT((uint8_t)(x >> s))` for each of `shifts`, as AArch64 counts
    the ones of a number, with `(uint8_t)x` for a shift of 0."""
    terms = []
    for s in shifts:
        value = operation(f, ">>", f.read(x), number(f, s, U32)) if s else f.read(x)
        terms.append(intrinsic(f, "POPCOUNT", cast(f, value, piece), U8))
    return reduce(lambda a, b: operation(f, "+", a, b), terms)


@pytest.mark.parametrize("kind", [U64, U32])
def test_the_counts_of_the_ones_of_each_byte_of_a_number_summed_are_its_count(
    kind: clike.IntType, basic: Analysis
) -> None:
    bits = kind.bits.data
    f = Built(U8)
    x = param(f, "x", kind)
    f.returning(counted_bytes(f, x, [24, 0, 8, 16, *range(32, bits, 8)]))
    before, text = changed(f)
    assert f"return popcount{bits}(x);" in text
    values = [0, 1, 0xFF, 1 << (bits - 1) | 1, (1 << bits) - 1, 0x0123_4567_89AB_CDEF]
    assert agrees(before, f.function, basic, map(given, [(v,) for v in values])) == len(values)


@pytest.mark.parametrize(
    "case", ["a byte left out", "a byte twice", "half a byte", "two numbers", "wider"]
)
def test_counts_of_bytes_that_are_not_each_byte_of_one_number_once_are_left(case: str) -> None:
    f = Built(U8)
    x, y = param(f, "x", U64), param(f, "y", U64)
    shifts = {"a byte left out": range(8, 64, 8), "a byte twice": [0, *range(0, 64, 8)]}
    if case == "wider":
        # Bytes 0 to 5 and 7 one at a time, and 6 and 7 in one piece: 7 is counted twice.
        bytes_ = counted_bytes(f, x, [*range(0, 48, 8), 56])
        total = operation(f, "+", bytes_, counted_bytes(f, x, [48], U16))
    elif case in shifts:
        total = counted_bytes(f, x, shifts[case])
    else:
        last = counted_bytes(f, y, [56]) if case == "two numbers" else counted_bytes(f, x, [60])
        total = operation(f, "+", counted_bytes(f, x, range(0, 56, 8)), last)
    f.returning(total)
    assert "popcount64(x)" not in changed(f)[1]


def test_a_sum_of_each_byte_counted_once_and_more_keeps_the_more() -> None:
    f = Built(U8)
    x = param(f, "x", U64)
    f.returning(operation(f, "+", counted_bytes(f, x, range(0, 64, 8)), number(f, 1, U8)))
    assert "return popcount64(x) + 1;" in changed(f)[1]


def test_a_sum_of_counts_of_bytes_one_of_another_kind_is_left() -> None:
    f = Built(U8)
    x = param(f, "x", U64)
    zeros = intrinsic(f, "LZCOUNT", cast(f, f.read(x), U8), U8)
    f.returning(operation(f, "+", zeros, counted_bytes(f, x, range(8, 64, 8))))
    assert "popcount64(x)" not in changed(f)[1]


def test_a_count_of_what_is_not_a_number_is_left() -> None:
    f = Built(U32)
    p = param(f, "p", POINTER)
    f.returning(intrinsic(f, "POPCOUNT", f.read(p), U32))
    assert "return POPCOUNT(p);" in changed(f)[1]


def counting_ones(f: Built, case: str = "") -> None:
    """`n = 0; while (x != 0) { x &= x - 1; n++; } return n;`: the ones of `x` counted
    by taking the lowest off until none is left. A `case` changes one thing: `signed`
    counts a signed `x`, `from one` starts `n` at 1, `boolean count` counts in a `bool`,
    `address taken` hands `&x` to `g` first, `starts another` sets `y = 0` right before
    the loop, `tests equal` and `tests y` test `x == 0` and `y != 0`, `to one` tests
    `x != 1`, `read after` gives back `n + x`, and `ones_body` says the others."""
    kind = I32 if case == "signed" else U64
    x = param(f, "x", kind)
    y = param(f, "y", POINTER if case == "counts in memory" else kind)
    n = f.local("n", clike.BOOL if case == "boolean count" else U32)
    if case == "address taken":
        f.statement(
            f.call("g", f.add(clike.AddrOp(operands=[x], result_types=[clike.PointerType(kind)])))
        )
    f.statement(f.assign(n, f.const(1 if case == "from one" else 0)))
    if case == "starts another":
        f.statement(f.assign(y, number(f, 0, kind)))
    test = f.read(y if case == "tests y" else x)
    symbol = "==" if case == "tests equal" else "!="
    with f.loop(f.binary(symbol, test, number(f, int(case == "to one"), kind))):
        ones_body(f, (x, y, n), kind, case)
    f.returning(operation(f, "+", f.read(n), f.read(x)) if case == "read after" else f.read(n))


def ones_body(f: Built, places: tuple[SSAValue, ...], kind: Attribute, case: str) -> None:
    """`x &= x - 1; n++;`, the body of the loop of `counting_ones`: `turned` puts its two
    statements the other way round, `more work` adds `y = x;`, `clears another` makes the
    first `x &= y - 1;`, `counts down` makes it `x = x - 1;`, `and plus` `x &= x + 1;`
    and `minus two` `x &= x - 2;`, and `counted_by` says the others."""
    x, y, _ = places
    cleared = y if case == "clears another" else x
    symbol = "+" if case == "and plus" else "-"
    by = 2 if case == "minus two" else 1
    minus = operation(f, symbol, f.read(cleared), number(f, by, kind))
    f.statement(f.add(compound(x, "" if case == "counts down" else "&", minus)))
    f.statement(f.add(counted_by(f, places, case)))
    first = f.block.first_op
    if case == "turned" and first is not None:
        first.detach()
        f.block.add_op(first)
    if case == "more work":
        f.statement(f.assign(y, f.read(x)))


def counted_by(f: Built, places: tuple[SSAValue, ...], case: str) -> clike.AssignOp | clike.StepOp:
    """`n++`, the count in the loop of `counting_ones`: `n += 2` for `by two`, `n--` for
    `steps down`, `x++` for `counts itself`, and `(*y)++` for `counts in memory`."""
    x, y, n = places
    if case == "by two":
        return compound(n, "+", f.const(2))
    place = f.deref(y) if case == "counts in memory" else (x if case == "counts itself" else n)
    properties = {"op": StringAttr("-" if case == "steps down" else "+"), "post": IntAttr(1)}
    return clike.StepOp(operands=[place], properties=properties, result_types=[clike.held(place)])


def compound(place: SSAValue, symbol: str, value: SSAValue) -> clike.AssignOp:
    """`place symbol= value`."""
    properties = {"op": StringAttr(symbol)}
    return clike.AssignOp(
        operands=[place, value], properties=properties, result_types=[clike.held(place)]
    )


@pytest.mark.parametrize(
    ("case", "counted"),
    [
        ("", "    return popcount64(x);\n"),
        ("turned", "    return popcount64(x);\n"),
        ("signed", "    return popcount32((uint32_t)x);\n"),
        ("from one", "    n = 1;\n    n += popcount64(x);\n    return n;\n"),
        # What is set right before the loop is not the count, so the count is added to.
        ("starts another", "    n = 0;\n    y = 0;\n    n += popcount64(x);\n    return n;\n"),
    ],
)
def test_a_loop_that_takes_the_lowest_one_off_and_counts_it_is_a_count_of_ones(
    case: str, counted: str, basic: Analysis
) -> None:
    f = Built(U32)
    counting_ones(f, case)
    before, text = changed(f)
    assert text.endswith(counted + "}\n")
    values = [0, 1, 0x80, -1, 1 << 31, 1 << 63 | 1, (1 << 64) - 1, 0x0123_4567_89AB_CDEF]
    assert agrees(before, f.function, basic, map(given, [(v, 0) for v in values])) == len(values)


@pytest.mark.parametrize(
    "case",
    [
        # What is left in `x` is read, or `&x` is handed on, so it may be read later.
        "read after",
        "address taken",
        # The loop tests something else than whether `x` has a one left.
        "to one",
        "tests equal",
        "tests y",
        # It takes something else off than the lowest one of `x`.
        "clears another",
        "counts down",
        "and plus",
        "minus two",
        # It counts otherwise, in memory, in `x` itself, or in a `bool`.
        "by two",
        "steps down",
        "counts in memory",
        "counts itself",
        "boolean count",
        "more work",
    ],
)
def test_a_loop_that_counts_otherwise_or_leaves_its_number_to_be_read_stays(case: str) -> None:
    f = Built(U32)
    counting_ones(f, case)
    assert "popcount" not in changed(f)[1]


def test_a_count_reads_a_signed_number_as_the_bits_of_its_width() -> None:
    # The interpreter hands a value over as its type holds it, so a signed one may be
    # negative; C converts it to the unsigned number of its width first. Neither reads
    # memory.
    ones, zeros = cs.ABSTRACTIONS["popcount"].work, cs.ABSTRACTIONS["clz"].work
    none = {}.get
    assert (ones([-1], 64, none), ones([-2], 32, none), ones([5], 8, none)) == (64, 31, 2)
    assert (zeros([-1], 64, none), zeros([1], 32, none), zeros([0], 16, none)) == (0, 31, 16)
    trailing = cs.ABSTRACTIONS["ctz"].work
    assert (trailing([-1], 64, none), trailing([-2], 32, none), trailing([0], 16, none)) == (
        0,
        1,
        16,
    )
    assert (trailing([1 << 63], 64, none), trailing([-(1 << 31)], 32, none)) == (63, 31)


def test_what_a_rewrite_took_away_is_not_looked_at_again() -> None:
    """`if ((x << 3 | x >> 29) > m) m = x << 3 | x >> 29;` is one `max` of one rotation,
    and the other rotation goes with the `if`."""
    f = Built(U32)
    x, m = param(f, "x", U32), param(f, "m", U32)

    def turned() -> SSAValue:
        high = operation(f, "<<", f.read(x), number(f, 3, U32))
        return operation(f, "|", high, operation(f, ">>", f.read(x), number(f, 29, U32)))

    test = operation(f, ">", turned(), f.read(m))
    two_way(f, test, lambda: f.statement(f.assign(m, turned())), lambda: None)
    f.returning(f.read(m))
    assert " m = max_u32(m, rotl32(x, 3));\n" in changed(f)[1]


# Bits found by a loop

# Cases of `scanning` whose loop is the number of a bit of `x`, and what it is written as.
SCANNED = [
    ("", "r = 63 - clz64(x);"),
    ("up", "r = ctz64(x);"),
    ("masked down", "r = 63 - clz64(x);"),
    ("32 bits", "r = 31 - clz32(x);"),
    ("signed", "r = 63 - clz64((uint64_t)x);"),
    ("not zero", "r = 63 - clz64(x);"),
    ("returns before", "return 63 - clz64(x);"),
    ("no cast", "r = 63 - clz64(x);"),
]
# Cases of `scanning` whose loop walks from bit 0 up.
UP = ("up", "unmasked up", "steps by shifting", "masks two bits", "ors one")
# Cases of `scanning` whose test takes the bit it walks to from `x >> i`, by an operator
# and a number.
BIT_MASKS = {
    "up": ("&", 1),
    "masked down": ("&", 1),
    "steps by shifting": ("&", 1),
    "masks two bits": ("&", 3),
    "ors one": ("|", 1),
}


def scanning(f: Built, case: str = "") -> None:
    """`if (x == 0) r = 63; else { i = 63; do { t = x >> i != 0; if (!t) n = i - 1;
    r = i; i = n; } while (!t); } return r;`, as x86's `bsr` is lifted, with `x` and `y`
    of 64 bits, `p` a pointer, `r` of 32 bits, `t` a `bool` and the others of 64 bits. A
    `case` changes one thing: `up` walks from 0 up, with `(x >> i & 1) != 0` and
    `n = i + 1`, as `bsf` is lifted; `32 bits`, `signed` and `of pointers` change the
    type of `x`, `no cast` makes `r` of 64 bits, each of `index`, `test` and `step read
    after` returns the variable it names, and each of `x`, `t`, `n` and `r in memory`
    puts the variable it names at `*p`; `walk_guarded`, `bits_walked`, `bit_test`,
    `step_of` and `index_kept` say what the others change."""
    kind = {"32 bits": U32, "signed": I64, "of pointers": POINTER}.get(case, U64)
    x, y, p = param(f, "x", kind), param(f, "y", U64), param(f, "p", POINTER)
    r = f.local("r", U64 if case == "no cast" else U32)
    i, t, n = f.local("i", U64), f.local("t", clike.BOOL), f.local("n", U64)
    places = (x, y, p, r, i, t, n)
    walk_guarded(f, places, case)
    later = {"index read after": i, "test read after": t, "step read after": n}
    f.returning(f.read(later.get(case, r)))


def two_way(
    f: Built, test: SSAValue, then: Callable[[], None], otherwise: Callable[[], None]
) -> None:
    """`if (test) then else otherwise`, each arm the statements its function makes."""
    cond = f.region(test)
    arms = [Block(), Block()]
    for arm, made in zip(arms, (then, otherwise), strict=True):
        with f.inside(arm):
            made()
    f.block.add_op(clike.IfOp(regions=[cond, *(Region(arm) for arm in arms)]))


def held_in(f: Built, places: tuple[SSAValue, ...], case: str, name: str) -> SSAValue:
    """The variable `name` of `scanning`, or `*p` for the case `<name> in memory`."""
    if case == f"{name} in memory":
        return f.deref(places[2])
    return dict(zip(("x", "y", "p", "r", "i", "t", "n"), places, strict=True))[name]


def walk_guarded(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """`if (x == 0) r = 63; else` the walk of `bits_walked`, `r = 0` for a walk up, by the
    cases of `where_not_zero`, and `guard tests another` tests `y`."""
    y, r = places[1], places[3]
    tested = y if case == "guard tests another" else held_in(f, places, case, "x")
    found = 0 if case in UP else 63
    where_not_zero(
        f,
        tested,
        lambda: f.statement(f.assign(r, number(f, found, clike.held(r)))),
        lambda: bits_walked(f, places, case),
        case,
    )


# Cases of `where_not_zero` whose walk comes after the `if`.
BEFORE = ("returns before", "goes on before", "returns for others", "does more before")


def where_not_zero(
    f: Built, x: SSAValue, other: Callable[[], None], walk: Callable[[], None], case: str
) -> None:
    """`if (x == 0) other else walk`: `not zero` makes it `if (x != 0) walk else other`,
    `wrong arm` `if (x == 0) walk else other` and `guard tests one` `if (x == 1) other else
    walk`, and `unguarded` leaves the walk alone. The cases of `BEFORE` put the walk after
    an `if`: `returns before` makes it `if (x == 0) return 63; walk`, `goes on before`
    `if (x == 0) other walk`, `returns for others` `if (x != 0) return 63; walk`, and `does
    more before` `if (x == 0) return 63; else other walk`."""
    if case == "unguarded":
        walk()
        return
    one = 1 if case == "guard tests one" else 0
    unlike = case in ("not zero", "returns for others")
    test = f.binary("!=" if unlike else "==", f.read(x), number(f, one, U64))
    if case in BEFORE:
        goes_on = case == "goes on before"
        leave = other if goes_on else lambda: f.returning(number(f, 63, U32))
        two_way(f, test, leave, other if case == "does more before" else lambda: None)
        walk()
        return
    two_way(f, test, *((walk, other) if case in ("not zero", "wrong arm") else (other, walk)))


def bits_walked(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """`i = 63; do { t = x >> i != 0; if (!t) n = i - 1; r = i; i = n; } while (!t);`,
    from 63 or as many bits as `x` has less one, and from 0 for a walk up: `sets x first`
    puts `x = y;` before it, `no start` leaves out `i = 63;`, `starts elsewhere` makes it
    `i = 62;` and `starts another` `n = 63;`; `moves on from another` makes the last
    statement `i = y;` and `moves another on` `y = n;`, `loop tests another` makes the
    loop's test `!n`, and `more work` adds `y = 0;` to its body."""
    x, y, i, n = places[0], places[1], places[4], places[6]
    kind = U32 if case == "x in memory" else clike.held(x)
    width = kind.bits.data if isinstance(kind, clike.IntType) else 64
    if case == "sets x first":
        f.statement(f.assign(x, f.read(y)))
    if case != "no start":
        start = 0 if case in UP else width - (2 if case == "starts elsewhere" else 1)
        f.statement(f.assign(n if case == "starts another" else i, number(f, start, U64)))
    tested = n if case == "loop tests another" else held_in(f, places, case, "t")
    with f.repeat(f.unary("!", f.read(tested))):
        f.statement(f.assign(held_in(f, places, case, "t"), bit_test(f, places, case)))
        step_of(f, places, case)
        index_kept(f, places, case)
        moved = y if case == "moves on from another" else held_in(f, places, case, "n")
        f.statement(f.assign(y if case == "moves another on" else i, f.read(moved)))
        if case == "more work":
            f.statement(f.assign(y, number(f, 0, U64)))


def bit_test(f: Built, places: tuple[SSAValue, ...], case: str) -> SSAValue:
    """`x >> i != 0`, the test of `bits_walked`, `(x >> i & 1) != 0` for the cases of
    `BIT_MASKS`, by their operator and number: `shifts left` makes it `x << i`, `tests one
    bit` `!= 1` and `tests equal` `== 0`."""
    x = held_in(f, places, case, "x")
    kind = clike.held(x) if isinstance(clike.held(x), clike.IntType) else U64
    shift = "<<" if case == "shifts left" else ">>"
    shifted = operation(f, shift, f.read(x), f.read(places[4]))
    if case in BIT_MASKS:
        symbol, by = BIT_MASKS[case]
        shifted = operation(f, symbol, shifted, number(f, by, kind))
    test = "==" if case == "tests equal" else "!="
    return f.binary(test, shifted, number(f, 1 if case == "tests one bit" else 0, kind))


def step_of(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """`if (!t) n = i - 1;`, the step of `bits_walked`, `n = i + 1` for a walk up: `step
    tests t` makes it `if (t)` and `step tests not of bits` `if (~t)`, `step has an else`
    adds `else n = 0;`, `two steps` adds `y = 0;` to its arm, `steps by two` makes it
    `n = i - 2`, `steps from another` `n = y - 1`, and `steps by shifting` `n = i >> 1`."""
    y, i = places[1], places[4]

    def then() -> None:
        stepped = f.read(y if case == "steps from another" else i)
        by = number(f, 2 if case == "steps by two" else 1, U64)
        symbol = ">>" if case == "steps by shifting" else ("+" if case in UP else "-")
        f.statement(f.assign(held_in(f, places, case, "n"), operation(f, symbol, stepped, by)))
        if case == "two steps":
            f.statement(f.assign(y, number(f, 0, U64)))

    def otherwise() -> None:
        if case == "step has an else":
            f.statement(f.assign(places[6], number(f, 0, U64)))

    test = f.read(held_in(f, places, case, "t"))
    if case != "step tests t":
        test = f.unary("~" if case == "step tests not of bits" else "!", test)
    two_way(f, test, then, otherwise)


def index_kept(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """`r = i;`, the third statement of `bits_walked`, with C's cast of `i` to the type of
    `r`: `keeps another` makes it `r = y;` and `keeps in the step` `n = i;`."""
    y, i, n = places[1], places[4], places[6]
    place = n if case == "keeps in the step" else held_in(f, places, case, "r")
    value = f.read(y if case == "keeps another" else i)
    if clike.held(place) != clike.held(i):
        value = cast(f, value, clike.held(place), implicit=True)
    f.statement(f.assign(place, value))


@pytest.mark.parametrize(("case", "found"), SCANNED, ids=[case for case, _ in SCANNED])
def test_a_loop_that_walks_the_bits_of_a_number_to_its_highest_or_lowest_one_is_its_number(
    case: str, found: str, basic: Analysis
) -> None:
    f = Built(U32)
    scanning(f, case)
    before, text = changed(f)
    assert f" {found}\n" in text
    assert "do {" not in text
    assert " i = " not in text
    values = [0, 1, 2, 3, 0x80, 1 << 31, 1 << 63, (1 << 64) - 1, 0x0123_4567_89AB_CDEF, -1]
    runs = map(given, [(v, 0, 0) for v in values])
    assert agrees(before, f.function, basic, runs) == len(values)


def test_the_lowest_one_found_by_a_loop_is_named_as_each_language_and_version_names_it() -> None:
    f = Built(U32)
    scanning(f, "up")
    changed(f)
    assert " r = stdc_trailing_zeros(x);\n" in Writer(f.function, False, "c23").text({})
    assert " r = std::countr_zero(x);\n" in Writer(f.function, True, "c++20").text({})


@pytest.mark.parametrize(
    "case",
    [
        # Nothing keeps the loop from being run where `x` is 0, where it would not end.
        "unguarded",
        "guard tests another",
        "guard tests one",
        "wrong arm",
        "sets x first",
        "x in memory",
        # What is left in the index, the test or the step may be read later.
        "index read after",
        "test read after",
        "step read after",
        # It works out something else than the number of the highest or the lowest one.
        "unmasked up",
        "no start",
        "starts elsewhere",
        "starts another",
        "shifts left",
        "tests one bit",
        "tests equal",
        "masks two bits",
        "ors one",
        "step tests t",
        "step tests not of bits",
        "step has an else",
        "two steps",
        "steps by two",
        "steps from another",
        "steps by shifting",
        "keeps another",
        "keeps in the step",
        "moves on from another",
        "moves another on",
        "loop tests another",
        "more work",
        "of pointers",
        # It sets memory, which a later reader may see.
        "t in memory",
        "n in memory",
        "r in memory",
    ],
)
def test_a_loop_that_walks_bits_otherwise_or_where_it_may_not_end_stays(case: str) -> None:
    f = Built(U32)
    scanning(f, case)
    assert "do {" in changed(f)[1]


# Cases of `seeking` whose loop is the number of a bit of `x`, and what it is written as.
SOUGHT = [
    ("", "i = 63 - clz64(x);"),
    ("masked", "i = 63 - clz64(x);"),
    ("up", "i = ctz64(x);"),
    ("32 bits", "i = 31 - clz32(x);"),
    ("128 bits", "i = 127 - clz128(x);"),
    ("signed", "i = 63 - clz64((uint64_t)x);"),
    ("not zero", "i = 63 - clz64(x);"),
    ("returns before", "return 63 - clz64(x);"),
]
# Cases of `seeking` whose loop walks from bit 0 up.
UPWARD = ("up", "unmasked up", "starts at one", "masks two bits", "ors one")
# Cases of `seeking` whose test takes the bit it walks to from `x >> i`, by an operator and
# a number.
TAKEN = {
    "masked": ("&", 1),
    "up": ("&", 1),
    "starts at one": ("&", 1),
    "steps away": ("&", 1),
    "masks two bits": ("&", 3),
    "ors one": ("|", 1),
}


def seeking(f: Built, case: str = "") -> None:
    """`if (x == 0) i = 63; else for (i = 63; x >> i == 0; i--) {} return i;`, with `x` and
    `y` of 64 bits, `p` a pointer and `i` of 32 bits. A `case` changes one thing: `up`
    walks from 0 up, with `(x >> i & 1) == 0` and `i++`; `32 bits`, `128 bits`, `signed`
    and `of pointers` change the type of `x`, `x in memory` puts it at `*p` and `walks
    itself` makes it `i`; `sets x first` puts `x = y;` before the loop, `has a body` puts
    `y = 0;` in it, and `guard tests another` tests `y`; `where_not_zero`, `bit_start`,
    `bit_missed` and `bit_step` say what the others change."""
    kinds = {"128 bits": U128, "signed": I64, "of pointers": POINTER}
    kinds |= dict.fromkeys(("32 bits", "x in memory", "walks itself"), U32)
    x, y = param(f, "x", kinds.get(case, U64)), param(f, "y", U64)
    p, i = param(f, "p", POINTER), f.local("i", U32)

    def tested() -> SSAValue:
        return f.deref(p) if case == "x in memory" else (i if case == "walks itself" else x)

    def walk() -> None:
        if case == "sets x first":
            f.statement(f.assign(x, f.read(y)))
        test = bit_missed(f, tested, (y, i), case)
        parts = [bit_start(f, clike.held(x), (y, i), case), test, bit_step(f, (y, i), case)]
        body = Block()
        if case == "has a body":
            with f.inside(body):
                f.statement(f.assign(y, number(f, 0, U64)))
        f.block.add_op(clike.ForOp(regions=[*parts, Region(body)]))

    guard = y if case == "guard tests another" else tested()
    where_not_zero(f, guard, lambda: f.statement(f.assign(i, number(f, 63, U32))), walk, case)
    f.returning(f.read(i))


def bit_start(f: Built, kind: Attribute, places: tuple[SSAValue, SSAValue], case: str) -> Region:
    """`i = 63`, the start of the loop of `seeking`, or as many bits as a `kind` has less
    one, and `i = 0` for a walk up: `no start` leaves it out, `starts lower` makes it
    `i = 62`, `starts at one` `i = 1`, `adds its start` `i += 63` and `starts another`
    `y = 63`."""
    y, i = places
    if case == "no start":
        return Region()
    first = 0 if case in UPWARD else (kind.bits.data if isinstance(kind, clike.IntType) else 64) - 1
    first = {"starts lower": first - 1, "starts at one": 1}.get(case, first)
    place = y if case == "starts another" else i
    symbol = "+" if case == "adds its start" else ""
    return f.region(f.assign(place, number(f, first, U32), symbol))


def bit_missed(
    f: Built, x: Callable[[], SSAValue], places: tuple[SSAValue, SSAValue], case: str
) -> Region:
    """`x >> i == 0`, the test of `seeking`, or `(x >> i & 1) == 0` by the operator and the
    number of `TAKEN`: `no test` leaves it out, `tests by not` makes it `!(x >> i)`, `tests
    for a one` `x >> i != 0`, `tests equal to one` `x >> i == 1`, `shifts left`
    `x << i == 0`, `shifts by another` `x >> y == 0` and `shifts by a number`
    `x >> 3 == 0`."""
    y, i = places
    if case == "no test":
        return Region()
    value = f.read(x())
    kind = value.type if isinstance(value.type, clike.IntType) else U64
    by = number(f, 3, U32) if case == "shifts by a number" else None
    by = by or f.read(y if case == "shifts by another" else i)
    shifted = operation(f, "<<" if case == "shifts left" else ">>", value, by)
    if case in TAKEN:
        symbol, taken = TAKEN[case]
        shifted = operation(f, symbol, shifted, number(f, taken, kind))
    if case == "tests by not":
        return f.region(f.unary("!", shifted))
    wanted = number(f, 1 if case == "tests equal to one" else 0, kind)
    return f.region(f.binary("!=" if case == "tests for a one" else "==", shifted, wanted))


def bit_step(f: Built, places: tuple[SSAValue, SSAValue], case: str) -> Region:
    """`i--`, the step of `seeking`, and `i++` for a walk up: `no step` leaves it out,
    `steps by two` makes it `i -= 2`, `steps another` `y--`, and `steps away` `i++` for a
    walk down, whose test then masks its bit."""
    y, i = places
    if case == "no step":
        return Region()
    if case == "steps by two":
        return f.region(f.add(compound(i, "-", number(f, 2, U32))))
    place = y if case == "steps another" else i
    symbol = "+" if case in (*UPWARD, "steps away") else "-"
    properties = {"op": StringAttr(symbol), "post": IntAttr(1)}
    made = clike.StepOp(operands=[place], properties=properties, result_types=[clike.held(place)])
    return f.region(f.add(made))


@pytest.mark.parametrize(("case", "found"), SOUGHT, ids=[case for case, _ in SOUGHT])
def test_a_for_that_does_nothing_but_walk_to_a_bit_of_a_number_is_the_bits_number(
    case: str, found: str, basic: Analysis
) -> None:
    f = Built(U32)
    seeking(f, case)
    before, text = changed(f)
    assert f" {found}\n" in text
    assert "for (" not in text
    assert all(op.result.uses for op in f.function.walk() if isinstance(op, clike.ConstOp))
    values = [0, 1, 2, 3, 0x80, 1 << 31, 1 << 63, (1 << 64) - 1, 0x0123_4567_89AB_CDEF, -1]
    values += [1 << 64, 3 << 100, 1 << 127]
    runs = map(given, [(v, 0, 0) for v in values])
    assert agrees(before, f.function, basic, runs) == len(values)


@pytest.mark.parametrize(
    "case",
    [
        # Nothing keeps the loop from being run where `x` is 0, where it would not end.
        "unguarded",
        "guard tests another",
        "guard tests one",
        "wrong arm",
        "goes on before",
        "returns for others",
        "does more before",
        "sets x first",
        "x in memory",
        # It works out something else than the number of the highest or the lowest one.
        "unmasked up",
        "masks two bits",
        "ors one",
        "no start",
        "starts lower",
        "starts at one",
        "starts another",
        "adds its start",
        "no test",
        "tests for a one",
        "tests equal to one",
        "shifts left",
        "shifts by another",
        "shifts by a number",
        "no step",
        "steps by two",
        "steps another",
        "steps away",
        "walks itself",
        "of pointers",
        # It does something each time round.
        "has a body",
        # A test that is written otherwise is not looked for.
        "tests by not",
    ],
)
def test_a_for_that_walks_bits_otherwise_or_where_it_may_not_end_stays(case: str) -> None:
    f = Built(U32)
    seeking(f, case)
    assert "for (" in changed(f)[1]


# Swaps


def traded(f: Built, case: str = "") -> tuple[SSAValue, SSAValue]:
    """`t = *p; v = n + 1; *p = *q; *q = t; return v;`, and `return t;` for the case
    `kept read again`; another case changes the middle or where `*p` is."""
    p, q, n = param(f, "p", POINTER), param(f, "q", POINTER), param(f, "n", U32)
    t, v = f.local("t"), f.local("v")
    first = (lambda: f.deref(f.deref(p))) if case == "address in memory" else (lambda: f.deref(p))
    f.statement(f.assign(t, f.read(first())))
    middle = {"address changed": (p, lambda: f.read(q)), "call between": (v, lambda: f.call("g"))}
    place, value = middle.get(case, (v, lambda: operation(f, "+", f.read(n), f.const(1))))
    f.statement(f.assign(place, value()))
    f.statement(f.assign(first(), f.read(f.deref(q))))
    f.statement(f.assign(f.deref(q), f.read(t)))
    f.returning(f.read(t if case == "kept read again" else v))
    return p, q


def test_a_value_kept_while_one_place_takes_anothers_is_a_swap(basic: Analysis) -> None:
    f = Built(U32)
    traded(f)
    before, text = changed(f)
    assert "    v = n + 1;\n    swap(*p, *q);\n    return v;\n" in text
    assert "uint32_t t" not in text
    places = [(0x5000_0000, 0x5000_0100, 5), (0x5000_0000, 0x5000_0000, 5)]
    assert agrees(before, f.function, basic, map(given, places)) == 2


def test_a_swap_through_a_pointer_moved_by_numbers_is_one_of_its_elements(
    basic: Analysis,
) -> None:
    f = Built(U32)
    p, i, j = param(f, "p", POINTER), param(f, "i", U32), param(f, "j", U32)
    a, b, t = f.local("a", POINTER), f.local("b", POINTER), f.local("t")
    f.statement(f.assign(a, operation(f, "+", f.read(p), f.read(i))))
    f.statement(f.assign(b, operation(f, "+", f.read(p), f.read(j))))
    f.statement(f.assign(t, f.read(f.deref(a))))
    f.statement(f.assign(f.deref(a), f.read(f.deref(b))))
    f.statement(f.assign(f.deref(b), f.read(t)))
    f.returning(f.const(0))
    before, text = changed(f)
    assert "    swap(p[i], p[j]);\n    return 0;\n" in text
    places = [(0x5000_0000, 1, 3), (0x5000_0000, 2, 2)]
    assert agrees(before, f.function, basic, map(given, places)) == 2


@pytest.mark.parametrize(
    "case", ["kept read again", "address changed", "call between", "address in memory"]
)
def test_a_trade_that_is_not_a_swap_is_left(case: str) -> None:
    f = Built(U32)
    traded(f, case)
    assert "swap(" not in changed(f)[1]


def exchanged(f: Built, case: str) -> None:
    """`t = *p; *p = *q; *q = t; return 0;`, but for what `case` changes: `t` narrower or
    a parameter, `**q` for `*q`, `*r` set in place of `*p` or given `t` in place of `*q`,
    or `*q` given `*r` with `return t;`."""
    p, q, r = (param(f, name, POINTER) for name in "pqr")
    if case == "kept in a parameter":
        t = param(f, "t", U32)
    else:
        t = f.local("t", U16 if case == "kept narrower" else U32)
    deep = case == "taken through memory"
    f.statement(f.assign(t, f.read(f.deref(p))))
    taken = f.read(f.deref(f.deref(q)) if deep else f.deref(q))
    f.statement(f.assign(f.deref(r if case == "set another" else p), taken))
    back = f.deref(r) if case == "given back elsewhere" else f.deref(f.deref(q) if deep else q)
    given_back = f.read(f.deref(r)) if case == "given back another" else f.read(t)
    f.statement(f.assign(back, given_back))
    f.returning(f.read(t) if case == "given back another" else f.const(0))


@pytest.mark.parametrize(
    "case",
    [
        "",
        "kept narrower",
        "kept in a parameter",
        "taken through memory",
        "set another",
        "given back elsewhere",
        "given back another",
    ],
)
def test_an_exchange_of_other_places_values_or_types_is_no_swap(case: str) -> None:
    f = Built(U32)
    exchanged(f, case)
    text = changed(f)[1]
    assert ("swap(*p, *q);" in text) == (case == "") and ("swap(" in text) == (case == "")


def test_an_abstraction_of_a_value_nothing_gave_is_unknown(basic: Analysis) -> None:
    f = Built(I32)
    a, x = param(f, "a", I32), f.local("x", I32)
    f.returning(f.add(cs.applied("min", [f.read(x), f.read(a)], I32)))
    machine = Machine(f.function, basic.program, basic.pointer_size, {})
    assert machine.run(given((1,)), Memory(basic.program, False, 3)).value is None


def test_a_run_notes_the_bytes_strlen_reads_and_knows_no_length_past_an_unknown_byte(
    basic: Analysis,
) -> None:
    f = Built(U64)
    s = param(f, "s", clike.PointerType(U8))
    f.returning(f.add(cs.applied("strlen", [f.read(s)], U64)))
    machine = Machine(f.function, basic.program, basic.pointer_size, {})
    start = 0x10_0000_0000
    memory = Memory(basic.program, False, 3)
    memory.update(zip(range(start, start + 4), b"abc\0", strict=True))
    found = machine.run(given((start,)), memory)
    assert found.value == 3
    assert [address for _, address, _ in found.reads] == list(range(start, start + 4))
    memory[start + 1] = None
    assert machine.run(given((start,)), memory).value is None


def test_a_block_with_no_abstraction_is_left_as_it_was() -> None:
    """`y = x; return y;`, which `copies` would write as `return x;`."""
    f = Built(U32)
    x, y = f.local("x"), f.local("y")
    f.statement(f.assign(y, f.read(x)))
    f.returning(f.read(y))
    assert "    y = x;\n    return y;\n" in changed(f)[1]


# Names, by language and version


def test_abstractions_are_named_as_each_language_and_version_names_them() -> None:
    rotl, largest = cs.ABSTRACTIONS["rotl"], cs.ABSTRACTIONS["max"]
    assert rotl.spelled(Target.of("c"), 32) == "rotl32"
    assert rotl.spelled(Target.of("c++", "c++17"), 64) == "rotl64"
    assert rotl.spelled(Target.of("c++", "c++20"), 32) == "std::rotl"
    size = cs.ABSTRACTIONS["abs"]
    assert [size.spelled(Target.of("c"), bits) for bits in (32, 64)] == ["abs", "llabs"]
    assert (largest.spelled(Target.of("c"), 8), largest.spelled(Target.of("c++"), 8)) == (
        "max",
        "std::max",
    )
    # An `int` holds every number of the narrower types.
    names = [
        largest.spelled(Target.of("c"), 32, cs.kind_of(kind)) for kind in (U16, I32, U32, I64, U64)
    ]
    assert names == ["max", "max", "max_u32", "max_i64", "max_u64"]
    divisor = cs.ABSTRACTIONS["gcd"]
    targets = (Target.of("c"), Target.of("c++", "c++14"), Target.of("c++", "c++17"))
    assert [divisor.spelled(target, 32) for target in targets] == ["gcd", "gcd", "std::gcd"]
    given = [divisor.work(pair, 32, lambda *place: None) for pair in ((4, 6), (-4, 6))]
    assert given == [2, None], "the function takes no negative number"
    kept = cs.ABSTRACTIONS["clamp"]
    assert [kept.spelled(target, 32) for target in targets] == [
        "clamp",
        "clamp",
        "std::clamp",
    ]
    length, hashed = cs.ABSTRACTIONS["strlen"], cs.ABSTRACTIONS["fnv1a32"]
    assert [length.spelled(target, 64) for target in targets[:2]] == ["strlen", "std::strlen"]
    assert [hashed.spelled(target, 32) for target in targets[:2]] == ["fnv1a32", "fnv1a32"]


def test_a_strings_length_and_hash_are_of_its_bytes_up_to_its_zero_and_no_further() -> None:
    """The hashes are FNV's own test values; a byte nobody knows, or no zero within
    `LONGEST` bytes, gives no answer."""
    length, hashed = cs.ABSTRACTIONS["strlen"], cs.ABSTRACTIONS["fnv1a32"]
    text = dict(enumerate(b"foobar\0"))
    assert length.work([0], 64, text.get) == 6 and length.work([6], 64, text.get) == 0
    assert hashed.work([0], 32, text.get) == 0xBF9CF968
    assert hashed.work([0], 32, dict(enumerate(b"a\0")).get) == 0xE40C292C
    assert hashed.work([6], 32, text.get) == 0x811C9DC5
    assert length.work([0], 64, {0: 0x61}.get) is None

    def ones(address: int) -> int:
        """Bytes of 1 up to `LONGEST`, where the zero is."""
        return int(address < cs.LONGEST)

    assert length.work([0], 64, ones) is None and length.work([1], 64, ones) == cs.LONGEST - 1
    # An address wraps at the width of the pointer.
    top = {(1 << 64) - 1: 0x61, (1 << 32) - 1: 0x62, 0: 0}
    assert length.work([(1 << 64) - 1], 64, top.get) == 1
    assert length.work([(1 << 32) - 1], 32, top.get) == 1


def test_what_a_string_abstraction_is_given_points_at_bytes() -> None:
    """`strlen(s)` reads the string at `s`, so `s` is `uint8_t *`; `gcd(a, b)` reads no
    memory, so `a` and `b` stay numbers."""
    f = Built(U64)
    s, a, b = param(f, "s", U64), param(f, "a", U32), param(f, "b", U32)
    t = f.local("t")
    f.statement(f.assign(t, f.add(cs.applied("gcd", [f.read(a), f.read(b)], U32))))
    f.returning(f.add(cs.applied("strlen", [f.read(s)], U64)))
    assert f.printed("pointers").startswith("uint64_t f(uint8_t *s, uint32_t a, uint32_t b)\n")


def test_a_copy_of_a_strings_length_stays_before_a_call_and_of_a_gcd_does_not() -> None:
    """A call may change the string `strlen` reads, and nothing `gcd` reads."""
    f = Built()
    a, b, t, u = f.local("a"), f.local("b"), f.local("t"), f.local("u")
    s = f.local("s", clike.PointerType(U8))
    f.statement(f.assign(t, f.add(cs.applied("strlen", [f.read(s)], U32))))
    f.statement(f.call("g", f.call("h"), f.read(t)))
    f.statement(f.assign(u, f.add(cs.applied("gcd", [f.read(a), f.read(b)], U32))))
    f.statement(f.call("g", f.call("h"), f.read(u)))
    assert f.printed("copies").split("\n\n")[1] == (
        "    t = strlen(s);\n    g(h(), t);\n    g(h(), gcd(a, b));\n}\n"
    )


def test_cxx_names_a_swap_and_from_cxx20_a_rotation_by_the_standard_library() -> None:
    f = Built(U32)
    traded(f)
    f.printed(*WRITING)
    assert "std::swap(*p, *q);" in Writer(f.function, True, "c++17").text({})
    g = Built(U32)
    x, n = param(g, "x", U32), param(g, "n", U32)
    rotated(g, x, counts_of(g, n, "masked", 32))
    g.printed(*WRITING)
    assert "return rotl32(x, n);" in Writer(g.function, True, "c++17").text({})
    assert "return std::rotl(x, n);" in Writer(g.function, True, "c++20").text({})


# Text a local array starts as

OUROBOROS = 0x6F726F626F72756F  # "ouroboro", little-endian


def decayed(f: Built, array: SSAValue) -> SSAValue:
    """A read of an array, which gives the address of its first element."""
    held = clike.held(array)
    assert isinstance(held, clike.ArrayType)
    return f.add(clike.ReadOp(operands=[array], result_types=[clike.PointerType(held.element)]))


def element(f: Built, array: SSAValue, index: int) -> SSAValue:
    """`array[index]`."""
    pointer = decayed(f, array)
    assert isinstance(pointer.type, clike.PointerType)
    made = clike.SubscriptOp(
        operands=[pointer, number(f, index, U32)],
        result_types=[clike.LValueType(pointer.type.pointee)],
    )
    return f.add(made)


def through(f: Built, array: SSAValue, offset: int, kind: clike.IntType) -> SSAValue:
    """`*(kind *)(array + offset)`, `*(kind *)(array - -offset)` below 0, or `*(kind *)array`
    at 0."""
    address = decayed(f, array)
    if offset:
        address = operation(f, "+" if offset > 0 else "-", address, number(f, abs(offset), U64))
    pointer = cast(f, address, clike.PointerType(kind))
    return f.add(clike.DerefOp(operands=[pointer], result_types=[clike.LValueType(kind)]))


def test_an_array_given_text_before_anything_else_is_done_with_it_starts_as_that_text() -> None:
    f = Built()
    s = f.local("s", clike.ArrayType(U64, IntAttr(5)))
    f.statement(f.assign(through(f, s, 0, U64), number(f, OUROBOROS, U64)))
    f.statement(f.assign(element(f, s, 1), number(f, ord("s"), U64)))
    f.statement(f.call("g", decayed(f, s)))
    assert changed(f)[1].split("{\n")[1] == '    uint8_t s[40] = "ouroboros";\n\n    g(s);\n}\n'
    local = next(op for op in f.function.walk() if isinstance(op, clike.LocalOp))
    assert {use.operation.results[0].type for use in local.result.uses} == {clike.PointerType(U8)}


def test_the_text_an_array_starts_as_is_what_its_stores_gave_it(basic: Analysis) -> None:
    f = Built(U8)
    t = f.local("t", clike.ArrayType(U8, IntAttr(8)))
    text = int.from_bytes(b"a ~\t\n", "little")
    f.statement(f.assign(through(f, t, 0, U64), number(f, text, U64)))
    f.statement(f.call("g", f.read(element(f, t, 5))))
    f.returning(f.read(element(f, t, 1)))
    before, after = changed(f)
    assert 'uint8_t t[8] = "a ~\\t\\n";' in after
    assert agrees(before, f.function, basic, [given(())]) == 1


def test_a_stores_bytes_are_taken_in_the_order_the_target_keeps_them() -> None:
    f = Built()
    t = f.local("t", clike.ArrayType(U8, IntAttr(4)))
    f.statement(f.assign(through(f, t, 0, U32), number(f, 0x61626300, U32)))
    f.statement(f.call("g", decayed(f, t)))
    language = SimpleNamespace(bigendian=True)
    big = SimpleNamespace(analysis=SimpleNamespace(language=language, program=None))
    assert 'uint8_t t[4] = "abc";' in f.printed(*WRITING, context=big)


# Stores into `t`, an array of eight bytes, that do not give it text then zeros:
# (the byte the store starts at, its type, the number).
NOT_TEXT = {
    "a gap": [(0, U16, 0x6261), (3, U8, 0)],
    "past the end": [(0, U64, 0x636261), (8, U8, 0)],
    "no zero": [(0, U32, 0x64636261)],
    "text after the zero": [(0, U32, 0x63006261)],
    "numbers": [(0, U32, 0x030201)],
    "a byte below a space": [(0, U16, 0x1F)],
    "delete": [(0, U16, 0x7F)],
    "a negative number": [(0, I32, -1)],
    "below the start": [(0, U16, 0x6261), (-2, U16, 0)],
}


@pytest.mark.parametrize("case", NOT_TEXT)
def test_an_array_whose_stores_do_not_give_text_then_zeros_is_left_as_it_is(case: str) -> None:
    f = Built()
    t = f.local("t", clike.ArrayType(U8, IntAttr(8)))
    for offset, kind, value in NOT_TEXT[case]:
        f.statement(f.assign(through(f, t, offset, kind), number(f, value, kind)))
    f.statement(f.call("g", decayed(f, t)))
    before, after = changed(f)
    assert after == Writer(before, False).text({})


def test_an_array_whose_stores_give_it_only_zeros_starts_as_zeros() -> None:
    f = Built()
    t = f.local("t", clike.ArrayType(U8, IntAttr(8)))
    f.statement(f.assign(through(f, t, 0, U32), number(f, 0, U32)))
    f.statement(f.call("g", decayed(f, t)))
    assert changed(f)[1].split("{\n")[1] == "    uint8_t t[8] = {0};\n\n    g(t);\n}\n"


def test_an_array_given_a_value_an_element_starts_as_their_list(basic: Analysis) -> None:
    f = Built(U32)
    x = param(f, "x", U32)
    a = f.local("a", clike.ArrayType(U32, IntAttr(8)))
    for index, value in enumerate((number(f, 3, U32), f.read(x), number(f, 2, U32))):
        f.statement(f.assign(element(f, a, index), value))
    f.statement(f.assign(element(f, a, 3), number(f, 0, U32)))
    f.statement(f.call("g", f.read(element(f, a, 0)), f.read(element(f, a, 3))))
    f.returning(f.read(element(f, a, 1)))
    before, after = changed(f)
    # The zero at the end goes: the elements after those listed start as zeros.
    assert "uint32_t a[8] = {3, x, 2};" in after
    assert agrees(before, f.function, basic, [given((7,))]) == 1


def test_a_value_that_may_change_ends_the_values_an_array_starts_as() -> None:
    f = Built()
    x, y = param(f, "x", U64), param(f, "y", U64)
    t, u = (
        f.local("t", clike.ArrayType(U64, IntAttr(4))),
        f.local("u", clike.ArrayType(U64, IntAttr(2))),
    )
    z, v = f.local("z", U64), f.local("v", clike.ArrayType(U64, IntAttr(2)))
    add = f.add(clike.NameOp(properties={"text": StringAttr("add")}, result_types=[U64]))
    f.statement(f.assign(element(f, t, 0), add))
    f.statement(f.assign(element(f, t, 1), f.read(x)))
    # `y` is set, `counter` is a place that may change, and `z` is declared among the
    # arrays, so none may be read where an array is declared.
    f.statement(f.assign(element(f, t, 2), f.read(y)))
    counter = clike.NameOp(
        properties={"text": StringAttr("counter")}, result_types=[clike.LValueType(U64)]
    )
    f.statement(f.assign(element(f, u, 0), f.read(f.add(counter))))
    f.statement(f.assign(element(f, v, 0), f.read(z)))
    f.statement(f.assign(y, number(f, 5, U64)))
    f.statement(f.call("g", decayed(f, t), decayed(f, u), decayed(f, v)))
    assert changed(f)[1].split("{\n")[1] == (
        "    uint64_t t[4] = {add, x};\n    uint64_t u[2];\n    uint64_t z;\n    uint64_t v[2];\n\n"
        "    t[2] = y;\n    u[0] = counter;\n    v[0] = z;\n    y = 5;\n    g(t, u, v);\n}\n"
    )


# Stores of numbers into `a`, an array of four `uint32_t`, that do not give each element
# from the first once: (the element the store starts at, its type, the number).
NOT_LISTED = {
    "part of an element": [(0, U16, 1)],
    "an element twice": [(0, U32, 1), (0, U32, 2)],
    "a gap": [(0, U32, 1), (2, U32, 2)],
    "past the end": [(index, U32, index + 1) for index in range(5)],
}


@pytest.mark.parametrize("case", NOT_LISTED)
def test_an_array_whose_stores_do_not_give_each_element_once_is_left_as_it_is(case: str) -> None:
    f = Built()
    a = f.local("a", clike.ArrayType(U32, IntAttr(4)))
    for index, kind, value in NOT_LISTED[case]:
        f.statement(f.assign(through(f, a, index, kind), number(f, value, kind)))
    f.statement(f.call("g", decayed(f, a)))
    before, after = changed(f)
    assert after == Writer(before, False).text({})


# Several elements given at once

U128 = clike.IntType.of(128)


def several(values: list[int], width: int) -> int:
    """The number that gives elements of `width` bytes `values`, the first in its lowest
    bytes."""
    return sum(value % (1 << 8 * width) << 8 * width * at for at, value in enumerate(values))


def test_a_store_of_a_number_of_several_elements_gives_each_its_part(basic: Analysis) -> None:
    f = Built(I32)
    a = f.local("a", clike.ArrayType(I32, IntAttr(4)))
    f.statement(f.assign(through(f, a, 0, U64), number(f, several([5, -1], 4), U64)))
    f.statement(f.call("g", f.read(element(f, a, 0))))
    f.returning(f.read(element(f, a, 1)))
    before, after = changed(f)
    assert "int32_t a[4] = {5, -1};" in after
    assert agrees(before, f.function, basic, [given(())]) == 1
    g = Built()
    b = g.local("b", clike.ArrayType(U32, IntAttr(4)))
    g.statement(g.assign(through(g, b, 0, U64), number(g, several([9, 3], 4), U64)))
    g.statement(g.call("g", decayed(g, b)))
    language = SimpleNamespace(bigendian=True)
    big = SimpleNamespace(analysis=SimpleNamespace(language=language, program=None))
    assert "uint32_t b[4] = {3, 9};" in g.printed(*WRITING, context=big)


def test_an_array_of_floating_point_numbers_given_two_at_once_holds_them() -> None:
    f = Built()
    t = f.local("t", clike.ArrayType(clike.FloatType.of(32), IntAttr(4)))
    # The bits of 1.5 and of -2.5.
    given_at_once = number(f, several([0x3FC00000, 0xC0200000], 4), U64)
    f.statement(f.assign(through(f, t, 0, U64), given_at_once))
    f.statement(f.call("g", decayed(f, t)))
    assert "float t[4] = {1.5f, -2.5f};" in changed(f)[1]


@pytest.mark.parametrize(
    ("width", "values", "declared"),
    [
        (8, [3, 9, "mul"], "uint64_t t[4] = {3, 9, mul};"),
        (8, [3, 9, 5], "uint64_t t[4] = {3, 9, 5};"),
        (4, [3, 9, -2, 7, 11, 4], "uint32_t t[8] = {3, 9, 0xfffffffe, 7, 11, 4};"),
        (
            2,
            [3, 9, 2, 7, 11, 4, 1, 0, 6, 8, 5, 10],
            "uint16_t t[16] = {3, 9, 2, 7, 11, 4, 1, 0, 6, 8, 5, 10};",
        ),
    ],
)
@pytest.mark.parametrize("held", [U8, U64])
def test_an_array_given_numbers_several_at_once_holds_the_widest_they_fit_half_of(
    held: clike.IntType, width: int, values: list[int | str], declared: str
) -> None:
    """A function's name is a value of its own, which fits. That a store gave 8 bytes says
    no more of the elements than that it gave 16."""
    f = Built()
    t = f.local("t", clike.ArrayType(held, IntAttr(256 // held.bits.data)))
    split = 16 // width
    last = values[split:]
    numbers = [value for value in last if isinstance(value, int)]
    given = named(f, str(last[0])) if not numbers else number(f, several(numbers, width), U64)
    f.statement(f.assign(through(f, t, 128 // held.bits.data, U64), given))
    first = [value for value in values[:split] if isinstance(value, int)]
    f.statement(f.assign(through(f, t, 0, U128), number(f, several(first, width), U128)))
    f.statement(f.call("g", decayed(f, t)))
    after = changed(f)[1]
    assert after.split("{\n")[1] == f"    {declared}\n\n    g(t);\n}}\n"
    local = next(op for op in f.function.walk() if isinstance(op, clike.LocalOp))
    read = {use.operation.results[0].type for use in local.result.uses}
    assert read == {clike.PointerType(clike.IntType.of(8 * width))}


def test_an_array_of_bytes_holds_elements_of_a_width_that_divides_it() -> None:
    """Half the bits of 3 and 9 hold each as numbers of 8 bytes, but 8 does not divide 20:
    they are elements of 4. Its address cast to a number is handed on as it was."""
    f = Built()
    t = f.local("t", clike.ArrayType(U8, IntAttr(20)))
    f.statement(f.assign(through(f, t, 0, U128), number(f, several([3, 9], 8), U128)))
    f.statement(f.call("g", cast(f, decayed(f, t), U64)))
    after = changed(f)[1]
    assert after.split("{\n")[1] == "    uint32_t t[5] = {3, 0, 9};\n\n    g((uint64_t)t);\n}\n"


def picked(f: Built, t: SSAValue, i: SSAValue, kind: clike.IntType) -> SSAValue:
    """`((kind *)t)[i % 3]`."""
    pointer = cast(f, decayed(f, t), clike.PointerType(kind))
    index = f.binary("%", f.read(i), f.const(3))
    return f.add(
        clike.SubscriptOp(operands=[pointer, index], result_types=[clike.LValueType(kind)])
    )


def test_an_array_of_bytes_read_through_a_cast_holds_what_it_is_cast_to_point_at(
    basic: Analysis,
) -> None:
    f = Built(U64)
    i = param(f, "i", U32)
    t = f.local("t", clike.ArrayType(U8, IntAttr(24)))
    f.statement(f.assign(through(f, t, 16, U64), number(f, 5, U64)))
    given_at_once = several([0x8000000700000002, 0x900000003], 8)
    f.statement(f.assign(through(f, t, 0, U128), number(f, given_at_once, U128)))
    f.returning(f.read(picked(f, t, i, U64)))
    before, after = changed(f)
    # The read says 8 bytes, where no width's half holds the first element.
    assert "uint64_t t[3] = {0x8000000700000002, 0x900000003, 5};" in after
    assert "return t[i % 3];" in after
    assert agrees(before, f.function, basic, [given((k,)) for k in range(3)]) == 3


NOT_REGROUPED = ["one element each", "read two ways", "moved", "a value", "no fit"]


@pytest.mark.parametrize("case", NOT_REGROUPED)
def test_an_array_of_bytes_whose_elements_are_not_found_is_left_as_it_is(case: str) -> None:
    f = Built()
    i = param(f, "i", U32)
    t = f.local("t", clike.ArrayType(U8, IntAttr(32)))
    if case == "one element each":
        for at, value in enumerate([3, 9]):
            f.statement(f.assign(through(f, t, 4 * at, U32), number(f, value, U32)))
    else:
        value = (
            several([3, 9, 2, 7], 4)
            if case != "no fit"
            else several([0x0123456789ABCDEF, 0x7EDCBA9876543210], 8)
        )
        given_at_once = f.read(param(f, "x", U128)) if case == "a value" else number(f, value, U128)
        f.statement(f.assign(through(f, t, 0, U128), given_at_once))
    if case == "read two ways":
        f.statement(f.call("g", f.read(picked(f, t, i, U64)), f.read(picked(f, t, i, U32))))
    moved = operation(f, "+", decayed(f, t), number(f, 4, U64)) if case == "moved" else None
    f.statement(f.call("g", decayed(f, t) if moved is None else moved))
    before, after = changed(f)
    assert after == Writer(before, False).text({})


def text_given(f: Built, case: str) -> None:
    """`*(uint32_t *)t = 0x636261;` (the text "abc") with `t` an array of eight bytes, or of
    one `uint64_t` for "read as a number", where `case` says the array starts as no text."""
    kind = U64 if case == "read as a number" else U8
    t = f.local("t", clike.ArrayType(kind, IntAttr(8 // (kind.bits.data // 8))))
    x = param(f, "x", U32)
    if case == "used first":
        f.statement(f.call("g", decayed(f, t)))
    within = f.branch(f.read(x)) if case == "in a branch" else contextlib.nullcontext()
    with within:
        value = f.read(x) if case == "a value" else number(f, 0x636261, U32)
        f.statement(f.assign(through(f, t, 0, U32), value, "|" if case == "compound" else ""))
    if case == "a label":
        f.label("L1")
    if case == "read as a number":
        f.statement(f.call("g", f.read(element(f, t, 0))))
    f.statement(f.call("g", decayed(f, t)))


@pytest.mark.parametrize(
    "case", ["used first", "a value", "compound", "in a branch", "a label", "read as a number"]
)
def test_an_array_given_text_after_or_beside_other_work_is_left_as_it_is(case: str) -> None:
    f = Built()
    text_given(f, case)
    before, after = changed(f)
    assert after == Writer(before, False).text({})
    g = Built()
    text_given(g, "")
    assert '[8] = "abc";' in changed(g)[1]


# Calls through a table of functions

CODE = clike.PointerType(clike.NamedType(StringAttr("code"), clike.VoidType()))


@pytest.fixture(scope="module")
def tabled(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Analysis]:
    """The x86 data program at -O0, with the signatures of the functions tables list,
    the C library's `printf` among them, and one stored by hand for `dot` that says it
    takes two 32-bit numbers and gives a signed one back."""
    with analysed(tmp_path_factory.mktemp("cs"), CORPUS / "elf-x86_64" / "data.O0") as found:
        for name in ("add", "sub", "mul", "max_of", "reverse", "printf"):
            function = found.program.function_named(name)
            assert function is not None
            raised(found, function.entry)
        dot = found.program.function_named("dot")
        assert dot is not None
        signed = {
            "params": 2, "returns": True, "param_sizes": {"0": 4, "1": 4},
            "return_size": 4, "return_signed": True,
        }  # fmt: skip
        found.program.set_function(dot.entry, signature=json.dumps(signed))
        yield found


def named(f: Built, text: str) -> SSAValue:
    """A function's name, which C reads as where the function is."""
    return f.add(clike.NameOp(properties={"text": StringAttr(text)}, result_types=[CODE]))


def table_filled(f: Built, t: SSAValue, case: str, entries: dict[str, int]) -> None:
    """`t[0] = add; t[1] = sub; t[2] = mul;`, or what `case` puts in their place; a
    function `entries` has is stored as the number where it starts."""
    others = {"a global": "counter", "takes one": "reverse", "of two types": "max_of"}
    last = {**others, "of two kinds": "dot", "a number": ""}.get(case, "mul")
    alike = {"a library's": ("printf",) * 3, "signed": ("dot",) * 3}
    for index, name in enumerate(alike.get(case, ("add", "sub", last))):
        if name in entries:
            value = number(f, entries[name], U64)
        else:
            value = named(f, name) if name else number(f, 16, U64)
        f.statement(f.assign(element(f, t, index), value))


def table_touched(f: Built, t: SSAValue, v: SSAValue, case: str) -> None:
    """What `case` does with `t` or `v` before `v` is set from the table."""
    if case == "set twice":
        f.statement(f.assign(v, f.read(element(f, t, 0))))
    if case in ("address taken", "its address taken"):
        taken = clike.AddrOp(operands=[v if case == "address taken" else t], result_types=[POINTER])
        f.statement(f.call("g", f.add(taken)))
    if case == "handed on":
        f.statement(f.call("g", decayed(f, t)))
    if case == "an element handed on":
        f.statement(f.call("g", f.read(element(f, t, 0))))
    if case == "handed on as code":
        code = cast(f, f.read(element(f, t, 0)), CODE)
        f.statement(f.call("g", code, number(f, 1, U64), number(f, 2, U64)))
    if case == "handed on through its address":
        whole = clike.ArrayType(U64, IntAttr(3))
        taken = f.add(clike.AddrOp(operands=[t], result_types=[clike.PointerType(whole)]))
        first = clike.SubscriptOp(
            operands=[taken, number(f, 0, U32)], result_types=[clike.LValueType(whole)]
        )
        f.statement(f.call("g", decayed(f, f.add(first))))
    if case == "kept":
        kept = clike.LocalOp(
            properties={"sym_name": StringAttr("p")},
            regions=[f.region(decayed(f, t))],
            result_types=[clike.LValueType(clike.PointerType(U64))],
        )
        f.block.add_op(kept)
        f.statement(f.call("g", f.read(kept.result)))


def table_called(case: str = "", entries: dict[str, int] | None = None) -> Built:
    """`t[0] = add; t[1] = sub; t[2] = mul; v = t[i % 3];` and the call `table_call`
    makes through `v`. `case` reads `t[i % 3]` where `v` is read ("read directly"); sets
    `v` twice ("set twice") or adds to it ("added to"); takes the address of `v` or `t`
    ("address taken", "its address taken"), hands `t` on ("handed on"), as `(&t)[0]`
    ("handed on through its address") or through a pointer it starts (`uint64_t *p =
    t;`, "kept"), hands `t[0]` on ("an element handed on"), as code with as many
    numbers as the functions take ("handed on as code"), or writes it after ("written
    after"); or puts a global, a function that takes one value, one whose signature
    leaves the size of a parameter out, a number or the C library's functions in the
    table ("a global", "takes one", "of two types", "a number", "a library's"), or
    `dot`, whose signature says it gives back a signed number, last or in every place
    ("of two kinds", "signed"). `a` is a pointer ("a pointer given"), and the call
    reads `t[i % 3]` itself where it is given only `a` ("given one")."""
    f = Built(U64)
    t = f.local("t", clike.ArrayType(U64, IntAttr(3)))
    v = f.local("v", U64)
    i = param(f, "i", U32)
    a = param(f, "a", POINTER if case == "a pointer given" else U32)
    b = param(f, "b", U32)
    direct = case in ("read directly", "given one")
    table_filled(f, t, case, entries or {})
    table_touched(f, t, v, case)
    w = set_before(f, b, case)
    index = [decayed(f, t), f.binary("%", f.read(i), f.const(3))]
    chosen = f.add(clike.SubscriptOp(operands=index, result_types=[clike.LValueType(U64)]))
    if not direct:
        f.statement(f.assign(v, f.read(chosen), "+" if case == "added to" else ""))
    if case == "written after":
        f.statement(f.assign(element(f, t, 0), f.read(v)))
    table_call(f, chosen if direct else v, (a, b, w), case)
    return f


VARIABLE = (
    "a variable given",
    "read again",
    "set by a call",
    "w set twice",
    "tested",
    "a parameter",
)


def set_before(f: Built, b: SSAValue, case: str) -> SSAValue | None:
    """`w = b / 3;`, from which the call through the table is given `w + w * 2` ("a
    variable given"), with `g(w);` ("read again"), `w = b * 5;` ("w set twice") or `if (w >
    1) g();` ("tested") after it, or `w = g();` in its place ("set by a call"), or `w` a
    parameter ("a parameter"); `w`, or None for another case."""
    if case not in VARIABLE:
        return None
    w = param(f, "w", U32) if case == "a parameter" else f.local("w")
    value = f.call("g") if case == "set by a call" else f.binary("/", f.read(b), f.const(3))
    f.statement(f.assign(w, value))
    if case == "read again":
        f.statement(f.call("g", f.read(w)))
    if case == "w set twice":
        f.statement(f.assign(w, f.binary("*", f.read(b), f.const(5))))
    if case == "tested":
        with f.branch(f.binary(">", f.read(w), f.const(1))):
            f.statement(f.call("g"))
    return w


def handed_third(f: Built, b: SSAValue, w: SSAValue | None, case: str) -> SSAValue:
    """What the call through the table is given third: `g()` ("a call given"), `w + w *
    2` where `w` is set before it, else `b`, as a `uint64_t`."""
    if case == "a call given":
        return f.call("g")
    if w is None:
        return cast(f, f.read(b), U64)
    return cast(f, f.binary("+", f.read(w), f.binary("*", f.read(w), f.const(2))), U64)


def table_call(
    f: Built, source: SSAValue, values: tuple[SSAValue, SSAValue, SSAValue | None], case: str
) -> None:
    """`return (*(code *)source)((uint64_t)a, (uint64_t)b, (uint64_t)b, source);`, as a
    call through a pointer is raised, with what `handed_third` makes in place of the
    second `b`, with only `a` and `b` ("given what they take") or only `a` ("given one"),
    with `a` cast to a byte instead ("narrowed"), the first `b` cast to a pointer ("a
    pointer made"), or times 3 ("worked on"); what it gives is handed to `g` where the
    table's functions give back a signed number ("signed")."""
    a, b, w = values
    target = cast(f, f.read(source), CODE)
    given = [cast(f, f.read(a), U8 if case == "narrowed" else U64)]
    if case != "given one":
        given.append(cast(f, f.read(b), POINTER if case == "a pointer made" else U64))
    if case not in ("given what they take", "given one"):
        given += [handed_third(f, b, w, case), f.read(source)]
    made = f.add(clike.CallOp(operands=[[target, *given]], result_types=[U64]))
    if case == "signed":
        made = f.call("g", made)
    f.returning(operation(f, "*", made, number(f, 3, U64)) if case == "worked on" else made)


REFUSED = [
    "set twice", "added to", "address taken", "its address taken", "handed on",
    "handed on through its address", "kept", "written after", "a global", "takes one",
    "a number", "a library's", "a call given",
]  # fmt: skip
UNTYPED = "    return (*(code *)t[i % 3])((uint64_t)a, (uint64_t)b);\n"


def given_type(op: Operation) -> Attribute | None:
    """The type C gives what a read or an element gives: a read what its place holds, an
    array read as a pointer to its first element; an element a place of what its
    pointer points at. None for any other operation."""
    if isinstance(op, clike.ReadOp):
        held = clike.held(op.place)
        return clike.PointerType(held.element) if isinstance(held, clike.ArrayType) else held
    if isinstance(op, clike.SubscriptOp):
        pointer = op.base.type
        assert isinstance(pointer, clike.PointerType)
        return clike.LValueType(pointer.pointee)
    return None


def listed_alike(op: clike.ListOp) -> bool:
    """Whether each value a list gives is of the type of the elements of its array."""
    array = op.result.type
    assert isinstance(array, clike.ArrayType)
    return all(value.type == array.element for value in op.elements)


def read_as_held(function: clike.FuncOp) -> bool:
    """Whether what `function` reads, lists and indexes has the type C gives it, by
    `given_type` and `listed_alike`."""
    ops = list(function.walk())
    kinds = [(given_type(op), op) for op in ops]
    alike = all(op.results[0].type == wanted for wanted, op in kinds if wanted is not None)
    return alike and all(listed_alike(op) for op in ops if isinstance(op, clike.ListOp))


def read_once(function: clike.FuncOp) -> bool:
    """Whether every value of `function` that is not a place is read once, as C writes
    an expression: a tree, with nothing left over."""
    values = [value for op in function.walk() for value in op.results]
    return all(
        value.has_one_use() for value in values if not isinstance(value.type, clike.LValueType)
    )


def test_a_call_through_a_table_of_functions_is_given_as_many_values_as_they_take(
    tabled: Analysis,
) -> None:
    context = SimpleNamespace(analysis=tabled)
    f = table_called()
    before = f.function.clone()
    text = f.printed(*WRITING, context=context)
    assert "    uint32_t (*t[3])(uint32_t, uint32_t) = {add, sub, mul};\n" in text
    assert "    return t[i % 3](a, b);\n" in text
    assert read_as_held(f.function) and read_once(f.function)
    assert agrees(before, f.function, tabled, map(answers, range(8))) > 0
    directly = table_called("read directly").printed(*WRITING, context=context)
    assert "    return t[i % 3](a, b);\n" in directly
    for case in REFUSED:
        text = table_called(case).printed(*WRITING, context=context)
        assert ", v);\n" in text and "    uint64_t t[3] = {" in text, case
    exact = table_called("given what they take").printed(*WRITING, context=context)
    assert "    return (*(code *)v)((uint64_t)a, (uint64_t)b);\n" in exact


@pytest.mark.parametrize(
    ("case", "line"),
    [
        ("narrowed", "    return t[i % 3]((uint8_t)a, b);\n"),
        ("worked on", "    return (uint64_t)t[i % 3](a, b) * 3;\n"),
        ("a pointer given", "    return t[i % 3]((uint64_t)a, b);\n"),
        ("signed", "    int32_t (*t[3])(uint32_t, uint32_t) = {dot, dot, dot};\n"),
        ("of two types", UNTYPED),
        ("of two kinds", UNTYPED),
        ("an element handed on", UNTYPED),
        ("handed on as code", UNTYPED),
        ("a pointer made", "    return (*(code *)t[i % 3])((uint64_t)a, (uint32_t *)b);\n"),
        ("given one", "    return (*(code *)t[i % 3])((uint64_t)a);\n"),
    ],
)
def test_a_table_of_functions_only_called_through_is_typed_as_pointers_to_them(
    case: str, line: str, tabled: Analysis
) -> None:
    """Typed where every element read is called with what the functions take, and the
    functions have one type by their signatures: a value is handed on with no cast that
    keeps as many bits as it is converted to, and what a call gives is converted back
    to what it gave before, by a cast written where C would not make it."""
    f = table_called(case)
    before = f.function.clone()
    assert line in f.printed(*WRITING, context=SimpleNamespace(analysis=tabled))
    # Sixteen runs, so that a function found signed gives back a negative number in some.
    assert agrees(before, f.function, tabled, map(answers, range(16))) > 0


@pytest.mark.parametrize(
    ("case", "kept"),
    [
        ("a variable given", []),
        ("read again", ["    g(b / 3);\n"]),
        ("set by a call", ["    uint32_t w;\n", "    w = g();\n"]),
        ("w set twice", []),
        ("tested", ["    if (b / 3 > 1) {\n", "        g();\n", "    }\n"]),
        ("a parameter", []),
    ],
)
def test_a_variable_only_what_a_call_through_a_table_is_not_given_read_goes(
    case: str, kept: list[str], tabled: Analysis
) -> None:
    """`w`, set from what changes nothing and read only by what the call is no longer
    given, goes with each statement that sets it, a parameter staying one; and stays
    where it is read again, there written where it is read, or set by a call."""
    f = table_called(case)
    before = f.function.clone()
    lines = f.printed(*WRITING, context=SimpleNamespace(analysis=tabled)).splitlines(keepends=True)
    assert ("uint32_t w)" in lines[0]) == (case == "a parameter")
    assert lines[2] == "    uint32_t (*t[3])(uint32_t, uint32_t) = {add, sub, mul};\n"
    assert lines[-2] == "    return t[i % 3](a, b);\n"
    assert [line for line in lines[3:-2] if line.strip()] == kept
    if case == "a variable given":
        assert agrees(before, f.function, tabled, map(answers, range(8))) > 0


# Numbers where functions start


def entries_of(analysis: Analysis, *names: str) -> dict[str, int]:
    """Where each of the program's functions `names` starts."""
    found = {name: analysis.program.function_named(name) for name in names}
    return {name: function.entry for name, function in found.items() if function is not None}


def test_a_table_of_numbers_where_functions_start_is_one_of_the_functions(
    tabled: Analysis,
) -> None:
    entries = entries_of(tabled, "add", "sub")
    f = table_called(entries=entries)
    before = f.function.clone()
    text = f.printed(*WRITING, context=SimpleNamespace(analysis=tabled))
    assert "    uint32_t (*t[3])(uint32_t, uint32_t) = {add, sub, mul};\n" in text
    assert "    return t[i % 3](a, b);\n" in text
    assert agrees(before, f.function, tabled, map(answers, range(8))) > 0


def functions_listed(
    values: list[str | int], entries: dict[str, int], kind: clike.IntType
) -> Built:
    """`t[k] = v;` for each value, a function `entries` has as the number where it starts
    and another name as it is, then `g(t);`."""
    f = Built()
    t = f.local("t", clike.ArrayType(kind, IntAttr(3)))
    for index, value in enumerate(values):
        if isinstance(value, int) or value in entries:
            given = number(f, value if isinstance(value, int) else entries[value], kind)
        else:
            given = named(f, value)
        f.statement(f.assign(element(f, t, index), given))
    f.statement(f.call("g", decayed(f, t)))
    return f


@pytest.mark.parametrize(
    ("values", "kind", "listed"),
    [
        (["add", 0, "mul"], U64, "{add, 0, mul}"),
        (["add", "sub", 16], U64, "{ADD, SUB, 16}"),
        (["add", "counter"], U64, "{ADD, counter}"),
        (["add", 0, 0], U64, "{ADD}"),
        (["add", "sub"], U32, "{ADD, SUB}"),
    ],
)
def test_numbers_are_named_in_a_list_of_addresses_that_are_all_functions_or_zeros(
    values: list[str | int], kind: clike.IntType, listed: str, tabled: Analysis
) -> None:
    """Where two or more elements, as wide as an address, are functions and the rest are
    zeros: not where one is another number or a global, nor where one is a function."""
    entries = entries_of(tabled, "add", "sub")
    text = functions_listed(values, entries, kind).printed(
        *WRITING, context=SimpleNamespace(analysis=tabled)
    )
    for name, entry in entries.items():
        listed = listed.replace(name.upper(), f"{entry:#x}")
    assert f"_t t[3] = {listed};" in text
    alone = functions_listed(["add", "sub"], entries, U64).printed(*WRITING)
    assert f"t[3] = {{{entries['add']:#x}, {entries['sub']:#x}}};" in alone


def test_a_function_in_a_list_is_named_as_c_can_write_it() -> None:
    entries = {0x1000: SimpleNamespace(name="add.part.0"), 0x2000: SimpleNamespace(name="sub")}
    program: Any = SimpleNamespace(function_at=entries.get)
    f = Built()
    numbers = [number(f, entry, U64) for entry in entries]
    listed = clike.ListOp(operands=[numbers], result_types=[clike.ArrayType(U64, IntAttr(2))])
    f.add(listed)
    entries_named(listed, program, 8)
    assert Writer(f.function, False).expression(listed.results[0])[0] == "{add_part_0, sub}"


# Loops that walk an array

WORDS = clike.PointerType(U64)
BYTES = clike.PointerType(U8)


def step(f: Built, place: SSAValue, symbol: str = "+") -> None:
    """`place++;`, or `place--;` for `symbol` "-"."""
    properties = {"op": StringAttr(symbol), "post": IntAttr(1)}
    made = clike.StepOp(operands=[place], properties=properties, result_types=[clike.held(place)])
    f.statement(f.add(made))


def loaded(f: Built, pointer: SSAValue, kind: Attribute) -> SSAValue:
    """`*pointer`, read."""
    return f.read(f.add(clike.DerefOp(operands=[pointer], result_types=[clike.LValueType(kind)])))


STARTS = {"walks from memory": clike.PointerType(WORDS), "walks another type": BYTES}
# Which of `walking`'s `p`, `n`, `q` and `t` it hands the address of, for each case that
# hands one.
ESCAPES = {"base escapes": 0, "walker escapes": 2, "temp escapes": 3}


def walking(f: Built, case: str = "") -> None:
    """`if (n <= 0) return 0; q = p; while (1) { t = q + 2; g(*(q + 1)); if (t == p +
    ((int64_t)n << 1)) break; q = t; } return n;`: the second word of each of `n` pairs
    handed to `g` by a pointer walked over them, as a compiler walks one. A `case` changes
    one thing: `names taken` declares `i`, `j` and `k`, `label before` puts a label after the
    `if`, which a jump past that may go to, `walks a parameter` walks a
    parameter `q`, `walks from memory` starts from `*p`, which `g` may change, `walks
    another type` from a `uint8_t *p`, `count narrowed` counts the low half of an `int64_t
    n`, `unguarded unsigned` a `uint32_t n`, `base escapes`, `walker escapes` and `temp
    escapes` hand `&p`, `&q` and `&t` to `h` first, `walks in a loop` does it all while
    `k()` holds, with `q = p` before, `two walks` walks again after the loop by `r` and
    `u`, `temp kept` hands `t` to `h` after the loop, `read after` gives back `*q`, `set
    after` sets `q = p` after it, and `walk`, `guarded`, `walk_body`, `ended` and
    `breaking` say the others."""
    p = param(f, "p", STARTS.get(case, WORDS))
    n = param(f, "n", {"count narrowed": I64, "unguarded unsigned": U32}.get(case, I32))
    m = param(f, "m", I32) if case == "guards another" else n
    q = param(f, "q", WORDS) if case == "walks a parameter" else f.local("q", WORDS)
    t = f.local("t", WORDS)
    for name in ("i", "j", "k") if case == "names taken" else ():
        f.local(name)
    if case in ESCAPES:
        escaped(f, (p, n, q, t)[ESCAPES[case]])
    outer = contextlib.nullcontext()
    if case == "walks in a loop":
        f.statement(f.assign(q, f.read(p)))
        outer = f.loop(f.call("k"))
    with outer:
        walk(f, (p, n, q, t), m, case)
    if case == "two walks":
        walk(f, (p, n, f.local("r", WORDS), f.local("u", WORDS)), m, case)
    if case == "temp kept":
        f.statement(f.call("h", f.read(t)))
    if case == "set after":
        f.statement(f.assign(q, f.read(p)))
    f.returning(loaded(f, f.read(q), U64) if case == "read after" else f.read(n))


def walk(f: Built, places: tuple[SSAValue, ...], m: SSAValue, case: str) -> None:
    """`if (n <= 0) return 0; q = p; while (1) { ... }`, the test of `m`, the start and the
    loop of `walking`: `walks in a loop` hands `*q` to `g` first, `start stepped` adds 2
    to `q` before the loop, `read before` hands `*q` to `g` there, `count moved` takes 1
    from `n` after the `if`, and `not forever` and `never` test `n` and 0 in place of
    1."""
    p, n, q, _ = places
    if case == "walks in a loop":
        f.statement(f.call("g", loaded(f, f.read(q), U64)))
    guarded(f, m, case)
    if case == "label before":
        f.label("L1")
    f.statement(f.assign(q, base(f, p, case)))
    if case == "start stepped":
        f.statement(f.assign(q, number(f, 2, I64), "+"))
    if case == "read before":
        f.statement(f.call("g", loaded(f, f.read(q), U64)))
    if case == "count moved":
        f.statement(f.assign(n, number(f, 1, I32), "-"))
    forever = number(f, 0 if case == "never" else 1, I32)
    with f.loop(f.read(n) if case == "not forever" else forever):
        walk_body(f, places, case)


def escaped(f: Built, place: SSAValue) -> None:
    """`h(&place);`, after which `h` may change what `place` holds at any time."""
    address = f.add(
        clike.AddrOp(operands=[place], result_types=[clike.PointerType(clike.held(place))])
    )
    f.statement(f.call("h", address))


def base(f: Built, p: SSAValue, case: str) -> SSAValue:
    """Where `walking` starts its walk: `p`, or `*p` for `walks from memory`."""
    return loaded(f, f.read(p), WORDS) if case == "walks from memory" else f.read(p)


def walked_to(f: Built, start: SSAValue, by: SSAValue, case: str) -> SSAValue:
    """Where `walking`'s walk ends, `start + by`: `end reversed` writes `by + start`, `end
    below` `start - by`, and `end from another` `start + 2 + by`."""
    if case == "end reversed":
        properties = {"op": StringAttr("+")}
        return f.add(
            clike.BinaryOp(operands=[by, start], properties=properties, result_types=[WORDS])
        )
    if case == "end from another":
        start = operation(f, "+", start, number(f, 2, I64))
    return operation(f, "-" if case == "end below" else "+", start, by)


def guarded(f: Built, n: SSAValue, case: str) -> None:
    """`if (n <= 0) return 0;`, the test before the loop of `walking`: `unguarded` and
    `unguarded unsigned` have none, `guard equal`, `guard below one` and `guard negative`
    test `n == 0`, `n < 1` and `n < 0`, `guard unsigned` tests `n <= 0u`, `guards another`
    tests a parameter `m`, `guard without return` calls `g(0)` there, and `guard sets in
    else` takes 1 from `n` where the test does not hold."""
    if case.startswith("unguarded"):
        return
    tests = {"guard equal": ("==", 0), "guard below one": ("<", 1), "guard negative": ("<", 0)}
    symbol, k = tests.get(case, ("<=", 0))
    limit = number(f, k, U32 if case == "guard unsigned" else clike.held(n))
    with f.branch(f.binary(symbol, f.read(n), limit)):
        if case == "guard without return":
            f.statement(f.call("g", number(f, 0, U64)))
        else:
            f.returning(number(f, 0, U64))
    guard = f.block.last_op
    assert isinstance(guard, clike.IfOp)
    if case == "guard sets in else":
        with f.inside(guard.otherwise.block):
            f.statement(f.assign(n, number(f, 1, I32), "-"))


def walk_body(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """`t = q + 2; g(*(q + 1)); if (t == p + ((int64_t)n << 1)) break; q = t;`, the body
    of `walking`'s loop: `labelled` puts a label first, `temp read first` hands `t` to `g`
    first, `reads ahead` hands `*(t - 1)` to `g` too, `continues`, `breaks twice` and
    `goes to` add `if (n == 3) continue;`, `break;` or `goto L1;`, `end moves` adds
    `n++;`, `temp set after` sets `q = t` before the test and `t` after it, `works after`
    adds `g(0);` after the test, `walked twice` sets `q = t` twice, and `ahead` and
    `ended` say the others."""
    _, n, q, t = places
    if case == "labelled":
        f.label("L1")
    if case == "temp read first":
        f.statement(f.call("g", f.read(t)))
    if case != "temp set after":
        ahead(f, places, case)
    f.statement(f.call("g", loaded(f, operation(f, "+", f.read(q), number(f, 1, I64)), U64)))
    if case == "reads ahead":
        f.statement(f.call("g", loaded(f, operation(f, "-", f.read(t), number(f, 1, I64)), U64)))
    jumps = {
        "continues": lambda: f.jump(clike.ContinueOp),
        "breaks twice": lambda: f.jump(clike.BreakOp),
        "goes to": lambda: f.leap("L1"),
    }
    if case in jumps:
        with f.branch(f.binary("==", f.read(n), number(f, 3, I32))):
            jumps[case]()
    if case == "end moves":
        step(f, n)
    if case == "temp set after":
        f.statement(f.assign(q, f.read(t)))
    ended(f, places, case)
    if case == "works after":
        f.statement(f.call("g", number(f, 0, U64)))
    if case == "temp set after":
        ahead(f, places, case)
        return
    for _ in range(2 if case == "walked twice" else 1):
        f.statement(f.assign(q, f.read(t)))


def ahead(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """`t = q + 2;`, the walk a step on, in `walk_body`: `set from another` sets `t = p +
    2`, `by one` and `by zero` `t = q + 1` and `t = q + 0`, and `temp in a store` sets `t`
    inside `*(t = p) = q + 2;`."""
    p, _, q, t = places
    source = p if case == "set from another" else q
    by = number(f, {"by one": 1, "by zero": 0}.get(case, 2), I64)
    value = operation(f, "+", f.read(source), by)
    if case != "temp in a store":
        f.statement(f.assign(t, value))
        return
    stored = clike.DerefOp(operands=[f.assign(t, f.read(p))], result_types=[clike.LValueType(U64)])
    f.statement(f.assign(f.add(stored), value))


def ended(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """The test that ends `walking`'s loop, `breaking`: in `if (n != 7) { ... }` for
    `breaks inside`, and with `g(0);` in an `else` for `breaks or works`."""
    outer = contextlib.nullcontext()
    if case == "breaks inside":
        outer = f.branch(f.binary("!=", f.read(places[1]), number(f, 7, I32)))
    with outer:
        breaking(f, places, case)
    guard = f.block.last_op
    assert isinstance(guard, clike.IfOp)
    if case == "breaks or works":
        with f.inside(guard.otherwise.block):
            f.statement(f.call("g", number(f, 0, U64)))


SCALED = {
    "multiplied": ("*", 2),
    "multiplied by four": ("*", 4),
    "shifted by two": ("<<", 2),
    "shifted back": ("<<", -1),
    "by zero": ("*", 0),
}


def breaking(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """`if (t == p + ((int64_t)n << 1)) break;`: `SCALED` says what other end some cases
    work out, `by one` works out `(int64_t)n`, `count narrowed` `(int64_t)(int32_t)n <<
    1`, `tests before step` and `temp set after` test `q`, `breaks unequal` tests `!=`,
    `tests reversed` tests `end == t`, and `breaks after work` calls `g(0)` before the
    `break`; `walked_to` says what `end` is."""
    p, n, q, t = places
    symbol, k = SCALED.get(case, ("<<", 1))
    by = cast(f, f.read(n), I32) if case == "count narrowed" else f.read(n)
    by = cast(f, by, I64)
    if case != "by one":
        by = operation(f, symbol, by, number(f, k, I64))
    side = f.read(q if case in ("tests before step", "temp set after") else t)
    end = walked_to(f, base(f, p, case), by, case)
    sides = (end, side) if case == "tests reversed" else (side, end)
    with f.branch(f.binary("!=" if case == "breaks unequal" else "==", *sides)):
        if case == "breaks after work":
            f.statement(f.call("g", number(f, 0, U64)))
        f.jump(clike.BreakOp)


def walked_runs() -> list[Answer]:
    """Runs of `walking` and `counting_down` over a few counts, 0 among them."""
    return [ran(n) for n in (0, 1, 2, 3, 8, 9)]


def ran(n: int) -> Answer:
    """The parameters `p` and `n`, and a third, for a count `n`; and `k()` true where it
    is asked before `2 * n + 3` other calls, which in `walks in a loop` is its first two
    times."""
    values = (0x5000_0000, n, 0x6000_0000)

    def answer(key: tuple[Any, ...], kind: Any) -> int:
        if key[0] == "param":
            return values[key[1]]
        return int(key[:2] == ("call", "k") and key[2] < 2 * n + 3)

    return answer


# What `walking` declares after the pass, and its first statement.
GUARDED = "    int64_t i;\n\n    if (n <= 0) return 0;\n"


@pytest.mark.parametrize(
    ("case", "written"),
    [
        (
            "",
            GUARDED + "    for (i = 0; i < n; i++) {\n"
            "        g(p[i * 2 + 1]);\n"
            "    }\n"
            "    return n;\n",
        ),
        # The walk is read after the loop, so it is given what the last time round left
        # it: the step before the test, and not the one after.
        (
            "read after",
            "    uint64_t *q;\n" + GUARDED + "    q = p;\n"
            "    for (i = 0; i < n; i++) {\n"
            "        g(q[i * 2 + 1]);\n"
            "    }\n"
            "    q += (n - 1) * 2;\n"
            "    return *q;\n",
        ),
        (
            "multiplied",
            GUARDED + "    for (i = 0; i < n; i++) {\n"
            "        g(p[i * 2 + 1]);\n"
            "    }\n"
            "    return n;\n",
        ),
        # The end written the other way round, tested the other way round, or a walk by 1.
        *[
            (
                case,
                GUARDED
                + "    for (i = 0; i < n; i++) {\n        g(p[i * 2 + 1]);\n    }\n    return n;\n",
            )
            for case in ("end reversed", "tests reversed")
        ],
        (
            "by one",
            GUARDED + "    for (i = 0; i < n; i++) {\n        g(p[i + 1]);\n    }\n    return n;\n",
        ),
        # A variable set again after the loop is not given what the loop left it.
        (
            "set after",
            "    uint64_t *q;\n" + GUARDED + "    q = p;\n"
            "    for (i = 0; i < n; i++) {\n"
            "        g(q[i * 2 + 1]);\n"
            "    }\n"
            "    q = p;\n"
            "    return n;\n",
        ),
        (
            "guard below one",
            "    int64_t i;\n\n    if (n < 1) return 0;\n"
            "    for (i = 0; i < n; i++) {\n"
            "        g(p[i * 2 + 1]);\n"
            "    }\n"
            "    return n;\n",
        ),
        # A parameter walked keeps its name, and what it starts at.
        (
            "walks a parameter",
            GUARDED + "    q = p;\n"
            "    for (i = 0; i < n; i++) {\n"
            "        g(q[i * 2 + 1]);\n"
            "    }\n"
            "    return n;\n",
        ),
        # What is read a step ahead of the walk is the element after the index's.
        (
            "reads ahead",
            GUARDED + "    for (i = 0; i < n; i++) {\n"
            "        g(p[i * 2 + 1]);\n"
            "        g(p[(i + 1) * 2 - 1]);\n"
            "    }\n"
            "    return n;\n",
        ),
        # A read of the walk before the loop, after where it starts, is of where it starts.
        (
            "read before",
            GUARDED + "    g(*p);\n"
            "    for (i = 0; i < n; i++) {\n"
            "        g(p[i * 2 + 1]);\n"
            "    }\n"
            "    return n;\n",
        ),
        # The first of two loops takes the first name.
        (
            "two walks",
            "    int64_t i;\n    int64_t j;\n\n"
            "    if (n <= 0) return 0;\n"
            "    for (i = 0; i < n; i++) {\n"
            "        g(p[i * 2 + 1]);\n"
            "    }\n"
            "    if (n <= 0) return 0;\n"
            "    for (j = 0; j < n; j++) {\n"
            "        g(p[j * 2 + 1]);\n"
            "    }\n"
            "    return n;\n",
        ),
        # A read before the loop in a loop around it is of what the last walk left.
        (
            "walks in a loop",
            "    uint64_t *q;\n    int64_t i;\n\n    q = p;\n    while (k()) {\n"
            "        g(*q);\n"
            "        if (n <= 0) return 0;\n"
            "        q = p;\n"
            "        for (i = 0; i < n; i++) {\n"
            "            g(q[i * 2 + 1]);\n"
            "        }\n"
            "        q += (n - 1) * 2;\n"
            "    }\n"
            "    return n;\n",
        ),
    ],
)
def test_a_loop_that_walks_an_array_by_a_pointer_is_a_for_over_an_index(
    case: str, written: str, basic: Analysis
) -> None:
    f = Built(U64)
    walking(f, case)
    before, text = changed(f)
    assert text.endswith(written + "}\n")
    runs = walked_runs()
    assert agrees(before, f.function, basic, runs) == len(runs)


@pytest.mark.parametrize(
    "case",
    [
        # Nothing before the loop shows it runs once or more, as a `while` may not.
        "unguarded",
        "unguarded unsigned",
        "guard equal",
        "guard without return",
        "guards another",
        "guard unsigned",
        "guard negative",
        "guard sets in else",
        "label before",
        "count moved",
        # The count is cut to fewer bits than its variable has.
        "count narrowed",
        # It goes on or ends otherwise than by its test.
        "continues",
        "breaks twice",
        "end moves",
        "breaks unequal",
        "breaks inside",
        "not forever",
        "never",
        "labelled",
        "goes to",
        # Work after the test would be done one time fewer than the work before it.
        "works after",
        "breaks after work",
        "breaks or works",
        # The walk is not one pointer stepped once a time round.
        "tests before step",
        "set from another",
        "walked twice",
        "by zero",
        "temp set after",
        "temp in a store",
        # What a function is handed the address of may change at any time.
        "base escapes",
        "walker escapes",
        "temp escapes",
        # The end is not a count of steps away from where the walk starts.
        "multiplied by four",
        "shifted by two",
        "shifted back",
        "walks another type",
        # Where it starts is not what the end is worked out from as the loop starts.
        "end from another",
        "end below",
        "start stepped",
        "walks from memory",
        # What is a step ahead of the walk is read before it is set, or after the loop.
        "temp read first",
        "temp kept",
        # Each name an index takes is the function's already.
        "names taken",
    ],
)
def test_a_loop_whose_count_or_walk_cannot_be_said_keeps_its_shape(case: str) -> None:
    f = Built(U64)
    walking(f, case)
    assert "for (" not in changed(f)[1]


@pytest.mark.parametrize(
    ("kind", "by", "counts", "loop"),
    [
        (U32, 1, (0, 1, 3), "for (i = 0; i < n; i++) {"),
        (U64, 4, (0, 1, 3), "for (i = 0; i < n; i++) {"),
        # `b + n * 4` wraps in 32 bits for the last count, and the loop goes round twice.
        (U32, 4, (0, 1, 3, 2**30 + 2), "} while (x != b + n * 4);"),
    ],
)
def test_a_number_narrower_than_a_pointer_is_walked_by_an_index_only_in_steps_of_one(
    kind: clike.IntType, by: int, counts: tuple[int, ...], loop: str, basic: Analysis
) -> None:
    """`if (n == 0) return 0; x = b; do { g(x); x += by; } while (x != b + n * by);`."""
    f = Built(kind)
    b, n, x = param(f, "b", kind), param(f, "n", kind), f.local("x", kind)
    with f.branch(f.binary("==", f.read(n), number(f, 0, kind))):
        f.returning(number(f, 0, kind))
    f.statement(f.assign(x, f.read(b)))
    times = f.read(n) if by == 1 else operation(f, "*", f.read(n), number(f, by, kind))
    with f.repeat(f.binary("!=", f.read(x), operation(f, "+", f.read(b), times))):
        f.statement(f.call("g", f.read(x)))
        f.statement(f.add(compound(x, "+", number(f, by, kind))))
    f.returning(f.read(n))
    before, text = changed(f)
    assert loop in text
    runs = [given((7, count)) for count in counts]
    assert agrees(before, f.function, basic, runs) == len(runs)


def counting_down(f: Built, case: str = "") -> None:
    """`h = n >> 1; if (h != 0) { e = p + n - 1; do { g(*p, *e); x = h != 1; h--; e--;
    p++; } while (x); } return n;`: each byte of the first half of `p` handed to `g` with
    the byte as far from the end, as a compiler counts the times left down to 1. A `case`
    changes one thing: `signed` counts in an `int64_t`, `narrow` and `narrow by one` in a
    `uint32_t`, `other kind` steps a `uint32_t` `w` too, `end another type` steps a
    `uint16_t *e`, `read after` hands `*p` to `g` after the loop, and `into_down` and
    `down` say the others."""
    p, n = param(f, "p", BYTES), param(f, "n", U64)
    kind = I64 if case == "signed" else U32 if case.startswith("narrow") else U64
    ends = clike.PointerType(U16) if case == "end another type" else BYTES
    h, e, x = f.local("h", kind), f.local("e", ends), f.local("x", clike.BOOL)
    more = [f.local("w", U32)] if case == "other kind" else []
    half = operation(f, ">>", f.read(n), number(f, 1, U64))
    f.statement(f.assign(h, half if kind == U64 else cast(f, half, kind)))
    into_down(f, (p, n, h, e, x, *more), case)
    if case == "read after":
        f.statement(f.call("g", loaded(f, f.read(p), U8)))
    f.returning(f.read(n))


def into_down(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """`if (h != 0) { ... }`, the test `counting_down` makes before its loop: `returns`
    leaves the function where `h == 0`, `guard above` and `guard at least` test `h > 0`
    and `h >= 1`, `in else` puts the loop in the `else`, and `read in else` hands `*p` to
    `g` there."""
    n, h = places[1], places[2]
    kind = clike.held(h)
    if case == "returns":
        with f.branch(f.binary("==", f.read(h), number(f, 0, kind))):
            f.returning(f.read(n))
        down(f, places, case)
        return
    symbol = {"guard above": ">", "guard at least": ">="}.get(case, "!=")
    with f.branch(f.binary(symbol, f.read(h), number(f, int(case == "guard at least"), kind))):
        if case != "in else":
            down(f, places, case)
    branch = f.block.last_op
    assert isinstance(branch, clike.IfOp)
    if case == "in else":
        with f.inside(branch.otherwise.block):
            down(f, places, case)
    if case == "read in else":
        with f.inside(branch.otherwise.block):
            f.statement(f.call("g", loaded(f, f.read(places[0]), U8)))


def down(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """`e = p + n - 1; do { g(*p, *e); x = h != 1; h--; e--; p++; } while (x);`, the loop
    of `counting_down`: `moves start` sets `n = 0` before the loop and `start changes`
    `n = k()` in it, `reads after step` hands `*p` to `g` after the steps, `flag kept`
    and `end read after` hand `x` and `*e` to `g` after the loop, and `handed_on`,
    `flagged` and `stepped_down` say the others."""
    p, n, h, e, x, *more = places
    end = operation(f, "-", operation(f, "+", f.read(p), f.read(n)), number(f, 1, U64))
    f.statement(f.assign(e, end))
    if case == "moves start":
        f.statement(f.assign(n, number(f, 0, U64)))
    for w in more:
        f.statement(f.assign(w, number(f, 0, U32)))
    with f.repeat(f.read(x)):
        f.statement(f.call("g", *handed_on(f, places, case)))
        if case == "start changes":
            f.statement(f.assign(n, f.call("k")))
        if case != "tests after":
            flagged(f, (h, x), case)
        stepped_down(f, places, case)
        if case == "tests after":
            flagged(f, (h, x), case)
        if case == "reads after step":
            f.statement(f.call("g", loaded(f, f.read(p), U8)))
    if case == "flag kept":
        f.statement(f.call("g", f.read(x)))
    if case == "end read after":
        f.statement(f.call("g", loaded(f, f.read(e), U8)))


def handed_on(f: Built, places: tuple[SSAValue, ...], case: str) -> list[SSAValue]:
    """What `down` hands to `g` each time round: `*p`, `*e` and each `w`; `*e` twice for
    `end read twice`, and as a `uint16_t` for `end another type`."""
    p, _, _, e, _, *more = places
    first = loaded(f, f.read(p), U8)
    kind = U16 if case == "end another type" else U8
    ends = [loaded(f, f.read(e), kind) for _ in range(2 if case == "end read twice" else 1)]
    return [first, *ends, *map(f.read, more)]


def flagged(f: Built, places: tuple[SSAValue, SSAValue], case: str) -> None:
    """`x = h != 1;`, which ends `counting_down`'s loop: `to two` tests `h != 2`, `tests
    after` `h != 0` after the steps, `tests equal` `h == 1`, `breaks` adds `if (h == 5)
    break;` before it, and `kept across the test` sets `y = k();` before it and hands `y`
    to `g` after it."""
    h, x = places
    kind = clike.held(h)
    if case == "breaks":
        with f.branch(f.binary("==", f.read(h), number(f, 5, kind))):
            f.jump(clike.BreakOp)
    kept = f.local("y", U32) if case == "kept across the test" else None
    if kept is not None:
        f.statement(f.assign(kept, f.call("k")))
    last = number(f, {"to two": 2, "tests after": 0}.get(case, 1), kind)
    f.statement(f.assign(x, f.binary("==" if case == "tests equal" else "!=", f.read(h), last)))
    if kept is not None:
        f.statement(f.call("g", f.read(kept)))


COUNTS_DOWN = {"counts by two": ("-", 2), "halves": (">>", 1)}


def stepped_down(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """`h--; e--; p++;`, the steps of `counting_down`'s loop, and `w++;` where there is a
    `w`: `counts up` steps `h++`, `counts by two` and `halves` `h -= 2` and `h >>= 1`,
    `steps by assign`, `steps by compound` and `steps down by two` write `e = e - 1`, `e
    -= 1` and `e -= 2`, and `narrow` and `by two` step `p += 2`."""
    p, _, h, e, _, *more = places
    if case in COUNTS_DOWN:
        symbol, k = COUNTS_DOWN[case]
        f.statement(f.assign(h, number(f, k, clike.held(h)), symbol))
    else:
        step(f, h, "+" if case == "counts up" else "-")
    if case == "steps by assign":
        f.statement(f.assign(e, operation(f, "-", f.read(e), number(f, 1, I64))))
    elif case in ("steps by compound", "steps down by two"):
        f.statement(f.assign(e, number(f, 2 if case == "steps down by two" else 1, I64), "-"))
    else:
        step(f, e, "-")
    if case in ("narrow", "by two"):
        f.statement(f.assign(p, number(f, 2, I64), "+"))
    else:
        step(f, p)
    for w in more:
        step(f, w)


# The test before `counting_down`'s loop and the loop, as the pass writes them.
GUARD = "    if (h != 0) {\n"
LOOP = "        for (i = 0; i < h; i++) {\n            g(p[i], p[n - i - 1]);\n        }\n    }\n"

# Cases written as the first: the flag tested after the steps, and `e` stepped by an
# assignment or a compound one.
SAME = ("tests after", "steps by assign", "steps by compound")


def counted_down(guard: str, loop: str) -> str:
    """The C `counting_down` is written as, with `guard` and `loop` its two ways to be."""
    declared = "    uint64_t h;\n    uint64_t i;\n\n"
    return declared + "    h = n >> 1;\n" + guard + loop + "    return n;\n"


@pytest.mark.parametrize(
    ("case", "written"),
    [
        ("", counted_down(GUARD, LOOP)),
        (
            "returns",
            counted_down(
                "    if (h == 0) return n;\n",
                "    for (i = 0; i < h; i++) {\n        g(p[i], p[n - i - 1]);\n    }\n",
            ),
        ),
        *[(case, counted_down(GUARD, LOOP)) for case in SAME],
        (
            "guard above",
            counted_down("    if (h > 0) {\n", LOOP),
        ),
        # A step of 2 is the index times 2, a step up or down.
        (
            "by two",
            counted_down(
                GUARD,
                "        for (i = 0; i < h; i++) {\n"
                "            g(p[i * 2], p[n - i - 1]);\n"
                "        }\n"
                "    }\n",
            ),
        ),
        (
            "steps down by two",
            counted_down(
                GUARD,
                "        for (i = 0; i < h; i++) {\n"
                "            g(p[i], p[n - i * 2 - 1]);\n"
                "        }\n"
                "    }\n",
            ),
        ),
        (
            "guard at least",
            counted_down("    if (h >= 1) {\n", LOOP),
        ),
        # Where the start is changed before or in the loop, the end is read from `e`.
        (
            "moves start",
            "    uint64_t h;\n    uint8_t *e;\n    uint64_t i;\n\n    h = n >> 1;\n"
            + GUARD
            + "        e = p + n - 1;\n"
            "        n = 0;\n"
            "        for (i = 0; i < h; i++) {\n"
            "            g(p[i], *(e - i));\n"
            "        }\n"
            "    }\n"
            "    return n;\n",
        ),
        (
            "start changes",
            "    uint64_t h;\n    uint8_t *e;\n    uint64_t i;\n\n    h = n >> 1;\n"
            + GUARD
            + "        e = p + n - 1;\n"
            "        for (i = 0; i < h; i++) {\n"
            "            g(p[i], *(e - i));\n"
            "            n = k();\n"
            "        }\n"
            "    }\n"
            "    return n;\n",
        ),
        # What the other arm of the `if` reads is never read after the loop.
        (
            "read in else",
            counted_down(
                GUARD,
                "        for (i = 0; i < h; i++) {\n"
                "            g(p[i], p[n - i - 1]);\n"
                "        }\n"
                "    } else {\n"
                "        g(*p);\n"
                "    }\n",
            ),
        ),
        # A variable stepped down and read after the loop is taken down by the count.
        (
            "end read after",
            "    uint64_t h;\n    uint8_t *e;\n    uint64_t i;\n\n    h = n >> 1;\n"
            + GUARD
            + "        e = p + n - 1;\n"
            "        for (i = 0; i < h; i++) {\n"
            "            g(p[i], *(e - i));\n"
            "        }\n"
            "        e -= h;\n"
            "        g(*e);\n"
            "    }\n"
            "    return n;\n",
        ),
        # A read after a step is of the element after the index's; a read after the loop
        # is of what the last time round left.
        (
            "reads after step",
            counted_down(
                GUARD,
                "        for (i = 0; i < h; i++) {\n"
                "            g(p[i], p[n - i - 1]);\n"
                "            g(p[i + 1]);\n"
                "        }\n"
                "    }\n",
            ),
        ),
        (
            "read after",
            counted_down(
                GUARD,
                "        for (i = 0; i < h; i++) {\n"
                "            g(p[i], p[n - i - 1]);\n"
                "        }\n"
                "        p += h;\n"
                "    }\n"
                "    g(*p);\n",
            ),
        ),
        # A variable stepped from where another kind of pointer starts, or read twice
        # where it starts from a sum, is read from where it is.
        (
            "end another type",
            "    uint64_t h;\n    uint16_t *e;\n    uint64_t i;\n\n    h = n >> 1;\n"
            + GUARD
            + "        e = p + n - 1;\n"
            "        for (i = 0; i < h; i++) {\n"
            "            g(p[i], *(e - i));\n"
            "        }\n"
            "    }\n"
            "    return n;\n",
        ),
        (
            "end read twice",
            "    uint64_t h;\n    uint8_t *e;\n    uint64_t i;\n\n    h = n >> 1;\n"
            + GUARD
            + "        e = p + n - 1;\n"
            "        for (i = 0; i < h; i++) {\n"
            "            g(p[i], *(e - i), *(e - i));\n"
            "        }\n"
            "    }\n"
            "    return n;\n",
        ),
        # With the test gone, a value set before it and read once after it is written
        # where it is read.
        (
            "kept across the test",
            counted_down(
                GUARD,
                "        for (i = 0; i < h; i++) {\n"
                "            g(p[i], p[n - i - 1]);\n"
                "            g(k());\n"
                "        }\n"
                "    }\n",
            ),
        ),
    ],
)
def test_a_loop_that_counts_the_times_left_down_to_one_is_a_for_over_an_index(
    case: str, written: str, basic: Analysis
) -> None:
    f = Built(U64)
    counting_down(f, case)
    before, text = changed(f)
    assert text.endswith(written + "}\n")
    runs = walked_runs()
    assert agrees(before, f.function, basic, runs) == len(runs)


def test_a_count_narrower_than_a_pointer_walks_it_by_one_and_is_not_added_to_its_end(
    basic: Analysis,
) -> None:
    # The index of `*(p + n - 1 - i)` would be worked out in a `uint32_t` as `n - 1 - i`.
    f = Built(U64)
    counting_down(f, "narrow by one")
    before, text = changed(f)
    assert "    uint32_t i;\n" in text
    assert "g(p[i], *(p + n - 1 - i));" in text
    runs = walked_runs()
    assert agrees(before, f.function, basic, runs) == len(runs)


@pytest.mark.parametrize(
    "case",
    [
        # The count is signed, so `h != 0` leaves it below 1 too.
        "signed",
        # Nothing before the loop shows it runs once or more.
        "in else",
        # It ends a time early or never, or is read after the loop.
        "to two",
        "counts up",
        "counts by two",
        "halves",
        "tests equal",
        "breaks",
        "flag kept",
        # The index would be worked out in a type that wraps where what it stands for
        # does not.
        "narrow",
        "other kind",
    ],
)
def test_a_loop_counted_down_otherwise_keeps_its_shape(case: str) -> None:
    f = Built(U64)
    counting_down(f, case)
    assert "for (" not in changed(f)[1]


PARTS = ("start", "test", "step")


def first_tested(f: Built, form: str, case: str = "") -> None:
    """`q = p; while (q != p + n) { g(*q); q++; } return n;`, or for a `form` other than
    `while` a `for` of the same parts: each of `n` words handed to `g` by a loop that tests
    before it runs. A `case` changes one thing: `signed` and `shown` count in an `int64_t`,
    `shown` after `if (n <= 0) return 0;`, as `tests a flag` does, `read after` gives back
    `*q`, and `parts_of` and `handing_on` say the others."""
    signed = case in ("signed", "shown", "tests a flag")
    p, n = param(f, "p", WORDS), param(f, "n", I64 if signed else U64)
    q = f.local("q", U64 if case == "counts down" else WORDS)
    t = f.local("t", WORDS) if case == "tests another" else q
    if case == "tests a flag":
        t = param(f, "t", clike.BOOL)
    if case in ("shown", "tests a flag"):
        with f.branch(f.binary("<=", f.read(n), number(f, 0, I64))):
            f.returning(number(f, 0, U64))
    if case == "tests another":
        f.statement(f.assign(q, f.read(p)))
    looped(f, form, parts_of(f, (p, n, q, t), case), partial(handing_on, f, (p, n, q, t), case))
    f.returning(loaded(f, f.read(q), U64) if case == "read after" else f.read(n))


def parts_of(
    f: Built, places: tuple[SSAValue, ...], case: str
) -> dict[str, Callable[[], SSAValue]]:
    """`q = p`, `q != p + n` and `q++`, the start, the test and the step of `first_tested`:
    `by two` ends at `p + n * 2` and steps by 2, `counts down` counts `q` from `n` down to
    0, `tests another` starts `t` at 0, tests it, and steps by `q = t`, and `tests a flag`
    tests a parameter `t` and steps by `t = q != p + n`."""
    p, n, q, t = places
    if case == "tests a flag":
        return {
            "start": lambda: f.assign(q, f.read(p)),
            "test": lambda: f.read(t),
            "step": lambda: f.assign(
                t, f.binary("!=", f.read(q), operation(f, "+", f.read(p), f.read(n)))
            ),
        }
    if case == "counts down":
        down = {"op": StringAttr("-"), "post": IntAttr(1)}
        return {
            "start": lambda: f.assign(q, f.read(n)),
            "test": lambda: f.binary("!=", f.read(q), number(f, 0, U64)),
            "step": lambda: f.add(clike.StepOp(operands=[q], properties=down, result_types=[U64])),
        }
    by = 2 if case == "by two" else 1

    def end() -> SSAValue:
        times = f.read(n) if by == 1 else operation(f, "*", f.read(n), number(f, by, U64))
        return operation(f, "+", f.read(p), times)

    def start() -> SSAValue:
        return f.assign(q, f.read(p)) if t is q else f.assign(t, number(f, 0, WORDS))

    def stepped() -> SSAValue:
        return f.add(compound(q, "+", number(f, by, U64))) if t is q else f.assign(q, f.read(t))

    return {"start": start, "test": lambda: f.binary("!=", f.read(t), end()), "step": stepped}


def handing_on(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """`g(*q);`, the body of the loop of `first_tested`: `breaks` and `continues` do so
    first where `n` is 3, `counts down` hands on `*p` and steps `p`, `tests a flag` steps
    `q`, and `tests another` sets `t = q + 1` after it."""
    p, n, q, t = places
    if case in ("breaks", "continues"):
        with f.branch(f.binary("==", f.read(n), number(f, 3, U64))):
            f.jump(clike.BreakOp if case == "breaks" else clike.ContinueOp)
    f.statement(f.call("g", loaded(f, f.read(p if case == "counts down" else q), U64)))
    if case in ("counts down", "tests a flag"):
        step(f, p if case == "counts down" else q)
    if case == "tests another":
        f.statement(f.assign(t, operation(f, "+", f.read(q), number(f, 1, U64))))


def looped(
    f: Built, form: str, parts: dict[str, Callable[[], SSAValue]], body: Callable[[], None]
) -> None:
    """`start; while (test) { body; step; }`, the same as a `do`, or a `for` of the same
    parts: one whose name ends `form` is left out of the `for`, a start for a statement
    before it and a step for the last in its body."""
    if form in ("while", "do"):
        f.statement(parts["start"]())
        with (f.loop if form == "while" else f.repeat)(parts["test"]()):
            body()
            f.statement(parts["step"]())
        return
    if form.endswith("start"):
        f.statement(parts["start"]())
    made = [Region() if form.endswith(name) else f.region(part()) for name, part in parts.items()]
    inner = Block()
    with f.inside(inner):
        body()
        if form.endswith("step"):
            f.statement(parts["step"]())
    f.block.add_op(clike.ForOp(regions=[*made, Region(inner)]))


@pytest.mark.parametrize("form", ["while", "for"])
@pytest.mark.parametrize(
    ("case", "written"),
    [
        ("", "    for (i = 0; i < n; i++) {\n        g(p[i]);\n    }\n    return n;\n"),
        ("by two", "    for (i = 0; i < n; i++) {\n        g(p[i * 2]);\n    }\n    return n;\n"),
        ("counts down", "    for (i = 0; i < n; i++) {\n        g(p[i]);\n    }\n    return n;\n"),
        (
            "shown",
            "    if (n <= 0) return 0;\n"
            "    for (i = 0; i < n; i++) {\n        g(p[i]);\n    }\n    return n;\n",
        ),
        (
            "read after",
            "    q = p;\n    for (i = 0; i < n; i++) {\n        g(q[i]);\n    }\n"
            "    q += n;\n    return *q;\n",
        ),
    ],
)
def test_a_loop_that_tests_first_goes_round_an_unsigned_count_or_one_shown_above_zero(
    case: str, written: str, form: str, basic: Analysis
) -> None:
    f = Built(U64)
    first_tested(f, form, case)
    before, text = changed(f)
    assert text.endswith("i;\n\n" + written + "}\n")
    runs = walked_runs()
    assert agrees(before, f.function, basic, runs) == len(runs)


@pytest.mark.parametrize("form", ["while", "for"])
@pytest.mark.parametrize("case", ["signed", "tests another", "tests a flag", "breaks", "continues"])
def test_a_loop_that_tests_first_and_is_no_walk_is_left_as_it_was(case: str, form: str) -> None:
    # A signed count may be below 0, where the loop does not end and a `for` never runs;
    # and what the loop sets says nothing yet where it is first tested.
    f = Built(U64)
    first_tested(f, form, case)
    before, text = changed(f)
    assert text == Writer(before, cplusplus=False).text({})


@pytest.mark.parametrize("form", ["do", *(f"for without {part}" for part in PARTS)])
def test_a_do_that_may_have_no_turns_and_a_for_with_a_part_left_out_are_left_as_they_were(
    form: str,
) -> None:
    f = Built(U64)
    first_tested(f, form)
    before, text = changed(f)
    assert text == Writer(before, cplusplus=False).text({})


# Tables in read-only data

# `classify`'s table in the x86 basic program at -O2, which gcc made of its `switch` and
# named `CSWTCH.6`: what each case gives, and -1 for the one the default covers.
CSWTCH = "{10, 21, 32, 43, 54, 65, 0xffffffff, 87}"
TABLE = 0x102040
TABLE_BYTES = clike.ArrayType(U8, IntAttr(32))
# Where each case reads a table instead: in data a program may write (`.dynamic`, whose
# bytes the file holds), after the table's first element, which has no name, in code,
# which nothing writes and whose bytes are more than the longest table, and where the C
# library's `_IO_stdin_used` is, a number then zeros.
ELSEWHERE = {
    "written": 0x103DC0, "unnamed": TABLE + 4, "too long": 0x101080,
    "zeros at the end": 0x102000, "all zeros": 0x102004,
}  # fmt: skip
# The type of the numbers each case reads instead of `uint32_t`.
KINDS = {"too long": U8, "of pointers": clike.PointerType(U32)}
# Each case's test of the index before a read of the table, `x > 7 ? -1 : t[x]`, and
# whether the table is read where it holds.
GUARDS = {
    "at most": ("<=", 7, True), "below": ("<", 8, True), "at least": (">=", 8, False),
    "fewer": (">", 3, False), "unnamed": (">", 6, False), "wrong arm": (">", 7, True),
    "twice": (">", 3, False), "never below": ("<", 0, True),
}  # fmt: skip
# Each case that works out the index from a number instead, `t[x & 7]`, and how.
MASKS = {
    "masked": ("&", 7), "past the segment": ("&", 0xFF), "too long": ("&", 0x4FF),
    "masked by all": ("&", -1), "or": ("|", 7), "zeros at the end": ("&", 1),
    "all zeros": ("&", 0),
}  # fmt: skip
# What the table is declared as in each case that declares it.
DECLARED = {
    "": f"CSWTCH_6[8] = {CSWTCH}",
    "at most": f"CSWTCH_6[8] = {CSWTCH}",
    "below": f"CSWTCH_6[8] = {CSWTCH}",
    "at least": f"CSWTCH_6[8] = {CSWTCH}",
    "masked": f"CSWTCH_6[8] = {CSWTCH}",
    "fewer": "CSWTCH_6[4] = {10, 21, 32, 43}",
    "unnamed": "DAT_00102044[7] = {21, 32, 43, 54, 65, 0xffffffff, 87}",
    "twice": f"CSWTCH_6[8] = {CSWTCH}",
    "zeros at the end": "_IO_stdin_used[2] = {0x20001}",
    "all zeros": "DAT_00102004[1] = {0}",
}
UNDECLARED = [
    "signed", "another index", "wrong arm", "never below", "unguarded", "masked by all",
    "or", "written", "past the segment", "too long", "of pointers", "one unbounded",
    "address taken", "another type",
]  # fmt: skip


def entry(f: Built, index: SSAValue, case: str, kind: Attribute = U32) -> SSAValue:
    """`((uint32_t *)0x102040)[index]`, or of another table or type, as a place."""
    if case in MASKS:
        symbol, by = MASKS[case]
        index = operation(f, symbol, index, number(f, by, index.type))
    elements = cast(f, number(f, ELSEWHERE.get(case, TABLE), U64), clike.PointerType(kind))
    return f.add(
        clike.SubscriptOp(operands=[elements, index], result_types=[clike.LValueType(kind)])
    )


def guarded_by(f: Built, x: SSAValue, value: SSAValue, case: str) -> SSAValue:
    """`value` where `x` is in the table, by the case's test, and -1 where it is not."""
    symbol, limit, holds = GUARDS.get(case, (">", 7, False))
    test = operation(f, symbol, f.read(x), number(f, limit, clike.held(x)))
    other = number(f, 0xFFFFFFFF, U32)
    return choice(f, test, (value, other) if holds else (other, value), U32)


def looked_up(f: Built, case: str) -> None:
    """`return x > 7 ? -1 : ((uint32_t *)0x102040)[x];`, the lookup gcc made of
    `classify`'s `switch`, with the case's other test, index or table."""
    x, y = param(f, "x", I32 if case == "signed" else U32), param(f, "y", U32)
    index = f.read(y if case == "another index" else x)
    place = entry(f, index, case, KINDS.get(case, U32))
    if case == "address taken":
        made = clike.AddrOp(operands=[place], result_types=[clike.PointerType(U32)])
        found = cast(f, f.add(made), U32)
    else:
        found = f.read(place) if case not in KINDS else cast(f, f.read(place), U32)
    if case in MASKS or case == "unguarded":
        f.returning(found)
        return
    value = guarded_by(f, x, found, case)
    if case in ("twice", "one unbounded", "another type"):
        kind = U16 if case == "another type" else U32
        bounded = "unguarded" if case == "one unbounded" else "masked"
        other = cast(f, f.read(entry(f, f.read(x), bounded, kind)), U32)
        value = operation(f, "+", value, other)
    f.returning(value)


@pytest.mark.parametrize("case", [*DECLARED, *UNDECLARED])
def test_a_table_in_read_only_data_read_at_bounded_indices_is_declared_with_its_numbers(
    case: str, basic: Analysis
) -> None:
    f = Built(U32)
    looked_up(f, case)
    before = f.function.clone()
    text = f.printed(*WRITING, context=SimpleNamespace(analysis=basic))
    declared = f"    static const uint32_t {DECLARED.get(case, '')};\n"
    assert (declared in text) == (case in DECLARED) and ("static" in text) == (case in DECLARED)
    if case in DECLARED:
        name = DECLARED[case].partition("[")[0]
        assert f"{name}[x" in text and "*)0x" not in text
        table = ELSEWHERE.get(case, TABLE)
        numbers = [op.value.data for op in f.function.walk() if isinstance(op, clike.ConstOp)]
        assert table not in numbers, "the number the table was read through is taken away"
        runs = [given((x, 0)) for x in range(12)]
        assert agrees(before, f.function, basic, runs) == len(runs)


# How the branches before a read of the table bound its index in each case, and the cases
# where they do not.
BRANCHED = ["left", "an arm", "the other arm", "an outer arm", "left a loop", "a label before"]
UNBRANCHED = ["set between", "a label", "the wrong way", "stays", "another index"]


def lookup(f: Built, x: SSAValue, y: SSAValue, asked: bool = False) -> None:
    """`y = ((uint32_t *)0x102040)[x];`, where `asked` under `if (y)`."""
    with f.branch(f.read(y)) if asked else contextlib.nullcontext():
        f.statement(f.assign(y, f.read(entry(f, f.read(x), "in an `if`"))))


def arms_of(f: Built, x: SSAValue, y: SSAValue, case: str) -> tuple[Callable[[], None], ...]:
    """What the case's `if` does where its test holds, and where it does not."""

    def stay() -> None:
        f.statement(f.assign(y, number(f, 1, U32)))

    def leave() -> None:
        f.returning(number(f, 0xFFFFFFFF, U32))

    look = partial(lookup, f, x, y)
    return {
        "an arm": (look, stay), "the other arm": (stay, look), "stays": (stay, stay),
        "an outer arm": (partial(look, True), stay),
        "left a loop": (partial(f.jump, clike.BreakOp), stay),
    }.get(case, (leave, stay))  # fmt: skip


def looked_up_past(f: Built, case: str) -> None:
    """`if (x > 7) return -1; else y = 1; y = y; y = ((uint32_t *)0x102040)[x]; return y;`,
    with the lookup in an arm of the `if`, in a loop that the `if` ends by `break`, or with
    what else the case says."""
    x, y = param(f, "x", U32), param(f, "y", U32)
    if case == "a label before":
        f.label("L1")
    once = operation(f, "==", f.read(y), number(f, 1, U32)) if case == "left a loop" else None
    with contextlib.nullcontext() if once is None else f.loop(once):
        symbol = "<=" if case in ("an arm", "an outer arm", "the wrong way") else ">"
        tested = f.read(y if case == "another index" else x)
        two_way(f, operation(f, symbol, tested, number(f, 7, U32)), *arms_of(f, x, y, case))
        f.statement(f.assign(x if case == "set between" else y, f.read(y)))
        if case == "a label":
            f.label("L1")
        if "arm" not in case:
            lookup(f, x, y)
    f.returning(f.read(y))


@pytest.mark.parametrize("case", [*BRANCHED, *UNBRANCHED])
def test_a_table_read_where_an_if_before_bounds_the_index_is_declared(
    case: str, basic: Analysis
) -> None:
    f = Built(U32)
    looked_up_past(f, case)
    before = f.function.clone()
    text = f.printed(*WRITING, context=SimpleNamespace(analysis=basic))
    assert ("CSWTCH_6[8] = " in text) == (case in BRANCHED)
    if case in BRANCHED:
        assert "CSWTCH_6[x]" in text
        runs = [given((x, y)) for x in range(12) for y in range(3)]
        assert agrees(before, f.function, basic, runs) == len(runs)


def global_at(f: Built, address: int | None = TABLE, kind: Attribute = TABLE_BYTES) -> SSAValue:
    """A global of the program, or, with no address, a name that is none of its."""
    properties: dict[str, Attribute] = {"text": StringAttr("CSWTCH.6")}
    if address is not None:
        properties["address"] = IntAttr(address)
    return f.add(clike.NameOp(properties=properties, result_types=[clike.LValueType(kind)]))


def start_of(f: Built, place: SSAValue) -> SSAValue:
    """What a name stands for, as a number: an array's name is where it begins."""
    return cast(f, f.read(place), U64)


# The ways to write where a table is, and the address each is where that is sure.
WRITTEN: dict[str, tuple[Callable[[Built], SSAValue], int | None]] = {
    "a number": (lambda f: number(f, TABLE, U64), TABLE),
    "an array's name": (lambda f: start_of(f, global_at(f)), TABLE),
    "the address of a number": (
        lambda f: f.add(
            clike.AddrOp(operands=[global_at(f, kind=U32)], result_types=[clike.PointerType(U32)])
        ),
        TABLE,
    ),
    "past the start": (
        lambda f: operation(f, "+", start_of(f, global_at(f)), number(f, 4, U64)),
        TABLE + 4,
    ),
    "before the start": (
        lambda f: operation(f, "-", start_of(f, global_at(f)), number(f, 4, U64)),
        None,
    ),
    "past it by any number": (
        lambda f: operation(f, "+", start_of(f, global_at(f)), f.read(param(f, "y", U64))),
        None,
    ),
    "elements past it": (
        lambda f: operation(
            f, "+", cast(f, number(f, TABLE, U64), clike.PointerType(U32)), number(f, 1, U64)
        ),
        None,
    ),
    "what a global holds": (lambda f: start_of(f, global_at(f, kind=U64)), None),
    "what is no global": (lambda f: start_of(f, global_at(f, None)), None),
}


@pytest.mark.parametrize("how", WRITTEN)
def test_where_a_table_is_may_be_written_in_several_ways(how: str) -> None:
    write, address = WRITTEN[how]
    assert address_of(write(Built())) == address


@pytest.mark.parametrize("name", ["$d", "2nd.table", ""])
def test_a_table_is_named_by_its_address_where_its_name_is_no_c_name(name: str) -> None:
    """An assembler's marker, a name C cannot have, and none."""
    program: Any = SimpleNamespace(name_at=lambda address: name or None)
    assert table_name(program, 0x100046C) == "DAT_0100046c"


# The corpus

# What the pass finds in each program, every one of which a test of `basic.c`, `data.c`
# or `wide.c` would name: the larger of each two of an array's elements, the swap that
# reverses a string, the rotation `rotl` computes, and the count of ones of `popcount`,
# whose loop the compiler made one count.
# Each was read: `max_of`, `reverse`, `rotl` and `popcount`, and where the compiler put a
# copy of one into `main`. For AArch64 a count of ones is a sum of the counts of each
# byte: one count in `popcount`, and eight counts of a byte in the copy in `main`, whose
# lowest byte the compiler worked out from `argc`. The four counts of leading zeros are
# in the division of 128-bit numbers that zig's runtime links in; on x86 the one that
# libgcc links in finds the highest one of the divisor's top word with `bsr`, whose loop
# is a count of leading zeros taken from 63. For AArch64, `main`'s copy of `reverse` is
# put back as a call of it, and its swap goes with it. At -O0, `max_of` keeps the larger
# in its variable by an `if`. In `total_name_length` and `reverse` the compiler walked
# the arrays by pointers or counted the times left down, and each loop is the `for` over
# an index it was; at -O0 they keep their index. At -O2 on x86 and at -O1 on AArch64,
# `classify` reads what its `switch` gives from a table where its number is at most 7,
# and the table is declared.
FOUND = {
    "elf-x86_64/basic.O2": {"table": 1},
    "elf-aarch64/basic.O1": {"table": 1},
    "elf-x86_64/data.O0": {"max": 1, "swap": 1},
    "elf-x86_64/data.O2": {"max": 3, "swap": 1, "for": 2},
    "elf-aarch64/data.O1": {"max": 1, "swap": 1, "for": 2},
    "elf-x86_64/wide.O0": {"rotl": 1, "popcount": 1, "clz": 1, "fnv1a32": 1},
    "elf-x86_64/wide.O2": {"rotl": 2, "popcount": 1, "clz": 1, "fnv1a32": 1},
    "elf-aarch64/wide.O1": {"rotl": 2, "popcount": 9, "clz": 4, "fnv1a32": 1, "for": 1},
}


def answers(seed: int) -> Answer:
    """Inputs made up from the test and what is asked: a pointer near one place, and
    on every other test small numbers, as counts and sizes are."""

    def answer(key: tuple[Any, ...], kind: Any) -> int:
        text = repr((seed, key)).encode()
        made = zlib.crc32(text) << 32 | zlib.crc32(text[::-1])
        if kind[2]:
            return 0x5000_0000 + (made & 0xFFF0)
        return made % 40 if seed % 2 else made

    return answer


def raised(analysis: Analysis, entry: int) -> tuple[clike.FuncOp, clike.FuncOp]:
    """A function raised to C as far as the passes `WRITING`, and a copy of it after them.
    The signature it was found to have is stored for its callers, as `ouro decompile`
    stores it."""
    pipeline = PassPipeline(emitter="c-abstract")
    steps = pipeline.steps()
    context = FunctionContext(analysis, entry, pipeline.given())
    module = pipeline.begin(context)
    for step in steps[: steps.index(WRITING[0])]:
        registry.get("passes", step).apply(module, context)
    if (signature := context.notes.get("signature")) is not None:
        analysis.program.set_function(entry, signature=json.dumps(signature))
    after = module.clone()
    for step in WRITING:
        registry.get("passes", step).apply(after, context)
    after.verify()
    functions = (next(op for op in m.ops if isinstance(op, clike.FuncOp)) for m in (module, after))
    return next(functions), next(functions)


def found_in(function: clike.FuncOp) -> Counter[str]:
    return Counter(
        op.abstraction.data if isinstance(op, cs.ApplyOp) else "swap"
        for op in function.walk()
        if isinstance(op, cs.ApplyOp | cs.SwapOp)
    )


def fors(function: clike.FuncOp) -> int:
    return sum(isinstance(op, clike.ForOp) for op in function.walk())


def tables_in(function: clike.FuncOp) -> int:
    return sum(isinstance(op, clike.LocalOp) and op.constant is not None for op in function.walk())


def checked(analysis: Analysis) -> tuple[Counter[str], int]:
    """What the pass `abstractions` finds in a program's functions, raised callee first as
    `ouro decompile` raises them, and how many runs of them end the same before it
    and after."""
    found: Counter[str] = Counter()
    told = 0
    for entry in callee_first(analysis):
        function = analysis.program.function_at(entry)
        if function is None or function.thunk is not None:
            continue
        before, after = raised(analysis, entry)
        changes = {"for": fors(after) - fors(before), "table": tables_in(after)}
        found += found_in(after) + Counter(changes)
        told += agrees(before, after, analysis, map(answers, range(12)))
    return found, told


@pytest.mark.parametrize(("program", "wanted"), FOUND.items(), ids=list(FOUND))
def test_the_abstractions_a_corpus_program_has_change_no_answer_it_gives(
    program: str, wanted: dict[str, int], tmp_path: Path
) -> None:
    with analysed(tmp_path, CORPUS / program) as analysis:
        found, told = checked(analysis)
    assert dict(found) == wanted
    assert told > 0
