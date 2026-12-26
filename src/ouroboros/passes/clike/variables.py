"""Passes over the `clike` dialect that leave a function the variables a person would write:
a variable set, then read once by the next statement, is written where it is read; two
arms that each only set one variable become one `?:`; a variable that only carries a
value to a `return` is returned where it is set, and no `else` follows an arm that
goes elsewhere; and each variable is declared in the innermost block that uses it,
where it is first set. After rev.ng's Clift transforms (its variable scopes, hoisted
initializers and terminal branches), read for their ideas; none of their code is here.
"""

from __future__ import annotations

from collections.abc import Iterator, Set
from typing import cast

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import (
    effects,
    movable,
    never_itself,
    own,
    settled,
    worked_out_first,
)
from ouroboros.passes.clike.expressions import (
    before_cast,
    bits,
    drop,
    expression,
    negated,
    number,
    same,
    truth,
    variable,
)
from ouroboros.passes.clike.liveness import Sets, followed, lives_of
from ouroboros.passes.clike.statements import (
    LOOPS,
    assignment,
    away,
    closed,
    closing,
    copied,
    endless,
    holds_statements,
    jumps,
    last_calls,
    onward,
    statement_blocks,
    sunk,
    swapped,
    work_of,
)
from ouroboros.passes.context import FunctionContext


def cut(value: SSAValue, read: clike.ReadOp) -> bool:
    """Whether what a variable is read for is to set a place that takes no more bits than the
    variable has, and so takes the same ones of the whole number `value` it was given."""
    use = read.result.get_unique_use()
    assign = None if use is None else use.operation
    if not isinstance(assign, clike.AssignOp) or assign.op.data:
        return False
    return bits(value) > 0 and 1 < bits(assign.place) <= bits(read.result)


def written_at(ops: list[Operation], value: SSAValue, read: clike.ReadOp) -> None:
    """Work out `value`, which `ops` do, where an expression has `read`, and in its place."""
    block = read.parent_block()
    assert block is not None
    for op in ops:
        op.detach()
        block.insert_op_before(op, read)
    if value.type != read.result.type and not cut(value, read):
        # The assignment changed the value's type; written in place, a cast does.
        cast = clike.CastOp(operands=[value], result_types=[read.result.type])
        block.insert_op_before(cast, read)
        value = cast.result
    read.result.replace_all_uses_with(value)
    drop(read.result)


def folded(before: Operation, statement: Operation) -> bool:
    """Write the value `before` sets where `statement` reads it, when nothing else reads
    the variable and the move changes nothing either does."""
    assign = assignment(before)
    region = worked_out_first(statement)
    if assign is None or region is None or not region.blocks:
        return False
    place = assign.place
    users = [use.operation for use in place.uses]
    read = next((op for op in users if op is not assign), None)
    if not isinstance(place.owner, clike.LocalOp) or not variable(place) or len(users) != 2:
        return False
    if not isinstance(read, clike.ReadOp) or read.parent_block() is not region.block:
        return False
    if not movable(assign, read, region):
        return False
    written_at(work_of(assign), assign.value, read)
    Rewriter.erase_op(before)
    Rewriter.erase_op(place.owner)
    return True


def low(value: SSAValue, wide: int) -> Operation:
    """What works out the lowest `wide` bits of a whole number, past the casts that keep
    those."""
    while (
        isinstance(made := value.owner, clike.CastOp)
        and min(bits(value), bits(made.operand)) >= wide
    ):
        value = made.operand
    return cast(Operation, value.owner)


def stepped_from(value: SSAValue, wide: int) -> tuple[clike.ReadOp, StringAttr] | None:
    """What `value` is one more or one less than, in its lowest `wide` bits, and which."""
    total = low(value, wide)
    if not isinstance(total, clike.BinaryOp) or total.op.data not in ("+", "-"):
        return None
    read = low(total.lhs, wide)
    return (read, total.op) if isinstance(read, clike.ReadOp) and number(total.rhs) == 1 else None


