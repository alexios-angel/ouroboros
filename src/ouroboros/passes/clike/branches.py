"""Branches kept few and shallow, as a person writes them.

A machine, a macro or a puzzle nests what can stand side by side, and writes twice what can
stand once. Here two tests of which one stands in the other, and which choose nothing else, are
one `a && b`, and a way out that a loop begins with, or a `do` ends with, is a part of the
loop's test. A way that changes nothing is not written. Two tests that lead to the same are one
`a || b`, and what both arms of an `if` begin or end with comes before or after it.
"""

from __future__ import annotations

from collections.abc import Sequence, Set
from typing import TypeGuard, cast

from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import (
    always_works,
    apart,
    effects,
    emptied,
    idle,
    meets,
    throws,
    told,
)
from ouroboros.passes.clike.expressions import (
    bits,
    expression,
    number,
    reads,
    tree,
    turned_test,
    variable,
)
from ouroboros.passes.clike.into_tests import set_inside
from ouroboros.passes.clike.leaps import leapt
from ouroboros.passes.clike.liveness import Live
from ouroboros.passes.clike.numbers import ARITHMETIC, fit
from ouroboros.passes.clike.operators import compound, stepped
from ouroboros.passes.clike.returns import jumps_out, settings
from ouroboros.passes.clike.statements import (
    assignment,
    away,
    endless,
    equal,
    jumps,
    last_calls,
    nests,
    statements_before,
    swapped,
    taken,
    work_of,
)
from ouroboros.passes.context import FunctionContext

# How many operations the question may take that is asked again after a loop it ends.
QUESTION = 6
# How many operations a value may take that a variable is set to before a test, needed or not.
USUAL = 5


def both(first: Region, symbol: str, second: Region) -> None:
    """Make the test in `first` ask what `second` does as well, after it and only where it
    has to: `a && b` or `a || b`."""
    ends = first.block.last_op
    left, right = clike.expression_of(first), clike.expression_of(second)
    assert ends is not None and left is not None and right is not None
    *ops, ended = taken(second.block)
    ended.erase()
    first.block.insert_ops_before(ops, ends)

    def with_left(right: SSAValue) -> SSAValue:
        top = right.owner
        assert isinstance(top, Operation)
        if isinstance(top, clike.BinaryOp) and top.op.data == symbol:
            # `a && (b && c)` is `(a && b) && c`, which needs no brackets.
            top.operands[0] = with_left(top.lhs)
            return right
        made = clike.BinaryOp(
            operands=[left, right], properties={"op": StringAttr(symbol)}, result_types=[clike.BOOL]
        )
        first.block.insert_op_after(made, top)
        return made.result

    ends.operands[0] = with_left(right)


def adds(statement: Operation) -> bool:
    """Whether a statement is `x += e;`, with this or another operator."""
    assign = expression(statement.value) if isinstance(statement, clike.ExprOp) else None
    return isinstance(assign, clike.AssignOp) and assign.op.data != ""


def begins(branch: clike.IfOp) -> bool:
    """Whether its block begins with an `if`, once what is set right before it is set in its
    test. What adds to a sum stays a statement, as it is work, not a part of a question."""
    before = statements_before(branch)
    if not any(adds(op) for op in before):
        set_inside(before, branch.cond)
    return branch.prev_op is None


def usual(statements: Sequence[Operation], test: Region) -> Live | None:
    """The variables that statements set, where they do nothing else and can as well be done
    before a test: it uses none of them and does not change what they are set to."""
    asked = list(test.walk())
    used = {value for op in asked for value in op.operands}
    changes = effects(asked)
    found: set[SSAValue] = set()
    for statement in statements:
        made = assignment(statement)
        work = [] if made is None else work_of(made)
        if made is None or made.place in used or not always_works(work):
            return None
        if len(work) > USUAL or (changes and any(isinstance(op, clike.ReadOp) for op in work)):
            return None
        found.add(made.place)
    return frozenset(found)


