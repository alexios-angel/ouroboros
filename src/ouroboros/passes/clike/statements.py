"""Questions about the statements of the tree that the passes over it share: what one sets, in
which blocks statements stand, where a jump goes, what nothing comes after, and what steps a
loop.
"""

from __future__ import annotations

from collections.abc import Sequence, Set
from itertools import takewhile

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, IRNode, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.analysis.flow import comes_back
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike
from ouroboros.passes.clike.expressions import (
    bits,
    expression,
    number,
    reads,
    turned_test,
    user,
    variable,
)

# What a `for` steps its counter by.
STEPS = frozenset({"+", "-", "*", "/", "<<", ">>"})


def taken(block: Block) -> list[Operation]:
    """The operations of a block, taken out of it."""
    ops = list(block.ops)
    for op in ops:
        op.detach()
    return ops


def target(jump: Operation) -> Operation | None:
    """The loop or `switch` a `break` leaves, or the loop a `continue` goes on with, or any
    other statement stands in; for a `break` with a label, the block of that name."""
    label = jump.label if isinstance(jump, clike.BreakOp) else None
    kinds: tuple[type[Operation], ...] = (clike.Loop,)
    if label is not None:
        kinds = (clike.LabelledOp,)
    elif isinstance(jump, clike.BreakOp):
        kinds = (clike.Loop, clike.SwitchOp)
    holder = jump.parent_op()
    while holder is not None and not (
        isinstance(holder, kinds) and (label is None or holder.properties["label"] == label)
    ):
        holder = holder.parent_op()
    return holder


def jumps(loop: Operation, kind: type[Operation]) -> list[Operation]:
    """The `break`s or `continue`s (`kind`) that leave or go on with `loop`."""
    return [op for op in loop.walk() if isinstance(op, kind) and target(op) is loop]


def onward(within: Operation) -> bool:
    """Whether each `goto` within goes to a label further down, as those the first pass writes
    do. Such a `goto` is a `break` that may leave more than one statement: it goes neither
    back nor into a block."""
    passed: set[str] = set()
    for op in within.walk():
        if isinstance(op, clike.LabelOp):
            passed.add(op.label.data)
        elif isinstance(op, clike.GotoOp) and (op.value.blocks or op.label.data in passed):
            return False
    return True


def untouched(statements: Sequence[Operation], place: SSAValue) -> bool:
    """Whether statements are expressions that neither read nor set `place`, so that one
    that only sets it from itself and numbers may move past them."""
    return all(
        isinstance(statement, clike.ExprOp)
        and not any(place in op.operands for op in statement.walk())
        for statement in statements
    )


def step_of(statement: Operation) -> SSAValue | None:
    """The variable `x` of a statement `x = x + k;`, `x += k;` or `x++;`, for `k` a number
    and `+` any operator a `for` steps by."""
    made = expression(statement.value) if isinstance(statement, clike.ExprOp) else None
    if isinstance(made, clike.StepOp):
        return made.place
    if not isinstance(made, clike.AssignOp):
        return None
    if made.op.data in STEPS and number(made.value) is not None:
        return made.place
    sum_ = made.value.owner
    if isinstance(sum_, clike.BinaryOp) and sum_.op.data in STEPS and number(sum_.rhs) is not None:
        return made.place if reads(sum_.lhs, made.place) else None
    return None


def sunk(loop: clike.WhileOp) -> None:
    """`while (t) { ...; x++; s; }` as `while (t) { ...; s; x++; }`, where `x` is a
    variable the test reads and `s` expressions that neither read nor set it: the step
    goes last, where a `for` has it."""
    block = loop.body.block
    tested = {op.place for op in loop.cond.walk() if isinstance(op, clike.ReadOp)}
    statements = list(block.ops)
    steps = [
        (at, place)
        for at, op in enumerate(statements)
        if (place := step_of(op)) is not None and place in tested
    ]
    if not steps:
        return
    at, counter = steps[-1]
    if variable(counter) and untouched(statements[at + 1 :], counter):
        statements[at].detach()
        block.add_op(statements[at])


