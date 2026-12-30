"""The passes over C's syntax tree, on functions built by hand."""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from functools import partial
from types import SimpleNamespace
from typing import Any, cast

import pytest
from tests.unit.test_c_printer import GLOBALS, into_a_global, turned_over
from xdsl.dialects import func, scf
from xdsl.dialects.builtin import (
    ArrayAttr,
    DenseArrayBase,
    IndexType,
    IntAttr,
    ModuleOp,
    StringAttr,
    i32,
    i64,
)
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

import ouroboros.abi.printf as printf
from ouroboros.codegen.c_writer import CHighPrinter, CWriter, CxxWriter
from ouroboros.core.registry import registry
from ouroboros.dialects import clike, high
from ouroboros.dialects.pcode import ConstOp, LoadOp, ReturnOp, StoreOp, compute, int_type
from ouroboros.dialects.upstream import IndexCastUIOp
from ouroboros.passes.clike.liveness import Lives, unset_at
from ouroboros.passes.clike.numbers import fit
from ouroboros.passes.clike.operators import keeps_every, straight
from ouroboros.passes.context import FunctionContext
from ouroboros.sleigh.types import OPCODE_NUMBERS

U32 = clike.IntType.of(32)
VOID = clike.VoidType()
COMPARES = ("<", "<=", ">", ">=", "==", "!=", "&&", "||")


class Built:
    """A `clike.func` made a statement at a time."""

    def __init__(self, returns: Attribute = VOID) -> None:
        self.body = Block()
        properties = {"sym_name": StringAttr("f"), "returns": returns}
        self.function = clike.FuncOp(properties=properties, regions=[Region(self.body)])
        self.block = self.body
        self.expression = Block()

    def local(self, name: str, kind: Attribute = U32) -> SSAValue:
        made = clike.LocalOp(
            properties={"sym_name": StringAttr(name)},
            regions=[Region()],
            result_types=[clike.LValueType(kind)],
        )
        self.body.add_op(made)
        return made.result

    def add(self, op: Operation) -> SSAValue:
        self.expression.add_op(op)
        return op.results[0]

    def read(self, place: SSAValue) -> SSAValue:
        return self.add(clike.ReadOp(operands=[place], result_types=[clike.held(place)]))

    def const(self, value: int, kind: Attribute = U32) -> SSAValue:
        return self.add(clike.ConstOp(properties={"value": IntAttr(value)}, result_types=[kind]))

    def deref(self, pointer: SSAValue) -> SSAValue:
        return self.add(
            clike.DerefOp(operands=[self.read(pointer)], result_types=[clike.LValueType(U32)])
        )

    def binary(self, symbol: str, lhs: SSAValue, rhs: SSAValue) -> SSAValue:
        properties = {"op": StringAttr(symbol)}
        kind = clike.BOOL if symbol in COMPARES else U32
        return self.add(
            clike.BinaryOp(operands=[lhs, rhs], properties=properties, result_types=[kind])
        )

    def call(self, callee: str, *arguments: SSAValue) -> SSAValue:
        properties = {"callee": StringAttr(callee)}
        return self.add(
            clike.CallOp(operands=[arguments], properties=properties, result_types=[U32])
        )

    def unary(self, symbol: str, operand: SSAValue) -> SSAValue:
        properties = {"op": StringAttr(symbol)}
        kind = clike.BOOL if symbol == "!" else U32
        return self.add(
            clike.UnaryOp(operands=[operand], properties=properties, result_types=[kind])
        )

    def select(self, test: SSAValue, then: SSAValue, otherwise: SSAValue) -> SSAValue:
        return self.add(clike.SelectOp(operands=[test, then, otherwise], result_types=[U32]))

    def assign(self, place: SSAValue, value: SSAValue, op: str = "") -> SSAValue:
        """`place = value`, or `place op= value`."""
        properties = {"op": StringAttr(op)}
        kind = clike.held(place)
        return self.add(
            clike.AssignOp(operands=[place, value], properties=properties, result_types=[kind])
        )

    def region(self, value: SSAValue) -> Region:
        """What was made since the last region, ending in `value`."""
        self.expression.add_op(clike.YieldOp(operands=[value]))
        made = Region(self.expression)
        self.expression = Block()
        return made

    def statement(self, value: SSAValue) -> None:
        self.block.add_op(clike.ExprOp(regions=[self.region(value)]))

    def jump(self, kind: type[clike.BreakOp | clike.ContinueOp]) -> None:
        self.block.add_op(kind())

    def leap(self, label: str, to: SSAValue | None = None) -> None:
        """`goto label;`, or `goto *to;` where the label has no name."""
        regions = [Region() if to is None else self.region(to)]
        self.block.add_op(clike.GotoOp(properties={"label": StringAttr(label)}, regions=regions))

    def label(self, name: str) -> None:
        self.block.add_op(clike.LabelOp(properties={"label": StringAttr(name)}))

    def returning(self, value: SSAValue | None = None) -> None:
        made = Region() if value is None else self.region(value)
        self.block.add_op(clike.ReturnOp(regions=[made]))

    @contextmanager
    def inside(self, block: Block) -> Generator[None]:
        outer, self.block = self.block, block
        yield
        self.block = outer

    @contextmanager
    def loop(self, test: SSAValue) -> Generator[None]:
        """`while (test)`, whose body is what is made inside the `with`."""
        cond = self.region(test)
        body = Block()
        with self.inside(body):
            yield
        self.block.add_op(clike.WhileOp(regions=[cond, Region(body)]))

    @contextmanager
    def repeat(self, test: SSAValue) -> Generator[None]:
        """`do ... while (test)`, whose body is what is made inside the `with`."""
        cond = self.region(test)
        body = Block()
        with self.inside(body):
            yield
        self.block.add_op(clike.DoOp(regions=[Region(body), cond]))

    @contextmanager
    def branch(self, test: SSAValue) -> Generator[None]:
        """`if (test)`, whose arm is what is made inside the `with`."""
        cond = self.region(test)
        then = Block()
        with self.inside(then):
            yield
        self.block.add_op(clike.IfOp(regions=[cond, Region(then), Region(Block())]))

    def printed(self, *passes: str, context: object = None) -> str:
        module = ModuleOp([self.function])
        for name in passes:
            registry.get("passes", name).apply(module, cast(Any, context))
        module.verify()
        return CWriter(self.function).text()


def test_an_assignment_that_reads_its_place_is_compound() -> None:
    f = Built()
    x, y, z = f.local("x"), f.local("y"), f.local("z")
    p = f.local("p", clike.PointerType(U32))
    f.statement(f.assign(x, f.binary("+", f.read(x), f.read(y))))
    f.statement(f.assign(x, f.binary("*", f.read(y), f.read(x))))
    # Only an operator whose sides can change places takes the place from the right.
    f.statement(f.assign(x, f.binary("-", f.read(y), f.read(x))))
    # (x + y) - z is x + (y - z), and (x - y) + z is not x - (y + z).
    f.statement(f.assign(x, f.binary("-", f.binary("+", f.read(x), f.read(y)), f.read(z))))
    f.statement(f.assign(x, f.binary("+", f.binary("-", f.read(x), f.read(y)), f.read(z))))
    f.statement(f.assign(x, f.binary("+", f.read(x), f.const(1))))
    f.statement(f.assign(x, f.binary("-", f.read(x), f.const(1))))
    # Two places worked out alike are one place.
    f.statement(f.assign(f.deref(p), f.binary("+", f.read(f.deref(p)), f.const(1))))
    f.statement(f.assign(f.deref(p), f.binary("+", f.read(f.deref(x)), f.const(1))))
    # A step whose value is read comes first.
    f.statement(f.assign(y, f.assign(x, f.binary("+", f.read(x), f.const(1)))))
    assert f.printed("operators").split("\n\n")[1] == (
        "    x += y;\n"
        "    x *= y;\n"
        "    x = y - x;\n"
        "    x += y - z;\n"
        "    x = x - y + z;\n"
        "    x++;\n"
        "    x--;\n"
        "    (*p)++;\n"
        "    *p = *x + 1;\n"
        "    y = ++x;\n"
        "}\n"
    )


def test_a_choice_of_a_truth_and_0_or_1_is_and_or_or() -> None:
    f = Built()
    x, y, z = f.local("x"), f.local("y"), f.local("z")

    def less() -> SSAValue:
        return f.binary("<", f.read(y), f.read(z))

    f.statement(f.assign(x, f.select(f.read(y), f.const(1), less())))
    f.statement(f.assign(x, f.select(f.read(y), f.const(0), less())))
    f.statement(f.assign(x, f.select(less(), less(), f.const(0))))
    f.statement(f.assign(x, f.select(less(), less(), f.const(1))))
    # A choice of a number is left as it is.
    f.statement(f.assign(x, f.select(f.read(y), f.const(0), f.read(z))))
    # A `!` goes into what it turns over where that makes no other.
    f.statement(f.assign(x, f.unary("!", f.binary("||", less(), f.unary("!", f.read(z))))))
    f.statement(f.assign(x, f.unary("!", f.binary("&&", less(), f.read(z)))))
    f.statement(f.assign(x, f.unary("!", f.binary("||", less(), f.unary("~", f.read(z))))))
    assert f.printed("operators").split("\n\n")[1] == (
        "    x = y || y < z;\n"
        "    x = !y && y < z;\n"
        "    x = y < z && y < z;\n"
        "    x = y >= z || y < z;\n"
        "    x = y ? 0 : z;\n"
        "    x = y >= z && z;\n"
        "    x = !(y < z && z);\n"
        "    x = !(y < z || ~z);\n"
        "}\n"
    )


def jumping(f: Built, test: SSAValue, kind: type[clike.BreakOp | clike.ContinueOp]) -> None:
    """`if (test) break;` or `if (test) continue;`."""
    with f.branch(f.read(test)):
        f.jump(kind)


def guard(f: Built, x: SSAValue, y: SSAValue) -> None:
    """`if (x >= 10) { y = 1; break; }`."""
    with f.branch(f.binary(">=", f.read(x), f.const(10))):
        f.statement(f.assign(y, f.const(1)))
        f.jump(clike.BreakOp)


def counting(
    stop: type[clike.BreakOp | clike.ContinueOp] | None = None, tested: bool = True
) -> Built:
    """`x = 0; while (x < 10) { y += x; x++; }`, perhaps with a jump or another test."""
    f = Built()
    x, y = f.local("x"), f.local("y")
    f.statement(f.assign(x, f.const(0)))
    with f.loop(f.binary("<", f.read(x if tested else y), f.const(10))):
        if stop is not None:
            jumping(f, y, stop)
        f.statement(f.assign(y, f.binary("+", f.read(y), f.read(x))))
        f.statement(f.assign(x, f.binary("+", f.read(x), f.const(1))))
    return f


def test_a_loop_with_a_start_a_test_and_a_step_is_a_for() -> None:
    work = "        y += x;\n    }\n}\n"
    assert (
        counting().printed("operators", "loops").endswith("    for (x = 0; x < 10; x++) {\n" + work)
    )
    assert (
        counting(clike.BreakOp)
        .printed("operators", "loops")
        .endswith("    for (x = 0; x < 10; x++) {\n        if (y) break;\n" + work)
    )
    # A `continue` would leave out the step, and a test that does not read the
    # counter does not count.
    for f in (counting(clike.ContinueOp), counting(tested=False)):
        assert "for (" not in f.printed("operators", "loops")


def ended_at(start: int | None, symbol: str = "!=", kind: Attribute = U32, by: int = 1) -> Built:
    """`x = start; do { x = x + 1; y = y + 1; } while (x != 7);`, with the start left out for
    None, the test one of another `symbol`, and the step `by` another number, or by `y` for 0."""
    f = Built()
    x, y = f.local("x", kind), f.local("y")
    if start is not None:
        f.statement(f.assign(x, f.const(start, kind)))
    with f.repeat(f.binary(symbol, f.read(x), f.const(7, kind))):
        f.statement(f.assign(x, f.binary("+", f.read(x), f.const(by, kind) if by else f.read(y))))
        f.statement(f.assign(y, f.binary("+", f.read(y), f.const(1))))
    return f


def test_a_loop_whose_test_holds_of_its_start_is_tested_first() -> None:
    passes = ("operators", "loops")
    assert "    for (x = 0; x != 7; x++) {\n        y++;\n    }\n" in ended_at(0).printed(*passes)
    assert "for (x = 0; x < 7; x += 2) {" in ended_at(0, "<", by=2).printed(*passes)
    # The number may be written without its sign, and is read as its type says.
    signed = clike.IntType.of(32, True)
    for start in (-1, 0xFFFFFFFF):
        assert "x < 7; x++)" in ended_at(start, "<", signed).printed(*passes)
    # A step by what the loop changes stays before that.
    assert "        x += y;\n        y++;\n" in ended_at(0, by=0).printed(*passes)
    # The test fails of the start, which may be a large number, or nobody knows the start.
    for f in (ended_at(7), ended_at(9, "<"), ended_at(0xFFFFFFFF, "<"), ended_at(None)):
        text = f.printed(*passes)
        assert "    do {\n" in text and "for (" not in text


LOOPING: dict[str, Callable[[Built], AbstractContextManager[None]]] = {
    "while": lambda f: f.loop(f.call("t")),
    "do": lambda f: f.repeat(f.call("t")),
    "for": lambda f: each(f, f.region(f.call("s"))),
}


def leap_in(f: Built, case: str) -> None:
    """`if (h()) goto L1;`, or that where the case says."""
    if case in ("in an inner loop", "in both"):
        with f.loop(f.call("t")), f.branch(f.call("h")):
            f.leap("L1")
    if case == "in a switch":
        with f.inside(Block()):
            f.leap("L1")
            arm = f.block
        regions = [f.region(f.call("h")), Region(Block()), [Region(arm)]]
        f.block.add_op(
            clike.SwitchOp(properties={"values": ArrayAttr([IntAttr(0)])}, regions=regions)
        )
    if case == "out of the loop":
        with f.branch(f.call("h")):
            f.leap("L2")
    if case in ("", "in both", "out of the loop", "work after the label"):
        with f.branch(f.call("h")):
            f.leap("L1")


def ending_early(kind: str, case: str) -> Built:
    """A loop whose turns are `if (h()) goto L1; g(); L1:;`, or that and what the case says."""
    f = Built()
    with LOOPING[kind](f):
        leap_in(f, case)
        f.statement(f.call("g"))
        f.label("L1")
        if case == "work after the label":
            f.statement(f.call("g"))
    if case == "out of the loop":
        f.label("L2")
    return f


@pytest.mark.parametrize("kind", LOOPING)
def test_a_jump_to_the_end_of_its_loop_is_a_continue(kind: str) -> None:
    text = ending_early(kind, "").printed("loops")
    assert "        if (h()) continue;\n        g();\n    }" in text and "L1" not in text
    text = ending_early(kind, "in a switch").printed("loops")
    assert "        case 0:\n            continue;\n" in text and "L1" not in text
    text = ending_early(kind, "out of the loop").printed("loops")
    assert "        if (h()) goto L2;\n        if (h()) continue;\n        g();\n    }" in text
    # `continue` in an inner loop goes on with that, and the label stays for its jump.
    text = ending_early(kind, "in both").printed("loops")
    assert "            if (h()) goto L1;\n        }\n        if (h()) continue;\n" in text
    assert "        g();\n    L1:;\n    }" in text
    for case in ("in an inner loop", "work after the label"):
        assert ending_early(kind, case).printed("loops") == ending_early(kind, case).printed()


def summing(case: str = "") -> Built:
    """`x = 0; y = 0; while (x < 10) { t = g(x); x = x + 1; y = y + t; }`: the step of
    `x` a statement before the end, and its start one before the loop. `case` puts in what
    keeps either where it is: a read of `x` after the step ("read after"), a `break`
    after it ("leaves after"), a step from or by `y`, which is set after it ("steps from
    y", "steps by y"), the address of `x` taken ("address taken"), a start that is no
    number ("starts from y") or a read of `x` after the start ("read between"); or else
    a step of a variable the test does not read after the step of `x` ("two steps"), or a
    step down ("counts down")."""
    f = Built()
    x, y, t, z = f.local("x"), f.local("y"), f.local("t"), f.local("z")
    f.statement(f.assign(x, f.read(y) if case == "starts from y" else f.const(0)))
    f.statement(f.assign(y, f.read(x) if case == "read between" else f.const(0)))
    with f.loop(f.binary("<", f.read(x), f.const(10))):
        if case == "address taken":
            given = f.add(clike.AddrOp(operands=[x], result_types=[clike.PointerType(U32)]))
        else:
            given = f.read(x)
        f.statement(f.assign(t, f.call("g", given)))
        by = f.read(y) if case == "steps by y" else f.const(1)
        step = "-" if case == "counts down" else "+"
        f.statement(f.assign(x, f.binary(step, f.read(y if case == "steps from y" else x), by)))
        if case == "two steps":
            f.statement(f.assign(z, f.binary("+", f.read(z), f.const(1))))
        added = f.read(x if case == "read after" else t)
        f.statement(f.assign(y, f.binary("+", f.read(y), added)))
        if case == "leaves after":
            jumping(f, y, clike.BreakOp)
    return f


def test_a_step_and_a_start_nothing_else_touches_move_to_where_a_for_has_them() -> None:
    """The step goes last, so that what was worked out before it is written where it is
    read; and a start that is a number goes just before the loop."""
    passes = ("copies", "operators", "loops")
    loop = "    for (x = 0; x < 10; x++) {\n        "
    assert summing().printed(*passes).endswith("    y = 0;\n" + loop + "y += g(x);\n    }\n}\n")
    assert loop in summing("two steps").printed(*passes)
    assert "    for (x = 0; x < 10; x--) {\n" in summing("counts down").printed(*passes)
    kept = {
        "read after": "x++;\n        y += x;\n",
        "leaves after": "x++;\n        y += t;\n",
        "steps from y": "x = y + 1;\n        y += t;\n",
        "steps by y": "x += y;\n        y += t;\n",
        "address taken": "x++;\n        y += t;\n",
    }
    for case, order in kept.items():
        assert order in summing(case).printed(*passes), case
    for case in ("starts from y", "read between"):
        assert "for (" not in summing(case).printed(*passes), case
    # The step went last all the same: only the start keeps the loop a `while`.
    assert "        y += g(x);\n        x++;\n" in summing("starts from y").printed(*passes)


def leaving(
    first: bool, extra: type[clike.BreakOp | clike.ContinueOp] | None = None, sets: bool = True
) -> Built:
    """`while (1)` that begins (or ends) with `if (x >= 10) { y = 1; break; }`, or where
    nothing `sets` y there, with `if (x >= 10) break;`."""
    f = Built()
    x, y = f.local("x"), f.local("y")
    leave = (lambda: guard(f, x, y)) if sets else (lambda: jumping(f, x, clike.BreakOp))
    steps = [leave, lambda: f.statement(f.assign(x, f.binary("+", f.read(x), f.const(2))))]
    with f.loop(f.const(1)):
        steps[not first]()
        if extra is not None:
            jumping(f, y, extra)
        steps[first]()
    return f


def test_a_loop_that_begins_or_ends_by_leaving_tests_there() -> None:
    assert (
        leaving(first=True)
        .printed("loops")
        .endswith("    while (x < 10) {\n        x = x + 2;\n    }\n    y = 1;\n}\n")
    )
    assert (
        leaving(first=False)
        .printed("loops")
        .endswith("    do {\n        x = x + 2;\n    } while (x < 10);\n    y = 1;\n}\n")
    )
    # A `continue` goes on with a loop that tests first, so it may stay.
    assert "while (x < 10)" in leaving(first=True, extra=clike.ContinueOp).printed("loops")
    # Another way out does without what is set on this one, and a `continue` would go to
    # the test of a `do`: they keep the loop as it was.
    for f in (leaving(False, clike.BreakOp), leaving(False, clike.ContinueOp)):
        assert "while (1)" in f.printed("loops")
    other = leaving(True, clike.BreakOp).printed("loops")
    assert "    do {\n        if (x >= 10) {\n            y = 1;\n            break;\n" in other
    assert other.endswith("        x = x + 2;\n    } while (!y);\n}\n")
    assert "while (1)" in leaving(False, clike.ContinueOp, sets=False).printed("loops")
    # Where nothing is set, the ways out are alike.
    assert (
        leaving(True, clike.BreakOp, sets=False)
        .printed("loops")
        .endswith("    while (!x) {\n        if (y) break;\n        x = x + 2;\n    }\n}\n")
    )
    assert (
        leaving(False, clike.BreakOp, sets=False)
        .printed("loops")
        .endswith("    do {\n        x = x + 2;\n        if (y) break;\n    } while (!x);\n}\n")
    )


def test_a_value_a_loop_is_left_with_is_returned_where_it_is_set() -> None:
    f = Built(returns=U32)
    x, y = f.local("x"), f.local("y")
    with f.loop(f.const(1)):
        guard(f, x, y)
        f.statement(f.assign(x, f.binary("+", f.read(x), f.const(2))))
    f.returning(f.read(y))
    assert f.printed("loops").split("\n\n")[1] == (
        "    while (x < 10) {\n        x = x + 2;\n    }\n    return 1;\n}\n"
    )


def test_a_loop_that_begins_with_a_way_out_of_the_function_has_its_test() -> None:
    f = Built()
    x = f.local("x")
    with f.loop(f.const(1)):
        with f.branch(f.read(x)):
            f.returning()
        f.statement(f.assign(x, f.binary("+", f.read(x), f.const(2))))
    assert "    while (!x) {\n        x = x + 2;\n    }\n    return;\n" in f.printed("loops")


