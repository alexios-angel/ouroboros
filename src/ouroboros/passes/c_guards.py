"""Arms that leave early, so that what the other arm holds stands less deep.

Where nothing is left to do after an `if` but to go on with a loop, or to leave it or the
function, the arm with little to do can say so: `if (t) { a; continue; } b;` holds `b` one
level less deep than `if (t) { a; } else { b; }`. Where both ways leave already, the one that
holds less is the one to stand in the `if`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence, Set
from itertools import takewhile

from xdsl.dialects.builtin import IntAttr, ModuleOp
from xdsl.ir import Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import c
from ouroboros.passes.c_flat import holding, whole
from ouroboros.passes.c_idioms import LOOPS, number, taken, tree, variable
from ouroboros.passes.c_leaps import onward
from ouroboros.passes.c_loops import always_works, promoted
from ouroboros.passes.c_variables import (
    Live,
    Lives,
    assignment,
    away,
    effects,
    emptied,
    last_calls,
    lives_of,
    swapped,
    work_of,
)
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.cs_parts import depth, nests

# How many operations the value of a `return` may take for the `return` to be written twice.
SHORT = 4
# How many operations a statement before a `return` may hold to be written twice with it.
STEP = 8
# How many operations a value may take that a variable is set to before a test, needed or not.
USUAL = 5


def links(branch: c.IfOp) -> list[c.IfOp]:
    """An `if` and each `else if` after it."""
    found = [branch]
    while isinstance(after := c.lone(found[-1].otherwise.block), c.IfOp):
        found.append(after)
    return found


def goes_on(statement: Operation) -> Operation | None:
    """A jump to where control goes after a statement, where one can say that: the one that
    comes next, if it is short, and in the last place of a loop or of a function that gives
    nothing `continue` or `return`."""
    after = statement.next_op
    if after is not None:
        value = c.expression_of(after.value) if isinstance(after, c.ReturnOp) else None
        jump = isinstance(after, c.BreakOp | c.ContinueOp | c.ReturnOp)
        return after if jump and (value is None or len(list(tree(value))) <= SHORT) else None
    holder = statement.parent_op()
    if isinstance(holder, LOOPS):
        return c.ContinueOp()
    if isinstance(holder, c.FuncOp) and isinstance(holder.returns, c.VoidType):
        return c.ReturnOp(regions=[Region()])
    return goes_on(holder) if isinstance(holder, c.IfOp) else None


def guarded(branch: c.IfOp, ends: Set[Operation]) -> None:
    """`if (t) { a; } else { b; }` as `if (t) { a; continue; } b;`, or as `if (!t) { b;
    continue; } a;`, where what comes out of its arm holds something that then stands less
    deep. A row of `else if`s is taken apart whole."""
    jump, block = goes_on(branch), branch.parent_block()
    if jump is None or block is None:
        return
    row = links(branch)
    last = row[-1]
    arms = [last.otherwise.block, last.then.block]
    # Each `else if` that becomes an `if` costs as much as it stands deep.
    more = depth(block) * (len(row) - 1)

    saved = [holding(arm) - more for arm in arms]
    if max(saved) <= 0:
        return
    if saved[1] > saved[0]:
        swapped(last)
    after: Operation = branch
    for link in row:
        if not away(link.then.block.last_op, ends):
            link.then.block.add_op(jump.clone())
        rest = taken(link.otherwise.block)
        block.insert_ops_after(rest, after)
        after = rest[-1] if rest else after


def number_set(branch: c.IfOp) -> tuple[c.AssignOp, int] | None:
    """The `v = 7` that is all one arm of an `if` does, where the other holds more, and what
    `v` then is."""
    then, otherwise = branch.then.block, branch.otherwise.block
    for arm, other in ((then, otherwise), (otherwise, then)):
        made = assignment(c.lone(arm))
        value = None if made is None else number(made.value)
        if made is None or value is None or not holding(other) or not variable(made.place):
            continue
        kept = whole(value, c.held(made.place))
        return None if kept is None else (made, kept)
    return None


def last_step(branch: c.IfOp, place: SSAValue) -> tuple[c.ExprOp, c.ReturnOp] | None:
    """The short `f(v);` after an `if`, and the `return` that comes next and does not read
    `v`, whose `place` is given."""
    step = branch.next_op
    after = goes_on(step) if isinstance(step, c.ExprOp) else None
    if not isinstance(step, c.ExprOp) or not isinstance(after, c.ReturnOp):
        return None
    work = list(step.walk())
    if len(work) > STEP or any(place in op.operands for op in after.walk()):
        return None
    used = [op for op in work if place in op.operands]
    return (step, after) if used and all(isinstance(op, c.ReadOp) for op in used) else None


def ends_early(branch: c.IfOp) -> bool:
    """Whether `ended_early` has something to do."""
    given = number_set(branch)
    return given is not None and last_step(branch, given[0].place) is not None


def ended_early(branch: c.IfOp) -> None:
    """`if (t) { v = 7; } else { b; } f(v); return 0;` as `if (t) { f(7); return 0; } b; f(v);
    return 0;`, where `b` holds something that then stands less deep."""
    given, block = number_set(branch), branch.parent_block()
    found = None if given is None else last_step(branch, given[0].place)
    if given is None or found is None or block is None:
        return
    place, value = given[0].place, IntAttr(given[1])
    if c.lone(branch.otherwise.block) is given[0].parent_op():
        swapped(branch)
    step, after = (op.clone() for op in found)
    for read in [op for op in step.walk() if place in op.operands]:
        kind = read.results[0].type
        Rewriter.replace_op(read, c.ConstOp(properties={"value": value}, result_types=[kind]))
    for op in taken(branch.then.block):
        op.erase()
    branch.then.block.add_ops([step, after])
    block.insert_ops_after(taken(branch.otherwise.block), branch)


def led_to(statements: Iterable[Operation]) -> bool:
    """Whether a `goto` may lead to one of some statements, which it had better not do once
    they stand in an arm."""
    return any(isinstance(op, c.LabelOp) for each in statements for op in each.walk())


def turned(branch: c.IfOp, ends: Set[Operation]) -> None:
    """`if (t) { a; return; } b; return;` as `if (!t) { b; return; } a; return;`, where more
    in `a` then stands less deep than in `b` stands deeper."""
    block, then = branch.parent_block(), branch.then.block
    if block is None or branch.otherwise.block.first_op or not away(then.last_op, ends):
        return
    rest = list(block.ops)
    rest = rest[rest.index(branch) + 1 :]
    if holding(then) <= sum(nests(op) for statement in rest for op in statement.walk()):
        return
    if not rest or led_to(rest):
        return
    ending = [] if away(rest[-1], ends) else [goes_on(rest[-1])]
    if None in ending:
        return
    for op in rest:
        op.detach()
    branch.otherwise.block.add_ops([*rest, *filter(None, ending)])
    swapped(branch)
    block.insert_ops_after(taken(branch.otherwise.block), branch)


def one_more_case(branch: c.IfOp, ends: Set[Operation]) -> None:
    """`else { if (t) { a; return; } b; }` as `else if (t) { a; return; } else { b; }`."""
    block = branch.parent_block()
    holder = None if block is None else block.parent_op()
    if not isinstance(holder, c.IfOp) or block is not holder.otherwise.block:
        return
    if (
        branch.prev_op
        or branch.otherwise.block.first_op
        or not away(branch.then.block.last_op, ends)
    ):
        return
    rest = [op for op in block.ops if op is not branch]
    if led_to(rest):
        return
    for op in rest:
        op.detach()
    branch.otherwise.block.add_ops(rest)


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
        if len(work) > USUAL or (changes and any(isinstance(op, c.ReadOp) for op in work)):
            return None
        found.add(made.place)
    return frozenset(found)


def usual_first(branch: c.IfOp, lives: Lives) -> None:
    """`if (t) { a; v = x; } else { v = 7; }` as `v = 7; if (t) { a; v = x; }`, where `a` does
    not ask for `v`: an arm that only sets variables may as well do so before the test."""
    block, arms = branch.parent_block(), (branch.otherwise.block, branch.then.block)
    again = arms[0].first_op
    # An `else if` would have to stand deeper, and so would what is about to be one. What an
    # arm that ends early leaves behind stands less deep.
    if block is None or not nests(branch) or ends_early(branch):
        return
    if isinstance(again, c.IfOp) and (c.lone(arms[0]) or away(again.then.block.last_op, set())):
        return
    for short, long in (arms, arms[::-1]):
        places = usual(list(short.ops), branch.cond)
        if places is None or not places <= lives.places - lives.before.get(long, lives.places):
            continue
        block.insert_ops_before(taken(short), branch)
        emptied(short)
        return


def set_first(function: c.FuncOp) -> None:
    """`usual_first` for each `if` of a function."""
    lives = lives_of(function, steps=True)
    if lives is None:
        return
    for op in list(function.walk()):
        if isinstance(op, c.IfOp):
            usual_first(op, lives)


def comes_next(leap: c.GotoOp, statement: Operation) -> bool:
    """Whether a jump goes to what comes right after a statement that holds it."""
    after = takewhile(lambda op: isinstance(op, c.LabelOp), onward(statement))
    return any(isinstance(op, c.LabelOp) and op.label == leap.label for op in after)


def straight_on(leap: c.GotoOp, function: c.FuncOp) -> None:
    """`if (t) { a; goto L; } L:` as `if (t) { a; } L:`, and `while (t) { a; goto L; } L:` as
    `while (t) { a; break; } L:`. The label goes with the last jump to it."""
    held, holder = leap.parent_block(), leap.parent_op()
    # What a `break` in its place would leave.
    while isinstance(holder, c.IfOp):
        holder = holder.parent_op()
    if comes_next(leap, leap):
        Rewriter.erase_op(leap)
        emptied(held)
    elif isinstance(holder, (*LOOPS, c.SwitchOp)) and comes_next(leap, holder):
        Rewriter.replace_op(leap, c.BreakOp())
    else:
        return
    ops = [op for op in function.walk() if isinstance(op, c.GotoOp | c.LabelOp)]
    named = [op for op in ops if op.label == leap.label]
    if len(named) == 1:
        Rewriter.erase_op(named[0])


def answered(function: c.FuncOp) -> None:
    """Each `goto L;` as `return x;` where that is what stands at `L`, and short, or without
    the jump where `L` comes next anyway."""
    for step in (answer, straight_on):
        named = (op for op in function.walk() if isinstance(op, c.GotoOp) and not op.value.blocks)
        for op in list(named):
            step(op, function)


def way_out(label: c.LabelOp) -> list[Operation]:
    """What is done from a label on until the function returns, where that is short: a few
    statements that do not branch and the `return`, with not much of a value."""
    way = list(takewhile(lambda op: isinstance(op, c.ExprOp), onward(label)))
    last = way[-1].next_op if way else label.next_op
    if not isinstance(last, c.ReturnOp) or len(way) >= SHORT:
        return []
    return [*way, last] if len(list(last.value.walk())) <= SHORT + 1 else []


def answer(leap: c.GotoOp, function: c.FuncOp) -> None:
    ops = list(function.walk())
    label = next(op for op in ops if isinstance(op, c.LabelOp) and op.label == leap.label)
    way = way_out(label)
    if not way:
        return
    Rewriter.replace_op(leap, [op.clone() for op in way], [])
    if any(isinstance(op, c.GotoOp) and op.label == label.label for op in function.walk()):
        return
    before = label.prev_op
    Rewriter.erase_op(label)
    if away(before, frozenset()):
        for op in reversed(way):
            Rewriter.erase_op(op)


def tested(last: c.ReturnOp) -> None:
    """`if (t) return true; return false;` as `return t;`, in a function that says whether
    something holds."""
    test = last.prev_op
    if not isinstance(test, c.IfOp) or test.otherwise.block.first_op is not None:
        return
    held = c.lone(test.then.block)
    ways = [c.expression_of(op.value) for op in (held, last) if isinstance(op, c.ReturnOp)]
    if [None if value is None else number(value) for value in ways] == [1, 0]:
        ret = c.ReturnOp(regions=[Region()])
        test.cond.move_blocks(ret.value)
        Rewriter.erase_op(test)
        Rewriter.replace_op(last, ret)


@register_pass
class Usual:
    """Sets what variables usually are before a test, for the parts of a function to be
    looked for in what is left."""

    name = "c_usual"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        for function in [op for op in module.ops if isinstance(op, c.FuncOp)]:
            set_first(function)


@register_pass
class Guards:
    """Has an arm with little to do leave, where nothing is left to do after its `if`."""

    name = "c_guards"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        ends = set() if context is None else last_calls(module, context.analysis.program)
        # Parts taken out of the function stand beside it.
        for function in [op for op in module.ops if isinstance(op, c.FuncOp)]:
            answered(function)
        for op in list(module.walk()):
            if isinstance(op, c.IfOp) and nests(op):
                turned(op, ends)
                guarded(op, ends)
                ended_early(op)
                one_more_case(op, ends)
        # Two tests joined since the loops were written may be all a loop begins with.
        for op in list(module.walk()):
            if isinstance(op, c.WhileOp):
                promoted(op)
        for function in [op for op in module.ops if isinstance(op, c.FuncOp)]:
            set_first(function)
            tests = function.walk() if function.returns == c.BOOL else ()
            for op in [op for op in tests if isinstance(op, c.ReturnOp)]:
                tested(op)