def stepped_past(before: Operation | None, statement: Operation) -> None:
    """`t = p; p = t + 1;` as `t = p++;`, and `t = p + 1; p = t;` as `t = ++p;`, where `p`
    is not a variable of the function's own: the steps of those tell what a loop counts."""
    first, second = assignment(before), assignment(statement)
    wide = 0 if second is None else bits(second.place)
    if first is None or second is None or not wide or bits(first.place) < wide:
        return
    read, again = low(first.value, wide), low(second.value, wide)
    post = stepped_from(second.value, wide)
    found = post or stepped_from(first.value, wide)
    if found is None or (post is None and bits(first.place) > wide):
        return
    read, again = (read, found[0]) if post else (found[0], again)
    if not isinstance(read, clike.ReadOp) or own(read.place) or not same(read.place, second.place):
        return
    if not isinstance(again, clike.ReadOp) or again.place is not first.place:
        return
    step = clike.StepOp(
        operands=[read.place],
        properties={"op": found[1], "post": IntAttr(int(post is not None))},
        result_types=[read.result.type],
    )
    if post:
        Rewriter.replace_op(read, step)
    else:
        put(first, step)
    Rewriter.erase_op(statement)


def put(assign: clike.AssignOp, step: clike.StepOp) -> None:
    """Have a statement set its place to what `step` gives, as a number of its own type."""
    old, block = assign.value, assign.parent_block()
    assert block is not None
    made: Operation = step
    block.insert_op_before(made, assign)
    if old.type != step.result.type:
        made = clike.CastOp(operands=[step.result], result_types=[old.type])
        block.insert_op_before(made, assign)
    # What works out the place stays with the step.
    assign.set_operands([assign.place, made.results[0]])
    drop(old)


def fold(block: Block) -> None:
    """Fold each statement into the next where `folded` allows, first to last."""
    statement = block.first_op
    while statement is not None:
        before = statement.prev_op
        if before is None or not folded(before, statement):
            statement = statement.next_op


def truthful(value: SSAValue) -> bool:
    """Whether a value is a truth, or a choice of one and 0 or 1, which `logical` makes one."""
    select = before_cast(value).owner
    if not isinstance(select, clike.SelectOp):
        return truth(value) is not None
    arms = select.operands[1:]
    return any(number(arm) in (0, 1) for arm in arms) and any(map(truthful, arms))


def called(assign: clike.AssignOp | None) -> clike.CallOp | None:
    """The call whose value, or that value cast, is all an assignment sets its place to."""
    made = None if assign is None else before_cast(assign.value).owner
    return made if isinstance(made, clike.CallOp) else None


def chosen(branch: clike.IfOp, short: bool) -> None:
    """`if (t) { x = a; } else { x = b; }` as `x = t ? a : b;`, and as `x = t;` or
    `x = !t;` where `a` and `b` are 1 and 0, when working out neither has an effect but that
    of a call it is, or took a statement of its own (`short`)."""
    first = assignment(clike.lone(branch.then.block))
    second = assignment(clike.lone(branch.otherwise.block))
    if first is None or second is None or first.place is not second.place:
        return
    work = [*work_of(first), *work_of(second)]
    if not variable(first.place):
        return
    # With a truth beside 0 or 1 it comes to be a `&&` or a `||`, where a reader looks for what
    # is done only sometimes.
    sides = {number(each.value): truthful(each.value) for each in (first, second)}
    # A call that is all of a side is seen at once in a `?:`, as one deeper in it is not.
    if not (sides.keys() & {0, 1} and any(sides.values())) and (
        not short
        or effects([op for op in work if op not in map(called, (first, second))])
        or any(isinstance(op, clike.SelectOp) for op in work)
    ):
        return
    test = clike.expression_of(branch.cond)
    yielded = branch.cond.block.last_op
    assert test is not None and yielded is not None
    for op in work:
        op.detach()
        branch.cond.block.insert_op_before(op, yielded)
    made = choice(test, first.value, second.value, first.place, yielded)
    branch.cond.block.insert_op_before(made, yielded)
    yielded.set_operands([made.result])
    statement = clike.ExprOp(regions=[Region()])
    branch.cond.move_blocks(statement.value)
    Rewriter.replace_op(branch, statement)
    for side in (first.value, second.value, test):
        drop(side)