class Turning(Built):
    """`while (1) { ...; if (...) break; y = y + x; }`: x, y and v are variables, b a byte,
    p and q pointers, r a pointer to a pointer."""

    def __init__(self) -> None:
        super().__init__()
        self.x, self.y, self.v = (self.local(name) for name in "xyv")
        self.b = self.local("b", clike.IntType.of(8))
        self.p, self.q = (self.local(name, clike.PointerType(U32)) for name in "pq")
        self.r = self.local("r", clike.PointerType(clike.PointerType(U32)))
        self.w = self.local("w", clike.PointerType(U32))
        self.n = param(self, "n")

    def put(self, place: SSAValue, value: SSAValue) -> None:
        self.statement(self.assign(place, value))

    def plus(self, place: SSAValue, more: int, symbol: str = "+") -> SSAValue:
        return self.binary(symbol, self.read(place), self.const(more))

    def over(self, value: SSAValue) -> SSAValue:
        return self.binary(">=", value, self.const(10))

    def at(self, address: SSAValue) -> SSAValue:
        """`*address`, read."""
        place = clike.DerefOp(operands=[address], result_types=[clike.LValueType(U32)])
        return self.read(self.add(place))

    def near(self) -> SSAValue:
        """`*r`, a pointer in memory."""
        kind = clike.LValueType(clike.PointerType(U32))
        return self.add(clike.DerefOp(operands=[self.read(self.r)], result_types=[kind]))

    def far(self) -> SSAValue:
        """`**r`."""
        return self.deref(self.near())

    def own(self, text: str, address: int | None, kind: Attribute = U32) -> SSAValue:
        """A whole number of the program's, or something else, and where it is if known."""
        properties: dict[str, Attribute] = {"text": StringAttr(text)}
        if address is not None:
            properties["address"] = IntAttr(address)
        return self.add(clike.NameOp(properties=properties, result_types=[clike.LValueType(kind)]))

    def turned(self, before: Making, test: Making, last: Making = lambda f: None) -> str:
        with self.loop(self.const(1)):
            before(self)
            with self.branch(cast(SSAValue, test(self))):
                self.jump(clike.BreakOp)
            self.put(self.y, self.binary("+", self.read(self.y), self.read(self.x)))
            last(self)
        return self.printed("operators", "loops").split("\n\n")[1]


type Making = Callable[[Turning], SSAValue | None]


def reached(f: Turning) -> SSAValue:
    """`y >= x`."""
    return f.binary(">=", f.read(f.y), f.read(f.x))


def reached_past(f: Turning) -> SSAValue:
    """`y >= x || g(&x)`."""
    address = f.add(clike.AddrOp(operands=[f.x], result_types=[clike.PointerType(U32)]))
    return f.binary("||", reached(f), f.call("g", address))


def test_what_is_the_same_on_every_turn_is_set_before_the_loop() -> None:
    def both(f: Turning) -> None:
        f.put(f.v, f.const(3))
        f.put(f.x, f.plus(f.v, 2))

    def one_after_a_call(f: Turning) -> None:
        f.statement(f.call("g"))
        f.put(f.x, f.plus(f.v, 2))

    def one_set_again(f: Turning) -> None:
        f.put(f.x, f.plus(f.v, 2))
        f.put(f.x, f.plus(f.v, 3))

    def one(f: Turning) -> None:
        f.put(f.x, f.plus(f.v, 2))

    loop = "    while (y < x) {\n        y += x;\n    }\n}\n"
    assert Turning().turned(one, reached) == "    x = v + 2;\n" + loop
    assert Turning().turned(both, reached) == "    v = 3;\n    x = v + 2;\n" + loop
    changing: list[tuple[Making, Making]] = [
        (lambda f: f.put(f.x, f.plus(f.y, 2)), reached),
        (lambda f: f.put(f.x, f.read(f.deref(f.p))), reached),
        (one, reached_past),
        (one_after_a_call, reached),
        (one_set_again, reached),
    ]
    for before, test in changing:
        assert Turning().turned(before, test).startswith("    while (")


def relayed(f: Turning, value: Callable[[], SSAValue], place: Callable[[], SSAValue]) -> None:
    """`v = value; place = v;`."""
    f.put(f.v, value())
    f.put(place(), f.read(f.v))


def stepping(f: Turning, place: Callable[[], SSAValue], symbol: str = "-", by: int = 1) -> None:
    """`v = place; place = v - 1;`."""
    f.put(f.v, f.read(place()))
    f.put(place(), f.plus(f.v, by, symbol))


# What a loop does before the `if` that leaves it, what that asks, and what the loop then asks
# itself.
TAKEN: list[tuple[Making, Making, str]] = [
    (lambda f: f.put(f.x, f.call("g")), lambda f: f.over(f.read(f.x)), "(x = g()) < 10"),
    (lambda f: f.put(f.x, f.plus(f.x, 2)), lambda f: f.over(f.read(f.x)), "(x += 2) < 10"),
    (lambda f: f.put(f.x, f.plus(f.x, 1)), lambda f: f.over(f.read(f.x)), "++x < 10"),
    # What waits for a `&&`, a `||`, a `?:` or a call comes after it all the same.
    (
        lambda f: f.put(f.x, f.call("g")),
        lambda f: f.binary("||", f.over(f.read(f.x)), f.read(f.deref(f.p))),
        "(x = g()) < 10 && !*p",
    ),
    (
        lambda f: f.put(f.deref(f.p), f.call("g")),
        lambda f: f.call("h", f.read(f.deref(f.p))),
        "!h(*p = g())",
    ),
    (
        lambda f: f.put(f.x, f.call("g")),
        lambda f: f.select(f.over(f.read(f.x)), f.read(f.deref(f.p)), f.read(f.x)),
        "!((x = g()) >= 10 ? *p : x)",
    ),
    (
        lambda f: f.put(f.deref(f.p), f.call("g")),
        lambda f: f.over(f.at(f.call("h", f.read(f.deref(f.p))))),
        "*h(*p = g()) < 10",
    ),
    # What is beside it is read as it was: a variable, or memory it cannot reach.
    (
        lambda f: f.put(f.deref(f.p), f.call("g")),
        lambda f: f.binary(">=", f.read(f.deref(f.p)), f.read(f.x)),
        "(*p = g()) < x",
    ),
    (
        lambda f: f.put(f.x, f.read(f.deref(f.p))),
        lambda f: f.binary("==", f.read(f.x), f.read(f.deref(f.q))),
        "(x = *p) != *q",
    ),
    (
        lambda f: stepping(f, lambda: f.own("i", 64), "+"),
        lambda f: f.binary(">=", f.read(f.v), f.read(f.own("n", 68))),
        "i++ < n",
    ),
    (
        lambda f: stepping(f, lambda: f.own("i", 68), "+"),
        lambda f: f.binary(">=", f.read(f.v), f.read(f.own("n", 64))),
        "i++ < n",
    ),
    # A variable that only carries the value to the test goes.
    (
        lambda f: relayed(f, lambda: f.call("g"), lambda: f.deref(f.p)),
        lambda f: f.over(f.read(f.v)),
        "(*p = g()) < 10",
    ),
    (
        lambda f: relayed(f, lambda: f.read(f.deref(f.q)), f.far),
        lambda f: f.over(f.read(f.v)),
        "(**r = *q) < 10",
    ),
    (
        lambda f: (f.put(f.w, f.call("g")), f.put(f.near(), f.read(f.w)))[1],
        lambda f: f.unary("!", f.read(f.w)),
        "*r = (uint32_t *)g()",
    ),
    (
        lambda f: relayed(f, lambda: f.plus(f.x, 3), lambda: f.x),
        lambda f: f.over(f.read(f.v)),
        "(x += 3) < 10",
    ),
    (
        lambda f: relayed(f, lambda: f.plus(f.x, 1), lambda: f.x),
        lambda f: f.over(f.read(f.v)),
        "++x < 10",
    ),
    (
        lambda f: stepping(f, lambda: f.deref(f.p)),
        lambda f: f.binary("<", f.read(f.v), f.const(1)),
        "(*p)-- >= 1",
    ),
    (
        lambda f: stepping(f, lambda: f.b, "+"),
        lambda f: f.over(f.read(f.v)),
        "(uint32_t)b++ < 10",
    ),
    # What is read where it points comes after it,
    (
        lambda f: f.put(f.own("i", 64, clike.PointerType(U32)), f.read(f.q)),
        lambda f: f.over(f.read(f.deref(f.own("i", 64, clike.PointerType(U32))))),
        "*(i = q) < 10",
    ),
    # and after the call that says where.
    (
        lambda f: f.put(f.p, f.call("g")),
        lambda f: f.over(f.read(f.deref(f.p))),
        "*(p = g()) < 10",
    ),
    # A count down to 0 is asked of the value it comes to.
    (lambda f: stepping(f, lambda: f.x), lambda f: compared(f, "==", f.v, number=1), "--x != 0"),
    (lambda f: stepping(f, lambda: f.x), lambda f: compared(f, "==", f.v, number=2), "x-- != 2"),
    (
        lambda f: stepping(f, lambda: f.x, "+"),
        lambda f: compared(f, "==", f.v, number=1),
        "x++ != 1",
    ),
]


@pytest.mark.parametrize("row", range(len(TAKEN)))
def test_what_a_loop_first_sets_is_set_in_its_test(row: int) -> None:
    before, test, asked = TAKEN[row]
    text = Turning().turned(before, test)
    assert text == f"    while ({asked}) {{\n        y += x;\n    }}\n}}\n"


# The same where the test cannot hold what is set: each says why.
STAYS: dict[str, tuple[Making, Making]] = {
    "the call may change what is beside it": (
        lambda f: f.put(f.x, f.call("g")),
        lambda f: f.binary("==", f.read(f.x), f.read(f.deref(f.p))),
    ),
    "it may be what is beside it": (
        lambda f: f.put(f.deref(f.p), f.read(f.x)),
        lambda f: f.binary("==", f.read(f.deref(f.p)), f.read(f.deref(f.q))),
    ),
    "it reaches into what is beside it": (
        lambda f: stepping(f, lambda: f.own("i", 64), "+"),
        lambda f: f.binary(">=", f.read(f.v), f.read(f.own("n", 66))),
    ),
    "what is beside it reaches further than a whole number's bits": (
        lambda f: stepping(f, lambda: f.own("i", 68), "+"),
        lambda f: f.binary("==", f.read(f.v), f.read(f.own("n", 64, clike.PointerType(U32)))),
    ),
    "it reaches further than a whole number's bits": (
        lambda f: f.put(f.own("i", 64, clike.PointerType(U32)), f.read(f.q)),
        lambda f: f.binary(
            "==", f.read(f.own("i", 64, clike.PointerType(U32))), f.read(f.own("n", 68))
        ),
    ),
    "where it is, is not known": (
        lambda f: stepping(f, lambda: f.own("i", None), "+"),
        lambda f: f.binary(">=", f.read(f.v), f.read(f.own("n", 64))),
    ),
    "where the other is, is not known": (
        lambda f: stepping(f, lambda: f.own("i", 64), "+"),
        lambda f: f.binary(">=", f.read(f.v), f.read(f.own("n", None))),
    ),
    "it is a parameter": (
        lambda f: (f.put(f.n, f.call("g")), f.put(f.x, f.read(f.n)))[1],
        lambda f: f.over(f.read(f.n)),
    ),
    "the place is of another kind than the variable": (
        lambda f: (f.put(f.w, f.call("g")), f.put(f.x, f.read(f.w)))[1],
        lambda f: f.unary("!", f.read(f.w)),
    ),
    "it may be what its own value leads to": (
        lambda f: f.put(f.near(), f.read(f.q)),
        lambda f: f.over(f.read(f.far())),
    ),
    "it is beside itself": (
        lambda f: f.put(f.x, f.call("g")),
        lambda f: f.over(f.binary("+", f.read(f.x), f.read(f.x))),
    ),
    "the place set is beside the variable": (
        lambda f: relayed(f, lambda: f.call("g"), lambda: f.x),
        lambda f: f.over(f.binary("+", f.read(f.v), f.read(f.x))),
    ),
    "a call is beside it": (
        lambda f: f.put(f.x, f.read(f.y)),
        lambda f: f.binary("==", f.read(f.x), f.call("h")),
    ),
    "the test does not always come to it": (
        lambda f: f.put(f.x, f.call("g")),
        lambda f: f.binary("&&", f.read(f.y), f.over(f.read(f.x))),
    ),
    "the test does not read it": (
        lambda f: f.put(f.x, f.call("g")),
        lambda f: f.over(f.read(f.y)),
    ),
    "the variable is read twice": (
        lambda f: relayed(f, lambda: f.call("g"), lambda: f.x),
        lambda f: f.binary("||", f.over(f.read(f.v)), f.read(f.v)),
    ),
    "the place is narrower than the variable": (
        lambda f: relayed(f, lambda: f.call("g"), lambda: f.b),
        lambda f: f.over(f.read(f.v)),
    ),
    "the variable is narrower than the place": (
        lambda f: (f.put(f.b, f.read(f.x)), f.put(f.x, f.plus(f.b, 1, "-")))[1],
        lambda f: f.over(f.read(f.b)),
    ),
    "the call may change where the value goes": (
        lambda f: relayed(f, lambda: f.call("g"), f.far),
        lambda f: f.over(f.read(f.v)),
    ),
    "it steps by two": (
        lambda f: stepping(f, lambda: f.x, by=2),
        lambda f: f.over(f.read(f.v)),
    ),
    "it is no step": (
        lambda f: stepping(f, lambda: f.x, "&"),
        lambda f: f.over(f.read(f.v)),
    ),
    "it steps from another place": (
        lambda f: (f.put(f.v, f.read(f.deref(f.q))), f.put(f.deref(f.p), f.plus(f.v, 1)))[1],
        lambda f: f.over(f.read(f.v)),
    ),
    "a call stands alone before it": (
        lambda f: (f.statement(f.call("h")), f.put(f.x, f.call("g")))[1],
        lambda f: f.over(f.read(f.x)),
    ),
}


@pytest.mark.parametrize("case", STAYS)
def test_what_a_test_cannot_hold_is_set_before_it(case: str) -> None:
    before, test = STAYS[case]

    def last(f: Turning) -> None:
        # What the call does would be done once more before the loop is left, and the other
        # way out leaves with the variables as they are set by then.
        f.statement(f.call("last"))
        with f.branch(f.call("done")):
            f.jump(clike.BreakOp)
        f.statement(f.call("next"))

    text = Turning().turned(before, test, last)
    assert text.startswith("    while (1) {\n")
    assert ") break;\n        y += x;\n        last();\n" in text


def compared(
    f: Built, symbol: str, place: SSAValue, floating: bool = False, number: int = 0
) -> SSAValue:
    """`place symbol number`, of floating-point numbers where `floating` says so."""
    properties = {"op": StringAttr(symbol)} | ({"floating": IntAttr(1)} if floating else {})
    sides = [f.read(place), f.const(number)]
    return f.add(clike.BinaryOp(operands=sides, properties=properties, result_types=[clike.BOOL]))


def counted_ones(
    guard: str = "==", test: str = "!=", start: int = 0, given: int = 0, case: str = ""
) -> Built:
    """`if (x == 0) return 0; n = 0; do { x = x & (x - 1); n = n + 1; } while (x != 0);
    return n;`: a count of ones whose loop is tested once before it goes in, with the two
    comparisons, the number `n` starts at and the number the guard gives back changeable.
    A `case` changes one thing more: `tests n` tests `n` both times, `floating` compares
    floating-point numbers, `to one` has the loop compare `x` with 1, `narrow n` makes `n`
    a byte, `address taken` sets `y = &n` first, and `else` calls `g()` where the `if` is
    not taken; `ones_guard`, `ones_started` and `ones_ended` say the others."""
    f = Built(U32)
    x, n = f.local("x"), f.local("n", clike.IntType.of(8) if case == "narrow n" else U32)
    y = f.local("y", clike.PointerType(U32) if case in ("stores", "address taken") else U32)
    if case == "address taken":
        f.statement(f.assign(y, f.add(clike.AddrOp(operands=[n], result_types=[y.type]))))
    tested = n if case == "tests n" else x
    with f.branch(compared(f, guard, tested, case == "floating")):
        ones_guard(f, (x, n, y), given, case)
    if case == "else":
        with f.inside(cast(clike.IfOp, f.block.last_op).otherwise.block):
            f.statement(f.call("g"))
    ones_started(f, (n, y), start, case)
    with f.repeat(compared(f, test, tested, case == "floating", int(case == "to one"))):
        f.statement(f.assign(x, f.binary("&", f.read(x), f.binary("-", f.read(x), f.const(1)))))
        f.statement(f.assign(n, f.binary("+", f.read(n), f.const(1))))
    ones_ended(f, (n, y), case)
    return f


def ones_given(f: Built, n: SSAValue, y: SSAValue, case: str) -> SSAValue | None:
    """What both returns of `counted_ones` give back where its `case` gives back one
    expression from both: `n + 1` for `sums`, and `*y` for `address taken`."""
    if case == "sums":
        return f.binary("+", f.read(n), f.const(1))
    return f.read(f.deref(y)) if case == "address taken" else None


def ones_guard(f: Built, places: tuple[SSAValue, ...], given: int, case: str) -> None:
    """The arm of the `if` before the loop of `counted_ones`: `return given;`, or `return
    x;` for `starts from y`. `calls first` calls `g()` before it, and `not a return` makes
    it the statement `given;`."""
    x, n, y = places
    if case == "calls first":
        f.statement(f.call("g"))
    value = ones_given(f, n, y, case)
    if value is None:
        value = f.read(x) if case == "starts from y" else f.const(given)
    if case == "not a return":
        f.statement(value)
    else:
        f.returning(value)


def ones_started(f: Built, places: tuple[SSAValue, ...], start: int, case: str) -> None:
    """`n = start;` between the `if` and the loop of `counted_ones`: `n = y;` for `starts
    from y`, and `n += start;` for `adds`. `set twice` sets `n = 1;` before it, and
    `stores` sets `*y = 0;` before it."""
    n, y = places
    if case == "set twice":
        f.statement(f.assign(n, f.const(1)))
    if case == "stores":
        f.statement(f.assign(f.deref(y), f.const(0)))
    value = f.read(y) if case == "starts from y" else f.const(start)
    f.statement(f.assign(n, value, "+" if case == "adds" else ""))


def ones_ended(f: Built, places: tuple[SSAValue, ...], case: str) -> None:
    """`return n;` after the loop of `counted_ones`, or what `ones_given` says; `goes on`
    makes it `n; return 7;`."""
    n, y = places
    if case == "goes on":
        f.statement(f.read(n))
        f.returning(f.const(7))
        return
    value = ones_given(f, n, y, case)
    f.returning(f.read(n) if value is None else value)


def euclid(case: str = "") -> Built:
    """`if (b == 0) return a; do { t = a % b; a = b; b = t; } while (t != 0); return a;`,
    with `case` one thing changed: `copies to a` ends the loop `b = a; a = t;`, and `adds
    the copy` ends it `b += t;`."""
    f = Built(U32)
    a, b, t = f.local("a"), f.local("b"), f.local("t")
    copy = f.local("w", clike.IntType.of(64)) if case == "wide" else b
    with f.branch(f.binary("==", f.read(copy), f.const(0))):
        f.returning(f.read(a))
    if case == "starts b":
        f.statement(f.assign(b, f.const(5)))
    with f.repeat(f.binary("!=", f.read(t), f.const(0))):
        f.statement(f.assign(t, f.binary("%", f.read(a), f.read(b))))
        first, then = (b, a) if case == "copies to a" else (a, copy)
        f.statement(f.assign(first, f.read(b if first is a else a)))
        if case == "continue":
            jumping(f, a, clike.ContinueOp)
        f.statement(f.assign(then, f.read(t), "+" if case == "adds the copy" else ""))
    f.returning(f.read(b if case == "other" else a))
    return f


def test_a_loop_tested_once_before_it_goes_in_is_a_while() -> None:
    body = " {\n        x = x & (x - 1);\n        n = n + 1;\n    }\n    return n;\n}\n"
    for f, start, test in (
        (counted_ones(), 0, "x != 0"),
        (counted_ones(start=1, given=1), 1, "x != 0"),
        (counted_ones(guard="<", test=">="), 0, "x >= 0"),
    ):
        text = f.printed("loops")
        assert text.endswith(f"    uint32_t y;\n\n    n = {start};\n    while ({test})" + body)
    # Of two numbers a variable is set to before the loop, the later is the one it starts at.
    text = counted_ones(case="set twice").printed("loops")
    assert "    n = 1;\n    n = 0;\n    while (x != 0) {" in text
    # The copy that ends the loop is what the test reads.
    assert (
        euclid()
        .printed("loops")
        .endswith(
            "    uint32_t t;\n\n    while (b != 0) {\n        t = a % b;\n        a = b;\n"
            "        b = t;\n    }\n    return a;\n}\n"
        )
    )


