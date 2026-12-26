"""Passes over the `clike` dialect that leave a function the variables a person would write:
a variable set, then read once by the next statement, is written where it is read; two
arms that each only set one variable become one `?:`; a variable that only carries a
value to a `return` is returned where it is set, and no `else` follows an arm that
goes elsewhere; and each variable is declared in the innermost block that uses it,
where it is first set. After rev.ng's Clift transforms (its variable scopes, hoisted
initializers and terminal branches), read for their ideas; none of their code is here.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence, Set
from typing import cast

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue, Use
from xdsl.rewriter import Rewriter

from ouroboros.analysis.flow import comes_back
from ouroboros.core.registry import register_pass
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike, cs
from ouroboros.passes.clike.evaluate import fit
from ouroboros.passes.clike.idioms import (
    LOOPS,
    before_cast,
    bits,
    drop,
    expression,
    jumps,
    negated,
    number,
    onward,
    same,
    sunk,
    tree,
    truth,
    turned_test,
    variable,
)
from ouroboros.passes.context import FunctionContext

# What does something when an expression is worked out.
_EFFECTS = (clike.CallOp, clike.AssignOp, clike.StepOp, cs.SwapOp)


def assignment(statement: Operation | None) -> clike.AssignOp | None:
    """The assignment `x = e;` a statement is, if it is one."""
    if not isinstance(statement, clike.ExprOp):
        return None
    found = expression(statement.value)
    return found if isinstance(found, clike.AssignOp) and not found.op.data else None


def work_of(assign: clike.AssignOp | clike.StepOp) -> list[Operation]:
    """What works out the value a statement sets a place to, and which place that is."""
    block = assign.parent_block()
    assert block is not None
    return [op for op in block.ops if op is not assign and not isinstance(op, clike.YieldOp)]


def effects(ops: Iterable[Operation]) -> bool:
    return any(isinstance(op, _EFFECTS) and not pure(op) for op in ops)


def pure(op: Operation) -> bool:
    """Whether an operation is a call that changes nothing its caller could see."""
    return isinstance(op, clike.CallOp) and op.pure is not None


def memory(ops: Iterable[Operation]) -> bool:
    """Whether any of `ops` reads what a call could change, a pure call and an abstraction
    that reads memory among them. The name of an array gives where it is, which none
    changes."""
    return any(
        pure(op)
        or (isinstance(op, cs.ApplyOp) and op.row.reads)
        or (
            isinstance(op, clike.ReadOp)
            and not variable(op.place)
            and not isinstance(clike.held(op.place), clike.ArrayType)
        )
        for op in ops
    )


def own(place: SSAValue) -> bool:
    """Whether a place is the function's own: a variable, a part of one, or an element of
    one of its arrays, so that writing it changes nothing a caller could see."""
    owner = place.owner
    if isinstance(owner, clike.MemberOp):
        return own(owner.base)
    if isinstance(owner, clike.SubscriptOp):
        base = owner.base.owner
        return (
            isinstance(base, clike.ReadOp)
            and isinstance(clike.held(base.place), clike.ArrayType)
            and own(base.place)
        )
    return isinstance(owner, clike.LocalOp | clike.ParamOp)


def settled(function: clike.FuncOp, context: FunctionContext | None) -> None:
    """Note in the signature whether the function's own C changes what a caller could see:
    a place not its own written, or a call of another function not known to change nothing.
    Where nothing does, its calls of itself are pure too."""
    name = function.sym_name.data
    selves = [
        op
        for op in function.walk()
        if isinstance(op, clike.CallOp) and op.callee is not None and op.callee.data == name
    ]
    changes = any(
        (isinstance(op, clike.CallOp) and op not in selves and not pure(op))
        or (isinstance(op, clike.AssignOp | clike.StepOp) and not own(op.place))
        or (isinstance(op, clike.GotoOp) and op.value.blocks)
        for op in function.walk()
    )
    signature = None if context is None else context.notes.get("signature")
    if isinstance(signature, dict):
        signature["changes"] = changes
    if not changes:
        for op in selves:
            op.properties["pure"] = IntAttr(1)


def worked_out_first(statement: Operation) -> Region | None:
    """The region a statement works out once, before it does anything else."""
    if isinstance(statement, clike.ExprOp | clike.ReturnOp | clike.GotoOp | clike.SwitchOp):
        return statement.value
    return statement.cond if isinstance(statement, clike.IfOp) else None


def readers(value: SSAValue) -> Iterator[Use]:
    """What reads a value of an expression, what reads the value that gives, and so on up to
    what the expression yields."""
    while True:
        use = value.get_unique_use()
        assert use is not None
        if isinstance(use.operation, clike.YieldOp):
            return
        yield use
        value = use.operation.results[0]


def decides(op: Operation) -> bool:
    """Whether an operation works out its first operand before the others, and by that
    whether it comes to them."""
    if isinstance(op, clike.BinaryOp):
        return op.op.data in ("&&", "||")
    return isinstance(op, clike.SelectOp)


def path(read: clike.ReadOp | clike.AssignOp) -> tuple[set[Operation], bool]:
    """The operations from `read` up to what its region yields, and whether `read` is
    worked out on some ways through them only (a side of `&&`, `||` or `?:`)."""
    uses = list(readers(read.result))
    return {use.operation for use in uses}, any(
        use.index and decides(use.operation) for use in uses
    )


def waiting(read: clike.ReadOp) -> set[Operation] | None:
    """What an expression comes to only once all of `read` is done, effects and all: that is
    what a `&&`, a `||`, a `?:` or a call that reads it has after it. None where it does not
    always come to `read`."""
    found: set[Operation] = set()
    for use in readers(read.result):
        op = use.operation
        if decides(op) and use.index:
            return None
        sides = op.operands[1:] if decides(op) else ()
        found.update(later for side in sides for later in tree(side))
        if found or isinstance(op, clike.CallOp):
            found.add(op)
    return found


def uncast(address: SSAValue) -> SSAValue:
    """What an address is made of by casts that keep all of it."""
    while isinstance(made := address.owner, clike.CastOp) and bits(made.operand) in (0, 64):
        address = made.operand
    return address


def spot(place: SSAValue) -> tuple[SSAValue | None, int] | None:
    """Where a place is: how many bytes past what a variable holds or an array starts at, or,
    with None for that, its address."""
    owner = place.owner
    if isinstance(owner, clike.NameOp):
        return None if owner.address is None else (None, owner.address.data)
    if not isinstance(owner, clike.DerefOp):
        return None
    base, past = uncast(owner.pointer), 0
    if (
        isinstance(total := base.owner, clike.BinaryOp)
        and total.op.data == "+"
        and bits(base) == 64
    ):
        base, past = uncast(total.lhs), fit(number(total.rhs) or 0, (64, True, 0))
        if number(total.rhs) is None:
            return None
    read = base.owner
    own = isinstance(read, clike.ReadOp) and isinstance(
        read.place.owner, clike.LocalOp | clike.ParamOp
    )
    return (read.place, past) if own else None


def apart(a: SSAValue, b: SSAValue) -> bool:
    """Whether two places are whole numbers at addresses the program names, or at so many
    bytes from the same one, of which neither reaches into the other."""
    x, y = spot(a), spot(b)
    if x is None or y is None or x[0] is not y[0] or not bits(a) or not bits(b):
        return False
    first, second = sorted([(x[1] * 8, bits(a)), (y[1] * 8, bits(b))])
    return sum(first) <= second[0]


def told(op: Operation, work: list[Operation]) -> bool:
    """Whether an operation may read what `work` changes: any memory where that calls
    something, and else not what is certainly elsewhere than the places it sets."""
    if not memory([op]):
        return False
    made = [each for each in work if effects([each])]
    return not (
        isinstance(op, clike.ReadOp)
        and all(
            isinstance(each, clike.AssignOp | clike.StepOp) and apart(op.place, each.place)
            for each in made
        )
    )


def movable(assign: clike.AssignOp, read: clike.ReadOp, region: Region) -> bool:
    """Whether the value `assign` sets can be worked out where `read` reads it: moved,
    nothing it does or reads may change places with what the statement does."""
    work = work_of(assign)
    on_path, sometimes = path(read)
    rest = [
        op
        for op in region.block.ops
        if op is not read and op not in on_path and not isinstance(op, clike.YieldOp)
    ]
    if effects(work) and (sometimes or effects(rest) or any(told(op, work) for op in rest)):
        return False
    return not (memory(work) and effects(rest))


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


def holds_statements(block: Block) -> bool:
    holder = block.parent_op()
    region = block.parent_region()
    if isinstance(holder, clike.FuncOp):
        return True
    if isinstance(holder, clike.IfOp):
        return region is not holder.cond
    if isinstance(holder, LOOPS):
        return region is holder.body
    return isinstance(holder, clike.SwitchOp) and region is not holder.value


def statement_blocks(module: Operation) -> list[Block]:
    return [
        block
        for op in module.walk()
        for region in op.regions
        for block in region.blocks
        if holds_statements(block)
    ]


@register_pass
class Copies:
    """Writes a value where it is read, and two arms that set one variable as one `?:`.
    A loop's step goes last first, where nothing after it reads or sets its variable, so
    that what was worked out before the step is written where it is read after it."""

    name = "c_copies"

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


class Unfollowed(Exception):
    """A statement the walk of what is read where does not follow."""


def followed(place: SSAValue, steps: bool = False) -> bool:
    """Whether a variable is only read and set by plain assignments, or with `steps` by any
    and by `x++`, so that a walk of its statements sees all it does."""
    owner = place.owner
    if not variable(place) or (isinstance(owner, clike.LocalOp) and owner.init.blocks):
        return False
    return all(
        isinstance(use.operation, clike.ReadOp)
        or (isinstance(use.operation, clike.AssignOp) and (steps or not use.operation.op.data))
        or (steps and isinstance(use.operation, clike.StepOp))
        for use in place.uses
    )


def copied(op: Operation | None) -> SSAValue | None:
    """The variable a plain `x = y` copies, as it is or as a whole number just as wide."""
    if not isinstance(op, clike.AssignOp):
        return None
    value, wide = op.value, bits(op.place)
    while (
        wide
        and isinstance(made := value.owner, clike.CastOp)
        and wide == bits(value) == bits(made.operand)
    ):
        value = made.operand
    return value.owner.place if isinstance(value.owner, clike.ReadOp) else None


# What a set of variables is: those read before they are set again.
Live = frozenset[SSAValue]
NOTHING: Live = frozenset()
type Loop = clike.WhileOp | clike.DoOp | clike.ForOp
# Where `break` and `continue` go on, as what is read from there; None outside a loop.
Jumps = tuple[Live | None, Live | None]
# For each operation that sets a variable: the variable, those read after it before they
# are set again, and the variable it copies, if it is a plain copy of one.
Sets = dict[Operation, tuple[SSAValue, Live, SSAValue | None]]


class Lives:
    """What each setting of a variable leaves to be read later: walks back over statements
    from the last, for the variables in `places`, each loop starting from what the walk
    before found it needs at its start, until a walk finds no such need grown. Nothing is
    read after one of `ends`, the calls that never come back."""

    def __init__(self, places: Live, ends: Set[Operation] = frozenset()) -> None:
        self.places = places
        self.ends = ends
        self.sets: Sets = {}
        # What is read after each statement before it is set again.
        self.after: dict[Operation, Live] = {}
        # What is read from the start of each block on.
        self.before: dict[Block, Live] = {}
        # What is read from each label on.
        self.labels: dict[str, Live] = {}
        # What each loop needed at its start in the walk before, and whether this walk
        # found more.
        self.starts: dict[Operation, Live] = {}
        self.grown = False

    def walked(self, ops: Sequence[Operation], live: Live = NOTHING) -> Live:
        """What statements need at their start, where `live` is read after them, walked again
        until no loop needs more at its start than the walk before found. Each walk but
        the last finds a loop needing one more variable, so there is a last."""
        while True:
            self.grown = False
            start = self.run(ops, live, (None, None))
            if not self.grown:
                return start

    def run(self, ops: Iterable[Operation], live: Live, jumps: Jumps) -> Live:
        for op in reversed(list(ops)):
            self.after[op] = live
            live = self.statement(op, live, jumps)
        return live

    def block(self, block: Block, live: Live, jumps: Jumps) -> Live:
        self.before[block] = self.run(block.ops, live, jumps)
        return self.before[block]

    def statement(self, op: Operation, live: Live, jumps: Jumps) -> Live:
        if isinstance(op, clike.ReturnOp) or op in self.ends:
            return self.expression(op.regions[0], NOTHING)
        if isinstance(op, clike.ExprOp | clike.LocalOp):
            return self.expression(op.regions[0], live)
        if isinstance(op, clike.IfOp):
            then = self.block(op.then.block, live, jumps)
            return self.expression(op.cond, then, self.block(op.otherwise.block, live, jumps))
        if isinstance(op, LOOPS):
            return self.loop(op, live)
        if isinstance(op, clike.SwitchOp):
            return self.switch(op, live, jumps[1])
        if isinstance(op, clike.BreakOp | clike.ContinueOp):
            found = jumps[isinstance(op, clike.ContinueOp)]
            if found is not None:
                return found
        elif isinstance(op, clike.GotoOp) and op.label.data in self.labels:
            return self.labels[op.label.data]
        elif isinstance(op, clike.LabelOp):
            self.labels[op.label.data] = live
            return live
        elif isinstance(op, clike.CommentOp | clike.ParamOp):
            return live
        raise Unfollowed

    def expression(self, region: Region, live: Live, other: Live | None = None) -> Live:
        """What an expression needs, with `live` read after it, or `other` where it is a test
        that fails."""
        ops = list(region.block.ops) if region.blocks else []
        fails = live if other is None else other
        if any(isinstance(op, clike.AssignOp) and path(op)[1] for op in ops):
            whole = clike.expression_of(region)
            assert whole is not None
            return self.value(whole, live, fails)
        live |= fails
        for op in reversed(ops):
            live = self.done(op, live)
        return live

    def value(self, value: SSAValue, holds: Live, fails: Live) -> Live:
        """What it takes to work a value out, where `holds` is read next if it is not 0, and
        `fails` if it is. What the right side of a `&&` sets is set wherever the whole
        holds."""
        op = value.owner
        if not isinstance(op, Operation):
            return holds | fails
        if isinstance(op, clike.BinaryOp) and decides(op):
            right = self.value(op.rhs, holds, fails)
            ways = (right, fails) if op.op.data == "&&" else (holds, right)
            return self.value(op.lhs, *ways)
        if isinstance(op, clike.SelectOp):
            then, otherwise = (self.value(v, holds, fails) for v in (op.then, op.otherwise))
            return self.value(op.cond, then, otherwise)
        if isinstance(op, clike.UnaryOp) and op.op.data == "!":
            return self.value(op.operands[0], fails, holds)
        live = self.done(op, holds | fails)
        for operand in reversed(op.operands):
            live = self.value(operand, live, live)
        return live

    def done(self, op: Operation, live: Live) -> Live:
        """What is needed before one operation of an expression, with `live` read after it."""
        met = self.places.intersection(op.operands)
        if not met:
            return live
        if not isinstance(op, clike.AssignOp) or op.op.data:
            # What changes a variable by what it holds reads it too.
            return live | met
        self.sets[op] = (op.place, live, copied(op))
        return live - met

    def loop(self, op: Loop, live: Live) -> Live:
        """What a loop needs at its start, `live` being what is read after it and the
        next turn needing what the walk before found. A loop with no test, or whose test is
        a number other than 0, is left by `break` alone."""
        test = clike.expression_of(op.cond)
        out = NOTHING if test is None or number(test) not in (None, 0) else live
        start = self.starts.get(op, NOTHING)
        if isinstance(op, clike.DoOp):
            tested = self.expression(op.cond, start, out)
            found = self.block(op.body.block, tested, (live, tested))
        else:
            onward = self.expression(op.step, start) if isinstance(op, clike.ForOp) else start
            body = self.block(op.body.block, onward, (live, onward))
            found = self.expression(op.cond, body, out)
        if found != start:
            self.starts[op] = found
            self.grown = True
        return self.expression(op.init, found) if isinstance(op, clike.ForOp) else found

    def switch(self, op: clike.SwitchOp, live: Live, onward: Live | None) -> Live:
        """A case that does not end in `break` goes on into the next, and the last into
        the default, which C prints after them."""
        jumps = (live, onward)
        after = self.block(op.default.block, live, jumps) if op.default.blocks else live
        starts = after
        for case in reversed(tuple(op.cases)):
            after = self.block(case.block, after, jumps)
            starts |= after
        return self.expression(op.value, starts)


class Unset(Lives):
    """Which variables some way to a statement leaves unset: those the function would need
    at its start if all of them were read there, and none anywhere else."""

    def __init__(self, places: Live, at: Operation) -> None:
        super().__init__(places)
        self.at = at

    def statement(self, op: Operation, live: Live, jumps: Jumps) -> Live:
        start = super().statement(op, live, jumps)
        return self.places if op is self.at else start

    def expression(self, region: Region, live: Live, other: Live | None = None) -> Live:
        ops = region.block.ops if region.blocks else ()
        return (live | (other or NOTHING)).difference(
            op.place
            for op in ops
            if isinstance(op, clike.AssignOp) and not (op.op.data or path(op)[1])
        )


def unset_at(function: clike.FuncOp, at: Operation) -> Live:
    """The variables that are not set on every way to a statement."""
    body = function.body.block
    declared = (op.result for op in body.ops if isinstance(op, clike.LocalOp))
    places = frozenset(place for place in declared if variable(place))
    try:
        return Unset(places, at).walked(list(body.ops))
    except Unfollowed:
        return places


def lives_of(function: clike.FuncOp, steps: bool = False) -> Lives | None:
    """What `Lives` finds of a function, a parameter set where it starts; None where it
    has a statement the walk does not follow. `steps` is what `followed` takes."""
    body = function.body.block
    made = (op.results[0] for op in body.ops if op.results)
    lives = Lives(frozenset(place for place in made if followed(place, steps)))
    try:
        start = lives.walked(list(body.ops))
    except Unfollowed:
        return None
    for op in body.ops:
        if isinstance(op, clike.ParamOp) and op.result in lives.places:
            lives.sets[op] = (op.result, start, None)
    return lives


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


def emptied(block: Block | None) -> None:
    """An `if` whose arm a merge left empty: turned round where the first is, and
    taken out where both are and its test does nothing."""
    branch = None if block is None else block.parent_op()
    if not isinstance(branch, clike.IfOp) or branch.then.block.first_op is not None:
        return
    if branch.otherwise.block.first_op is not None:
        swapped(branch)
    elif not effects(branch.cond.block.ops):
        outer = branch.parent_block()
        Rewriter.erase_op(branch)
        emptied(outer)


def never_itself(place: SSAValue) -> None:
    """Take out each statement that only copies a variable to itself."""
    for use in list(place.uses):
        statement = use.operation.parent_op()
        if copied(use.operation) is place and assignment(statement) is use.operation:
            block = cast(Operation, statement).parent_block()
            Rewriter.erase_op(cast(Operation, statement))
            emptied(block)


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

    name = "c_coalesce"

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

_AWAY = (clike.ReturnOp, clike.BreakOp, clike.ContinueOp, clike.GotoOp)


def away(op: Operation | None, ends: Set[Operation]) -> bool:
    """Whether none of the statements after `op` in its block runs: it goes elsewhere, as an
    `if` does whose arms both do, or is one of `ends`, the calls of functions that never
    come back."""
    if isinstance(op, clike.IfOp):
        return all(away(arm.block.last_op, ends) for arm in (op.then, op.otherwise))
    return isinstance(op, _AWAY) or op in ends


def closing(block: Block) -> Operation | None:
    """The last statement of a block, before the `break` that ends a case."""
    last = block.last_op
    if isinstance(last, clike.BreakOp) and isinstance(block.parent_op(), clike.SwitchOp):
        return last.prev_op
    return last


def closed(switch: clike.SwitchOp, ends: Set[Operation]) -> bool:
    """Whether every case of `switch` ends by going elsewhere, so that none goes on into
    the next, and every `break` that leaves it ends a case."""
    if not all(away(case.block.last_op, ends) for case in switch.cases):
        return False
    return all(
        jump.parent_op() is switch and jump.next_op is None for jump in jumps(switch, clike.BreakOp)
    )


def endless(loop: clike.WhileOp) -> bool:
    """Whether a loop is `while (1)`."""
    test = clike.expression_of(loop.cond)
    return test is not None and bool(number(test))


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


def swapped(branch: clike.IfOp) -> None:
    """`if (t) a else b` as `if (!t) b else a`."""
    turned_test(branch).move_blocks(branch.cond)
    held = Region()
    branch.then.move_blocks(held)
    branch.otherwise.move_blocks(branch.then)
    held.move_blocks(branch.otherwise)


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


def never_returns(op: Operation | None, program: ProgramDB) -> bool:
    """Whether `op` is a call of a function that never comes back: one of the C library's
    (`exit`, `abort`) or one of the program's found not to."""
    return (
        isinstance(op, clike.CallOp)
        and op.callee is not None
        and not comes_back(program, op.callee.data)
    )