def arms_chosen(branch: clike.IfOp) -> None:
    """Make each arm as few statements as it can be, then `chosen`."""
    arms = branch.then.block, branch.otherwise.block
    short = all(clike.lone(arm) is not None for arm in arms)
    for arm in arms:
        fold(arm)
    # What a call gives is put in a variable first, wherever it goes then.
    chosen(branch, short or any(called(assignment(clike.lone(arm))) for arm in arms))


def choice(
    test: SSAValue, then: SSAValue, otherwise: SSAValue, place: SSAValue, before: Operation
) -> clike.AssignOp:
    """`place = test ? then : otherwise`, the choice made right `before` an operation;
    as `place = test` or `place = !test` where the two are 1 and 0 and `test` a truth."""
    numbers = (number(then), number(otherwise))
    kind = clike.held(place)
    if test.type == clike.BOOL and numbers in ((1, 0), (0, 1)):
        value = test if numbers == (1, 0) else negated(test, truth=False)
    else:
        select = clike.SelectOp(operands=[test, then, otherwise], result_types=[kind])
        block = before.parent_block()
        assert block is not None
        block.insert_op_before(select, before)
        value = select.result
    properties = {"op": StringAttr("")}
    return clike.AssignOp(operands=[place, value], properties=properties, result_types=[kind])


@register_pass
class Copies:
    """Writes a value where it is read, and two arms that set one variable as one `?:`.
    A loop's step goes last first, where nothing after it reads or sets its variable, so
    that what was worked out before the step is written where it is read after it."""

    name = "copies"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        for function in module.ops:
            if isinstance(function, clike.FuncOp):
                settled(function, context)
        # The innermost first, so that an arm made one assignment can be chosen in turn.
        for op in reversed(list(module.walk())):
            if isinstance(op, clike.IfOp):
                arms_chosen(op)
            elif isinstance(op, clike.WhileOp):
                sunk(op)
        for block in statement_blocks(module):
            for statement in list(block.ops)[1:]:
                stepped_past(statement.prev_op, statement)
            fold(block)


# Variables that never hold two wanted values at once


def meet(sets: Sets, a: SSAValue, b: SSAValue) -> bool:
    """Whether one of `a` and `b` is set, but for a copy of the other, where the other is
    read later: then they hold two wanted values at once."""
    for place, live, source in sets.values():
        other = b if place is a else a if place is b else None
        if other is not None and other in live and source is not other:
            return True
    return False


def pairs(function: clike.FuncOp) -> Iterator[tuple[SSAValue, SSAValue]]:
    """For each plain copy of one variable to another of its type, the one that stays
    and the one that goes: a parameter stays, or else the variable the copy sets."""
    for op in function.walk():
        assign = assignment(op)
        source = copied(assign)
        if assign is None or source is None or source is assign.place:
            continue
        if not (followed(source) and followed(assign.place)):
            continue
        if clike.held(source) != clike.held(assign.place):
            continue
        keep, gone = assign.place, source
        if isinstance(source.owner, clike.ParamOp):
            keep, gone = source, assign.place
        if isinstance(gone.owner, clike.LocalOp):
            yield keep, gone


def merged(keep: SSAValue, gone: SSAValue, sets: Sets) -> None:
    """`gone` read and set as `keep`, and the copies between them taken out. In `sets`,
    `gone` becomes `keep`: two variables that never hold two wanted values at once are,
    as one, read later wherever either was. `sets` keeps the copies taken out, and where
    one was what read `gone` last, or a test went with it, says more is read later than
    is, which can keep a merge from being made but never makes a wrong one."""
    gone.replace_all_uses_with(keep)
    Rewriter.erase_op(cast(Operation, gone.owner))
    never_itself(keep)
    for op, (place, live, source) in sets.items():
        if gone in live:
            live = live - {gone} | {keep}
        sets[op] = (keep if place is gone else place, live, keep if source is gone else source)