def test_a_loop_whose_guard_asks_or_gives_back_otherwise_stays() -> None:
    for f in (
        # Another test, of floating-point numbers or of the variable set before the
        # loop, and another number given back.
        counted_ones(guard="<"),
        counted_ones(guard="<", test=">=", case="floating"),
        counted_ones(case="tests n"),
        counted_ones(given=1),
        # What the variable set before the loop starts as is no number, or is read by
        # what is given back, and another variable is given back.
        counted_ones(case="starts from y"),
        counted_ones(case="sums"),
        euclid("other"),
        # A copy a `continue` can skip, a copy to a variable of another type, a copy to
        # a variable set before the loop, a copy to another variable than the guard
        # tests, and no copy but a sum.
        euclid("continue"),
        euclid("wide"),
        euclid("starts b"),
        euclid("copies to a"),
        euclid("adds the copy"),
        # The loop tests another number; what is set before it is another type's number,
        # a place in memory, a sum, or a variable whose address is taken.
        counted_ones(case="to one"),
        counted_ones(start=300, given=300, case="narrow n"),
        counted_ones(case="stores"),
        counted_ones(case="adds"),
        counted_ones(case="address taken"),
        # The `if` does something more, or something else than give back, and something
        # more follows the loop than a return.
        counted_ones(case="else"),
        counted_ones(case="calls first"),
        counted_ones(case="not a return"),
        counted_ones(case="goes on"),
    ):
        assert "do {" in f.printed("loops")


def given_to(place: Attribute, variable: Attribute, value: str = "call", op: str = "") -> str:
    """The text of `v = f(); x = v;`, with both of the types given, once `v` is gone."""
    f = Built()
    x, v = f.local("x", place), f.local("v", variable)
    p = f.local("p", clike.PointerType(U32))
    f.statement(f.assign(v, f.call("f") if value == "call" else f.read(p)))
    f.statement(f.assign(x, f.read(v), op))
    return f.printed("copies").split("\n\n")[1].splitlines()[0].strip()


def test_a_cast_that_storing_makes_anyway_is_left_out() -> None:
    """A place takes the low bits of a whole number, which one as wide as the place or wider
    has kept; a truth takes whether it is 0."""
    signed, byte, wide = clike.IntType.of(32, True), clike.IntType.of(8), clike.IntType.of(64)
    assert given_to(U32, signed) == "x = f();"
    assert given_to(byte, signed) == "x = f();"
    assert given_to(wide, signed) == "x = (int32_t)f();"
    assert given_to(U32, byte) == "x = (uint8_t)f();"
    assert given_to(clike.BOOL, byte) == "x = (uint8_t)f();"
    assert given_to(U32, signed, op="/") == "x /= (int32_t)f();"
    assert given_to(wide, wide, "address") == "x = (uint64_t)p;"


def test_a_value_read_once_by_the_next_statement_is_written_there() -> None:
    f = Built()
    a, b, v, w, r, x = (f.local(name) for name in ("a", "b", "v", "w", "r", "x"))
    p = f.local("p", clike.PointerType(U32))
    signed = f.local("s", clike.IntType.of(32, True))
    f.statement(f.assign(a, f.call("f")))
    f.statement(f.assign(x, f.read(a)))
    f.statement(f.assign(b, f.binary("+", f.read(x), f.const(1))))
    f.statement(f.assign(x, f.read(b)))
    f.statement(f.assign(signed, f.call("f")))
    f.statement(f.assign(x, f.read(signed)))
    # A call may change memory, so it does not move past a read of it, nor past
    # another call, nor into a side of `&&` that is not always worked out.
    f.statement(f.assign(v, f.call("f")))
    f.statement(f.assign(x, f.binary("+", f.read(f.deref(p)), f.read(v))))
    f.statement(f.assign(w, f.read(f.deref(p))))
    f.statement(f.call("g", f.call("h"), f.read(w)))
    f.statement(f.assign(r, f.call("f")))
    f.returning(f.binary("&&", f.read(x), f.read(r)))
    assert f.printed("copies").split("\n\n")[1] == (
        "    x = f();\n"
        "    x = x + 1;\n"
        "    x = f();\n"
        "    v = f();\n"
        "    x = *p + v;\n"
        "    w = *p;\n"
        "    g(h(), w);\n"
        "    r = f();\n"
        "    return x && r;\n"
        "}\n"
    )


def named_place(f: Built, name: str, address: int | None) -> SSAValue:
    """The global `name`, at an address where that is known."""
    given = {} if address is None else {"address": IntAttr(address)}
    properties = {"text": StringAttr(name)} | given
    return f.add(clike.NameOp(properties=properties, result_types=[clike.LValueType(U32)]))


def test_a_step_moves_past_what_is_certainly_elsewhere() -> None:
    def beside(address: int | None, call: bool = False) -> str:
        """`t = left++; h(other, t);`, with `left` at 0x100 and `other` at `address`."""
        f = Built()
        t = f.local("t")
        if call:
            f.statement(f.assign(t, f.call("f")))
        else:
            left = named_place(f, "left", 0x100)
            made = clike.StepOp(operands=[left], properties=STEP, result_types=[U32])
            f.statement(f.assign(t, f.add(made)))
        f.statement(f.call("h", f.read(named_place(f, "other", address)), f.read(t)))
        return f.printed("copies")

    assert "    h(other, left++);\n" in beside(0x104)
    for text in (beside(0x102), beside(None), beside(0x104, call=True)):
        assert "    h(other, t);\n" in text


def test_a_call_moves_past_the_name_of_an_array() -> None:
    f = Built()
    t = f.local("t")
    frame = f.local("frame", clike.ArrayType(U8, IntAttr(8)))
    f.statement(f.assign(t, f.call("f")))
    f.statement(f.call("g", f.read(frame), f.read(t)))
    assert f.printed("copies").split("\n\n")[1] == "    g(frame, f());\n}\n"


def pure(value: SSAValue) -> SSAValue:
    """A call's value, the call marked as changing nothing."""
    cast(clike.CallOp, value.owner).properties["pure"] = IntAttr(1)
    return value


def test_a_pure_call_moves_past_another_but_not_past_what_changes_memory() -> None:
    f = Built()
    a, t, u, v = f.local("a"), f.local("t"), f.local("u"), f.local("v")
    f.statement(f.assign(t, pure(f.call("sub", f.read(a)))))
    f.statement(f.call("g", pure(f.call("add", f.read(a))), f.read(t)))
    # A pure call may read what another call changes, and the other way round.
    f.statement(f.assign(u, pure(f.call("sub", f.read(a)))))
    f.statement(f.call("g", f.call("h"), f.read(u)))
    f.statement(f.assign(v, f.call("h")))
    f.statement(f.call("g", pure(f.call("sub", f.read(a))), f.read(v)))
    assert f.printed("copies").split("\n\n")[1] == (
        "    g(add(a), sub(a));\n"
        "    u = sub(a);\n"
        "    g(h(), u);\n"
        "    v = h();\n"
        "    g(sub(a), v);\n"
        "}\n"
    )


def changes(f: Built) -> object:
    """What the copies pass notes of whether `f` changes what its caller could see."""
    context = SimpleNamespace(notes={"signature": {"params": 0}})
    f.printed("copies", context=context)
    return context.notes["signature"]["changes"]


def global_place(f: Built, kind: Attribute = U32) -> SSAValue:
    """The global `g`, holding a `kind`."""
    return f.add(
        clike.NameOp(properties={"text": StringAttr("g")}, result_types=[clike.LValueType(kind)])
    )


def element(f: Built, base: SSAValue) -> SSAValue:
    """`base[1]`."""
    return f.add(
        clike.SubscriptOp(operands=[base, f.const(1)], result_types=[clike.LValueType(U32)])
    )


def member(f: Built, base: SSAValue) -> SSAValue:
    """`base.x`."""
    properties = {"field": StringAttr("x")}
    return f.add(
        clike.MemberOp(operands=[base], properties=properties, result_types=[clike.LValueType(U32)])
    )


def test_a_function_that_sets_only_its_own_places_changes_nothing() -> None:
    f = Built()
    x, frame = f.local("x"), f.local("frame", clike.ArrayType(U32, IntAttr(4)))
    s, n = f.local("s", clike.StructType(StringAttr("pair"))), param(f, "n")
    f.statement(f.assign(element(f, f.read(frame)), f.const(2)))
    f.statement(f.assign(member(f, s), f.const(3)))
    f.statement(f.assign(n, f.const(4)))
    f.leap("next")
    f.label("next")
    f.statement(f.add(clike.StepOp(operands=[n], properties=STEP, result_types=[U32])))
    f.statement(f.assign(x, f.call("f")))
    f.returning(f.read(x))
    assert changes(f) is False
    calls = [op for op in f.function.walk() if isinstance(op, clike.CallOp)]
    assert [op.pure for op in calls] == [IntAttr(1)]


# `x++`.
STEP = {"op": StringAttr("+"), "post": IntAttr(1)}

# Places a function sets that its caller could see, each made from the function and a
# pointer it holds.
SEEN: dict[str, Callable[[Built, SSAValue], SSAValue]] = {
    "a global": lambda f, p: global_place(f),
    "what a pointer points at": lambda f, p: f.deref(p),
    "a field reached through a pointer": lambda f, p: member(f, f.deref(p)),
    "an element reached through a pointer": lambda f, p: element(f, f.read(p)),
    "an element of a global array": lambda f, p: element(
        f, f.read(global_place(f, clike.ArrayType(U32, IntAttr(4))))
    ),
}


def test_a_function_that_sets_memory_or_calls_another_changes_what_its_caller_sees() -> None:
    def jump(f: Built) -> None:
        f.leap("", f.const(64))

    ways: dict[str, Callable[[Built, SSAValue], object]] = {
        **{
            name: lambda f, p, at=at: f.statement(f.assign(at(f, p), f.const(1)))
            for name, at in SEEN.items()
        },
        "a step of a global": lambda f, p: f.statement(
            f.add(clike.StepOp(operands=[global_place(f)], properties=STEP, result_types=[U32]))
        ),
        "a call of another": lambda f, p: f.statement(f.call("g")),
        "a jump to an address worked out": lambda f, p: jump(f),
    }
    for name, way in ways.items():
        f = Built()
        way(f, f.local("p", clike.PointerType(U32)))
        f.statement(f.call("f"))
        assert changes(f) is True, name
        assert all(op.pure is None for op in f.function.walk() if isinstance(op, clike.CallOp))


def raised_call(signature: str | None, entry: int = 64) -> clike.CallOp:
    """The call in `return g();` raised to C, where the program keeps `signature` for the
    function `g` at `entry`; the function raised is at 0."""
    kept = SimpleNamespace(entry=entry, signature=signature, thunk=None)
    program = SimpleNamespace(function_named=lambda name: kept if name == "g" else None)
    call = high.CallOp(properties={"callee": StringAttr("g")}, operands=[[]], result_types=[[i32]])
    body = Block([call, ReturnOp.build(operands=[[call.res[0]]])])
    module = ModuleOp([func.FuncOp("f", ((), (i32,)), Region(body))])
    analysis = SimpleNamespace(language=None, abi=None, program=program)
    registry.get("passes", "to_clike").apply(module, FunctionContext(cast(Any, analysis), 0))
    return next(op for op in module.walk() if isinstance(op, clike.CallOp))


def test_a_call_of_another_function_kept_as_changing_nothing_is_raised_pure() -> None:
    assert raised_call('{"changes": false}').pure == IntAttr(1)
    for signature in ('{"changes": true}', '{"params": 0}', None):
        assert raised_call(signature).pure is None, signature
    # What the function's own calls of itself are, the copies pass says.
    assert raised_call('{"changes": false}', entry=0).pure is None


def test_a_call_gives_the_type_its_function_is_declared_with() -> None:
    # Taken for the unsigned number it is not, it would be widened with zeros in the C.
    for signed in (False, True):
        signature = json.dumps({"return_signed": signed})
        assert raised_call(signature).result.type == clike.IntType.of(32, signed)


def arms(f: Built, test: SSAValue, x: SSAValue, *values: Callable[[], SSAValue]) -> None:
    """`if (test) { x = values[0](); } else { x = values[1](); }`."""
    branch = clike.IfOp(regions=[f.region(test), Region(Block()), Region(Block())])
    for block, value in zip((branch.then.block, branch.otherwise.block), values, strict=True):
        with f.inside(block):
            f.statement(f.assign(x, value()))
    f.block.add_op(branch)


def test_two_arms_that_set_one_variable_are_one_choice() -> None:
    f = Built()
    x, y, z = f.local("x"), f.local("y"), f.local("z")
    zero, one = partial(f.const, 0), partial(f.const, 1)
    arms(f, f.binary("<", f.read(y), f.read(z)), x, zero, one)
    arms(f, f.binary("<", f.read(y), f.read(z)), x, one, zero)
    arms(f, f.read(y), x, one, zero)
    # `!y` turned over is `y` only where a truth is wanted, and `y` is more than 0 or 1.
    arms(f, f.unary("!", f.read(y)), x, zero, one)
    arms(f, f.unary("!", f.binary("<", f.read(y), f.read(z))), x, zero, one)
    # An arm may be a call, but one that only holds a call is left as a statement.
    arms(f, f.read(y), x, partial(f.read, z), partial(f.call, "g"))
    arms(f, f.read(y), x, lambda: f.binary("+", f.call("g"), f.read(z)), partial(f.call, "g"))
    assert f.printed("copies").split("\n\n")[1] == (
        "    x = y >= z;\n"
        "    x = y < z;\n"
        "    x = y ? 1 : 0;\n"
        "    x = !!y;\n"
        "    x = y < z;\n"
        "    x = y ? z : g();\n"
        "    if (y) {\n"
        "        x = g() + z;\n"
        "    } else {\n"
        "        x = g();\n"
        "    }\n"
        "}\n"
    )


def test_a_truth_that_takes_a_call_beside_0_or_1_is_and_or_or() -> None:
    f = Built()
    x, y, t = f.local("x"), f.local("y"), f.local("t")
    zero, one = partial(f.const, 0), partial(f.const, 1)

    def asked() -> SSAValue:
        return f.binary("==", f.call("g"), f.const(2))

    def kept() -> None:
        f.statement(f.assign(t, f.call("g")))
        f.statement(f.assign(x, f.binary("!=", f.read(t), f.const(2))))

    arms(f, f.binary("<", f.read(y), f.const(3)), x, asked, zero)
    # As a whole number, which setting `x` makes of it anyway.
    arms(f, f.read(y), x, one, lambda: f.add(clike.CastOp(operands=[asked()], result_types=[U32])))
    either(f, f.binary("<", f.read(y), f.const(3)), lambda: f.statement(f.assign(x, one())), kept)
    # What the call gives is no truth, or stands beside another number.
    arms(f, f.read(y), x, partial(f.call, "g"), zero)
    arms(f, f.read(y), x, asked, partial(f.const, 2))
    assert f.printed("copies", "operators", "c_casts").split("\n\n")[1] == (
        "    x = y < 3 && g() == 2;\n"
        "    x = y || g() == 2;\n"
        "    x = y < 3 || g() != 2;\n"
        "    x = y ? g() : 0;\n"
        "    if (y) {\n        x = g() == 2;\n    } else {\n        x = 2;\n    }\n"
        "}\n"
    )


def test_an_arm_that_hands_on_what_a_call_gives_is_a_choice() -> None:
    f = Built()
    x, y = f.local("x"), f.local("y")
    spare = iter([f.local(name) for name in "abcd"])

    def handed(callee: str, step: bool = False) -> None:
        t = next(spare)
        f.statement(f.assign(t, f.call(callee)))
        if step:
            f.statement(f.call("s"))
        f.statement(f.assign(x, f.read(t)))

    either(f, f.read(y), partial(handed, "g"), partial(handed, "h"))
    either(f, f.read(y), partial(handed, "g"), partial(handed, "h", True))
    text = f.printed("copies")
    assert "    x = y ? g() : h();\n    if (y) {\n        x = g();\n    } else {\n" in text


def test_an_arm_of_two_statements_is_no_choice_of_numbers() -> None:
    f = Built()
    x, y, t = f.local("x"), f.local("y"), f.local("t")

    def worked() -> None:
        f.statement(f.assign(t, pure(f.call("g", f.read(y)))))
        f.statement(f.assign(x, f.binary("+", f.read(t), f.const(2))))

    either(f, f.read(y), worked, lambda: f.statement(f.assign(x, f.read(y))))
    assert "    if (y) {\n        x = g(y) + 2;\n    } else {" in f.printed("copies")


def test_a_number_made_of_a_choice_of_truths_is_still_one() -> None:
    f = Built()
    x, y = f.local("x"), f.local("y")
    number = f.add(clike.CastOp(operands=[f.binary("<", f.read(x), f.read(y))], result_types=[U32]))
    f.statement(f.call("g", f.select(f.read(y), number, f.const(0))))
    assert "    g((uint32_t)(y && x < y));\n" in f.printed("operators")


def cases(
    f: Built,
    test: SSAValue,
    x: SSAValue,
    *values: Callable[[], SSAValue],
    through: bool = False,
) -> None:
    """`switch (test)` with a case that sets `x` to each value but the last, which the
    default sets; each case ends in a `break` unless it goes on `through` to the next."""
    cond = f.region(test)
    regions = []
    for value in values:
        block = Block()
        with f.inside(block):
            f.statement(f.assign(x, value()))
        if value is not values[-1] and not through:
            block.add_op(clike.BreakOp())
        regions.append(Region(block))
    numbers = ArrayAttr([IntAttr(number) for number in range(len(values) - 1)])
    switch = clike.SwitchOp(
        properties={"values": numbers}, regions=[cond, regions[-1], regions[:-1]]
    )
    f.block.add_op(switch)


def either(f: Built, test: SSAValue, then: Callable[[], object], otherwise: Callable[[], object]):
    """`if (test) { then } else { otherwise }`, each arm made by what it is given."""
    made = clike.IfOp(regions=[f.region(test), Region(Block()), Region(Block())])
    for block, build in ((made.then.block, then), (made.otherwise.block, otherwise)):
        with f.inside(block):
            build()
    f.block.add_op(made)


def test_a_value_carried_to_a_return_is_returned_where_it_is_set() -> None:
    f = Built(returns=U32)
    x, y = f.local("x"), f.local("y")
    arms(f, f.binary("<", f.read(y), f.const(2)), x, partial(f.read, y), partial(f.call, "f"))
    f.returning(f.read(x))
    # The variable goes with the last of its uses.
    assert f.printed("returns") == (
        "uint32_t f(void)\n{\n    uint32_t y;\n\n    if (y < 2) return y;\n    return f();\n}\n"
    )
    f = Built(returns=U32)
    x, y = f.local("x"), f.local("y")
    either(
        f,
        f.read(y),
        lambda: f.statement(f.assign(x, f.binary("+", f.read(x), f.const(1)))),
        lambda: f.returning(f.const(5)),
    )
    f.returning(f.read(x))
    # A way that goes elsewhere does not reach the `return`, and a read of the
    # variable before it is set stays.
    assert f.printed("returns").split("\n\n")[1] == (
        "    if (!y) return 5;\n    return x + 1;\n}\n"
    )
    f = Built(returns=U32)
    x, y = f.local("x"), f.local("y")
    cases(f, f.read(y), x, partial(f.const, 10), partial(f.const, 20), partial(f.const, 0))
    f.returning(f.read(x))
    assert f.printed("returns").split("\n\n")[1] == (
        "    switch (y) {\n"
        "    case 0:\n"
        "        return 10;\n"
        "    case 1:\n"
        "        return 20;\n"
        "    default:\n"
        "        return 0;\n"
        "    }\n"
        "}\n"
    )
    f = Built(returns=U32)
    x = f.local("x")
    f.statement(f.assign(x, f.call("h")))
    f.statement(f.call("g", f.read(x)))
    f.statement(f.assign(x, f.binary("+", f.read(x), f.const(1))))
    f.returning(f.read(x))
    assert f.printed("returns").split("\n\n")[1] == (
        "    x = h();\n    g(x);\n    return x + 1;\n}\n"
    )


def first_case(f: Built, x: SSAValue, y: SSAValue, last: Callable[[], object]) -> None:
    """`switch (y)` with a case that leaves the function where `y` holds and else does `last`,
    with no `break` after it, and a default that sets `x`."""
    regions = [Region(Block()), Region(Block())]
    with f.inside(regions[0].block):
        either(f, f.read(y), lambda: f.returning(f.const(7)), last)
    with f.inside(regions[1].block):
        f.statement(f.assign(x, f.const(2)))
    numbers = {"values": ArrayAttr([IntAttr(0)])}
    test = f.region(f.read(y))
    f.block.add_op(clike.SwitchOp(properties=numbers, regions=[test, regions[1], regions[:1]]))


def test_a_case_that_leaves_on_every_way_does_not_go_on_into_the_next() -> None:
    f = Built(returns=U32)
    x, y = f.local("x"), f.local("y")
    first_case(f, x, y, lambda: f.returning(f.const(8)))
    f.returning(f.read(x))
    assert f.printed("returns").split("\n\n")[1] == (
        "    switch (y) {\n"
        "    case 0:\n"
        "        if (y) return 7;\n"
        "        return 8;\n"
        "    default:\n"
        "        return 2;\n"
        "    }\n"
        "}\n"
    )


def goes_on(f: Built, x: SSAValue, y: SSAValue) -> None:
    """A case that goes on into the next on one of its ways only."""
    first_case(f, x, y, lambda: f.statement(f.assign(x, f.const(1))))


def read_between(f: Built, x: SSAValue, y: SSAValue) -> None:
    """A statement between the arms that set `x` and the `return`."""
    arms(f, f.read(y), x, partial(f.const, 1), partial(f.const, 2))
    f.statement(f.call("g", f.read(x)))


def set_on_one_way(f: Built, x: SSAValue, y: SSAValue) -> None:
    """A way to the `return` that does not set `x`."""
    with f.branch(f.read(y)):
        f.statement(f.assign(x, f.const(1)))


