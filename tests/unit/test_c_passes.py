"""The passes over C's syntax tree, on functions built by hand."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import partial
from types import SimpleNamespace
from typing import Any, cast

from xdsl.dialects import func, scf
from xdsl.dialects.builtin import (
    ArrayAttr,
    DenseArrayBase,
    IndexType,
    IntAttr,
    ModuleOp,
    StringAttr,
    i64,
)
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.codegen.c_high import Writer
from ouroboros.core.registry import registry
from ouroboros.dialects import c
from ouroboros.dialects.pcode import ConstOp, LoadOp, ReturnOp, StoreOp
from ouroboros.dialects.upstream import IndexCastUIOp
from ouroboros.passes.context import FunctionContext

U32 = c.IntType.of(32)
VOID = c.VoidType()
COMPARES = ("<", "<=", ">", ">=", "==", "!=", "&&", "||")


class Built:
    """A `c.func` made a statement at a time."""

    def __init__(self, returns: Attribute = VOID) -> None:
        self.body = Block()
        properties = {"sym_name": StringAttr("f"), "returns": returns}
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

    def call(self, callee: str, *arguments: SSAValue) -> SSAValue:
        properties = {"callee": StringAttr(callee)}
        return self.add(c.CallOp(operands=[arguments], properties=properties, result_types=[U32]))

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

    def returning(self, value: SSAValue | None = None) -> None:
        made = Region() if value is None else self.region(value)
        self.block.add_op(c.ReturnOp(regions=[made]))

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


def test_a_value_read_once_by_the_next_statement_is_written_there() -> None:
    f = Built()
    a, b, v, w, r, x = (f.local(name) for name in ("a", "b", "v", "w", "r", "x"))
    p = f.local("p", c.PointerType(U32))
    signed = f.local("s", c.IntType.of(32, True))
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
    assert f.printed("c_copies").split("\n\n")[1] == (
        "    x = f();\n"
        "    x = x + 1;\n"
        "    x = (int32_t)f();\n"
        "    v = f();\n"
        "    x = *p + v;\n"
        "    w = *p;\n"
        "    g(h(), w);\n"
        "    r = f();\n"
        "    return x && r;\n"
        "}\n"
    )


def arms(f: Built, test: SSAValue, x: SSAValue, *values: Callable[[], SSAValue]) -> None:
    """`if (test) { x = values[0](); } else { x = values[1](); }`."""
    branch = c.IfOp(regions=[f.region(test), Region(Block()), Region(Block())])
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
    # An arm that calls is left as a statement.
    arms(f, f.read(y), x, partial(f.read, z), partial(f.call, "f"))
    assert f.printed("c_copies").split("\n\n")[1] == (
        "    x = y >= z;\n"
        "    x = y < z;\n"
        "    x = y ? 1 : 0;\n"
        "    x = !!y;\n"
        "    x = y < z;\n"
        "    if (y) {\n"
        "        x = z;\n"
        "    } else {\n"
        "        x = f();\n"
        "    }\n"
        "}\n"
    )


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
            block.add_op(c.BreakOp())
        regions.append(Region(block))
    numbers = ArrayAttr([IntAttr(number) for number in range(len(values) - 1)])
    switch = c.SwitchOp(properties={"values": numbers}, regions=[cond, regions[-1], regions[:-1]])
    f.block.add_op(switch)


def either(f: Built, test: SSAValue, then: Callable[[], object], otherwise: Callable[[], object]):
    """`if (test) { then } else { otherwise }`, each arm made by what it is given."""
    made = c.IfOp(regions=[f.region(test), Region(Block()), Region(Block())])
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
    assert f.printed("c_returns") == (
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
    assert f.printed("c_returns").split("\n\n")[1] == (
        "    if (!y) return 5;\n    return x + 1;\n}\n"
    )
    f = Built(returns=U32)
    x, y = f.local("x"), f.local("y")
    cases(f, f.read(y), x, partial(f.const, 10), partial(f.const, 20), partial(f.const, 0))
    f.returning(f.read(x))
    assert f.printed("c_returns").split("\n\n")[1] == (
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
        jumping(f, y, c.BreakOp)
        f.statement(f.assign(x, f.const(1)))
        f.jump(c.BreakOp)
    with f.inside(regions[1].block):
        f.statement(f.assign(x, f.const(2)))
    numbers = {"values": ArrayAttr([IntAttr(0)])}
    test = f.region(f.read(y))
    f.block.add_op(c.SwitchOp(properties=numbers, regions=[test, regions[1], regions[:1]]))


def set_through(f: Built, x: SSAValue, y: SSAValue) -> None:
    """A case that goes on into the next, which sets `x` again."""
    cases(f, f.read(y), x, partial(f.const, 1), partial(f.const, 2), through=True)


def set_both_ways(f: Built, x: SSAValue, y: SSAValue) -> None:
    """Both ways set `x`."""
    arms(f, f.read(y), x, partial(f.const, 1), partial(f.const, 2))


def test_a_value_read_or_set_elsewhere_is_still_returned_from_its_variable() -> None:
    for shape in (read_between, set_on_one_way, left_before_set, set_through, set_both_ways):
        # Where both ways set it, `x` has another type than the function.
        f = Built(returns=c.IntType.of(32, True) if shape is set_both_ways else U32)
        x, y = f.local("x"), f.local("y")
        shape(f, x, y)
        f.returning(f.read(x))
        assert f.printed("c_returns").endswith("    return x;\n}\n"), shape.__name__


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
    assert f.printed("c_returns").split("\n\n")[1] == (
        "    if (y >= z) {\n        h();\n        return;\n    }\n    g();\n    k();\n}\n"
    )


def test_the_shorter_of_two_arms_that_go_elsewhere_comes_first() -> None:
    f = Built(returns=U32)
    y, z = f.local("y"), f.local("z")

    def longer() -> None:
        f.statement(f.call("g"))
        f.returning(f.const(1))

    either(f, f.binary("<", f.read(y), f.read(z)), longer, lambda: f.returning(f.const(2)))
    assert f.printed("c_returns").split("\n\n")[1] == (
        "    if (y >= z) return 2;\n    g();\n    return 1;\n}\n"
    )


def test_an_arm_whose_last_if_goes_elsewhere_both_ways_goes_elsewhere() -> None:
    f = Built(returns=U32)
    y, z = f.local("y"), f.local("z")

    def inner() -> None:
        either(f, f.read(y), lambda: f.returning(f.const(1)), lambda: f.returning(f.const(2)))

    either(f, f.binary("<", f.read(y), f.read(z)), inner, lambda: f.statement(f.call("g")))
    f.returning(f.const(3))
    assert f.printed("c_returns").split("\n\n")[1] == (
        "    if (y < z) {\n"
        "        if (y) return 1;\n"
        "        return 2;\n"
        "    }\n"
        "    g();\n"
        "    return 3;\n"
        "}\n"
    )


def test_a_function_with_a_label_keeps_its_statements() -> None:
    f = Built()
    f.statement(f.call("g"))
    f.block.add_op(c.LabelOp(properties={"label": StringAttr("L1")}))
    f.returning()
    # A jump could reach what would move, and before C23 a label needs a statement
    # after it.
    assert f.printed("c_returns").endswith("L1:\n    return;\n}\n")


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
    assert f.printed("c_operators", "c_loops", "c_declare") == (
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


def test_no_declaration_moves_where_a_jump_could_pass_it() -> None:
    f = Built()
    x = f.local("x")
    f.statement(f.assign(x, f.call("f")))
    f.block.add_op(c.LabelOp(properties={"label": StringAttr("L1")}))
    f.statement(f.call("g", f.read(x)))
    assert f.printed("c_declare").startswith("void f(void)\n{\n    uint32_t x;\n\n    x = f();\n")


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
    assert f.printed("c_operators").split("\n\n")[1] == (
        "    x = y > 1;\n"
        "    x = y <= 1;\n"
        "    x = y == 0;\n"
        "    x = y < 1;\n"
        "    x = 1 < 2;\n"
        "    x = 1 - y;\n"
        "}\n"
    )


# The raise


def stored(address: int, value: int) -> list[Operation]:
    """`*(uint32_t *)address = value;`, as p-code."""
    where, what = ConstOp.of(address, 8), ConstOp.of(value, 4)
    return [where, what, StoreOp.of(where.result, what.result)]


def switched(case: list[Operation], default: list[Operation]) -> str:
    """A function that switches on a flag it loads from 0x20, `case` its case for 0 and
    `default` the rest, raised to C and printed."""
    address = ConstOp.of(0x20, 8)
    flag = LoadOp.of(address.result, 4)
    index = IndexCastUIOp.build(operands=[flag.result], result_types=[IndexType()])
    arms = [Region(Block([*arm, scf.YieldOp()])) for arm in (default, case)]
    numbers = DenseArrayBase.from_list(i64, [0])
    switch = scf.IndexSwitchOp(index.results[0], numbers, arms[0], arms[1:], [])
    body = Block([address, flag, index, switch, ReturnOp.build(operands=[[]])])
    module = ModuleOp([func.FuncOp("f", ((), ()), Region(body))])
    context = FunctionContext(cast(Any, SimpleNamespace(language=None, abi=None)), 0)
    registry.get("passes", "c").apply(module, context)
    return Writer(cast(c.FuncOp, module.body.block.first_op), cplusplus=False).text({})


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