def renumbered(function: clike.FuncOp) -> None:
    """The variables named `local_N` numbered again from 1, in the order the function
    first uses them, and declared in that order, so that no number is left out where
    two became one."""
    body = function.body.block
    owners = (operand.owner for op in function.walk() for operand in op.operands)
    found = dict.fromkeys(owner for owner in owners if isinstance(owner, clike.LocalOp))
    found.update(dict.fromkeys(op for op in body.ops if isinstance(op, clike.LocalOp)))
    numbered = [
        op
        for op in found
        if op.parent_block() is body and op.sym_name.data.removeprefix("local_").isdigit()
    ]
    first = next((op for op in body.ops if not isinstance(op, clike.ParamOp | clike.LocalOp)), None)
    for index, local in enumerate(numbered, 1):
        local.properties["sym_name"] = StringAttr(f"local_{index}")
        local.detach()
        if first is None:
            body.add_op(local)
        else:
            body.insert_op_before(local, first)


@register_pass
class Coalesce:
    """Gives two variables one name where they never hold two wanted values at once, so
    that a loop changes its variables in place and no value is copied from one variable
    to another only to be read there; then numbers its variables again."""

    name = "coalesce"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, clike.FuncOp))
        lives = lives_of(function)
        sets = None if lives is None else lives.sets
        # Each turn takes a variable away, or is the last.
        for _ in range(len(function.body.block.ops)):
            if sets is None:
                break
            found = next((pair for pair in pairs(function) if not meet(sets, *pair)), None)
            if found is None:
                break
            merged(*found, sets)
        renumbered(function)


# Returns


def settings(
    statement: Operation | None, place: SSAValue, ends: Set[Operation], loops: bool = False
) -> list[Operation] | None:
    """The assignments of `place` that each way through `statement` to its end does
    last, or None where a way gets there without one, or with `loops` false may do so out
    of a loop."""
    found = assignment(statement)
    if found is not None and found.place is place:
        assert statement is not None
        return [statement]
    if away(statement, ends):
        return []
    if isinstance(statement, clike.IfOp):
        arms = [statement.then.block, statement.otherwise.block]
    elif isinstance(statement, clike.SwitchOp) and closed(statement, ends):
        arms = [*(case.block for case in statement.cases), statement.default.block]
    elif loops and isinstance(statement, clike.WhileOp) and endless(statement):
        # It is left by `break` alone, and each has to come right after an assignment.
        set_last = [assignment(jump.prev_op) for jump in jumps(statement, clike.BreakOp)]
        if not all(assign is not None and assign.place is place for assign in set_last):
            return None
        return [
            jump.prev_op for jump in jumps(statement, clike.BreakOp) if jump.prev_op is not None
        ]
    else:
        return None
    each = [settings(closing(arm), place, ends, loops) for arm in arms]
    if any(arm is None for arm in each):
        return None
    return [setting for arm in each for setting in arm or ()]


def set_in_arm(
    branch: Operation | None, place: SSAValue, ends: Set[Operation], loops: bool
) -> None:
    """`x = 7; if (t) { a; x = b; } return x;` as `if (t) { a; x = b; } else { x = 7; }
    return x;`, where neither `t` nor `a` uses `x`: each way then sets what it returns."""
    if not isinstance(branch, clike.IfOp) or branch.prev_op is None:
        return
    before, arms = branch.prev_op, [branch.then.block, branch.otherwise.block]
    usual = assignment(before)
    if (
        usual is None
        or usual.place is not place
        or not isinstance(usual.value.owner, clike.ConstOp)
    ):
        return
    arms.sort(key=lambda arm: arm.first_op is not None)
    users = [op for op in branch.walk() if place in op.operands]
    if arms[0].first_op or not settings(closing(arms[1]), place, ends, loops):
        return
    if all(isinstance(op, clike.AssignOp) and not op.op.data for op in users):
        before.detach()
        arms[0].add_op(before)