def left_before_set(f: Built, x: SSAValue, y: SSAValue) -> None:
    """A case that leaves before it sets `x`."""
    regions = [Region(Block()), Region(Block())]
    with f.inside(regions[0].block):
        jumping(f, y, clike.BreakOp)
        f.statement(f.assign(x, f.const(1)))
        f.jump(clike.BreakOp)
    with f.inside(regions[1].block):
        f.statement(f.assign(x, f.const(2)))
    numbers = {"values": ArrayAttr([IntAttr(0)])}
    test = f.region(f.read(y))
    f.block.add_op(clike.SwitchOp(properties=numbers, regions=[test, regions[1], regions[:1]]))


def set_through(f: Built, x: SSAValue, y: SSAValue) -> None:
    """A case that goes on into the next, which sets `x` again."""
    cases(f, f.read(y), x, partial(f.const, 1), partial(f.const, 2), through=True)


def left_unset(f: Built, x: SSAValue, y: SSAValue) -> None:
    """A loop is left by one `break` that sets `x`, and by one that does not."""
    with f.loop(f.const(1)):
        with f.branch(f.read(y)):
            f.statement(f.assign(x, f.const(1)))
            f.jump(clike.BreakOp)
        with f.branch(f.call("h")):
            f.jump(clike.BreakOp)
        f.statement(f.call("s"))


def left_by_its_test(f: Built, x: SSAValue, y: SSAValue) -> None:
    """A loop is left by a `break` that sets `x`, and by its test."""
    with f.loop(f.read(y)):
        left_with(f, x, 1)


def set_both_ways(f: Built, x: SSAValue, y: SSAValue) -> None:
    """Both ways set `x`."""
    arms(f, f.read(y), x, partial(f.const, 1), partial(f.const, 2))


def set_by_the_test(f: Built, x: SSAValue, y: SSAValue) -> None:
    """A test sets `x` between a number it is set to and the one way that sets it again."""
    f.statement(f.assign(x, f.const(1)))
    with f.branch(f.binary("<", f.assign(x, f.read(y)), f.const(3))):
        f.statement(f.assign(x, f.const(7)))


def known_to_a_call(f: Built, x: SSAValue, y: SSAValue) -> None:
    """A call may read `x` between a number it is set to and the one way that sets it again."""
    address = clike.AddrOp(operands=[x], result_types=[clike.PointerType(U32)])
    f.statement(f.call("g", f.add(address)))
    f.statement(f.assign(x, f.const(1)))
    with f.branch(f.call("h")):
        f.statement(f.assign(x, f.const(7)))


ELSEWHERE = (
    read_between,
    set_on_one_way,
    left_before_set,
    set_through,
    goes_on,
    set_both_ways,
    set_by_the_test,
    known_to_a_call,
)


def test_a_value_read_or_set_elsewhere_is_still_returned_from_its_variable() -> None:
    for shape in ELSEWHERE:
        # Where both ways set it, `x` is another kind of number than the function gives.
        f = Built(returns=clike.FloatType.of(32) if shape is set_both_ways else U32)
        x, y = f.local("x"), f.local("y")
        shape(f, x, y)
        f.returning(f.read(x))
        assert f.printed("returns").endswith("    return x;\n}\n"), shape.__name__


def taken_along(f: Built, x: SSAValue, leave: Callable[[], None]) -> None:
    """A way out of the statement that may set `x` again."""
    f.statement(f.assign(x, f.const(1)))
    with f.branch(f.call("g")):
        with f.branch(f.call("h")):
            leave()
        f.statement(f.assign(x, f.const(7)))
    f.returning(f.read(x))


def test_a_number_that_a_jump_takes_along_stays_before_it() -> None:
    """What stands after the loop reads the 1 that `x` was set to."""
    for by in (clike.BreakOp, clike.ContinueOp, None):
        f = Built(returns=U32)
        x = f.local("x")
        with f.loop(f.call("s")):
            taken_along(f, x, partial(f.jump, by) if by else partial(f.leap, "L"))
        f.label("L")
        f.returning(f.read(x))
        assert "        x = 1;\n        if (g()) {\n" in f.printed("returns")


def left_with(f: Built, x: SSAValue, value: int) -> None:
    """`if (h()) { x = value; break; }`"""
    with f.branch(f.call("h")):
        f.statement(f.assign(x, f.const(value)))
        f.jump(clike.BreakOp)


def test_a_value_a_loop_is_left_with_is_returned_from_the_loop() -> None:
    def text(name: str) -> str:
        f = Built(returns=U32)
        x = f.local("x")
        with f.loop(f.const(1)):
            left_with(f, x, 3)
            left_with(f, x, 4)
        f.returning(f.read(x))
        return " ".join(f.printed(name).split())

    assert text("loops").endswith("{ while (1) { if (h()) return 3; if (h()) return 4; } }")
    # Before a loop has its test, a `break` may yet be that.
    assert "break;" in text("returns")


def test_a_value_not_every_way_out_of_a_loop_sets_is_returned_after_it() -> None:
    for shape in (left_unset, left_by_its_test):
        f = Built(returns=U32)
        x, y = f.local("x"), f.local("y")
        shape(f, x, y)
        f.returning(f.read(x))
        assert f.printed("loops").endswith("    return x;\n}\n"), shape.__name__


def test_a_value_returned_where_it_is_set_is_what_its_variable_would_have_held() -> None:
    f = Built(returns=clike.IntType.of(64, True))
    y, near, far = f.local("y"), f.local("near", U8), f.local("far", clike.IntType.of(64))
    for x in (near, far):
        with f.branch(f.read(y)):
            arms(f, f.read(y), x, partial(f.read, y), partial(f.call, "g"))
            f.returning(f.read(x))
    # Kept in 8 bits it loses the others, and in 64 nothing the `return` does not see.
    assert f.printed("returns", "operators", "c_casts").split("\n\n")[1] == (
        "    if (y) {\n"
        "        if (y) return (uint8_t)y;\n"
        "        return (uint8_t)g();\n"
        "    }\n"
        "    if (y) {\n"
        "        if (y) return y;\n"
        "        return g();\n"
        "    }\n"
        "}\n"
    )


def test_no_else_follows_an_arm_that_goes_elsewhere() -> None:
    f = Built()
    y, z = f.local("y"), f.local("z")

    def leaving() -> None:
        f.statement(f.call("h"))
        f.returning()

    either(f, f.binary("<", f.read(y), f.read(z)), lambda: f.statement(f.call("g")), leaving)
    f.statement(f.call("k"))
    f.returning()
    # Only the second arm goes elsewhere, so it comes first; the `return;` that ends
    # the function goes.
    assert f.printed("returns").split("\n\n")[1] == (
        "    if (y >= z) {\n        h();\n        return;\n    }\n    g();\n    k();\n}\n"
    )


def test_the_shorter_of_two_arms_that_go_elsewhere_comes_first() -> None:
    f = Built(returns=U32)
    y, z = f.local("y"), f.local("z")

    def longer() -> None:
        f.statement(f.call("g"))
        f.returning(f.const(1))

    either(f, f.binary("<", f.read(y), f.read(z)), longer, lambda: f.returning(f.const(2)))
    assert f.printed("returns").split("\n\n")[1] == (
        "    if (y >= z) return 2;\n    g();\n    return 1;\n}\n"
    )


def test_an_arm_whose_last_if_goes_elsewhere_both_ways_goes_elsewhere() -> None:
    f = Built(returns=U32)
    y, z = f.local("y"), f.local("z")

    def inner() -> None:
        either(f, f.read(y), lambda: f.returning(f.const(1)), lambda: f.returning(f.const(2)))

    either(f, f.binary("<", f.read(y), f.read(z)), inner, lambda: f.statement(f.call("g")))
    f.returning(f.const(3))
    assert f.printed("returns").split("\n\n")[1] == (
        "    if (y < z) {\n"
        "        if (y) return 1;\n"
        "        return 2;\n"
        "    }\n"
        "    g();\n"
        "    return 3;\n"
        "}\n"
    )


def test_a_call_that_never_comes_back_is_a_statement_not_a_value_returned() -> None:
    f = Built(returns=U32)
    y, z, p = f.local("y"), f.local("z"), f.local("p", clike.PointerType(U32))
    for test, callee in ((y, "exit"), (z, "fail"), (y, "stub"), (z, "err")):
        with f.branch(f.read(test)):
            f.returning(f.call(callee, f.const(1)))
    with f.branch(f.read(z)):
        # What comes after such a call is never reached.
        f.statement(f.call("exit", f.const(2)))
        f.returning(f.const(0))
    with f.branch(f.read(y)):
        # A call by address is of no function known by name.
        f.returning(f.add(clike.CallOp(operands=[[f.read(p)]], result_types=[U32])))
    f.returning(f.call("g"))
    found = {
        "fail": SimpleNamespace(noreturn=True, thunk=None),
        "g": SimpleNamespace(noreturn=False, thunk=None),
        "stub": SimpleNamespace(noreturn=True, thunk="exit"),
        "err": SimpleNamespace(noreturn=False, thunk=None),
    }
    context = SimpleNamespace(
        analysis=SimpleNamespace(program=SimpleNamespace(function_named=found.get))
    )
    # `exit` is the C library's, `fail` one of the program's found not to come back, `stub`
    # one that only goes on to `exit`, and `err` one of the program's that comes back.
    assert f.printed("returns", context=context).split("\n\n")[1] == (
        "    if (y) {\n        exit(1);\n    }\n"
        "    if (z) {\n        fail(1);\n    }\n"
        "    if (y) {\n        stub(1);\n    }\n"
        "    if (z) return err(1);\n"
        "    if (z) {\n        exit(2);\n    }\n"
        "    if (y) return (*p)();\n"
        "    return g();\n}\n"
    )


def test_a_way_that_ends_in_a_call_that_never_comes_back_goes_elsewhere() -> None:
    """It sets nothing for a `return` after it, in an `if` or a `switch`; and it comes first,
    with no `else` after it, however short the other way is. One that ends in any other call
    goes on."""

    def printed(
        build: Callable[[Built, SSAValue, SSAValue, Callable[[], None]], None], last: str = "exit"
    ) -> str:
        f = Built(returns=U32)
        build(f, f.local("x"), f.local("y"), lambda: f.statement(f.call(last, f.const(1))))
        program = SimpleNamespace(function_named=lambda name: None)
        context = SimpleNamespace(analysis=SimpleNamespace(program=program))
        return f.printed("returns", context=context).split("\n\n", 1)[1]

    def carried(f: Built, x: SSAValue, y: SSAValue, leave: Callable[[], None]) -> None:
        either(f, f.read(y), leave, lambda: f.statement(f.assign(x, f.const(2))))
        f.returning(f.read(x))

    def chosen(f: Built, x: SSAValue, y: SSAValue, leave: Callable[[], None]) -> None:
        case, default = Block(), Block()
        with f.inside(case):
            leave()
        with f.inside(default):
            f.statement(f.assign(x, f.const(2)))
        regions = [f.region(f.read(y)), Region(default), [Region(case)]]
        numbers = ArrayAttr([IntAttr(0)])
        f.body.add_op(clike.SwitchOp(properties={"values": numbers}, regions=regions))
        f.returning(f.read(x))

    def shorter(f: Built, x: SSAValue, y: SSAValue, leave: Callable[[], None]) -> None:
        either(f, f.unary("!", f.read(y)), lambda: f.returning(f.const(2)), leave)

    first = "    if (y) {\n        exit(1);\n    }\n    return 2;\n}\n"
    assert printed(carried) == printed(shorter) == first
    assert "    } else {\n        x = 2;\n    }\n    return x;\n" in printed(carried, "work")
    assert printed(chosen) == (
        "    switch (y) {\n    case 0:\n        exit(1);\n"
        "    default:\n        return 2;\n    }\n}\n"
    )


WHY = "    /* not structured: a jump leaves several loops or passes what comes next */\n"


def test_a_function_with_a_jump_back_keeps_its_statements() -> None:
    f = Built()
    f.label("L1")
    with f.branch(f.call("h")):
        f.leap("L1")
    f.returning()
    # The jump could reach what would move.
    text = f"void f(void)\n{{\n{WHY}L1:\n    if (h()) goto L1;\n    return;\n}}\n"
    assert f.printed("returns") == text


def test_a_computed_jump_could_go_back() -> None:
    f = Built()
    with f.branch(f.call("h")):
        f.leap("", f.const(64))
    f.returning()
    work = "    if (h()) goto *64;\n    return;\n}\n"
    assert f.printed("returns").endswith(work)
    program = SimpleNamespace(function_named=lambda name: None, symbol_named=lambda name: None)
    why = {"structured": "a computed jump is not resolved"}
    context = SimpleNamespace(analysis=SimpleNamespace(program=program), version="", notes=why)
    text = CHighPrinter().emit(cast(ModuleOp, f.function.parent_op()), cast(Any, context))
    assert text.endswith("    /* not structured: a computed jump is not resolved */\n" + work)


def test_a_way_that_ends_in_a_jump_goes_elsewhere() -> None:
    f = Built(returns=U32)
    x, y = f.local("x"), f.local("y")
    either(f, f.read(y), lambda: f.leap("L1"), lambda: f.statement(f.assign(x, f.const(2))))
    f.returning(f.read(x))
    f.label("L1")
    f.returning(f.const(3))
    assert f.printed("returns").split("\n\n")[1] == (
        f"{WHY}    if (y) goto L1;\n    return 2;\nL1:\n    return 3;\n}}\n"
    )
    # What is set before a label is not all that comes to what follows it.
    f = Built(returns=U32)
    x, y = f.local("x"), f.local("y")
    with f.branch(f.read(y)):
        f.leap("L1")
    f.statement(f.assign(x, f.const(2)))
    f.label("L1")
    f.returning(f.read(x))
    assert f.printed("returns").endswith("    x = 2;\nL1:\n    return x;\n}\n")


def test_a_label_stands_before_a_statement() -> None:
    """Before C23 it could stand neither before `}` nor before a declaration."""
    f = Built()
    x, y = f.local("x"), f.local("y")
    with f.branch(f.read(x)):
        with f.branch(f.call("h")):
            f.leap("L1")
        f.statement(f.call("g"))
        f.label("L1")
    f.label("L2")
    f.statement(f.assign(y, f.call("h")))
    f.statement(f.call("g", f.read(y)))
    f.label("L3")
    f.returning()
    assert f.printed("returns", "declare") == (
        f"void f(void)\n{{\n    uint32_t x;\n\n{WHY}    if (x) {{\n"
        "        if (h()) goto L1;\n        g();\n    L1:;\n    }\n"
        "L2:;\n    uint32_t y = h();\n    g(y);\nL3:;\n}\n"
    )


def test_a_variable_is_declared_where_it_is_first_set() -> None:
    f = Built()
    x, y, z, i, unused = (f.local(name) for name in ("x", "y", "z", "i", "unused"))
    f.statement(f.assign(x, f.call("f")))
    with f.branch(f.read(x)):
        f.statement(f.assign(y, f.const(3)))
        f.statement(f.call("g", f.read(y)))
    with f.loop(f.read(x)):
        # Set on some turns only, `z` keeps its value from one turn to the next.
        with f.branch(f.call("f")):
            f.statement(f.assign(z, f.const(1)))
        f.statement(f.call("g", f.read(z)))
    f.statement(f.assign(i, f.const(0)))
    with f.loop(f.binary("<", f.read(i), f.const(10))):
        f.statement(f.call("g", f.read(i)))
        f.statement(f.assign(i, f.binary("+", f.read(i), f.const(1))))
    del unused
    assert f.printed("operators", "loops", "declare") == (
        "void f(void)\n"
        "{\n"
        "    uint32_t x = f();\n"
        "    if (x) {\n"
        "        uint32_t y = 3;\n"
        "        g(y);\n"
        "    }\n"
        "    uint32_t z;\n"
        "    while (x) {\n"
        "        if (f()) {\n"
        "            z = 1;\n"
        "        }\n"
        "        g(z);\n"
        "    }\n"
        "    for (uint32_t i = 0; i < 10; i++) {\n"
        "        g(i);\n"
        "    }\n"
        "}\n"
    )


@pytest.mark.parametrize(
    ("first", "more", "wanted"),
    [
        (
            False,
            False,
            "    uint32_t x;\n\n    if (t()) {\n        g();\n    } else if ((x = h()) < 9) {\n",
        ),
        (
            False,
            True,
            "    } else {\n        g();\n        uint32_t x;\n        if ((x = h()) < 9) {\n",
        ),
        (True, False, "    if (t()) {\n        uint32_t x;\n        if ((x = h()) < 9) {\n"),
    ],
    ids=["else-if", "second-arm", "first-arm"],
)
def test_a_declaration_makes_no_else_of_an_else_if(first: bool, more: bool, wanted: str) -> None:
    """What the test of the `if` in one arm sets is declared in that arm, unless the arm is no
    more than that `if` and comes second."""
    f = Built()
    x = f.local("x")

    def other() -> None:
        f.statement(f.call("g"))

    def tested() -> None:
        if more:
            other()
        test = f.binary("<", f.assign(x, f.call("h")), f.const(9))
        either(f, test, *(lambda name=name: f.statement(f.call(name, f.read(x))) for name in "gk"))

    either(f, f.call("t"), *((tested, other) if first else (other, tested)))
    assert wanted in f.printed("declare")


def jumped_past(back: bool) -> Built:
    """`x = h(); if (x) goto L1; y = h(); g(y); L1: z = h(); g(z);`, or with the label first
    where the jump goes `back`."""
    f = Built()
    x, y, z = (f.local(name) for name in "xyz")
    if back:
        f.label("L1")
    f.statement(f.assign(x, f.call("h")))
    with f.branch(f.read(x)):
        f.leap("L1")
    f.statement(f.assign(y, f.call("h")))
    f.statement(f.call("g", f.read(y)))
    if not back:
        f.label("L1")
    f.statement(f.assign(z, f.call("h")))
    f.statement(f.call("g", f.read(z)))
    return f


def test_a_declaration_moves_where_a_jump_goes_on_past_it() -> None:
    f = jumped_past(back=False)
    before = f"void f(void)\n{{\n{WHY}    uint32_t x = h();\n    if (x) goto L1;\n"
    after = "    g(y);\nL1:;\n    uint32_t z = h();\n    g(z);\n}\n"
    assert f.printed("declare") == f"{before}    uint32_t y = h();\n{after}"
    # C++ forbids to jump past a declaration with a value.
    text = CxxWriter(f.function).text().replace("f(void)", "f()")
    assert text == f"{before.replace('f(void)', 'f()')}    uint32_t y;\n    y = h();\n{after}"
    assert jumped_past(back=True).printed("declare") == jumped_past(back=True).printed()


def test_a_jump_out_of_a_block_passes_no_declaration_of_it() -> None:
    f = Built()
    x = f.local("x")
    with f.branch(f.call("t")):
        with f.branch(f.call("h")):
            f.leap("L2")
        f.statement(f.assign(x, f.call("h")))
        # Nor does one that comes after it.
        with f.branch(f.read(x)):
            f.leap("L1")
        f.statement(f.call("g", f.read(x)))
        f.label("L1")
        f.statement(f.call("g"))
    f.statement(f.call("g"))
    f.label("L2")
    f.printed("declare")
    assert "        uint32_t x = h();\n" in CxxWriter(f.function).text()


def test_a_number_reads_in_the_base_whose_digits_are_rounder() -> None:
    f = Built()
    x = f.local("x")
    numbers = (1000000007, 1200, 86400, 0x400, 0xFFF, 0x7FFFFFFF, 0x9E3779B9, 0x1020A38, 258)
    f.statement(f.call("h", *(f.const(number) for number in numbers)))
    # A mask stays in hexadecimal.
    f.statement(f.call("h", f.binary("&", f.read(x), f.const(3600)), f.const(-2000)))
    assert f.printed().split("\n\n")[1] == (
        "    h(1000000007, 1200, 86400, 0x400, 0xfff, 0x7fffffff, 0x9e3779b9, 0x1020a38, 258);\n"
        "    h(x & 0xe10, -2000);\n"
        "}\n"
    )


def test_a_number_compared_goes_on_the_right() -> None:
    f = Built()
    x, y = f.local("x"), f.local("y")
    f.statement(f.assign(x, f.binary("<", f.const(1), f.read(y))))
    f.statement(f.assign(x, f.binary(">=", f.const(1), f.read(y))))
    f.statement(f.assign(x, f.binary("==", f.const(0), f.read(y))))
    # The `!` goes in after the sides change places.
    f.statement(f.assign(x, f.unary("!", f.binary("<=", f.const(1), f.read(y)))))
    # Two numbers, and an operator that is no comparison, stay as they are.
    f.statement(f.assign(x, f.binary("<", f.const(1), f.const(2))))
    f.statement(f.assign(x, f.binary("-", f.const(1), f.read(y))))
    assert f.printed("operators").split("\n\n")[1] == (
        "    x = y > 1;\n"
        "    x = y <= 1;\n"
        "    x = y == 0;\n"
        "    x = y < 1;\n"
        "    x = 1 < 2;\n"
        "    x = 1 - y;\n"
        "}\n"
    )


def converted(f: Built, kind: Attribute, value: SSAValue) -> SSAValue:
    return f.add(clike.CastOp(operands=[value], result_types=[kind]))


def converted_as_c_does(function: clike.FuncOp) -> bool:
    """Whether every cast left unwritten on what is assigned is to the place's type, the
    conversion C makes."""
    casts = [op for op in function.walk() if isinstance(op, clike.CastOp) and op.implicit]
    uses = [(op, op.result.get_unique_use()) for op in casts]
    return all(
        op.result.type == clike.held(use.operation.place)
        for op, use in uses
        if use is not None and isinstance(use.operation, clike.AssignOp)
    )