def set_before(branch: clike.IfOp, statements: list[Operation]) -> bool:
    """Have what an `if` begins by setting set before it, where only the `if` asks for that:
    `if (a) { v = x + 1; if (b) ... }` as `v = x + 1; if (a) { if (b) ... }`."""
    places, held = usual(statements, branch.cond), list(branch.walk())
    block = branch.parent_block()
    if places is None or block is None or not nests(branch):
        return False
    for place in places:
        used = [op for op in held if place in op.operands]
        # A turn of a loop may ask first for what the one before it set.
        if not isinstance(place.owner, clike.LocalOp) or not isinstance(used[0], clike.AssignOp):
            return False
        if any(use.operation not in used for use in place.uses):
            return False
    for one in statements:
        one.detach()
    block.insert_ops_before(statements, branch)
    return True


def joined(branch: clike.IfOp) -> bool:
    """`if (a) { if (b) { s; } }` as `if (a && b) { s; }`, and `if (a) { x = f(); if (x < 0) {
    s; } }` as `if (a && (x = f()) < 0) { s; }`."""
    inner = branch.then.block.last_op
    if not isinstance(inner, clike.IfOp) or branch.otherwise.block.first_op is not None:
        return False
    if inner.otherwise.block.first_op is not None:
        return False
    if not begins(inner) and not set_before(branch, statements_before(inner)):
        return False
    both(branch.cond, "&&", inner.cond)
    held = taken(inner.then.block)
    Rewriter.erase_op(inner)
    branch.then.block.add_ops(held)
    return True


def ended_alike(branch: clike.IfOp) -> bool:
    """`if (t) { a; s; } else { b; s; }` as `if (t) { a; } else { b; } s;`."""
    last, other = branch.then.block.last_op, branch.otherwise.block.last_op
    if last is None or other is None or not nests(branch) or not equal(last, other):
        return False
    Rewriter.erase_op(other)
    last.detach()
    Rewriter.insert_op(last, InsertPoint.after(branch))
    emptied(branch.then.block)
    return True


def began_alike(branch: clike.IfOp) -> bool:
    """`if (t) { s; a; } else { s; b; }` as `s; if (t) { a; } else { b; }`, where `t` does
    nothing but ask, and nothing that `s` changes."""
    first, other = branch.then.block.first_op, branch.otherwise.block.first_op
    if first is None or other is None or not nests(branch) or not equal(first, other):
        return False
    asked, work = list(branch.cond.walk()), list(first.walk())
    sets = [op for op in work if isinstance(op, clike.Store)]
    places = {op.operands[0] for op in sets}
    # No one but the function itself sees what a variable holds.
    seen = [op for op in work if op not in sets or not variable(op.operands[0])]
    if not idle(asked) or any(told(op, seen) or places & set(op.operands) for op in asked):
        return False
    Rewriter.erase_op(other)
    first.detach()
    Rewriter.insert_op(first, InsertPoint.before(branch))
    emptied(branch.then.block)
    return True


def whole(value: int, kind: Attribute) -> int | None:
    """`value` as C keeps it in the type `kind`, where that is one of whole numbers."""
    held = clike.bare(kind)
    if not isinstance(held, clike.IntType):
        return None
    return fit(value, (held.bits.data, bool(held.signed.data), 0))


def worked_out(value: SSAValue, place: SSAValue, known: int) -> int | None:
    """What a value comes to where `place` holds `known`. None where it reads another."""
    top, found = value.owner, number(value)
    if reads(value, place):
        found = known
    elif isinstance(top, clike.CastOp):
        found = worked_out(top.operands[0], place, known)
    elif isinstance(top, clike.BinaryOp) and top.op.data in ARITHMETIC:
        lhs, rhs = (worked_out(side, place, known) for side in (top.lhs, top.rhs))
        found = None if lhs is None or rhs is None else ARITHMETIC[top.op.data](lhs, rhs)
    return None if found is None else whole(found, value.type)


