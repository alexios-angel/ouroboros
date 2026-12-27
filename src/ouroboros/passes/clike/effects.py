"""What an expression does when it is worked out, and by that what may change places with it:
whether it calls or sets something, whether it may throw, whether it reads what a call could
change, and which parts of it are worked out before which.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import cast

from xdsl.dialects.builtin import IntAttr
from xdsl.ir import Block, Operation, Region, SSAValue, Use
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike, cs
from ouroboros.passes.clike.expressions import bits, number, same, tree, uncast, variable
from ouroboros.passes.clike.numbers import fit
from ouroboros.passes.clike.statements import assignment, copied, swapped, work_of
from ouroboros.passes.context import FunctionContext


def effects(ops: Iterable[Operation]) -> bool:
    return any(isinstance(op, clike.Effect) and not pure(op) for op in ops)


def throws(ops: Iterable[Operation]) -> bool:
    """Whether any of `ops` may throw where it is to give a value."""
    return any(isinstance(op, clike.Plain) and op.throws is not None for op in ops)


def idle(ops: Iterable[Operation]) -> bool:
    """Whether `ops` only work something out, so that nobody can tell whether they are done."""
    ops = list(ops)
    return not (effects(ops) or throws(ops))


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
    return isinstance(owner, clike.Variable)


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
        or (isinstance(op, clike.Store) and not own(op.place))
        or (isinstance(op, clike.GotoOp) and op.value.blocks)
        or isinstance(op, clike.ThrowOp)
        or throws([op])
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
    if isinstance(statement, clike.IfOp):
        return statement.cond
    once = clike.ExprOp | clike.ReturnOp | clike.ThrowOp | clike.GotoOp | clike.SwitchOp
    return statement.value if isinstance(statement, once) else None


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
    own = isinstance(read, clike.ReadOp) and isinstance(read.place.owner, clike.Variable)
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
        and all(isinstance(each, clike.Store) and apart(op.place, each.place) for each in made)
    )


def used(ops: Iterable[Operation]) -> set[SSAValue]:
    """The variables that `ops` read or set."""
    return {place for op in ops for place in op.operands if variable(place)}


def stepped(ops: Iterable[Operation]) -> set[SSAValue]:
    """The variables that `ops` set, as `n++` does within an expression."""
    return {op.place for op in ops if isinstance(op, clike.Store) and variable(op.place)}


def movable(assign: clike.AssignOp, read: clike.ReadOp, region: Region) -> bool:
    """Whether the value `assign` sets can be worked out where `read` reads it: moved,
    nothing it does or reads may change places with what the statement does."""
    work = work_of(assign)
    on_path, sometimes = path(read)
    ops = list(region.block.ops)
    rest = [
        op
        for op in ops
        if op is not read and op not in on_path and not isinstance(op, clike.YieldOp)
    ]
    # What is worked out before `read` would come before the work, and might throw first.
    if not idle(work) and (sometimes or not idle(ops[: ops.index(read)])):
        return False
    if effects(work) and (effects(rest) or any(told(op, work) for op in rest)):
        return False
    if stepped(work) & used(rest) or used(work) & stepped(rest):
        return False
    return not (memory(work) and effects(rest))


def emptied(block: Block | None) -> None:
    """An `if` whose arm a merge left empty: turned round where the first is, and
    taken out where both are and its test does nothing."""
    branch = None if block is None else block.parent_op()
    if not isinstance(branch, clike.IfOp) or branch.then.block.first_op is not None:
        return
    if branch.otherwise.block.first_op is not None:
        swapped(branch)
    elif idle(branch.cond.block.ops):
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


def steady(value: SSAValue) -> bool:
    """Whether a value is the same wherever in the function it is worked out: a number, a
    name (a value is never a place: a global is read), or a parameter nothing sets."""
    owner = value.owner
    if isinstance(owner, clike.ReadOp) and isinstance(owner.place.owner, clike.ParamOp):
        return all(isinstance(use.operation, clike.ReadOp) for use in owner.place.uses)
    return isinstance(owner, clike.ConstOp | clike.NameOp)


def unread(place: SSAValue) -> None:
    """Take away the statements that set a variable nothing reads, where working out what
    they set it to changes nothing, and the variable too where it is a local one."""
    users = [use.operation for use in place.uses]
    sets = [op for op in users if assignment(op.parent_op()) is op]
    if len(sets) != len(users) or not all(idle(work_of(op)) for op in sets):
        return
    for op in sets:
        statement = op.parent_op()
        assert statement is not None
        Rewriter.erase_op(statement)
    if isinstance(place.owner, clike.LocalOp):
        Rewriter.erase_op(place.owner)


def sets(place: SSAValue, within: Operation) -> list[Operation]:
    """The assignments and steps of `place` inside `within`."""
    return [
        use.operation
        for use in place.uses
        if isinstance(use.operation, clike.Store) and within.is_ancestor(use.operation)
    ]


def invariant(value: SSAValue, loop: Operation) -> bool:
    """Whether `value` is worked out of numbers and of variables `loop` does not set."""
    return all(
        isinstance(op, clike.ConstOp | clike.CastOp | clike.BinaryOp)
        or (isinstance(op, clike.ReadOp) and variable(op.place) and not sets(op.place, loop))
        for op in tree(value)
    )


def meets(op: Operation, x: SSAValue, calls: bool) -> bool:
    """Whether an operation may read a place, or, with `calls`, what a call changes."""
    if isinstance(op, clike.ReadOp) and same(op.place, x):
        return True
    if not memory([op]):
        return False
    return calls or not (variable(x) or (isinstance(op, clike.ReadOp) and apart(op.place, x)))


def always_works(ops: list[Operation]) -> bool:
    """Whether operations do nothing but work a value out of numbers, of variables and of
    what the program names, so that they can be done where nobody asks for the value."""
    follows = clike.DerefOp, clike.SubscriptOp, clike.MemberOp, clike.CallOp, cs.ApplyOp
    divides = (isinstance(op, clike.BinaryOp) and op.op.data in ("/", "%") for op in ops)
    return idle(ops) and not (any(isinstance(op, follows) for op in ops) or any(divides))