def test_a_cast_c_makes_anyway_is_not_written() -> None:
    wide, signed, pointer = clike.IntType.of(64), clike.IntType.of(32, True), clike.PointerType(U32)
    f = Built(returns=U32)
    x, y, s = f.local("x"), f.local("y", wide), f.local("s", signed)
    b, p = f.local("b", clike.BOOL), f.local("p", pointer)
    f.statement(f.assign(x, converted(f, U32, f.read(y))))
    f.statement(f.assign(y, converted(f, wide, f.read(x))))
    f.statement(f.assign(s, converted(f, signed, f.read(x))))
    f.statement(f.assign(y, converted(f, clike.IntType.of(64, True), f.read(s))))
    # A cast that changes what is assigned, is a part of it, or is to or from no whole
    # number, stays.
    f.statement(f.assign(y, converted(f, U32, f.read(y))))
    f.statement(f.assign(x, f.binary("+", converted(f, U32, f.read(y)), f.const(1))))
    divided = clike.AssignOp(
        operands=[x, converted(f, U32, f.read(y))],
        properties={"op": StringAttr("/")},
        result_types=[U32],
    )
    f.statement(f.add(divided))
    f.statement(f.assign(b, converted(f, clike.BOOL, f.read(x))))
    f.statement(f.assign(x, converted(f, U32, f.read(p))))
    f.statement(f.assign(p, converted(f, pointer, f.read(x))))
    with f.branch(converted(f, U32, f.read(y))):
        f.returning(converted(f, wide, f.read(x)))
    with f.branch(f.read(x)):
        f.returning(converted(f, clike.IntType.of(8), f.read(y)))
    f.returning(converted(f, U32, f.read(y)))
    assert f.printed("operators", "c_casts").split("\n\n")[1] == (
        "    x = y;\n"
        "    y = x;\n"
        "    s = x;\n"
        "    y = s;\n"
        "    y = (uint32_t)y;\n"
        "    x = (uint32_t)y + 1;\n"
        "    x /= (uint32_t)y;\n"
        "    b = (bool)x;\n"
        "    x = (uint32_t)p;\n"
        "    p = (uint32_t *)x;\n"
        "    if ((uint32_t)y) return x;\n"
        "    if (x) return (uint8_t)y;\n"
        "    return y;\n"
        "}\n"
    )
    assert converted_as_c_does(f.function)


def test_a_side_widened_as_c_widens_it_is_not_cast() -> None:
    wide = clike.IntType.of(64)
    f = Built()
    x, y, z = f.local("x"), f.local("y", wide), f.local("z", wide)
    f.statement(f.assign(z, f.binary("*", f.read(y), converted(f, wide, f.read(x)))))
    f.statement(f.assign(z, f.binary("<", converted(f, wide, f.read(x)), f.read(y))))
    assert (
        f.printed("operators", "c_casts").split("\n\n")[1] == "    z = y * x;\n    z = x < y;\n}\n"
    )


def test_a_side_cast_otherwise_than_c_widens_it_keeps_its_cast() -> None:
    wide, signed = clike.IntType.of(64), clike.IntType.of(32, True)
    f = Built()
    x, y, z, s = f.local("x"), f.local("y", wide), f.local("z", wide), f.local("s", signed)
    b, h = f.local("b", clike.IntType.of(8)), f.local("h", clike.IntType.of(16))
    f.statement(f.assign(z, f.binary("<<", converted(f, wide, f.read(x)), f.read(y))))
    f.statement(f.assign(z, f.binary("*", converted(f, wide, f.read(x)), f.const(3))))
    f.statement(
        f.assign(z, f.binary("*", converted(f, wide, f.read(x)), converted(f, wide, f.read(x))))
    )
    f.statement(f.assign(z, f.binary("+", converted(f, U32, f.read(y)), f.read(x))))
    f.statement(
        f.assign(z, f.binary("+", converted(f, clike.IntType.of(16), f.read(b)), f.read(h)))
    )
    f.statement(f.assign(z, f.binary("<", converted(f, signed, f.read(x)), f.read(s))))
    floated = f.binary("<", converted(f, wide, f.read(x)), f.read(y))
    cast(clike.BinaryOp, floated.owner).properties["floating"] = IntAttr(1)
    f.statement(f.assign(z, floated))
    assert f.printed("operators").split("\n\n")[1] == (
        "    z = (uint64_t)x << y;\n"
        "    z = (uint64_t)x * 3;\n"
        "    z = (uint64_t)x * (uint64_t)x;\n"
        "    z = (uint32_t)y + x;\n"
        "    z = (uint16_t)b + h;\n"
        "    z = (int32_t)x < s;\n"
        "    z = (uint64_t)x < y;\n"
        "}\n"
    )


def reached_by(f: Built, pointer: SSAValue, symbol: str, by: SSAValue) -> SSAValue:
    """`*(pointer symbol by)`, a place, where `pointer` holds a pointer."""
    moved = clike.BinaryOp(
        operands=[f.read(pointer), by],
        properties={"op": StringAttr(symbol)},
        result_types=[clike.held(pointer)],
    )
    return f.add(clike.DerefOp(operands=[f.add(moved)], result_types=[clike.LValueType(U32)]))


def test_a_read_through_a_pointer_with_a_number_added_is_an_index() -> None:
    f = Built()
    x, i, n, p = f.local("x"), f.local("i"), f.local("n"), f.local("p", clike.PointerType(U32))
    q = f.local("q", clike.PointerType(U32))
    f.statement(f.assign(x, f.read(reached_by(f, p, "+", f.read(i)))))
    wide = converted(f, clike.IntType.of(64), f.read(i))
    f.statement(f.assign(reached_by(f, p, "+", wide), f.const(1)))
    f.statement(f.assign(x, f.read(reached_by(f, p, "-", f.const(2)))))
    # A pointer with a pointer added to it is no index, and a number with a number added
    # to it is no pointer.
    f.statement(f.assign(x, f.read(reached_by(f, p, "+", f.read(q)))))
    f.statement(f.assign(x, f.read(through(f, U32, f.binary("+", f.read(n), f.read(i))))))
    assert f.printed("operators", "c_casts").split("\n\n")[1] == (
        "    x = p[i];\n"
        "    p[i] = 1;\n"
        "    x = *(p - 2);\n"
        "    x = *(p + q);\n"
        "    x = *(uint32_t *)(n + i);\n"
        "}\n"
    )


def edges(kind: clike.IntType) -> list[int]:
    """The numbers at the ends of a whole number type and either side of where a sign
    would turn: what converting one is likeliest to get wrong."""
    bits, signed = kind.bits.data, kind.signed.data
    low = -(1 << (bits - 1)) if signed else 0
    turn = 1 << (bits - 1 - signed)
    return sorted({low, low + 1, -1 if signed else 0, 0, 1, turn - 1, turn, (turn << 1) - 1})


def test_converting_through_a_type_is_taken_as_one_conversion_only_where_it_is_one() -> None:
    """Against what the interpreter of C makes of each conversion, for every three whole
    number types and the numbers at the edges of the first."""
    every = [clike.BOOL] + [
        clike.IntType.of(bits, sign) for bits in (8, 16, 32, 64) for sign in (0, 1)
    ]
    kind_of = {kind: (kind.bits.data, bool(kind.signed.data), 0) for kind in every}
    for given, middle, kind in itertools.product(every, every, every):
        values = edges(given)
        kept = [fit(value, kind_of[kind]) == value for value in values]
        assert keeps_every(kind, given) == all(kept), (kind, given)
        twice = [fit(fit(value, kind_of[middle]), kind_of[kind]) for value in values]
        alike = twice == [fit(value, kind_of[kind]) for value in values]
        assert not straight(kind, middle, given) or alike, (kind, middle, given)
        assert (
            straight(kind, middle, given) or middle.bits.data < kind.bits.data or kind == clike.BOOL
        )


def read_into(f: Built, pointer: SSAValue, place: SSAValue, index: SSAValue) -> None:
    """`place = pointer[index];`."""
    element = clike.SubscriptOp(
        operands=[f.read(pointer), index], result_types=[clike.LValueType(U32)]
    )
    f.statement(f.assign(place, f.read(f.add(element))))


def test_a_cast_of_a_cast_is_written_as_one_where_it_converts_the_same() -> None:
    s32, s64 = clike.IntType.of(32, True), clike.IntType.of(64, True)
    wide, byte = clike.IntType.of(64), clike.IntType.of(8)
    f = Built(returns=U32)
    x, y, s, b = f.local("x"), f.local("y", wide), f.local("s", s32), f.local("b", byte)
    p = f.local("p", clike.PointerType(U32))
    f.statement(f.call("g", converted(f, s32, converted(f, U32, f.read(s)))))
    f.statement(f.call("g", converted(f, wide, converted(f, s64, f.read(s)))))
    f.statement(f.call("g", converted(f, s64, converted(f, U32, f.read(b)))))
    f.statement(f.call("g", converted(f, wide, converted(f, U32, f.read(y)))))
    f.statement(f.call("g", converted(f, s64, converted(f, s32, f.read(x)))))
    f.statement(f.call("g", converted(f, clike.BOOL, converted(f, byte, f.read(x)))))
    read_into(f, p, x, converted(f, s64, f.read(s)))
    read_into(f, p, x, converted(f, s64, converted(f, s32, f.binary("&", f.read(x), f.const(3)))))
    read_into(f, p, x, converted(f, s64, converted(f, s32, f.read(x))))
    read_into(f, p, x, converted(f, s32, f.binary("&", f.read(x), f.const(0x80000000))))
    read_into(f, p, x, converted(f, s32, f.binary("&", f.read(x), f.const(-4))))
    read_into(f, p, x, converted(f, s32, f.binary("|", f.read(x), f.const(3))))
    assert f.printed("operators", "c_casts").split("\n\n")[1] == (
        "    g(s);\n"
        "    g((uint64_t)s);\n"
        "    g((int64_t)b);\n"
        "    g((uint64_t)(uint32_t)y);\n"
        "    g((int64_t)(int32_t)x);\n"
        "    g((bool)(uint8_t)x);\n"
        "    x = p[s];\n"
        "    x = p[x & 0x3];\n"
        "    x = p[(int32_t)x];\n"
        "    x = p[(int32_t)(x & 0x80000000)];\n"
        "    x = p[(int32_t)(x & -4)];\n"
        "    x = p[(int32_t)(x | 0x3)];\n"
        "}\n"
    )


# The raise


def stored(address: int, value: int) -> list[Operation]:
    """`*(uint32_t *)address = value;`, as p-code."""
    where, what = ConstOp.of(address, 8), ConstOp.of(value, 4)
    return [where, what, StoreOp.of(where.result, what.result)]


def raised_tree(ops: list[Operation], *given: SSAValue) -> clike.FuncOp:
    """A function of `ops`, then a return of what is given, raised to C."""
    body = Block([*ops, ReturnOp.build(operands=[given])])
    module = ModuleOp([func.FuncOp("f", ((), ()), Region(body))])
    program = SimpleNamespace(function_at={}.get, function_named={}.get, segment_at={}.get)
    analysis = SimpleNamespace(language=None, abi=None, program=program)
    registry.get("passes", "to_clike").apply(module, FunctionContext(cast(Any, analysis), 0))
    return cast(clike.FuncOp, module.body.block.first_op)


def raised_text(ops: list[Operation]) -> str:
    return CWriter(raised_tree(ops)).text()


@pytest.mark.parametrize(("place", "width", "shown"), GLOBALS)
def test_the_tree_counts_what_lies_in_a_global_from_its_start(
    place: tuple[int, int] | None, width: int | None, shown: str
) -> None:
    made = into_a_global(place, width)
    raised = raised_tree(made, made[-1].results[0])
    assert f"    return {shown};\n" in CWriter(raised).text()
    # Whatever is read or taken of it, its name is of where it starts.
    names = [op.address for op in raised.walk() if isinstance(op, clike.NameOp)]
    assert names == [IntAttr(0x2000)]
    made = turned_over()
    raised = raised_tree(made, made[-1].results[0])
    assert "-*(double *)&table" in CWriter(raised).text()


def test_a_name_the_program_gave_is_written_as_c_can_write_it() -> None:
    """The function's own name, that of one it calls and that of a global."""
    table = {"symbol": StringAttr("table.3"), "address": IntAttr(0x2000)}
    whole = {"offset": IntAttr(0), "size": IntAttr(64)}
    place = high.SymbolOp.build(properties=table | whole, result_types=[int_type(8)])
    called = high.CallOp.build(
        operands=[[place.results[0]]],
        properties={"callee": StringAttr("g.part.0")},
        result_types=[[]],
    )
    raised = raised_tree([place, called])
    raised.sym_name = StringAttr("f.cold")
    text = CWriter(raised).text()
    assert text == "void f_cold(void)\n{\n    g_part_0(table_3);\n    return;\n}\n"
    # What is no name of the program's is C as it stands.
    field = clike.NameOp(
        properties={"text": StringAttr("NtCurrentTeb()->Self")}, result_types=[clike.INT]
    )
    assert CWriter(raised).place(field.result)[0] == "NtCurrentTeb()->Self"


def test_what_nothing_in_the_function_sets_is_declared_with_no_value() -> None:
    """What was in a register or on the stack when it was entered, each once. A global has
    its declaration elsewhere, and so has a name a header gives."""
    f = Built()

    def read(text: str, kind: Attribute = U32, **properties: Attribute) -> SSAValue:
        name = clike.NameOp(
            properties={"text": StringAttr(text), **properties},
            result_types=[clike.LValueType(kind)],
        )
        return f.read(f.add(name))

    given = [read("in_EAX"), read("in_EAX"), read("in_use", address=IntAttr(0x2000)), read("errno")]
    f.statement(f.call("g", *given, read("stack_8", clike.ArrayType(U8, IntAttr(16)))))
    text = CWriter(f.function).text()
    assert text == (
        "void f(void)\n{\n    uint32_t in_EAX;\n    uint8_t stack_8[16];\n\n"
        "    g(in_EAX, in_EAX, in_use, errno, stack_8);\n}\n"
    )


def switched(case: list[Operation], default: list[Operation]) -> str:
    """A function that switches on a flag it loads from 0x20, `case` its case for 0 and
    `default` the rest, raised to C and printed."""
    address = ConstOp.of(0x20, 8)
    flag = LoadOp.of(address.result, 4)
    index = IndexCastUIOp.build(operands=[flag.result], result_types=[IndexType()])
    arms = [Region(Block([*arm, scf.YieldOp()])) for arm in (default, case)]
    numbers = DenseArrayBase.from_list(i64, [0])
    switch = scf.IndexSwitchOp(index.results[0], numbers, arms[0], arms[1:], [])
    return raised_text([address, flag, index, switch])


def test_a_signed_value_joined_with_another_is_made_unsigned_first() -> None:
    # The sign bit of either piece, copied, would lie over the other or past both.
    address, where = ConstOp.of(0x20, 8), ConstOp.of(0x40, 8)
    x = LoadOp.of(address.result, 4)
    signed = compute(OPCODE_NUMBERS["INT_SEXT"], [x.result], 8)
    both = compute(OPCODE_NUMBERS["PIECE"], [signed.result, signed.result], 16)
    text = raised_text([address, where, x, signed, both, StoreOp.of(where.result, both.result)])
    unsigned = "(uint64_t)(int64_t)local_1"
    assert f"((uint128_t){unsigned} << 64) | ({unsigned})" in text, text


def test_a_signed_value_widened_with_zeros_is_made_unsigned_first() -> None:
    # C widens a signed value by copying its sign bit, so `(int64_t)x` is made
    # `uint64_t` before it is widened with zeros.
    address, where = ConstOp.of(0x20, 8), ConstOp.of(0x40, 8)
    x = LoadOp.of(address.result, 4)
    signed = compute(OPCODE_NUMBERS["INT_SEXT"], [x.result], 8)
    wide = compute(OPCODE_NUMBERS["INT_ZEXT"], [signed.result], 16)
    text = raised_text([address, where, x, signed, wide, StoreOp.of(where.result, wide.result)])
    assert "(uint128_t)(uint64_t)(int64_t)" in text, text


def test_a_switch_on_a_flag_with_one_case_for_0_is_an_if() -> None:
    assert switched(stored(0x10, 1), stored(0x18, 2)) == (
        "void f(void)\n{\n"
        "    if (*(uint32_t *)32) {\n"
        "        *(uint32_t *)24 = 2;\n"
        "    } else {\n"
        "        *(uint32_t *)16 = 1;\n"
        "    }\n"
        "    return;\n}\n"
    )
    # With nothing to do but for 0, the test is turned over.
    assert switched(stored(0x10, 1), []) == (
        "void f(void)\n{\n    if (!*(uint32_t *)32) {\n        *(uint32_t *)16 = 1;\n    }\n"
        "    return;\n}\n"
    )
    assert switched([], []) == "void f(void)\n{\n    return;\n}\n"


# Variables merged


def param(f: Built, name: str, kind: Attribute = U32) -> SSAValue:
    """A parameter, which the function's other statements come after."""
    made = clike.ParamOp(
        properties={"sym_name": StringAttr(name)}, result_types=[clike.LValueType(kind)]
    )
    if f.body.first_op is None:
        f.body.add_op(made)
    else:
        f.body.insert_op_before(made, f.body.first_op)
    return made.result


def turn(f: Built, between: Callable[[SSAValue], object] = print) -> tuple[SSAValue, SSAValue]:
    """`x = 0; while (1) { y = x + 1; between(x); if (y) break; x = y; }`."""
    x, y = f.local("x"), f.local("y")
    f.statement(f.assign(x, f.const(0)))
    with f.loop(f.const(1)):
        f.statement(f.assign(y, f.binary("+", f.read(x), f.const(1))))
        between(x)
        jumping(f, y, clike.BreakOp)
        f.statement(f.assign(x, f.read(y)))
    return x, y


def test_a_value_carried_round_a_loop_is_changed_in_place() -> None:
    f = Built()
    _, y = turn(f, lambda x: None)
    f.statement(f.call("g", f.read(y)))
    assert f.printed("coalesce") == (
        "void f(void)\n{\n    uint32_t x;\n\n"
        "    x = 0;\n"
        "    while (1) {\n"
        "        x = x + 1;\n"
        "        if (x) break;\n"
        "    }\n"
        "    g(x);\n}\n"
    )


def wanted_at_once(f: Built) -> None:
    """`r = a % b; a = b; b = r;`: each copy sets what the other still reads."""
    a, b, r = f.local("a"), f.local("b"), f.local("r")
    with f.loop(f.const(1)):
        f.statement(f.assign(r, f.binary("%", f.read(a), f.read(b))))
        jumping(f, r, clike.BreakOp)
        f.statement(f.assign(a, f.read(b)))
        f.statement(f.assign(b, f.read(r)))
    f.statement(f.call("g", f.read(a)))


def read_after_set(f: Built) -> None:
    """The copy's variable is read after the other is set."""
    turn(f, lambda x: f.statement(f.call("g", f.read(x))))


def old_value_after(f: Built) -> None:
    """The copy's variable is read after the loop, as it was before the turn."""
    x, _ = turn(f, lambda x: None)
    f.statement(f.call("g", f.read(x)))


def continued(f: Built) -> None:
    """A `continue` goes back to where the copy's variable is read again."""
    turn(f, lambda x: jumping(f, f.local("t"), clike.ContinueOp))


def through_a_case(f: Built) -> None:
    """A case goes on into the default, which reads what the copy copies."""
    x, y, t = f.local("x"), f.local("y"), f.local("t")
    f.statement(f.assign(y, f.call("h")))
    regions = [Region(Block()), Region(Block())]
    with f.inside(regions[0].block):
        f.statement(f.assign(x, f.const(2)))
    with f.inside(regions[1].block):
        f.statement(f.call("g", f.read(y)))
        f.statement(f.assign(x, f.read(y)))
    numbers = {"values": ArrayAttr([IntAttr(0)])}
    test = f.region(f.read(t))
    f.block.add_op(clike.SwitchOp(properties=numbers, regions=[test, regions[1], regions[:1]]))
    f.statement(f.call("g", f.read(x)))


def set_on_one_side(f: Built) -> None:
    """A variable set on one side of `&&` only, which keeps its value on the other."""
    x, y, z = f.local("x"), f.local("y"), f.local("z")
    f.statement(f.assign(x, f.call("h")))
    f.statement(f.assign(y, f.const(3)))
    f.statement(f.call("g", f.read(y)))
    f.statement(f.assign(z, f.binary("&&", f.read(z), f.assign(x, f.const(5)))))
    f.statement(f.call("g", f.read(x)))
    f.statement(f.assign(y, f.read(x)))
    f.statement(f.call("g", f.read(y)))


def other_types(f: Built) -> None:
    x, y = f.local("x"), f.local("y", clike.IntType.of(32, True))
    f.statement(f.assign(y, f.call("h")))
    f.statement(f.assign(x, f.read(y)))
    f.statement(f.call("g", f.read(x)))


def address_taken(f: Built) -> None:
    """What the copy copies may be changed through its address before the copy is read."""
    x, y = f.local("x"), f.local("y")
    f.statement(f.assign(y, f.call("h")))
    address = f.add(clike.AddrOp(operands=[y], result_types=[clike.PointerType(U32)]))
    f.statement(f.call("g", address))
    f.statement(f.assign(x, f.read(y)))
    f.statement(f.call("k"))
    f.statement(f.call("g", f.read(x)))


def gone_back(f: Built) -> None:
    """A jump back, which the walk does not follow."""
    x, y = f.local("x"), f.local("y")
    f.label("L1")
    f.statement(f.assign(y, f.call("h")))
    f.statement(f.assign(x, f.read(y)))
    f.statement(f.call("g", f.read(x)))
    f.leap("L1")