def returned_call(op: Operation, program: ProgramDB) -> None:
    """`return f(x);` as `f(x);`, where `f` never comes back to give a value."""
    if isinstance(op, clike.ReturnOp) and never_returns(expression(op.value), program):
        made = clike.ExprOp(regions=[Region()])
        op.value.move_blocks(made.value)
        Rewriter.replace_op(op, made)


def last_calls(module: ModuleOp, program: ProgramDB) -> set[Operation]:
    """The calls that never come back, each made a statement that no `return` follows."""
    for op in list(module.walk()):
        returned_call(op, program)
    calls = (op for op in module.walk() if isinstance(op, clike.ExprOp))
    found: set[Operation] = {op for op in calls if never_returns(expression(op.value), program)}
    for op in found:
        if isinstance(op.next_op, clike.ReturnOp):
            Rewriter.erase_op(op.next_op)
    return found


@register_pass
class Returns:
    """Returns a value from each arm that sets it where a variable only carries it to a
    `return`, takes away the `else` after an arm that goes elsewhere, and the `return;`
    that ends a function. A call that never comes back is a statement, not a value
    returned, and no `return` follows it."""

    name = "c_returns"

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

    name = "c_declare"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        if not onward(module):
            return  # a jump back could begin a block again that is no loop
        for op in list(module.walk()):
            if isinstance(op, clike.LocalOp) and isinstance(op.parent_op(), clike.FuncOp):
                declared(op)