def equal_arm(branch: clike.IfOp) -> tuple[SSAValue, int, Block, Block] | None:
    """The variable `x` and the number 7 of `if (x == 7) { a; } else { b; }`, with the arm
    where `x` is that all along and the other one."""
    test = expression(branch.cond)
    if not isinstance(test, clike.BinaryOp) or test.op.data not in ("==", "!="):
        return None
    read, known = test.lhs.owner, number(test.rhs)
    if not isinstance(read, clike.ReadOp) or not variable(read.place) or known is None:
        return None
    arms = branch.then.block, branch.otherwise.block
    equal, other = arms if test.op.data == "==" else reversed(arms)
    for op in equal.walk():
        # A jump to a label comes from where `x` may be anything.
        if isinstance(op, clike.LabelOp):
            return None
        if isinstance(op, clike.Store) and op.operands[0] is read.place:
            return None
    return read.place, known, equal, other


def one_value(branch: clike.IfOp) -> bool:
    """`if (x != 7) { a; v = x - 1; } else { v = 6; }` as `if (x != 7) { a; } v = x - 1;`: a
    compiler puts the number in where it knows `x`."""
    found = equal_arm(branch)
    if found is None or not nests(branch):
        return False
    place, known, equal, other = found
    given, worked = assignment(equal.last_op), assignment(other.last_op)
    if given is None or worked is None or given.place is not worked.place:
        return False
    value, wanted = worked_out(worked.value, place, known), number(given.value)
    kind = clike.held(given.place)
    if value is None or wanted is None or whole(value, kind) != whole(wanted, kind):
        return False
    Rewriter.replace_op(cast(Operation, equal.last_op), cast(Operation, other.last_op).clone())
    return ended_alike(branch)


def repeated(one: Block, other: Block) -> bool:
    """Whether two blocks hold the same statements."""
    return len(one.ops) == len(other.ops) and all(map(equal, one.ops, other.ops))


def either(branch: clike.IfOp, ends: Set[Operation]) -> bool:
    """`if (a) { s; } else if (b) { s; } else { r; }` as `if (a || b) { s; } else { r; }`, also
    where it is the last arm that is `s`, and `if (a) { s; return; } if (b) { s; return; }` as
    `if (a || b) { s; return; }`."""
    then, otherwise = branch.then.block, branch.otherwise.block
    after = otherwise.first_op is None and away(then.last_op, ends)
    other = branch.next_op if after else clike.lone(otherwise)
    if not isinstance(other, clike.IfOp) or then.first_op is None:
        return False
    if not after and repeated(then, other.otherwise.block):
        swapped(other)
    if not repeated(then, other.then.block):
        return False
    both(branch.cond, "||", other.cond)
    Rewriter.insert_op(taken(other.otherwise.block), InsertPoint.before(other))
    Rewriter.erase_op(other)
    return True


def trimmed(region: Region) -> None:
    """Take out of an expression region what its value is not worked out from."""
    value = clike.expression_of(region)
    assert value is not None
    wanted = set(tree(value))
    for op in reversed(list(region.block.ops)):
        if op not in wanted and not isinstance(op, clike.YieldOp):
            Rewriter.erase_op(op)


def setting(statement: Operation | None) -> clike.AssignOp | None:
    """The `x = e` or `x += e` a statement is."""
    made = expression(statement.value) if isinstance(statement, clike.ExprOp) else None
    return made if isinstance(made, clike.AssignOp) else None


def choice(statement: Operation | None) -> clike.SelectOp | None:
    """The choice in `x = a ? p : q;`, or in `x += a ? p : q;`."""
    assign = setting(statement)
    made = None if assign is None else assign.value.owner
    return made if isinstance(made, clike.SelectOp) else None


def ways(value: SSAValue) -> list[SSAValue]:
    """What a value may be, by the choices it is made by."""
    top = value.owner
    return [*ways(top.then), *ways(top.otherwise)] if isinstance(top, clike.SelectOp) else [value]