def read_where_a_jump_goes(f: Built) -> None:
    """`x = h(); y = x; g(y); if (t) { y = 5; goto L1; } return; L1: g(x); g(y);`."""
    x, y = copied_first(f)
    with f.branch(f.read(f.local("t"))):
        f.statement(f.assign(y, f.const(5)))
        f.leap("L1")
    f.returning()
    f.label("L1")
    f.statement(f.call("g", f.read(x)))
    f.statement(f.call("g", f.read(y)))


def copied_first(f: Built) -> tuple[SSAValue, SSAValue]:
    """`x = h(); y = x; g(y);`, giving `x` and `y`."""
    x, y = f.local("x"), f.local("y")
    f.statement(f.assign(x, f.call("h")))
    f.statement(f.assign(y, f.read(x)))
    f.statement(f.call("g", f.read(y)))
    return x, y


def read_next_turn(f: Built) -> None:
    """`y` set where `x` is read again on the next turn only."""
    x, y = copied_first(f)
    with f.loop(f.const(1)):
        f.statement(f.call("g", f.read(x)))
        jumping(f, f.local("t"), clike.BreakOp)
        f.statement(f.assign(y, f.const(5)))
        f.statement(f.call("g", f.read(y)))


def after_the_turn(
    body: Callable[[SSAValue, SSAValue], object], test: Callable[[SSAValue], SSAValue]
):
    """`x = h(); y = x; g(y); do { body } while (test);`."""

    def shape(f: Built) -> None:
        x, y = copied_first(f)
        block = Block()
        with f.inside(block):
            body(x, y)
        f.block.add_op(clike.DoOp(regions=[Region(block), f.region(test(x))]))

    return shape


def read_next_turn_after_test(f: Built) -> None:
    """In a loop that tests after its turn, `x` is read again on the next turn only."""

    def body(x: SSAValue, y: SSAValue) -> None:
        f.statement(f.call("g", f.read(x)))
        f.statement(f.assign(y, f.const(5)))
        f.statement(f.call("g", f.read(y)))

    after_the_turn(body, lambda x: f.read(f.local("t")))(f)


def continued_to_test(f: Built) -> None:
    """A `continue` goes on to the test, which reads `x`, past where `x` is set."""

    def body(x: SSAValue, y: SSAValue) -> None:
        f.statement(f.assign(y, f.const(5)))
        jumping(f, f.local("t"), clike.ContinueOp)
        f.statement(f.assign(x, f.const(1)))

    after_the_turn(body, lambda x: f.binary("<", f.read(x), f.const(10)))(f)


def read_in_the_default(f: Built) -> None:
    """`y` set where `x` is read in a switch's default only."""
    x, y = copied_first(f)
    f.statement(f.assign(y, f.const(5)))
    f.statement(f.call("g", f.read(y)))
    regions = [Region(Block()), Region(Block())]
    with f.inside(regions[0].block):
        f.statement(f.call("g", f.read(y)))
        f.jump(clike.BreakOp)
    with f.inside(regions[1].block):
        f.statement(f.call("g", f.read(x)))
    numbers = {"values": ArrayAttr([IntAttr(0)])}
    test = f.region(f.read(f.local("t")))
    f.block.add_op(clike.SwitchOp(properties=numbers, regions=[test, regions[1], regions[:1]]))


def added_to(f: Built) -> None:
    """`x += y` sets `x` where `y` is still read: no plain copy."""
    x, y = f.local("x"), f.local("y")
    f.statement(f.assign(y, f.call("h")))
    f.statement(f.assign(x, f.read(y)))
    plus = {"op": StringAttr("+")}
    f.statement(f.add(clike.AssignOp(operands=[x, f.read(y)], properties=plus, result_types=[U32])))
    f.statement(f.call("g", f.read(y)))
    f.statement(f.call("g", f.read(x)))


def stepped(f: Built) -> None:
    """`x++` sets `x` where `y` is still read."""
    x, y = f.local("x"), f.local("y")
    f.statement(f.assign(y, f.call("h")))
    f.statement(f.assign(x, f.read(y)))
    step = clike.StepOp(
        operands=[x], properties={"op": StringAttr("+"), "post": IntAttr(1)}, result_types=[U32]
    )
    f.statement(f.add(step))
    f.statement(f.call("g", f.read(y)))
    f.statement(f.call("g", f.read(x)))


def copied_to_memory(f: Built) -> None:
    """A copy to memory, which is no variable."""
    x, p = f.local("x"), f.local("p", clike.PointerType(U32))
    f.statement(f.assign(x, f.call("h")))
    f.statement(f.assign(f.deref(p), f.read(x)))
    f.statement(f.call("g", f.read(x)))


def a_field(f: Built) -> None:
    """A structure set through a field after it is copied."""
    kind = clike.StructType(StringAttr("s"))
    s, t = f.local("s", kind), f.local("t", kind)

    def field(place: SSAValue) -> SSAValue:
        member = clike.MemberOp(
            operands=[place],
            properties={"field": StringAttr("f")},
            result_types=[clike.LValueType(U32)],
        )
        return f.add(member)

    f.statement(f.assign(field(t), f.const(1)))
    f.statement(f.assign(s, f.read(t)))
    f.statement(f.assign(field(t), f.const(2)))
    f.statement(f.call("g", f.read(field(s))))


def declared_with_a_value(f: Built) -> None:
    """A variable declared with its first value, which the walk does not see set."""
    x, y = f.local("x"), f.local("y")
    x.owner.detach()
    cast(clike.LocalOp, x.owner).init.add_block(f.region(f.call("h")).detach_block(0))
    f.block.add_op(cast(Operation, x.owner))
    f.statement(f.assign(y, f.read(x)))
    f.statement(f.call("g", f.read(y)))


def two_parameters(f: Built) -> None:
    """A copy of one parameter to another, neither of which is read as it came."""
    p, q = param(f, "p"), param(f, "q")
    f.statement(f.assign(p, f.const(5)))
    f.statement(f.assign(q, f.read(p)))
    f.statement(f.call("g", f.read(q)))


def read_before_set(f: Built) -> None:
    """A variable read before it is set, as a parameter is set before the function."""
    p, x = param(f, "p"), f.local("x")
    f.statement(f.call("g", f.read(x)))
    f.statement(f.assign(x, f.read(p)))
    f.statement(f.call("g", f.read(x)))


def test_variables_that_hold_two_wanted_values_at_once_are_not_merged() -> None:
    shapes = (
        wanted_at_once,
        read_after_set,
        old_value_after,
        continued,
        through_a_case,
        set_on_one_side,
        other_types,
        address_taken,
        gone_back,
        read_where_a_jump_goes,
        read_next_turn,
        read_next_turn_after_test,
        continued_to_test,
        read_in_the_default,
        added_to,
        stepped,
        copied_to_memory,
        a_field,
        declared_with_a_value,
        two_parameters,
        read_before_set,
    )
    for shape in shapes:
        before, after = Built(), Built()
        shape(before)
        shape(after)
        assert after.printed("coalesce") == before.printed(), shape.__name__


def test_a_variable_is_merged_past_a_label() -> None:
    f = Built()
    x, y = f.local("x"), f.local("y")
    f.statement(f.assign(y, f.call("h")))
    with f.branch(f.call("t")):
        f.leap("L1")
    f.statement(f.call("g", f.read(y)))
    f.label("L1")
    f.statement(f.assign(x, f.read(y)))
    f.statement(f.call("g", f.read(x)))
    assert f.printed("coalesce").split("\n\n")[1] == (
        f"{WHY}    x = h();\n    if (t()) goto L1;\n    g(x);\nL1:\n    g(x);\n}}\n"
    )


def here(f: Built) -> None:
    f.statement(f.call("here"))


def set_one(f: Built, x: SSAValue) -> None:
    f.statement(f.assign(x, f.const(1)))


def read_first(f: Built, x: SSAValue) -> None:
    f.statement(f.call("g", f.read(x)))
    set_one(f, x)


def in_one_arm(f: Built, x: SSAValue, other: Callable[[], object]) -> None:
    either(f, f.call("t"), lambda: set_one(f, x), other)


def passed_over(f: Built, x: SSAValue, before: bool) -> None:
    """`if (t()) goto L1; x = 1; L1:`, or the jump after `x` is set where that comes `before`."""
    if before:
        set_one(f, x)
    with f.branch(f.call("t")):
        f.leap("L1")
    if not before:
        set_one(f, x)
    f.label("L1")


def in_a_turn(f: Built, x: SSAValue, kind: str) -> None:
    with LOOPING[kind](f):
        set_one(f, x)


def in_a_turn_that_may_end_before(f: Built, x: SSAValue) -> None:
    with f.repeat(f.call("t")):
        with f.branch(f.call("h")):
            f.jump(clike.BreakOp)
        set_one(f, x)


def on_the_next_turn(f: Built, x: SSAValue) -> None:
    with f.loop(f.const(1)):
        here(f)
        set_one(f, x)


def after_a_jump_back(f: Built, x: SSAValue) -> None:
    set_one(f, x)
    f.label("L1")
    here(f)
    f.leap("L1")


# What sets `x` before a statement or not, and whether some way comes there without it.
SOME_WAY: dict[str, tuple[Callable[[Built, SSAValue], object], bool]] = {
    "nothing": (lambda f, x: None, True),
    "an assignment": (set_one, False),
    "a read and an assignment": (read_first, False),
    "a sum in place": (lambda f, x: f.statement(f.assign(x, f.const(1), "+")), True),
    "both arms": (lambda f, x: in_one_arm(f, x, lambda: set_one(f, x)), False),
    "one arm": (lambda f, x: in_one_arm(f, x, lambda: None), True),
    "the arm that goes on": (lambda f, x: in_one_arm(f, x, f.returning), False),
    "what a jump passes": (partial(passed_over, before=False), True),
    "what comes before a jump": (partial(passed_over, before=True), False),
    "the turns of a while": (partial(in_a_turn, kind="while"), True),
    "the turns of a do": (partial(in_a_turn, kind="do"), False),
    "a turn that may be left before": (in_a_turn_that_may_end_before, True),
    "one side of a test": (
        lambda f, x: f.statement(f.binary("&&", f.call("t"), f.assign(x, f.const(1)))),
        True,
    ),
    "what comes after it": (on_the_next_turn, True),
    "what is not followed": (after_a_jump_back, True),
}


@pytest.mark.parametrize("case", SOME_WAY)
def test_a_variable_is_unset_where_some_way_does_not_set_it(case: str) -> None:
    build, unset = SOME_WAY[case]
    f = Built()
    p, x = param(f, "p"), f.local("x")
    build(f, x)
    if case not in ("what comes after it", "what is not followed"):
        here(f)
    f.returning(f.binary("+", f.read(x), f.read(p)))
    calls = (op for op in f.function.walk() if isinstance(op, clike.CallOp))
    at = next(op for op in calls if op.callee == StringAttr("here")).parent_op()
    assert isinstance(at, clike.ExprOp)
    assert unset_at(f.function, at) == ({x} if unset else set())


def test_a_parameter_keeps_its_name_where_a_copy_of_it_is_merged() -> None:
    f = Built(returns=U32)
    p = param(f, "p")
    x = f.local("x")
    f.statement(f.assign(x, f.read(p)))
    with f.loop(f.const(1)):
        f.statement(f.assign(x, f.binary("-", f.read(x), f.const(1))))
        jumping(f, x, clike.BreakOp)
    f.returning(f.read(x))
    assert f.printed("coalesce") == (
        "uint32_t f(uint32_t p)\n{\n"
        "    while (1) {\n"
        "        p = p - 1;\n"
        "        if (p) break;\n"
        "    }\n"
        "    return p;\n}\n"
    )


def emptied(both: bool) -> str:
    """`y = h(); if (t) { x = y; } else { x = ...; } g(x);`, merged and printed: the
    second arm sets `x` to 1, or copies `y` too where `both` is set."""
    f = Built()
    x, y, t = f.local("x"), f.local("y"), f.local("t")
    f.statement(f.assign(y, f.call("h")))
    second = partial(f.read, y) if both else partial(f.const, 1)
    arms(f, f.read(t), x, partial(f.read, y), second)
    f.statement(f.call("g", f.read(x)))
    return f.printed("coalesce").split("\n\n")[1]


def test_an_arm_a_merge_empties_is_turned_round_or_taken_out() -> None:
    assert emptied(both=False) == (
        "    x = h();\n    if (!t) {\n        x = 1;\n    }\n    g(x);\n}\n"
    )
    assert emptied(both=True) == "    x = h();\n    g(x);\n}\n"


@pytest.mark.parametrize(
    ("held", "through", "merges"),
    [
        (U32, [clike.IntType.of(32, True), U32], True),
        (U32, [clike.IntType.of(8), U32], False),
        (U32, [clike.IntType.of(64), U32], False),
        (clike.FloatType.of(64), [clike.FloatType.of(32), clike.FloatType.of(64)], False),
    ],
    ids=["as wide", "narrower", "wider", "a real number"],
)
def test_a_copy_through_whole_numbers_as_wide_is_a_copy(
    held: Attribute, through: list[Attribute], merges: bool
) -> None:
    f = Built()
    x, y = f.local("x", held), f.local("y", held)
    f.statement(f.assign(y, f.call("h")))
    value = f.read(y)
    for kind in through:
        value = f.add(clike.CastOp(operands=[value], result_types=[kind]))
    f.statement(f.assign(x, value))
    f.statement(f.call("g", f.read(x)))
    text = f.printed("coalesce").split("\n\n")[1]
    assert (text == "    x = h();\n    g(x);\n}\n") == merges, text


def test_a_loop_that_tests_after_its_turn_is_followed() -> None:
    f = Built()
    x, y, t = f.local("x"), f.local("y"), f.local("t")
    body = Block()
    with f.inside(body):
        f.statement(f.assign(y, f.binary("*", f.read(x), f.const(3))))
        f.statement(f.assign(x, f.read(y)))
    test = f.region(f.binary("<", f.read(y), f.read(t)))
    f.block.add_op(clike.DoOp(regions=[Region(body), test]))
    f.statement(f.call("g", f.read(x)))
    assert f.printed("coalesce").split("\n\n")[1] == (
        "    do {\n        x = x * 3;\n    } while (x < t);\n    g(x);\n}\n"
    )


@contextmanager
def each(
    f: Built, step: Region, start: Region | None = None, test: Region | None = None
) -> Generator[None]:
    """`for (start; test; step)`, whose body is what is made inside the `with`."""
    body = Block()
    with f.inside(body):
        yield
    f.block.add_op(clike.ForOp(regions=[start or Region(), test or Region(), step, Region(body)]))


def test_what_is_read_after_each_statement_is_followed_through_a_for() -> None:
    """`y = 0; for (x = 0; x < n; x = z) { y += x; w++; } y += n; g(y);`."""
    f = Built()
    n, w, x, y, z = (f.local(name) for name in "nwxyz")
    f.statement(f.assign(y, f.const(0)))
    step = f.region(f.assign(x, f.read(z)))
    with each(
        f, step, f.region(f.assign(x, f.const(0))), f.region(f.binary("<", f.read(x), f.read(n)))
    ):
        f.statement(f.assign(y, f.read(x), "+"))
        f.statement(f.add(clike.StepOp(operands=[w], properties=STEP, result_types=[U32])))
    f.statement(f.assign(y, f.read(n), "+"))
    f.statement(f.call("g", f.read(y)))
    lives = Lives(frozenset([n, w, x, y, z]))
    # A sum in place reads what it adds to, and a step what it goes on from.
    assert lives.walked(list(f.body.ops)) == {n, w, z}
    statements = [op for op in f.function.walk() if isinstance(op, clike.ExprOp | clike.ForOp)]
    every = {n, w, y, z}
    assert [lives.after[op] for op in statements] == [every, {n, y}, every, every, {y}, set()]


@pytest.mark.parametrize("leaves", [False, True])
def test_a_for_with_no_test_is_left_by_its_ways_out_alone(leaves: bool) -> None:
    """`for (;; x = z) { if (x) continue; break; } g(y);`, and the same without `break`. A
    turn that is cut short takes the step as well."""
    f = Built()
    x, y, z = (f.local(name) for name in "xyz")
    with each(f, f.region(f.assign(x, f.read(z)))):
        jumping(f, x, clike.ContinueOp)
        if leaves:
            f.jump(clike.BreakOp)
    f.statement(f.call("g", f.read(y)))
    needed = Lives(frozenset([x, y, z])).walked(list(f.body.ops))
    assert needed == ({x, y, z} if leaves else {x, z})


@pytest.mark.parametrize("sometimes", [False, True])
def test_what_is_set_on_some_ways_only_is_needed_on_the_others(sometimes: bool) -> None:
    """`z && (x = y); g(x);` and `(x = y) && z; g(x);`."""
    f = Built()
    x, y, z = (f.local(name) for name in "xyz")
    if sometimes:
        f.statement(f.binary("&&", f.read(z), f.assign(x, f.read(y))))
    else:
        f.statement(f.binary("&&", f.assign(x, f.read(y)), f.read(z)))
    f.statement(f.call("g", f.read(x)))
    lives = Lives(frozenset([x, y, z]))
    assert lives.walked(list(f.body.ops)) == ({x, y, z} if sometimes else {y, z})
    assert list(lives.sets.values()) == [(x, {x} if sometimes else {x, z}, y)]


def test_variables_are_numbered_again_in_the_order_they_are_used() -> None:
    f = Built()
    n, seventh, third = f.local("n"), f.local("local_7"), f.local("local_3")
    f.local("local_9")
    f.statement(f.assign(third, f.call("h")))
    f.statement(f.assign(seventh, f.binary("+", f.read(third), f.read(n))))
    f.statement(f.call("g", f.read(seventh)))
    assert f.printed("coalesce") == (
        "void f(void)\n{\n"
        "    uint32_t n;\n    uint32_t local_1;\n    uint32_t local_2;\n    uint32_t local_3;\n\n"
        "    local_1 = h();\n    local_2 = local_1 + n;\n    g(local_2);\n}\n"
    )


def test_merges_go_on_while_a_copy_is_left_to_merge() -> None:
    f = Built(returns=U32)
    x, y, z, t = f.local("x"), f.local("y"), f.local("z"), f.local("t")
    f.statement(f.assign(y, f.call("h")))
    # Nothing is read after a `return`.
    with f.branch(f.read(t)):
        f.statement(f.assign(x, f.read(y)))
        f.statement(f.assign(x, f.binary("+", f.read(x), f.const(1))))
        f.returning(f.read(x))
    regions = [Region(Block()), Region(Block())]
    with f.inside(regions[0].block):
        f.statement(f.assign(z, f.read(y)))
        f.jump(clike.BreakOp)
    with f.inside(regions[1].block):
        f.statement(f.assign(z, f.const(1)))
    numbers = {"values": ArrayAttr([IntAttr(0)])}
    test = f.region(f.read(t))
    f.block.add_op(clike.SwitchOp(properties=numbers, regions=[test, regions[1], regions[:1]]))
    f.returning(f.read(z))
    assert f.printed("coalesce").split("\n\n")[1] == (
        "    z = h();\n"
        "    if (t) {\n        z = z + 1;\n        return z;\n    }\n"
        "    switch (t) {\n    case 0:\n        break;\n    default:\n        z = 1;\n    }\n"
        "    return z;\n}\n"
    )


def set_between(z_first: bool) -> str:
    """`y = h(); z = k(); g(z); x = y; g(x); z = x; g(z);`, with `z` set first where
    `z_first` is, merged and printed."""
    f = Built()
    x, y, z = f.local("x"), f.local("y"), f.local("z")
    for place, callee in ((z, "k"), (y, "h")) if z_first else ((y, "h"), (z, "k")):
        f.statement(f.assign(place, f.call(callee)))
    f.statement(f.call("g", f.read(z)))
    f.statement(f.assign(x, f.read(y)))
    f.statement(f.call("g", f.read(x)))
    f.statement(f.assign(z, f.read(x)))
    f.statement(f.call("g", f.read(z)))
    return f.printed("coalesce").split("\n\n")[1]


def test_a_merge_is_held_to_the_merges_before_it() -> None:
    # Once `y` is `x`, `z` meets `x` where it met `y`: set where the other is wanted.
    tail = "    g(z);\n    g(x);\n    z = x;\n    g(z);\n}\n"
    assert set_between(z_first=False) == "    x = h();\n    z = k();\n" + tail
    assert set_between(z_first=True) == "    z = k();\n    x = h();\n" + tail
    # And a copy of `y` is a copy of `x`.
    f = Built()
    x, y, w = f.local("x"), f.local("y"), f.local("w")
    f.statement(f.assign(y, f.call("h")))
    f.statement(f.assign(x, f.read(y)))
    f.statement(f.assign(w, f.read(y)))
    f.statement(f.call("g", f.read(x)))
    f.statement(f.call("g", f.read(w)))
    assert f.printed("coalesce").split("\n\n")[1] == "    w = h();\n    g(w);\n    g(w);\n}\n"


# Pointers


U8 = clike.IntType.of(8)


def through(f: Built, kind: Attribute, address: SSAValue) -> SSAValue:
    """`*(kind *)address`, a place."""
    pointer = converted(f, clike.PointerType(kind), address)
    return f.add(clike.DerefOp(operands=[pointer], result_types=[clike.LValueType(kind)]))


def loaded(f: Built, place: SSAValue, kind: Attribute, address: SSAValue) -> None:
    """`place = *(kind *)address;`."""
    f.statement(f.assign(place, f.read(through(f, kind, address))))


def put(f: Built, kind: Attribute, address: SSAValue, value: SSAValue) -> None:
    """`*(kind *)address = value;`."""
    f.statement(f.assign(through(f, kind, address), value))