def assignment(statement: Operation | None) -> clike.AssignOp | None:
    """The assignment `x = e;` a statement is, if it is one."""
    if not isinstance(statement, clike.ExprOp):
        return None
    found = expression(statement.value)
    return found if isinstance(found, clike.AssignOp) and not found.op.data else None


def work_of(assign: clike.Store) -> list[Operation]:
    """What works out the value a statement sets a place to, and which place that is."""
    block = assign.parent_block()
    assert block is not None
    return [op for op in block.ops if op is not assign and not isinstance(op, clike.YieldOp)]


def holds_statements(block: Block) -> bool:
    holder, region = block.parent_op(), block.parent_region()
    if isinstance(holder, clike.Nest):
        return any(region is body for body in holder.bodies)
    return isinstance(holder, clike.FuncOp)


def statement_blocks(module: Operation) -> list[Block]:
    return [
        block
        for op in module.walk()
        for region in op.regions
        for block in region.blocks
        if holds_statements(block)
    ]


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


def away(op: Operation | None, ends: Set[Operation]) -> bool:
    """Whether none of the statements after `op` in its block runs: it goes elsewhere, as an
    `if` does whose arms both do, or is one of `ends`, the calls of functions that never
    come back."""
    if isinstance(op, clike.IfOp):
        return all(away(arm.block.last_op, ends) for arm in (op.then, op.otherwise))
    return isinstance(op, clike.Leave) or op in ends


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


def swapped(branch: clike.IfOp) -> None:
    """`if (t) a else b` as `if (!t) b else a`."""
    turned_test(branch).move_blocks(branch.cond)
    held = Region()
    branch.then.move_blocks(held)
    branch.otherwise.move_blocks(branch.then)
    held.move_blocks(branch.otherwise)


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


def nests(op: Operation) -> bool:
    """Whether an operation costs one more for each it stands in, and what it holds stands
    one deeper. The `if` of an `else if` does not: it goes on with the first."""
    if isinstance(op, clike.IfOp):
        block = op.parent_block()
        holder = None if block is None else block.parent_op()
        alone = op.prev_op is None and op.next_op is None
        return not (alone and isinstance(holder, clike.IfOp) and block is holder.otherwise.block)
    return isinstance(op, clike.Nest | clike.SelectOp)


def depth(block: Block) -> int:
    """How many loops, choices and branches a block of statements stands in."""
    found = 0
    holder = block.parent_op()
    while holder is not None:
        found += nests(holder)
        holder = holder.parent_op()
    return found


def stands_alone(assign: clike.AssignOp) -> bool:
    """Whether an assignment is a statement of its own, which nothing else reads."""
    yielded = user(assign.result)
    return isinstance(yielded, clike.YieldOp) and isinstance(yielded.parent_op(), clike.ExprOp)


def written_in(op: Operation) -> Block | None:
    """The block of statements an operation is written in."""
    block = op.parent_block()
    while block is not None and not holds_statements(block):
        holder = block.parent_op()
        block = None if holder is None else holder.parent_block()
    return block


def equal(one: Operation, other: Operation) -> bool:
    """Whether two statements, each in a block of its own, are one written twice."""
    block, beside = one.parent_block(), other.parent_block()
    assert block is not None and beside is not None
    known: dict[IRNode | SSAValue, IRNode | SSAValue] = {block: beside}
    # Which types the values have is left out there, and tells `(int8_t)x` from `(uint8_t)x`.
    return one.is_structurally_equivalent(other, known) and all(
        x.result_types == y.result_types for x, y in zip(one.walk(), other.walk(), strict=True)
    )


def statements_before(statement: Operation) -> list[Operation]:
    """The statements that come before one in its block."""
    block = statement.parent_block()
    assert block is not None
    return list(takewhile(lambda op: op is not statement, block.ops))


def setting(statement: Operation) -> clike.Store | None:
    """The `x = e`, `x += e` or `x++` a statement is, but for one that divides."""
    made = expression(statement.value) if isinstance(statement, clike.ExprOp) else None
    kept = isinstance(made, clike.Store) and made.op.data not in ("/", "%")
    return made if kept else None