def changes_nothing(assign: clike.AssignOp, value: SSAValue) -> bool:
    """Whether a place is as it was once `assign` sets it with `value`: `x = x`, `x += 0`."""
    symbol = assign.op.data
    if not symbol:
        return reads(value, assign.place)
    same = 0 if symbol in ("+", "-", "|", "^", "<<", ">>") else 1 if symbol in ("*", "/") else None
    return same is not None and number(value) == same and bits(assign.place) > 0


def one_side(statement: clike.ExprOp, side: int) -> list[Operation]:
    """`x = p;` for a statement `x = a ? p : q;`, and nothing where `x` stays as it was."""
    assign, select = setting(statement), choice(statement)
    assert assign is not None and select is not None
    if changes_nothing(assign, select.operands[side]):
        return []
    made = statement.clone()
    assign, select = setting(made), choice(made)
    assert assign is not None and select is not None
    value, kind = select.operands[side], select.result.type
    if kind not in (value.type, clike.held(assign.place)):
        converted = clike.CastOp(operands=[value], result_types=[kind])
        Rewriter.insert_op(converted, InsertPoint.before(select))
        value = converted.result
    assign.operands[1] = value
    trimmed(made.value)
    if not assign.op.data:
        compound(assign)
    stepped(assign)
    return [made]


def parted(statement: clike.ExprOp) -> clike.IfOp:
    """`x = a ? p : q;` as `if (a) { x = p; } else { x = q; }`, and `x = a ? p : x;` as `if (a)
    { x = p; }`."""
    select, ends = choice(statement), statement.value.block.last_op
    assert select is not None and ends is not None
    arms = [Region(Block(one_side(statement, side))) for side in (1, 2)]
    ends.operands[0] = select.cond
    trimmed(statement.value)
    cond = Region()
    statement.value.move_blocks(cond)
    branch = clike.IfOp(regions=[cond, *arms])
    Rewriter.replace_op(statement, branch)
    emptied(branch.then.block)
    return branch


def kept_else(statement: Operation) -> bool:
    """`x = a ? p : x;` as `if (a) { x = p; }`, and `x += a ? b ? 0 : p : q;` as `if (!a) { x +=
    q; } else if (!b) { x += p; }`."""
    assign, select = setting(statement), choice(statement)
    if assign is None or select is None or not isinstance(statement, clike.ExprOp):
        return False
    if not any(changes_nothing(assign, way) for way in ways(select.result)):
        return False
    branch = parted(statement)
    for arm in (branch.then.block, branch.otherwise.block):
        kept_else(cast(Operation, arm.last_op))
    second(branch)
    return True


def carrier(statement: Operation) -> clike.LocalOp | None:
    """The variable `v` of `x += v;` or `x = v;`, for `x` a variable or what the program
    names."""
    assign = setting(statement)
    read = None if assign is None else assign.value.owner
    if assign is None or not isinstance(read, clike.ReadOp):
        return None
    if not isinstance(assign.place.owner, clike.Variable | clike.NameOp):
        return None
    local = read.place.owner
    found = (
        isinstance(local, clike.LocalOp) and variable(read.place) and read.place is not assign.place
    )
    return local if found else None


def beside(statement: Operation, place: SSAValue) -> bool:
    """Whether a statement only sets another place than `place`, and does not read that."""
    other = assignment(statement)
    if other is None or not isinstance(other.place.owner, clike.Variable | clike.NameOp):
        return False
    if not (variable(other.place) or variable(place) or apart(other.place, place)):
        return False
    work = work_of(other)
    return other.place is not place and not (
        effects(work)
        or (throws(work) and not variable(place))
        or any(meets(op, place, False) for op in work)
    )


def passed_on(statement: clike.ExprOp) -> bool:
    """`if (a) { v = p; } else { v = 0; } x += v;` as `if (a) { x += p; }`, where one way at
    least leaves `x` as it was, and nothing but `x += v;` reads `v`."""
    local, assign = carrier(statement), setting(statement)
    if local is None or assign is None:
        return False
    before = statement.prev_op
    found = settings(before, local.result, set())
    while found is None and before is not None and beside(before, assign.place):
        before = before.prev_op
        found = settings(before, local.result, set())
    if found is None or len(found) != len(list(local.result.uses)) - 1:
        return False
    given = [cast(clike.AssignOp, assignment(each)) for each in found]
    work = [op for each in given for op in work_of(each)]
    if effects(work) or (throws(work) and throws(work_of(assign))):
        return False
    if not any(changes_nothing(assign, way) for each in given for way in ways(each.value)):
        return False
    for each in given:
        handed(each, assign)
    Rewriter.erase_op(statement)
    Rewriter.erase_op(local)
    return True