def test_a_variable_reached_through_at_one_type_is_a_pointer() -> None:
    f = Built()
    p = param(f, "p")
    q, r, x = f.local("q"), f.local("r"), f.local("x", U8)
    loaded(f, x, U8, f.read(p))
    loaded(f, x, U8, f.binary("+", f.read(p), f.const(1)))
    f.statement(f.assign(p, f.binary("+", f.read(p), f.const(1))))
    f.statement(f.assign(q, f.read(p)))
    put(f, U8, f.binary("-", f.read(q), f.const(2)), f.read(x))
    with f.branch(f.binary("!=", f.read(q), f.const(0))):
        f.statement(f.call("g", f.read(q)))
    with f.branch(f.binary("<", f.read(q), f.binary("+", f.read(p), f.const(0xFFFFFFFD)))):
        f.statement(f.assign(q, f.const(0)))
    # A copy goes with what it is copied from, though nothing reads through it.
    f.statement(f.assign(r, f.read(q)))
    f.statement(f.call("g", f.read(r)))
    assert f.printed("pointers") == (
        "void f(uint8_t *p)\n{\n    uint8_t *q;\n    uint8_t *r;\n    uint8_t x;\n\n"
        "    x = *p;\n"
        "    x = p[1];\n"
        "    p = p + 1;\n"
        "    q = p;\n"
        "    q[-2] = x;\n"
        "    if (q != 0) {\n"
        "        g(q);\n"
        "    }\n"
        "    if (q < p - 3) {\n"
        "        q = 0;\n"
        "    }\n"
        "    r = q;\n"
        "    g(r);\n"
        "}\n"
    )


def test_an_array_of_bytes_reached_through_at_one_type_is_an_array_of_it() -> None:
    f = Built()
    i = f.local("i")
    frame = f.local("frame", clike.ArrayType(U8, IntAttr(24)))
    put(f, U64, f.read(frame), f.const(1))
    put(f, U64, f.binary("+", f.read(frame), f.const(16)), f.const(2))
    words = converted(f, clike.PointerType(U64), f.read(frame))
    element = f.add(
        clike.SubscriptOp(operands=[words, f.read(i)], result_types=[clike.LValueType(U64)])
    )
    f.statement(
        f.call("g", f.read(element), f.read(frame), f.binary("+", f.read(frame), f.const(8)))
    )
    declared, body = f.printed("pointers").split("\n\n")
    assert declared.endswith("    uint32_t i;\n    uint64_t frame[3];")
    assert body == "    frame[0] = 1;\n    frame[2] = 2;\n    g(frame[i], frame, frame + 1);\n}\n"


def test_an_array_reached_through_otherwise_stays_an_array_of_bytes() -> None:
    f = Built()
    i = f.local("i")
    two, odd, walked, one = (
        f.local(name, clike.ArrayType(U8, IntAttr(8))) for name in ("two", "odd", "walked", "one")
    )
    ragged = f.local("ragged", clike.ArrayType(U8, IntAttr(12)))
    # One reached at two widths, from a step its type does not divide, by bytes worked
    # out, or at a type its size is no whole number of stays an array of bytes; one of
    # bytes loses its casts all the same.
    put(f, U32, f.read(two), f.const(3))
    put(f, U64, f.read(two), f.const(4))
    put(f, U32, f.binary("+", f.read(odd), f.const(2)), f.const(5))
    put(f, U32, f.read(walked), f.const(6))
    f.statement(f.call("g", f.binary("+", f.read(walked), f.read(i))))
    put(f, U64, f.read(ragged), f.const(8))
    put(f, U8, f.binary("+", f.read(one), f.const(3)), f.const(7))
    declared, body = f.printed("pointers").split("\n\n")
    assert declared.endswith(
        "    uint32_t i;\n    uint8_t two[8];\n    uint8_t odd[8];\n"
        "    uint8_t walked[8];\n    uint8_t one[8];\n    uint8_t ragged[12];"
    )
    assert body == (
        "    *(uint32_t *)two = 3;\n"
        "    *(uint64_t *)two = 4;\n"
        "    *(uint32_t *)(odd + 2) = 5;\n"
        "    *(uint32_t *)walked = 6;\n"
        "    g(walked + i);\n"
        "    *(uint64_t *)ragged = 8;\n"
        "    one[3] = 7;\n"
        "}\n"
    )


def test_an_index_into_what_a_pointer_reaches_counts_elements() -> None:
    f = Built()
    p, i = param(f, "p"), param(f, "i")
    w = f.local("w")
    loaded(f, w, U32, f.binary("+", f.read(p), f.const(8)))
    loaded(f, w, U32, f.binary("+", f.read(p), f.binary("*", f.read(i), f.const(4))))
    loaded(f, w, U32, f.binary("+", f.read(p), f.binary("<<", f.read(i), f.const(3))))
    loaded(f, w, U32, f.binary("+", f.read(p), f.binary("*", f.read(i), f.const(12))))
    loaded(f, w, U32, f.binary("+", f.read(p), f.binary("<<", f.read(i), f.const(2))))
    f.statement(f.call("g", f.binary("+", f.read(p), f.binary("*", f.read(i), f.const(8)))))
    assert f.printed("pointers").split("\n\n")[1] == (
        "    w = p[2];\n"
        "    w = p[i];\n"
        "    w = p[i << 1];\n"
        "    w = p[i * 3];\n"
        "    w = p[i];\n"
        "    g(p + i * 2);\n"
        "}\n"
    )


def test_a_pointer_to_bytes_is_indexed_by_any_whole_number_on_either_side() -> None:
    f = Built()
    p, s = param(f, "p"), param(f, "s")
    i, j, q = f.local("i"), f.local("j"), f.local("q")
    x = f.local("x", U8)
    # `i` and `j` are numbers by what else is done with them, so the others hold addresses.
    f.statement(f.assign(i, f.binary(">>", f.read(j), f.const(1))))
    f.statement(f.assign(j, f.binary("*", f.read(i), f.const(3))))
    loaded(f, x, U8, f.binary("+", f.read(i), f.read(p)))
    loaded(f, x, U8, f.binary("+", f.read(p), f.binary("-", f.read(i), f.read(j))))
    f.statement(f.assign(q, f.binary("+", f.binary("+", f.read(s), f.const(2)), f.read(i))))
    loaded(f, x, U8, f.read(q))
    loaded(f, x, U8, f.binary("+", f.binary("+", f.read(s), f.const(2)), f.read(i)))
    declared, body = f.printed("pointers").split("\n\n")
    assert declared.startswith("void f(uint8_t *s, uint8_t *p)\n")
    assert "    uint8_t *q;\n" in declared
    assert body == (
        "    i = j >> 1;\n"
        "    j = i * 3;\n"
        "    x = p[i];\n"
        "    x = p[i - j];\n"
        "    q = s + 2 + i;\n"
        "    x = *q;\n"
        "    x = *(s + 2 + i);\n"
        "}\n"
    )


def test_a_copy_of_a_number_or_the_right_of_a_difference_holds_no_address() -> None:
    f = Built()
    e, i, k, m, n, u = (f.local(name) for name in "eikmnu")
    x = f.local("x", U8)
    # `i`, and `k` as a copy of it, are numbers, and of a difference only the left may
    # hold an address, so `u` and `e` are the addresses.
    f.statement(f.call("g", f.binary("*", f.read(i), f.const(3))))
    f.statement(f.assign(k, f.read(i)))
    loaded(f, x, U8, f.binary("+", f.read(u), f.read(k)))
    moved = f.binary("-", f.read(i), f.binary("+", f.read(m), f.read(n)))
    loaded(f, x, U8, f.binary("+", f.read(e), moved))
    assert f.printed("pointers").split("\n\n")[1] == (
        "    g(i * 3);\n    k = i;\n    x = u[k];\n    x = e[i - (m + n)];\n}\n"
    )


def test_a_sum_of_two_variables_either_of_which_may_be_an_address_is_left() -> None:
    f = Built()
    a, b, h, k, m, n, r = (f.local(name) for name in "abhkmnr")
    x = f.local("x", U8)
    # Nothing else says which of `a` and `b` is the address, and `m` may hold one too,
    # so `n + (m + 1)` is no step of `n`; nor, though `k` is a number, are `h + (k + m)`
    # of `h` and `r + k + m` of `r`.
    loaded(f, x, U8, f.binary("+", f.read(a), f.read(b)))
    loaded(f, x, U8, f.read(n))
    loaded(f, x, U8, f.binary("+", f.read(n), f.binary("+", f.read(m), f.const(1))))
    f.statement(f.call("g", f.binary("*", f.read(k), f.const(2))))
    loaded(f, x, U8, f.binary("+", f.read(h), f.binary("+", f.read(k), f.read(m))))
    loaded(f, x, U8, f.binary("+", f.binary("+", f.read(r), f.read(k)), f.read(m)))
    f.statement(f.call("g", f.read(m)))
    assert f.printed("pointers").split("\n\n")[1] == (
        "    x = *(uint8_t *)(a + b);\n"
        "    x = *(uint8_t *)n;\n"
        "    x = *(uint8_t *)(n + (m + 1));\n"
        "    g(k * 2);\n"
        "    x = *(uint8_t *)(h + (k + m));\n"
        "    x = *(uint8_t *)(r + k + m);\n"
        "    g(m);\n"
        "}\n"
    )


def test_a_variable_worked_on_as_a_number_stays_one() -> None:
    f = Built()
    a, h, i = (f.local(name) for name in "ahi")
    s, x, y = f.local("s", clike.IntType.of(32, True)), f.local("x", U8), f.local("y")
    loaded(f, x, U8, f.read(a))
    f.statement(f.assign(y, f.binary("*", f.read(a), f.const(2))))
    loaded(f, x, U8, f.read(h))
    f.statement(f.assign(x, converted(f, U8, f.read(h))))
    loaded(f, x, U8, f.read(i))
    f.statement(
        f.call("g", f.add(clike.AddrOp(operands=[i], result_types=[clike.PointerType(U32)])))
    )
    loaded(f, x, U8, f.read(s))
    assert f.printed("pointers").split("\n\n")[1] == (
        "    x = *(uint8_t *)a;\n"
        "    y = a * 2;\n"
        "    x = *(uint8_t *)h;\n"
        "    x = (uint8_t)h;\n"
        "    x = *(uint8_t *)i;\n"
        "    g(&i);\n"
        "    x = *(uint8_t *)s;\n"
        "}\n"
    )


def test_a_variable_moved_by_no_whole_step_stays_a_number() -> None:
    f = Built()
    a, v, w, z = (f.local(name) for name in "avwz")
    x, y = f.local("x", U8), f.local("y")
    # A number too far to be a step, an address, and two steps of which one is no whole
    # number of elements.
    loaded(f, x, U8, f.binary("+", f.read(w), f.const(0x404000)))
    address = f.add(clike.AddrOp(operands=[v], result_types=[clike.PointerType(U8)]))
    loaded(f, x, U8, f.binary("+", f.read(z), address))
    moved = f.binary("+", f.read(a), f.const(2))
    loaded(f, y, U32, f.binary("+", moved, f.binary("*", f.read(y), f.const(4))))
    assert f.printed("pointers").split("\n\n")[1] == (
        "    x = *(uint8_t *)(w + 0x404000);\n"
        "    x = *(uint8_t *)(z + &v);\n"
        "    y = *(uint32_t *)(a + 2 + y * 4);\n"
        "}\n"
    )


def test_a_variable_reached_at_two_types_or_between_elements_stays_one() -> None:
    f = Built()
    b, n, t, m, d, e, j = (f.local(name) for name in "bntmdej")
    x, y = f.local("x", U8), f.local("y")
    loaded(f, x, U8, f.read(b))
    loaded(f, y, U32, f.read(b))
    loaded(f, y, U32, f.read(n))
    loaded(f, y, U32, f.binary("+", f.read(n), f.const(2)))
    loaded(f, y, U32, f.binary("+", f.read(t), f.const(4096)))
    loaded(f, y, U32, f.binary("+", f.read(m), f.const(0xFFFFF000)))
    loaded(f, y, U32, f.binary("-", f.read(d), f.binary("*", f.read(y), f.const(4))))
    loaded(f, y, U32, f.binary("+", f.read(e), f.binary("<<", f.read(y), f.const(8))))
    loaded(f, y, U32, f.binary("+", f.read(j), f.binary("*", f.read(y), f.read(y))))
    assert f.printed("pointers").split("\n\n")[1] == (
        "    x = *(uint8_t *)b;\n"
        "    y = *(uint32_t *)b;\n"
        "    y = *(uint32_t *)n;\n"
        "    y = *(uint32_t *)(n + 2);\n"
        "    y = *(uint32_t *)(t + 0x1000);\n"
        "    y = *(uint32_t *)(m + 0xfffff000);\n"
        "    y = *(uint32_t *)(d - y * 4);\n"
        "    y = *(uint32_t *)(e + (y << 8));\n"
        "    y = *(uint32_t *)(j + y * y);\n"
        "}\n"
    )


def test_a_variable_compared_or_stepped_as_a_number_stays_one() -> None:
    f = Built()
    k, v, o, u, z = (f.local(name) for name in "kvouz")
    x = f.local("x", U8)
    loaded(f, x, U8, f.read(k))
    with f.branch(f.binary("<", f.read(k), f.const(5))):
        loaded(f, x, U8, f.read(v))
    with f.branch(f.binary("==", f.read(v), f.const(5))):
        put(f, U32, f.read(o), f.const(1))
    loaded(f, x, U8, f.read(u))
    with f.branch(f.binary("<", f.read(u), f.const(0))):
        loaded(f, x, U8, f.read(z))
    compound = clike.AssignOp(
        operands=[o, f.const(4)], properties={"op": StringAttr("+")}, result_types=[U32]
    )
    f.statement(f.add(compound))
    assert f.printed("pointers").split("\n\n")[1] == (
        "    x = *(uint8_t *)k;\n"
        "    if (k < 5) {\n"
        "        x = *(uint8_t *)v;\n"
        "    }\n"
        "    if (v == 5) {\n"
        "        *(uint32_t *)o = 1;\n"
        "    }\n"
        "    x = *(uint8_t *)u;\n"
        "    if (u < 0) {\n"
        "        x = *z;\n"
        "    }\n"
        "    o += 4;\n"
        "}\n"
    )


def test_a_pointer_set_to_a_number_takes_a_cast_and_one_stored_stays_a_number() -> None:
    f = Built()
    m, u, z, v, y = (f.local(name) for name in "muzvy")
    put(f, U32, f.read(u), f.read(m))
    loaded(f, y, U32, f.read(m))
    f.statement(f.assign(z, f.call("g")))
    f.statement(f.assign(v, f.const(0)))
    put(f, U32, f.read(z), f.read(through(f, U32, f.read(v))))
    assert f.printed("pointers").split("\n\n")[1] == (
        "    *u = m;\n"
        "    y = *(uint32_t *)m;\n"
        "    z = (uint32_t *)g();\n"
        "    v = 0;\n"
        "    *z = *v;\n"
        "}\n"
    )


def test_a_variable_compared_with_or_copied_to_a_number_stays_one() -> None:
    f = Built()
    h, u, r, y = (f.local(name) for name in "hury")
    wide = f.local("wide", clike.IntType.of(64))
    loaded(f, y, U32, f.read(h))
    with f.branch(f.binary("==", f.read(h), f.read(through(f, U32, f.read(u))))):
        loaded(f, y, U32, f.read(r))
    f.statement(f.assign(y, f.assign(r, f.call("g"))))
    put(f, U8, f.read(wide), f.const(1))
    f.statement(f.assign(wide, f.read(y)))
    assert f.printed("pointers").split("\n\n")[1] == (
        "    y = *(uint32_t *)h;\n"
        "    if (h == *u) {\n"
        "        y = *(uint32_t *)r;\n"
        "    }\n"
        "    y = r = g();\n"
        "    *(uint8_t *)wide = 1;\n"
        "    wide = y;\n"
        "}\n"
    )


def called(f: Built, target: SSAValue, argument: SSAValue) -> None:
    """`(*(code *)target)(argument);`."""
    code = clike.PointerType(clike.NamedType(StringAttr("code"), clike.VoidType()))
    arguments = [converted(f, code, f.read(target)), f.read(argument)]
    f.statement(f.add(clike.CallOp(operands=[arguments], result_types=[U32])))


def test_a_variable_called_or_set_where_it_is_declared_stays_one() -> None:
    f = Built()
    w, a, c_ = (f.local(name) for name in "wac")
    start = clike.LocalOp(
        properties={"sym_name": StringAttr("l")},
        regions=[f.region(f.const(5))],
        result_types=[clike.LValueType(U32)],
    )
    f.body.add_op(start)
    put(f, U32, f.read(w), f.const(1))
    called(f, w, w)
    put(f, U8, f.read(a), f.const(1))
    called(f, c_, a)
    put(f, U8, f.read(start.result), f.const(1))
    assert f.printed("pointers").split("\n\n")[1] == (
        "    uint32_t l = 5;\n"
        "    *(uint32_t *)w = 1;\n"
        "    (*(code *)w)(w);\n"
        "    *(uint8_t *)a = 1;\n"
        "    (*(code *)c)(a);\n"
        "    *(uint8_t *)l = 1;\n"
        "}\n"
    )


# Arguments of the printf family


U8_P = clike.PointerType(U8)


def string(f: Built, text: str) -> SSAValue:
    return f.add(
        clike.StringOp(properties={"text": StringAttr(text)}, result_types=[clike.PointerType(U8)])
    )


def widened(f: Built, place: SSAValue, *kinds: Attribute) -> SSAValue:
    """`place` read, then cast to each of `kinds` in turn."""
    value = f.read(place)
    for kind in kinds:
        value = converted(f, kind, value)
    return value


def printed_calls(f: Built) -> None:
    """Calls whose arguments are cast to other widths than they have."""
    u64 = clike.IntType.of(64)
    x, y, s = f.local("x"), f.local("y", u64), f.local("s", clike.IntType.of(32, True))
    ch, h, p = (
        f.local("ch", U8),
        f.local("h", clike.IntType.of(128)),
        f.local("p", clike.PointerType(U32)),
    )
    arguments = [(x, u64), (s, U32, u64), (ch, u64), (x, u64), (y, U32, u64), (x, u64)]
    arguments += [(h, u64), (s, clike.IntType.of(64, True)), (x, u64), (x, U8)]
    template = string(f, "%d %u %c %ld %d %s %d %d %zu %d")
    f.statement(f.call("printf", template, *(widened(f, *each) for each in arguments)))
    f.statement(f.call("__printf_chk", f.const(2), string(f, "%d"), widened(f, x, u64)))
    f.statement(f.call("printf", string(f, "%d"), widened(f, x, u64), widened(f, x, u64)))
    # A floating-point conversion is read from other registers than the rest.
    f.statement(f.call("printf", string(f, "%f %d"), widened(f, x, u64)))
    f.statement(f.call("printf", string(f, "%d %s"), widened(f, p, u64), widened(f, y, U8_P)))
    # The program has a function of its own by the last name.
    for callee in ("warnx", "scanf", "g", "warn"):
        f.statement(f.call(callee, string(f, "%d"), widened(f, x, u64)))
    f.statement(f.call("puts", widened(f, x, u64)))
    f.statement(f.call("printf", f.read(x), widened(f, x, u64)))
    f.statement(f.call("__printf_chk", f.const(2)))


def printing(system: str) -> str:
    """`printed_calls` after the operators pass, in a 64-bit program of `system`."""
    f = Built()
    printed_calls(f)
    own = {"warn": SimpleNamespace(thunk=None)}
    program = SimpleNamespace(meta={"os": system}.get, function_named=own.get)
    analysis = SimpleNamespace(pointer_size=8, program=program)
    text = f.printed("operators", "c_casts", context=SimpleNamespace(analysis=analysis))
    return text.split("\n\n")[1]


def test_an_argument_of_the_printf_family_is_not_cast_where_it_is_read_the_same() -> None:
    kept = (
        '    __printf_chk(2, "%d", x);\n'
        '    printf("%d", x, (uint64_t)x);\n'
        '    printf("%f %d", (uint64_t)x);\n'
        '    printf("%d %s", (uint64_t)p, (uint8_t *)y);\n'
        '    warnx("%d", x);\n'
        '    scanf("%d", (uint64_t)x);\n'
        '    g("%d", (uint64_t)x);\n'
        '    warn("%d", (uint64_t)x);\n'
        "    puts((uint64_t)x);\n"
        "    printf(x, (uint64_t)x);\n"
        "    __printf_chk(2);\n"
        "}\n"
    )
    assert printing("linux") == (
        '    printf("%d %u %c %ld %d %s %d %d %zu %d", x, s, ch, (uint64_t)x, (uint32_t)y, '
        "(uint64_t)x, (uint64_t)h, s, (uint64_t)x, (uint8_t)x);\n" + kept
    )
    # A long is 32 bits on Windows.
    assert printing("windows") == (
        '    printf("%d %u %c %ld %d %s %d %d %zu %d", x, s, ch, x, (uint32_t)y, (uint64_t)x, '
        "(uint64_t)h, s, (uint64_t)x, (uint8_t)x);\n" + kept
    )


# Variables narrowed


U64 = clike.IntType.of(64)