def to_return(statement: Operation, returns: Attribute) -> None:
    """`x = e;` as `return e;`, and without the `break` after it in a case."""
    assert isinstance(statement, clike.ExprOp)
    assign = expression(statement.value)
    yielded = statement.value.block.last_op
    assert isinstance(assign, clike.AssignOp) and yielded is not None
    value, kind = assign.value, clike.held(assign.place)
    if kind != returns:
        # `x` held the value as its own type, which the `return` then converts.
        cast = clike.CastOp(operands=[value], result_types=[kind])
        statement.value.block.insert_op_before(cast, yielded)
        value = cast.result
    yielded.set_operands([value])
    Rewriter.erase_op(assign)
    made = clike.ReturnOp(regions=[Region()])
    statement.value.move_blocks(made.value)
    if isinstance(statement.next_op, clike.BreakOp):
        Rewriter.erase_op(statement.next_op)
    Rewriter.replace_op(statement, made)


def returned(
    ret: clike.ReturnOp, returns: Attribute, ends: Set[Operation], loops: bool = True
) -> None:
    """`if (t) { x = a; } else { x = b; } return x;` as `if (t) { return a; } else {
    return b; }`, `x = a; return x;` as `return a;`, and `while (1) { ...; x = a; break; }
    return x;` as `while (1) { ...; return a; }`, where `x` has the function's type or both
    are whole numbers. Nothing runs between where each way sets `x` last and the
    `return`, so no other read of `x` can tell. A loop is looked into with `loops`, once a
    `break` is not what its test may yet be made of."""
    value = clike.expression_of(ret.value) if ret.value.blocks else None
    read = None if value is None else value.owner
    if not isinstance(read, clike.ReadOp):
        return
    place = read.place
    set_in_arm(ret.prev_op, place, ends, loops)
    found = settings(ret.prev_op, place, ends, loops)
    kinds = {clike.held(place), returns}
    if not found or (len(kinds) > 1 and not all(isinstance(kind, clike.IntType) for kind in kinds)):
        return
    for statement in found:
        to_return(statement, returns)
    Rewriter.erase_op(ret)
    if isinstance(place.owner, clike.LocalOp) and not place.uses:
        Rewriter.erase_op(place.owner)


def size(block: Block) -> int:
    return sum(1 for _ in block.walk())


def hoisted(branch: clike.IfOp, ends: Set[Operation]) -> None:
    """`if (t) { a; return; } else { b; }` as `if (t) { a; return; } b;`: an arm that
    goes elsewhere needs no `else` after it. The arms are turned round where only the
    second goes elsewhere, or both do and only the second never comes back, or else is
    the shorter."""
    then, otherwise = branch.then.block, branch.otherwise.block
    first, second = (away(block.last_op, ends) for block in (then, otherwise))
    if otherwise.first_op is None or not (first or second):
        return
    ranks = [(block.last_op not in ends, size(block)) for block in (then, otherwise)]
    if not first or (second and ranks[1] < ranks[0]):
        swapped(branch)
    rest = list(branch.otherwise.block.ops)
    for op in rest:
        op.detach()
    block = branch.parent_block()
    assert block is not None
    block.insert_ops_after(rest, branch)


@register_pass
class Returns:
    """Returns a value from each arm that sets it where a variable only carries it to a
    `return`, takes away the `else` after an arm that goes elsewhere, and the `return;`
    that ends a function. A call that never comes back is a statement, not a value
    returned, and no `return` follows it."""

    name = "returns"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        if not onward(module):
            return  # a jump could reach a statement these move
        function = next(op for op in module.ops if isinstance(op, clike.FuncOp))
        ends = set() if context is None else last_calls(module, context.analysis.program)
        for op in list(module.walk()):
            if isinstance(op, clike.ReturnOp):
                returned(op, function.returns, ends, loops=False)
        # Inner first, so that an arm ending in an `if` whose arms both go elsewhere
        # ends in a statement that does by the time its own `if` is seen.
        for op in list(module.walk(region_first=True)):
            if isinstance(op, clike.IfOp):
                hoisted(op, ends)
        last = function.body.block.last_op
        if isinstance(last, clike.ReturnOp) and not last.value.blocks:
            Rewriter.erase_op(last)