def handed(given: clike.AssignOp, assign: clike.AssignOp) -> None:
    """Have the statement `v = e;` do what `assign`, `x += v`, does with `e`."""
    statement, place, value = given.parent_op(), assign.place, given.value
    assert isinstance(statement, clike.ExprOp)
    if changes_nothing(assign, value):
        block = statement.parent_block()
        Rewriter.erase_op(statement)
        emptied(block)
        return
    if isinstance(place.owner, clike.NameOp):
        named = place.owner.clone()
        Rewriter.insert_op(named, InsertPoint.before(given))
        place = named.result
    if value.type != assign.value.type:
        converted = clike.CastOp(operands=[value], result_types=[assign.value.type])
        Rewriter.insert_op(converted, InsertPoint.before(given))
        value = converted.result
    made = clike.AssignOp(
        operands=[place, value], properties={"op": assign.op}, result_types=[assign.result.type]
    )
    Rewriter.replace_op(given, made)
    if not made.op.data:
        compound(made)
    stepped(made)
    kept_else(statement)


def holding(block: Block) -> int:
    """How many loops, choices and branches a block holds."""
    return sum(nests(op) for op in block.walk())


def asks(block: Block) -> bool:
    """Whether a block is no more than an `if`, once what is set right before that is set in
    its test, and a choice between two values is written as one."""
    last = block.last_op
    if isinstance(last, clike.ExprOp) and last.prev_op is None and choice(last) is not None:
        last = parted(last)
    return isinstance(last, clike.IfOp) and begins(last)


def second(branch: clike.IfOp) -> bool:
    """`if (a) { if (b) { s; } } else { r; }` as `if (!a) { r; } else if (b) { s; }`, as what
    the second arm asks stands no deeper than the first test. Of two arms that ask, the one
    that holds more comes second."""
    then, otherwise = branch.then.block, branch.otherwise.block
    if otherwise.first_op is None or (asks(otherwise) and holding(then) - 1 <= holding(otherwise)):
        return False
    if not asks(then):
        return False
    swapped(branch)
    return True


def only_leaves(guard: Operation | None) -> TypeGuard[clike.IfOp]:
    """Whether a statement is an `if (t) break;`."""
    return (
        isinstance(guard, clike.IfOp)
        and isinstance(clike.lone(guard.then.block), clike.BreakOp)
        and guard.otherwise.block.first_op is None
    )


def asked_first(loop: clike.WhileOp | clike.ForOp) -> bool:
    """`while (a) { if (!b) break; s; }` as `while (a && b) { s; }`, and `while (a) { x = f();
    if (x < 0) break; s; }` as `while (a && (x = f()) >= 0) { s; }`."""
    test, body = clike.expression_of(loop.cond), loop.body.block
    guard = next((op for op in body.ops if isinstance(op, clike.IfOp)), None)
    if test is None or number(test) is not None or not only_leaves(guard):
        return False
    if guard is body.last_op and guard is not body.first_op:
        return False  # the loop would do all it does in its test
    if not begins(guard):
        return False
    both(loop.cond, "&&", turned_test(guard))
    Rewriter.erase_op(guard)
    return True


def leaves_for(guard: Operation | None, way: type[Operation]) -> TypeGuard[clike.IfOp]:
    """Whether a statement is an `if` with no `else` that ends in a `return` or `break`."""
    return (
        isinstance(guard, clike.IfOp)
        and isinstance(guard.then.block.last_op, way)
        and guard.otherwise.block.first_op is None
        and not effects(guard.cond.walk())
    )