def test_a_variable_only_read_cut_narrower_is_the_narrower_number() -> None:
    f = Built()
    p = param(f, "p", U64)
    x, y, s = f.local("x", U64), f.local("y", U64), f.local("s", U64)
    u = f.local("u")
    f.statement(f.assign(x, converted(f, U64, f.call("g"))))
    f.statement(f.assign(x, f.read(y)))
    f.statement(f.assign(x, converted(f, clike.IntType.of(16), f.read(y))))
    f.statement(f.call("h", converted(f, U32, f.read(x)), converted(f, U32, f.read(p))))
    f.statement(f.assign(p, f.read(y)))
    f.statement(f.assign(s, f.const(0)))
    f.statement(f.call("h", converted(f, clike.IntType.of(32, True), f.read(s))))
    f.statement(f.call("h", converted(f, U32, f.read(y)), f.read(y)))
    # A variable read with the other sign only has that sign.
    f.statement(f.call("h", converted(f, clike.IntType.of(32, True), f.read(u))))
    assert f.printed("narrow") == (
        "void f(uint32_t p)\n{\n    uint32_t x;\n    uint64_t y;\n    int32_t s;\n"
        "    int32_t u;\n\n"
        "    x = g();\n"
        "    x = (uint32_t)y;\n"
        "    x = (uint32_t)(uint16_t)y;\n"
        "    h(x, p);\n"
        "    p = (uint32_t)y;\n"
        "    s = 0;\n"
        "    h(s);\n"
        "    h((uint32_t)y, y);\n"
        "    h(u);\n"
        "}\n"
    )


def test_a_variable_that_was_cut_itself_is_not_copied_to_itself() -> None:
    f = Built()
    x, y = f.local("x", U64), f.local("y")
    f.statement(f.assign(x, converted(f, U64, f.read(y))))
    with f.branch(f.call("t")):
        f.statement(f.assign(x, converted(f, U64, converted(f, U32, f.read(x)))))
        f.statement(f.call("s"))
    f.statement(f.call("h", converted(f, U32, f.read(x))))
    text = " ".join(f.printed("narrow").split())
    assert text.endswith("uint32_t x; uint32_t y; x = y; if (t()) { s(); } h(x); }")


def test_a_variable_uncut_or_cut_two_ways_or_to_a_truth_or_wider_stays_as_wide() -> None:
    f = Built()
    a, b, d, e = (f.local(name, U64) for name in "abde")
    q, w, z = f.local("q", U8_P), f.local("w", U64), f.local("z", U64)
    f.statement(f.call("h", f.binary("<", f.read(w), f.const(1))))
    f.statement(f.call("h", converted(f, U32, f.read(z)), f.read(z)))
    f.statement(f.call("h", converted(f, U32, f.read(a)), converted(f, U8, f.read(a))))
    f.statement(f.call("h", converted(f, clike.BOOL, f.read(b))))
    f.statement(f.call("h", converted(f, clike.IntType.of(128), f.read(d))))
    f.statement(f.call("h", converted(f, U8_P, f.read(e))))
    f.statement(f.call("h", converted(f, U32, f.read(q))))
    assert f.printed("narrow").split("\n\n")[1] == (
        "    h(w < 1);\n"
        "    h((uint32_t)z, z);\n"
        "    h((uint32_t)a, (uint8_t)a);\n"
        "    h((bool)b);\n"
        "    h((uint128_t)d);\n"
        "    h((uint8_t *)e);\n"
        "    h((uint32_t)q);\n"
        "}\n"
    )


def test_a_variable_set_but_as_a_statement_or_declared_with_a_value_stays_as_wide() -> None:
    f = Built()
    a, b, d = f.local("a", U64), f.local("b", U64), f.local("d", U64)
    start = clike.LocalOp(
        properties={"sym_name": StringAttr("l")},
        regions=[f.region(f.const(5))],
        result_types=[clike.LValueType(U64)],
    )
    f.body.add_op(start)
    f.statement(
        f.call("h", f.add(clike.AddrOp(operands=[a], result_types=[clike.PointerType(U64)])))
    )
    compound = clike.AssignOp(
        operands=[b, f.const(1)], properties={"op": StringAttr("+")}, result_types=[U64]
    )
    f.statement(f.add(compound))
    f.statement(f.call("h", f.assign(d, f.const(1))))
    for place in (a, b, d, start.result):
        f.statement(f.call("h", converted(f, U32, f.read(place))))
    assert f.printed("narrow").split("\n\n")[1] == (
        "    uint64_t l = 5;\n"
        "    h(&a);\n"
        "    b += 1;\n"
        "    h(d = 1);\n"
        "    h((uint32_t)a);\n"
        "    h((uint32_t)b);\n"
        "    h((uint32_t)d);\n"
        "    h((uint32_t)l);\n"
        "}\n"
    )


# The prototype of `main`

WORD = SimpleNamespace(analysis=SimpleNamespace(pointer_size=8))
CHARS = clike.PointerType(clike.NamedType(StringAttr("char"), clike.IntType.of(8, True)))


def main_of(returns: Attribute, *kinds: Attribute) -> tuple[Built, list[SSAValue]]:
    """A function named `main` with parameters of `kinds`, in that order."""
    f = Built(returns=returns)
    f.function.properties["sym_name"] = StringAttr("main")
    made = [param(f, f"param_{n}", kind) for n, kind in reversed(list(enumerate(kinds, 1)))]
    return f, made[::-1]


def subscripted(f: Built, pointer: SSAValue, index: int | None) -> SSAValue:
    """The place `pointer[index]`, or `*pointer` with no index."""
    kind = clike.LValueType(cast(clike.PointerType, clike.held(pointer)).pointee)
    if index is None:
        return f.add(clike.DerefOp(operands=[f.read(pointer)], result_types=[kind]))
    return f.add(clike.SubscriptOp(operands=[f.read(pointer), f.const(index)], result_types=[kind]))


def test_main_has_the_parameters_and_the_type_c_gives_it() -> None:
    kinds = (clike.IntType.of(32, True), clike.PointerType(U64), U64, U64)
    f, (argc, argv, envp, extra) = main_of(U64, *kinds)
    f.statement(f.call("strtol", f.read(subscripted(f, argv, 1)), f.const(0), f.const(10)))
    f.statement(f.call("h", f.binary("==", f.read(subscripted(f, argv, None)), f.const(0))))
    f.statement(f.call("h", f.binary("!=", f.const(0), f.read(subscripted(f, argv, 3)))))
    f.statement(f.call("h", converted(f, U8_P, f.read(subscripted(f, argv, 2))), f.read(argv)))
    f.statement(f.call("h", converted(f, U8_P, f.read(argv))))
    f.statement(f.call("h", f.read(argc), f.read(envp), f.read(extra)))
    f.returning(f.read(argc))
    assert f.printed("c_main", context=WORD) == (
        "int main(int argc, char **argv, char **envp, uint64_t param_4)\n{\n"
        "    strtol(argv[1], 0, 10);\n"
        "    h(*argv == 0);\n"
        "    h(0 != argv[3]);\n"
        "    h((uint8_t *)argv[2], argv);\n"
        "    h((uint8_t *)argv);\n"
        "    h(argc, envp, param_4);\n"
        "    return argc;\n"
        "}\n"
    )
    first = next(op for op in f.function.walk() if isinstance(op, clike.CallOp))
    assert [value.type for value in first.arguments] == [CHARS, U32, U32]


def test_an_unsigned_argc_that_is_only_read_is_an_int() -> None:
    f, (argc,) = main_of(U32, U32)
    f.returning(f.read(argc))
    assert f.printed("c_main", context=WORD) == "int main(int argc)\n{\n    return argc;\n}\n"
    (read,) = [op for op in f.function.walk() if isinstance(op, clike.ReadOp)]
    assert read.result.type == clike.IntType.of(32, True), "its reads are too"
    assert read.place.owner is f.body.first_op and read.place in f.body.first_op.results
    g, (argc,) = main_of(U32, U32)
    g.statement(g.assign(argc, g.const(0)))
    assert g.printed("c_main", context=WORD).startswith("int main(uint32_t argc)\n")
    h, _ = main_of(U32, U64)
    assert h.printed("c_main", context=WORD).startswith("int main(int argc)\n"), "never read"


def calling_itself(last: str = "") -> str:
    """`main(argc, argv)`, which copies `argv` where `argc` is not 0 and calls itself with its
    copy, or hands it to another function, or sets the copy to a number, where `last` says
    so."""
    f, (argc, argv) = main_of(U32, U32, U64)
    x = f.local("x", U64)
    with f.branch(f.read(argc)):
        f.statement(f.assign(x, f.read(argv)))
    if last == "set":
        f.statement(f.assign(x, f.const(3, U64)))
    if last == "stepped":
        f.statement(f.assign(x, f.const(3, U64), "+"))
    f.statement(f.call("main" if last != "called" else "h", f.const(5), f.read(x)))
    f.returning(f.read(argc))
    return f.printed("c_main", context=WORD)


def test_what_main_only_hands_on_to_itself_is_taken_away() -> None:
    assert calling_itself() == "int main(int argc)\n{\n    main(5);\n    return argc;\n}\n"
    for other in ("set", "stepped", "called"):
        assert calling_itself(other).startswith("int main(int argc, "), other


def test_main_keeps_a_type_its_parameter_is_used_as() -> None:
    f, params = main_of(VOID, U64, clike.PointerType(U8_P), clike.PointerType(U32))
    f.statement(f.call("h", *(f.read(subscripted(f, place, 1)) for place in params[1:])))
    f.statement(f.call("h", f.read(params[0])))
    assert f.printed("c_main", context=WORD).startswith(
        "void main(uint64_t argc, uint8_t **argv, uint32_t *envp)\n"
    )


def test_argv_used_as_more_than_strings_handed_on_keeps_its_type() -> None:
    uses: list[Callable[[Built, SSAValue], SSAValue]] = [
        lambda f, argv: f.binary("==", f.read(subscripted(f, argv, 1)), f.const(1)),
        lambda f, argv: f.binary("<", f.read(subscripted(f, argv, 1)), f.const(0)),
        lambda f, argv: f.add(
            clike.AddrOp(operands=[subscripted(f, argv, 1)], result_types=[clike.PointerType(U64)])
        ),
        lambda f, argv: f.binary("+", f.read(argv), f.const(8)),
        lambda f, argv: f.assign(f.local("x", U64), f.read(subscripted(f, argv, 1))),
        lambda f, argv: f.assign(argv, f.const(0)),
        lambda f, argv: f.read(
            f.add(
                clike.SubscriptOp(
                    operands=[f.read(f.local("t", U8_P)), f.read(argv)],
                    result_types=[clike.LValueType(U8)],
                )
            )
        ),
    ]
    for use in uses:
        f, (_, argv) = main_of(VOID, U32, clike.PointerType(U64))
        f.statement(f.call("h", use(f, argv)))
        assert f.printed("c_main", context=WORD).startswith("void main(int argc, uint64_t *argv)")


def test_main_s_unused_parameters_are_c_s_and_a_name_it_reads_is_kept() -> None:
    f, _ = main_of(U32, U32, U32, U64)
    envp = f.add(clike.NameOp(properties={"text": StringAttr("envp")}, result_types=[U64]))
    f.statement(f.call("h", envp))
    assert f.printed("c_main", context=WORD) == (
        "int main(int argc, char **argv, uint64_t param_3)\n{\n    h(envp);\n}\n"
    )
    g = Built(returns=U64)
    param(g, "param_1", U64)
    assert g.printed("c_main", context=WORD) == "uint64_t f(uint64_t param_1)\n{\n}\n"


I64 = clike.IntType.of(64, True)


def library_call(f: Built, callee: str, *arguments: SSAValue, kind: Attribute = I64) -> SSAValue:
    properties = {"callee": StringAttr(callee)}
    return f.add(clike.CallOp(operands=[arguments], properties=properties, result_types=[kind]))


def strtol_read(
    kind: Attribute = U32,
    *,
    end: int = 0,
    base: int = 10,
    op: str = "",
    cast: Attribute | None = None,
    passes: tuple[str, ...] = ("c_library",),
) -> tuple[str, Built]:
    """`x op= strtol(s, end, base)` for `x` holding `kind`, the call cast to `cast`
    first where one is given, after `passes`."""
    f = Built()
    x, s = f.local("x", kind), f.local("s", CHARS)
    value = library_call(f, "strtol", f.read(s), f.const(end), f.const(base))
    if cast is not None:
        value = f.add(clike.CastOp(operands=[value], result_types=[cast]))
    f.statement(f.assign(x, value, op))
    return f.printed(*passes), f


def test_a_strtol_in_base_ten_read_as_an_int_is_atoi() -> None:
    for kind in (U32, clike.INT, U8):
        text, f = strtol_read(kind)
        assert "x = atoi(s);" in text
        call = next(op for op in f.function.walk() if isinstance(op, clike.CallOp))
        assert call.result.type == clike.INT
        assert not any(isinstance(op, clike.ConstOp) for op in f.function.walk())
    assert "x = (uint32_t)atoi(s);" in strtol_read(U64, cast=U32)[0]
    # The cast of an `int` to what the variable holds is one C makes anyway.
    assert "x = atoi(s);" in strtol_read(cast=U32, passes=("c_library", "operators", "c_casts"))[0]
    # A cast to 64 bits says no more than what is read of it says.
    for cut, callee in ((U32, "atoi(s)"), (clike.IntType.of(64, True), "strtol(s, 0, 10)")):
        f = Built()
        x, s = f.local("x", U64), f.local("s", CHARS)
        value = library_call(f, "strtol", f.read(s), f.const(0), f.const(10))
        for kind in (U64, cut):
            value = f.add(clike.CastOp(operands=[value], result_types=[kind]))
        f.statement(f.assign(x, value))
        assert callee in f.printed("c_library")


def rooted(callee: str, wide: int = 64, own: bool = False) -> bool:
    """Whether a call of `callee` with a number so `wide` is the processor's square root, and
    still printed as the call; the program has a function by that name of its `own`."""
    kind = clike.FloatType(IntAttr(wide))
    f = Built()
    x = f.local("x", kind)
    f.statement(f.assign(x, library_call(f, callee, f.read(x), kind=kind)))
    found = SimpleNamespace(thunk=None if own else 0x1000)
    program = SimpleNamespace(function_named=lambda name: found)
    context = SimpleNamespace(analysis=SimpleNamespace(program=program))
    assert f"x = {callee}(x);" in f.printed("c_library", context=context)
    return any(isinstance(op, clike.IntrinsicOp) for op in f.function.walk())


def test_a_square_root_is_the_same_called_or_worked_out() -> None:
    assert rooted("sqrt") and rooted("sqrtf", 32)
    assert not rooted("sqrt", 32) and not rooted("sin") and not rooted("sqrt", own=True)


def test_other_strtol_calls_stay() -> None:
    for text in (
        # Another base, an end that is asked for, and the whole of a long read.
        strtol_read(base=16)[0],
        strtol_read(end=8)[0],
        strtol_read(U64)[0],
        # A truth asks whether the whole of the long is 0, and `+=` is no plain read.
        strtol_read(U64, cast=clike.BOOL)[0],
        strtol_read(op="+")[0],
    ):
        assert "strtol(" in text and "atoi" not in text


def test_a_call_of_strtol_with_other_arguments_stays() -> None:
    f = Built()
    x, s = f.local("x"), f.local("s", CHARS)
    f.statement(f.assign(x, library_call(f, "strtol", f.read(s), f.const(0))))
    assert "x = strtol(s, 0);" in f.printed("c_library")


def checked(template: str | None, flag: int | None = 1, *more: int) -> tuple[str, Built]:
    """`__printf_chk(flag, template, more...)` as a statement, after `c_library`; a
    template or a flag of None is a variable's."""
    f = Built()
    y, p = f.local("y"), f.local("p", CHARS)
    first = f.read(y) if flag is None else f.const(flag)
    if template is None:
        text = f.read(p)
    else:
        made = clike.StringOp(properties={"text": StringAttr(template)}, result_types=[CHARS])
        text = f.add(made)
    rest = (f.const(number) for number in more)
    f.statement(library_call(f, "__printf_chk", first, text, *rest, kind=U32))
    return f.printed("c_library"), f


def test_a_checked_printf_that_checks_nothing_is_printf() -> None:
    text, f = checked("%d of %s\n", 2, 7, 8)
    assert 'printf("%d of %s\\n", 7, 8);' in text
    assert "__printf_chk" not in text
    assert sum(isinstance(op, clike.ConstOp) for op in f.function.walk()) == 2


def test_a_checked_printf_that_checks_something_stays() -> None:
    for text in (
        # A `%n`, an argument taken by its number, a flag and a template not known.
        checked("%n")[0],
        checked("%1$d", 1, 3)[0],
        checked("%d", None, 3)[0],
        checked(None, 1, 3)[0],
    ):
        assert "__printf_chk(" in text


def test_a_checked_printf_given_a_flag_alone_stays() -> None:
    f = Built()
    f.statement(library_call(f, "__printf_chk", f.const(1), kind=U32))
    assert "__printf_chk(1);" in f.printed("c_library")


def flag_set(*values: str, op: str = "", kind: Attribute = U32, step: bool = False) -> str:
    """A variable `x` of `kind` set, a statement each, to each of `values` (a number,
    `t` for a truth, `y` for a number that is no truth), stepped where `step` says, and
    given back, after `narrow`."""
    f = Built(returns=U32)
    x, y = f.local("x", kind), f.local("y")
    for value in values:
        if value == "t":
            made = f.binary("<", f.read(y), f.const(3))
        elif value == "y":
            made = f.read(y)
        else:
            made = f.const(int(value))
        f.statement(f.assign(x, made, op))
    if step:
        f.statement(f.add(clike.StepOp(operands=[x], properties=STEP, result_types=[U32])))
    f.returning(f.read(x))
    return f.printed("narrow")


def test_a_variable_set_only_to_truths_is_a_bool() -> None:
    assert "bool x;" in flag_set("0", "t")
    assert "x = false;" in flag_set("1", "0")
    assert "x = true;" in flag_set("t", "1")
    assert "bool x;" in flag_set("1", kind=clike.INT)
    f = Built()
    x = f.local("x")
    local = cast(clike.LocalOp, x.owner)
    f.statement(f.assign(x, f.const(1)))
    f.returning(f.read(x))
    f.printed("narrow")
    reads = [use.operation for use in local.result.uses if isinstance(use.operation, clike.ReadOp)]
    assert reads and all(op.result.type == clike.BOOL for op in reads)


def test_a_variable_set_to_anything_else_stays() -> None:
    for text in (
        # A number of another value, one that is no truth, and a truth worked out with x.
        flag_set("0", "2"),
        flag_set("t", "y"),
        flag_set("1", op="|"),
        # A variable stepped, one only ever 0, and a pointer.
        flag_set("1", step=True),
        flag_set("0", "0"),
        flag_set("1", kind=clike.PointerType(U32)),
    ):
        assert "bool x;" not in text


def test_a_parameter_a_started_variable_and_a_set_in_an_expression_stay() -> None:
    f = Built(returns=U32)
    x, y, z, w = param(f, "x"), f.local("y"), f.local("z"), f.local("w")
    # Each is set to 1 alone, but `x` is a parameter, `y` starts as 5, and `z` is set to 1
    # in an expression `w` is set to.
    start = clike.ConstOp(properties={"value": IntAttr(5)}, result_types=[U32])
    cast(clike.LocalOp, y.owner).init.add_block(
        Block([start, clike.YieldOp(operands=[start.result])])
    )
    f.statement(f.assign(x, f.const(1)))
    f.statement(f.assign(y, f.const(1)))
    f.statement(f.assign(w, f.assign(z, f.const(1))))
    f.returning(f.binary("+", f.read(x), f.binary("+", f.read(y), f.read(w))))
    assert "bool" not in f.printed("narrow")


def test_glibc_checks_only_n_and_numbered_arguments_in_a_template() -> None:
    for template in ("plain", "%d %s\n", "100%%", "%-*.*f", "%'lld", "%%n", "%I64d", "%m", ""):
        assert printf.unchecked(template), template
    for template in ("%n", "%hhn", "%'n", "%-5n", "%1$d", "%*2$d", "%.*3$f", "ends in %", "%5%"):
        assert not printf.unchecked(template), template


def test_a_variable_that_is_read_unseen_is_set_wherever_it_was() -> None:
    """It is declared at the top too, as what reads it unseen may do so from there on."""
    for exposed in (False, True):
        f = Built()
        x = f.local("x")
        assert isinstance(x.owner, clike.LocalOp)
        x.owner.exposed = IntAttr(1) if exposed else None
        f.statement(f.call("g"))
        f.statement(f.assign(x, f.call("g")))
        f.statement(f.call("h", f.read(x)))
        passes = ("copies", "returns", "coalesce", "operators", "loops", "guards", "declare")
        plain = "void f(void)\n{\n    g();\n    h(g());\n}\n"
        kept = "void f(void)\n{\n    uint32_t x;\n\n    g();\n    x = g();\n    h(x);\n}\n"
        assert f.printed(*passes) == (kept if exposed else plain)


def test_what_is_worked_out_to_be_thrown_is_written_there() -> None:
    """The object that is thrown may be made in the same place, but not after a call that
    comes after it."""
    kind = clike.PointerType(clike.NamedType(StringAttr("T"), VOID))
    for between in (False, True):
        f = Built()
        x = f.local("x", kind)
        made = clike.NewOp(operands=[[f.const(1)]], result_types=[kind])
        f.statement(f.assign(x, f.add(made)))
        if between:
            f.statement(f.call("g"))
        thrown = clike.ThrowOp(regions=[f.region(f.read(x))])
        f.block.add_op(thrown)
        registry.get("passes", "copies").apply(ModuleOp([f.function]), cast(Any, None))
        value = clike.expression_of(thrown.value)
        assert value is not None
        assert isinstance(value.owner, clike.ReadOp if between else clike.NewOp)