# Declarations


def scopes(op: Operation) -> list[Block]:
    """The blocks of statements that hold `op`, innermost first."""
    found = []
    block = op.parent_block()
    while block is not None:
        if holds_statements(block):
            found.append(block)
        holder = block.parent_op()
        block = None if holder is None else holder.parent_block()
    return found


def looped(block: Block) -> bool:
    """Whether a block of statements may be worked through more than once a call."""
    holder = block.parent_op()
    return holder is not None and (
        isinstance(holder, LOOPS) or any(isinstance(b.parent_op(), LOOPS) for b in scopes(holder))
    )


def follows(block: Block) -> bool:
    """Whether a block is no more than the `else if` of the `if` it is an arm of."""
    holder = block.parent_op()
    second = isinstance(holder, clike.IfOp) and block is holder.otherwise.block
    return second and isinstance(clike.lone(block), clike.IfOp)


def first_holding(block: Block, users: list[Operation]) -> Operation:
    """The first statement of `block` that holds one of `users`."""
    return next(op for op in block.ops if any(op.is_ancestor(user) for user in users))


def started(local: clike.LocalOp, statement: Operation, users: list[Operation]) -> bool:
    """Declare `local` with the value `statement` sets it to, where `statement` is its
    plain assignment and reads nothing else of it."""
    assign = assignment(statement)
    if (
        not isinstance(statement, clike.ExprOp)
        or assign is None
        or assign.place is not local.result
    ):
        return False
    if [user for user in users if statement.is_ancestor(user)] != [assign]:
        return False
    region = statement.value
    yielded = region.block.last_op
    assert yielded is not None
    yielded.set_operands([assign.value])
    Rewriter.erase_op(assign)
    region.move_blocks(local.init)
    local.detach()
    block = statement.parent_block()
    assert block is not None
    block.insert_op_before(local, statement)
    Rewriter.erase_op(statement)
    return True


def counter(local: clike.LocalOp, loop: Operation, users: list[Operation]) -> bool:
    """Declare `local` in the start of a `for` that alone uses it."""
    if not isinstance(loop, clike.ForOp) or not all(loop.is_ancestor(user) for user in users):
        return False
    start = clike.ExprOp(regions=[Region()])
    loop.init.move_blocks(start.value)
    block = loop.parent_block()
    assert block is not None
    block.insert_op_before(start, loop)
    if not started(local, start, users):
        start.value.move_blocks(loop.init)
        Rewriter.erase_op(start)
        return False
    local.detach()
    loop.init.add_block(Block([local]))
    return True


def declared(local: clike.LocalOp) -> None:
    """Move the declaration of `local` to the innermost block that uses it, with its
    first value where it is set before anything else reads it."""
    users = [use.operation for use in local.result.uses]
    if not users:
        Rewriter.erase_op(local)
        return
    if not variable(local.result):
        return
    chains = [scopes(user) for user in users]
    block = next(b for b in chains[0] if all(b in chain for chain in chains[1:]))
    statement = first_holding(block, users)
    if started(local, statement, users) or counter(local, statement, users):
        return
    while looped(block) or follows(block):
        # Set on some turns only, it keeps its value from one turn to the next. Before the
        # `if` of an `else if` a declaration would make it an `else { ... }`.
        holder = block.parent_op()
        assert holder is not None
        block = scopes(holder)[0]
    local.detach()
    block.insert_op_before(local, first_holding(block, users))


@register_pass
class Declarations:
    """Declares each variable in the innermost block that uses it, where it is first set."""

    name = "declare"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        if not onward(module):
            return  # a jump back could begin a block again that is no loop
        for op in list(module.walk()):
            if isinstance(op, clike.LocalOp) and isinstance(op.parent_op(), clike.FuncOp):
                declared(op)