def asked_twice(loop: clike.WhileOp) -> bool:
    """`while (1) { if (a) return x; if (b) break; s; }` as `while (!a && !b) { s; } if (a)
    return x;`, where `a` is a short question that neither test can change."""
    test, first = expression(loop.cond), loop.body.block.first_op
    if not isinstance(test, clike.ConstOp) or not test.value.data:
        return False
    if not leaves_for(first, clike.ReturnOp) or len(list(first.cond.walk())) > QUESTION:
        return False
    second = first.next_op
    if not only_leaves(second) or not leaves_for(second, clike.BreakOp) or second.next_op is None:
        return False
    if jumps(loop, clike.BreakOp) != [second.then.block.last_op] or jumps_out(first):
        return False
    again = first.cond.clone()
    asked = turned_test(first)
    both(asked, "&&", turned_test(second))
    then = Region(Block(taken(first.then.block)))
    for op in (first, second):
        Rewriter.erase_op(op)
    loop.cond.erase_block(loop.cond.block)
    asked.move_blocks(loop.cond)
    Rewriter.insert_op(clike.IfOp(regions=[again, then, Region(Block())]), InsertPoint.after(loop))
    return True


def one_loop(loop: clike.WhileOp, ends: Set[Operation]) -> bool:
    """`while (1) { while (1) { r; if (a) break; s; } t; }` as `while (1) { r; if (a) { t;
    continue; } s; }`, where `t` holds no more than `s`, as it comes to stand deeper."""
    inner = loop.body.block.first_op
    if not (isinstance(inner, clike.WhileOp) and endless(inner) and endless(loop)):
        return False
    ways = jumps(inner, clike.BreakOp)
    guard = ways[0].parent_op() if len(ways) == 1 else None
    if not only_leaves(guard) or guard.parent_op() is not inner:
        return False
    rest = list(loop.body.block.ops)[1:]
    met = {op.label for op in inner.walk() if isinstance(op, clike.GotoOp)}
    if any(isinstance(op, clike.LabelOp) and op.label in met for op in rest):
        return False  # no jump goes into a block
    if sum(nests(op) for top in rest for op in top.walk()) > holding(inner.body.block) - 1:
        return False
    Rewriter.erase_op(ways[0])
    for op in rest:
        op.detach()
    guard.then.block.add_ops(rest)
    if not away(guard.then.block.last_op, ends):
        guard.then.block.add_op(clike.ContinueOp())
    loop.body.block.insert_ops_before(taken(inner.body.block), inner)
    Rewriter.erase_op(inner)
    return True


def asked_last(loop: clike.DoOp) -> bool:
    """`do { s; if (!b) break; } while (a);` as `do { s; } while (b && a);`."""
    guard = loop.body.block.last_op
    if not only_leaves(guard) or jumps(loop, clike.ContinueOp):
        return False
    asked = turned_test(guard)
    Rewriter.erase_op(guard)
    both(asked, "&&", loop.cond)
    loop.cond.erase_block(loop.cond.block)
    asked.move_blocks(loop.cond)
    return True


def flattened(op: Operation, ends: Set[Operation]) -> bool:
    """Whether a statement could be written flatter, as it is now."""
    if isinstance(op, clike.ExprOp):
        return kept_else(op) or passed_on(op)
    if isinstance(op, clike.IfOp):
        if leapt(op) or joined(op) or ended_alike(op) or began_alike(op):
            return True
        return one_value(op) or either(op, ends) or second(op)
    if isinstance(op, clike.WhileOp | clike.ForOp):
        return asked_first(op) or (
            isinstance(op, clike.WhileOp) and (asked_twice(op) or one_loop(op, ends))
        )
    return isinstance(op, clike.DoOp) and asked_last(op)


@register_pass
class Flat:
    """Joins tests that stand one in another."""

    name = "branches"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        ends = set() if context is None else last_calls(module, context.analysis.program)
        # Each comes after those it holds and those that follow it, as they are then.
        for op in list(module.walk(reverse=True, region_first=True)):
            while flattened(op, ends):
                pass
