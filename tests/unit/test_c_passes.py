"""The passes over C's syntax tree, on functions built by hand."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, cast

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.codegen.c_high import Writer
from ouroboros.core.registry import registry
from ouroboros.dialects import c

U32 = c.IntType.of(32)
COMPARES = ("<", "<=", ">", ">=", "==", "!=", "&&", "||")


class Built:
    """A `c.func` made a statement at a time."""

    def __init__(self) -> None:
        self.body = Block()
        properties = {"sym_name": StringAttr("f"), "returns": c.VoidType()}
        self.function = c.FuncOp(properties=properties, regions=[Region(self.body)])
        self.block = self.body
        self.expression = Block()

    def local(self, name: str, kind: Attribute = U32) -> SSAValue:
        made = c.LocalOp(
            properties={"sym_name": StringAttr(name)},
            regions=[Region()],
            result_types=[c.LValueType(kind)],
        )
        self.body.add_op(made)
        return made.result

    def add(self, op: Operation) -> SSAValue:
        self.expression.add_op(op)
        return op.results[0]

    def read(self, place: SSAValue) -> SSAValue:
        return self.add(c.ReadOp(operands=[place], result_types=[c.held(place)]))

    def const(self, value: int) -> SSAValue:
        return self.add(c.ConstOp(properties={"value": IntAttr(value)}, result_types=[U32]))

    def deref(self, pointer: SSAValue) -> SSAValue:
        return self.add(c.DerefOp(operands=[self.read(pointer)], result_types=[c.LValueType(U32)]))

    def binary(self, symbol: str, lhs: SSAValue, rhs: SSAValue) -> SSAValue:
        properties = {"op": StringAttr(symbol)}
        kind = c.BOOL if symbol in COMPARES else U32
        return self.add(c.BinaryOp(operands=[lhs, rhs], properties=properties, result_types=[kind]))

    def unary(self, symbol: str, operand: SSAValue) -> SSAValue:
        properties = {"op": StringAttr(symbol)}
        kind = c.BOOL if symbol == "!" else U32
        return self.add(c.UnaryOp(operands=[operand], properties=properties, result_types=[kind]))

    def select(self, test: SSAValue, then: SSAValue, otherwise: SSAValue) -> SSAValue:
        return self.add(c.SelectOp(operands=[test, then, otherwise], result_types=[U32]))

    def assign(self, place: SSAValue, value: SSAValue) -> SSAValue:
        return self.add(
            c.AssignOp(
                operands=[place, value], properties={"op": StringAttr("")}, result_types=[U32]
            )
        )

    def region(self, value: SSAValue) -> Region:
        """What was made since the last region, ending in `value`."""
        self.expression.add_op(c.YieldOp(operands=[value]))
        made = Region(self.expression)
        self.expression = Block()
        return made

    def statement(self, value: SSAValue) -> None:
        self.block.add_op(c.ExprOp(regions=[self.region(value)]))

    def jump(self, kind: type[c.BreakOp | c.ContinueOp]) -> None:
        self.block.add_op(kind())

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
        self.block.add_op(c.WhileOp(regions=[cond, Region(body)]))

    @contextmanager
    def branch(self, test: SSAValue) -> Generator[None]:
        """`if (test)`, whose arm is what is made inside the `with`."""
        cond = self.region(test)
        then = Block()
        with self.inside(then):
            yield
        self.block.add_op(c.IfOp(regions=[cond, Region(then), Region(Block())]))

    def printed(self, *passes: str) -> str:
        module = ModuleOp([self.function])
        for name in passes:
            registry.get("passes", name).apply(module, cast(Any, None))
        module.verify()
        return Writer(self.function, cplusplus=False).text({})


def test_an_assignment_that_reads_its_place_is_compound() -> None:
    f = Built()
    x, y, z = f.local("x"), f.local("y"), f.local("z")
    p = f.local("p", c.PointerType(U32))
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
    assert f.printed("c_operators").split("\n\n")[1] == (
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
    assert f.printed("c_operators").split("\n\n")[1] == (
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


def jumping(f: Built, test: SSAValue, kind: type[c.BreakOp | c.ContinueOp]) -> None:
    """`if (test) break;` or `if (test) continue;`."""
    with f.branch(f.read(test)):
        f.jump(kind)


def guard(f: Built, x: SSAValue, y: SSAValue) -> None:
    """`if (x >= 10) { y = 1; break; }`."""
    with f.branch(f.binary(">=", f.read(x), f.const(10))):
        f.statement(f.assign(y, f.const(1)))
        f.jump(c.BreakOp)


def counting(stop: type[c.BreakOp | c.ContinueOp] | None = None, tested: bool = True) -> Built:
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
        counting()
        .printed("c_operators", "c_loops")
        .endswith("    for (x = 0; x < 10; x++) {\n" + work)
    )
    assert (
        counting(c.BreakOp)
        .printed("c_operators", "c_loops")
        .endswith("    for (x = 0; x < 10; x++) {\n        if (y) break;\n" + work)
    )
    # A `continue` would leave out the step, and a test that does not read the
    # counter does not count.
    for f in (counting(c.ContinueOp), counting(tested=False)):
        assert "for (" not in f.printed("c_operators", "c_loops")


def leaving(first: bool, extra: type[c.BreakOp | c.ContinueOp] | None = None) -> Built:
    """`while (1)` that begins (or ends) with `if (x >= 10) { y = 1; break; }`."""
    f = Built()
    x, y = f.local("x"), f.local("y")
    with f.loop(f.const(1)):
        if first:
            guard(f, x, y)
        if extra is not None:
            jumping(f, y, extra)
        f.statement(f.assign(x, f.binary("+", f.read(x), f.const(2))))
        if not first:
            guard(f, x, y)
    return f


def test_a_loop_that_begins_or_ends_by_leaving_tests_there() -> None:
    assert (
        leaving(first=True)
        .printed("c_loops")
        .endswith("    while (x < 10) {\n        x = x + 2;\n    }\n    y = 1;\n}\n")
    )
    assert (
        leaving(first=False)
        .printed("c_loops")
        .endswith("    do {\n        x = x + 2;\n    } while (x < 10);\n    y = 1;\n}\n")
    )
    # A `continue` goes on with a loop that tests first, so it may stay.
    assert "while (x < 10)" in leaving(first=True, extra=c.ContinueOp).printed("c_loops")
    # Another way out, or a `continue` that would go to the test of a `do`, keeps
    # the loop as it was.
    for f in (leaving(True, c.BreakOp), leaving(False, c.BreakOp), leaving(False, c.ContinueOp)):
        assert "while (1)" in f.printed("c_loops")
