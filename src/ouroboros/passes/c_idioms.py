"""Passes over the `c` dialect that write a raised function in C's own idioms: an
assignment that reads the place it writes as `x += y` or `x++`, a choice between a
truth and 0 or 1 as `&&` or `||`, a number compared with something else on the right,
a cast C makes anyway left unwritten, and loops as `for`, `while (t)` and
`do ... while (t)` where their shape allows. After rev.ng's Clift transforms, read for
their ideas; none of their code is here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

import ouroboros.abi.printf as printf
from ouroboros.abi import prototypes
from ouroboros.core.registry import register_pass
from ouroboros.dialects import c, cs
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.prototype import library_function
from ouroboros.passes.statements import OPPOSITE

# Operators C has a compound assignment for, and those whose sides can change places.
COMPOUND = frozenset({"+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>"})
COMMUTES = frozenset({"+", "*", "&", "|", "^"})
# A comparison, and the one that asks the same with its sides the other way round.
MIRRORED = {"==": "==", "!=": "!=", "<": ">", "<=": ">=", ">": "<", ">=": "<="}
# Operators that convert both sides to one type before they are worked out; a shift
# does not.
CONVERTED = COMPOUND - {"<<", ">>"} | frozenset(MIRRORED)
# What a `for` steps its counter by.
STEPS = frozenset({"+", "-", "*", "/", "<<", ">>"})
# Operations that work out one value wherever they stand in an expression, which has
# no effect before its last operation.
_PURE = (
    c.ReadOp, c.DerefOp, c.MemberOp, c.SubscriptOp, c.AddrOp, c.BinaryOp, c.UnaryOp,
    c.CastOp, c.ConstOp, c.NameOp, c.StringOp, c.SelectOp, c.IntrinsicOp, cs.ApplyOp,
)  # fmt: skip
LOOPS = (c.WhileOp, c.DoOp, c.ForOp)


def same(a: SSAValue, b: SSAValue, alias: Mapping[SSAValue, SSAValue] | None = None) -> bool:
    """Whether two values of one expression are one value: the same, or worked out alike,
    with a place `alias` maps taken for the place it maps to."""
    if a is b or (alias and alias.get(a) is b):
        return True
    x, y = a.owner, b.owner
    if not isinstance(x, _PURE) or type(x) is not type(y) or a.type != b.type:
        return False
    assert isinstance(y, Operation)
    return (
        x.properties == y.properties
        and len(x.operands) == len(y.operands)
        and all(same(p, q, alias) for p, q in zip(x.operands, y.operands, strict=True))
    )


def reads(value: SSAValue, place: SSAValue) -> bool:
    owner = value.owner
    return isinstance(owner, c.ReadOp) and same(owner.place, place)


def number(value: SSAValue) -> int | None:
    """The whole number a constant is."""
    owner = value.owner
    whole = isinstance(owner, c.ConstOp) and not isinstance(owner.result.type, c.FloatType)
    return owner.value.data if whole else None


def drop(value: SSAValue) -> None:
    """Take away what works out `value` once nothing reads it, and so on down."""
    owner = value.owner
    if value.uses or not isinstance(owner, _PURE):
        return
    operands = list(owner.operands)
    Rewriter.erase_op(owner)
    for operand in operands:
        drop(operand)


def tree(value: SSAValue) -> list[Operation]:
    """The operations of an expression that work out `value`."""
    op = value.owner
    if not isinstance(op, Operation) or isinstance(op, c.LocalOp | c.ParamOp):
        return []
    return [op, *(found for operand in op.operands for found in tree(operand))]


def expression(region: Region) -> Operation | None:
    """The operation an expression region ends in."""
    value = c.expression_of(region)
    owner = None if value is None else value.owner
    return owner if isinstance(owner, Operation) else None


def target(jump: Operation) -> Operation | None:
    """The loop or `switch` a `break` leaves, or the loop a `continue` goes on with."""
    catches = LOOPS if isinstance(jump, c.ContinueOp) else (*LOOPS, c.SwitchOp)
    holder = jump.parent_op()
    while holder is not None and not isinstance(holder, catches):
        holder = holder.parent_op()
    return holder


def jumps(loop: Operation, kind: type[Operation]) -> list[Operation]:
    """The `break`s or `continue`s (`kind`) that leave or go on with `loop`."""
    return [op for op in loop.walk() if isinstance(op, kind) and target(op) is loop]


# Operators


def compound(assign: c.AssignOp) -> None:
    """`x = x op y` as `x op= y`, and `x = x + y - z` as `x += y - z`, which is the same
    in the arithmetic of whole numbers that wrap, and not in that of floating-point ones,
    where each sum is rounded."""
    top = assign.value.owner
    if assign.op.data or not isinstance(top, c.BinaryOp) or top.op.data not in COMPOUND:
        return
    place = assign.place
    symbol = top.op.data
    if reads(top.lhs, place) or (symbol in COMMUTES and reads(top.rhs, place)):
        rest = top.rhs if reads(top.lhs, place) else top.lhs
        assign.set_operands([place, rest])
        drop(top.result)
    elif isinstance(top.result.type, c.FloatType):
        return
    else:
        bottom = top
        while bottom.op.data in ("+", "-") and isinstance(bottom.lhs.owner, c.BinaryOp):
            bottom = bottom.lhs.owner
        if bottom is top or bottom.op.data != "+" or not reads(bottom.lhs, place):
            return
        # (x + a) - b is x + (a - b): the place comes out from the foot of the chain.
        bottom.result.replace_all_uses_with(bottom.rhs)
        drop(bottom.result)
        symbol = "+"
    assign.properties["op"] = StringAttr(symbol)


def stepped(assign: c.AssignOp) -> None:
    """`x += 1` as `x++`, or as `++x` where the value it gives is read."""
    one = cast(Operation, assign.value.owner)
    if assign.op.data not in ("+", "-") or number(assign.value) != 1:
        return
    users = [use.operation for use in assign.result.uses]
    alone = len(users) == 1 and isinstance(users[0], c.YieldOp)
    alone = alone and isinstance(users[0].parent_op(), c.ExprOp)
    properties = {"op": assign.op, "post": IntAttr(int(alone))}
    step = c.StepOp(
        operands=[assign.place], properties=properties, result_types=[assign.result.type]
    )
    Rewriter.replace_op(assign, step)
    drop(one.results[0])


def logical(select: c.SelectOp) -> None:
    """`t ? 1 : u` as `t || u` and `t ? u : 0` as `t && u`, and `t ? 0 : u` and
    `t ? u : 1` as the same with `t` turned over, where `u` is a truth: each works out
    `u` exactly when the choice would."""
    test, then, otherwise = select.operands
    if number(then) in (0, 1) and otherwise.type == c.BOOL:
        constant, other = then, otherwise
    elif number(otherwise) in (0, 1) and then.type == c.BOOL:
        constant, other = otherwise, then
    else:
        return
    symbol = "||" if number(constant) else "&&"
    # `t ? 0 : u` and `t ? u : 1` work out `u` where `t` is false.
    left = negated(test) if (constant is then) == (symbol == "&&") else test
    made = c.BinaryOp(
        operands=[left, other], properties={"op": StringAttr(symbol)}, result_types=[c.BOOL]
    )
    Rewriter.replace_op(select, made)
    drop(constant)


def turns_freely(value: SSAValue) -> bool:
    """Whether `negated` turns a truth over without making a `!`."""
    op = value.owner
    if isinstance(op, c.UnaryOp):
        return op.op.data == "!"
    if not isinstance(op, c.BinaryOp):
        return False
    if op.op.data in ("&&", "||"):
        return all(turns_freely(side) for side in op.operands)
    return op.floating is None and op.op.data in OPPOSITE


def pushed(op: c.UnaryOp) -> None:
    """`!(a < b)` as `a >= b`, and `!(a < b || !c)` as `a >= b && c`: a `!` taken into
    what it turns over, where that makes no other."""
    inner = op.operand
    if op.op.data != "!" or not isinstance(inner.owner, c.BinaryOp) or not turns_freely(inner):
        return
    op.result.replace_all_uses_with(negated(inner))
    Rewriter.erase_op(op)


def mirrored(op: c.BinaryOp) -> None:
    """`1 < x` as `x > 1`: a number compared with something else goes on the right,
    where a reader looks for it. A number reads nothing and changes nothing, so which
    side is worked out first tells nothing."""
    symbol = op.op.data
    if symbol in MIRRORED and number(op.lhs) is not None and number(op.rhs) is None:
        op.set_operands([op.rhs, op.lhs])
        op.properties["op"] = StringAttr(MIRRORED[symbol])


def implied(op: c.CastOp, returns: Attribute) -> None:
    """A cast from one whole number to another marked as one C makes anyway, so that it
    is not written: of all of what is assigned to a place, or given back by a function,
    where converting straight to the type of the place, or of what the function gives
    back, gives the same, which C then does; and of one side of an operator, widened to
    at least an `int` of the type of a variable on the other side, which C widens in the
    same way before it works the operator out."""
    inner, kind = c.bare(op.operand.type), op.result.type
    if not isinstance(inner, c.IntType) or not isinstance(kind, c.IntType):
        return
    user = next((use.operation for use in op.result.uses), None)
    if isinstance(user, c.AssignOp) and not user.op.data:
        wanted = c.held(user.place)
    elif isinstance(user, c.YieldOp) and isinstance(user.parent_op(), c.ReturnOp):
        wanted = returns
    elif isinstance(user, c.BinaryOp) and inner.bits.data < kind.bits.data >= 32:
        if beside(user, op.result) != kind:
            return
        wanted = kind
    else:
        return
    if not straight(wanted, kind, inner):
        return
    if wanted != kind:
        Rewriter.replace_value_with_new_type(op.result, wanted)
    op.properties["implicit"] = IntAttr(1)


def keeps_every(kind: Attribute, given: Attribute) -> bool:
    """Whether every number of the whole number type `given` is one of `kind` too, so
    that converting one to `kind` keeps it. A truth is a number of one bit here, which
    keeps 0 and 1 and no other."""
    if not isinstance(kind, c.IntType) or not isinstance(given, c.IntType):
        return False
    bits, before = kind.bits.data, given.bits.data
    if given.signed.data:
        return bool(kind.signed.data) and bits >= before
    return bits > before or (bits == before and not kind.signed.data)


def straight(kind: Attribute, middle: Attribute, given: Attribute) -> bool:
    """Whether converting a whole number of the type `given` to `middle` and then to
    `kind` gives what converting it straight to `kind` does: `middle` has at least the
    bits of `kind`, of which C keeps the low ones either way, or keeps every number of
    `given`. What a truth becomes is any bit set, which its low bits do not tell, so the
    last conversion may not make one."""
    if not isinstance(kind, c.IntType) or not isinstance(middle, c.IntType):
        return False
    if kind == c.BOOL or not isinstance(given, c.IntType):
        return False
    return middle.bits.data >= kind.bits.data or keeps_every(middle, given)


def through(op: c.CastOp) -> bool:
    """A cast of a cast made one where `straight` says it converts the same, and no cast
    at all where what the inner cast is given is of the outer type. Whether `op` is
    still there."""
    inner = op.operand.owner
    if not isinstance(inner, c.CastOp):
        return True
    given = c.bare(inner.operand.type)
    if not straight(op.result.type, inner.result.type, given):
        return True
    op.operands[0] = inner.operand
    drop(inner.result)
    if given != op.result.type:
        return True
    op.result.replace_all_uses_with(op.operand)
    Rewriter.erase_op(op)
    return False


def kept(cast: c.CastOp) -> bool:
    """Whether a cast between whole numbers keeps the number it is given: of a type every
    number of which is one of its own, or masked to fewer bits than make it negative."""
    kind, given = cast.result.type, c.bare(cast.operand.type)
    if keeps_every(kind, given):
        return True
    masked = cast.operand.owner
    if not isinstance(kind, c.IntType) or not isinstance(given, c.IntType):
        return False
    if not isinstance(masked, c.BinaryOp) or masked.op.data != "&":
        return False
    mask = number(masked.rhs)
    return mask is not None and 0 <= mask < 1 << (kind.bits.data - kind.signed.data)


def dereferenced(op: c.DerefOp) -> None:
    """`*(p + i)` as `p[i]`, for a whole number `i`: what it is added to is the pointer."""
    sum_ = op.pointer.owner
    if not isinstance(sum_, c.BinaryOp) or sum_.op.data != "+":
        return
    if not isinstance(sum_.rhs.type, c.IntType):
        return
    made = c.SubscriptOp(operands=[sum_.lhs, sum_.rhs], result_types=[op.result.type])
    Rewriter.replace_op(op, made)
    Rewriter.erase_op(sum_)
    indexed(made)


def indexed(op: c.SubscriptOp) -> None:
    """No cast on an index that keeps the number it is given, as C indexes by the
    number."""
    while isinstance(cast := op.index.owner, c.CastOp) and kept(cast):
        op.operands[1] = cast.operand
        drop(cast.result)


def beside(user: c.BinaryOp, side: SSAValue) -> Attribute | None:
    """What a variable on the other side of `user` from `side` holds, where `user` is an
    operator C works out with both sides converted to one type."""
    if user.op.data not in CONVERTED or user.floating is not None:
        return None
    other = (user.rhs if user.lhs is side else user.lhs).owner
    return c.held(other.place) if isinstance(other, c.ReadOp) else None


def read_of(op: c.CallOp, context: FunctionContext) -> dict[int, int]:
    """How many bits a function of the printf family reads of each argument after its
    format, by where that is, as the format's text says: `printf.REAL` of a floating-point
    number. Nothing for any other call, or where the text is not known."""
    name = op.callee.data if op.callee else ""
    known = prototypes.known(name)
    if known is None or known.format is None or known.scans:
        return {}
    analysis, arguments = context.analysis, op.arguments
    template = arguments[known.format].owner if known.format < len(arguments) else None
    if not isinstance(template, c.StringOp) or not library_function(analysis.program, name):
        return {}
    windows = analysis.program.meta("os") == "windows"
    read = printf.takes(template.text.data, word=analysis.pointer_size, windows=windows)
    return dict(enumerate(read or (), known.format + 1))


def formatted(op: c.CallOp, context: FunctionContext) -> None:
    """No cast on an argument that a function of the printf family reads at as many
    bits without it."""
    read = read_of(op, context)
    # A call may be given fewer arguments than its format asks for, or more.
    for index, value in enumerate(op.arguments):
        bits = read.get(index, printf.REAL)
        while isinstance(cast := value.owner, c.CastOp) and unneeded(cast, bits):
            value = cast.operand
            cast.result.replace_all_uses_with(value)
            Rewriter.erase_op(cast)


def unneeded(cast: c.CastOp, bits: int) -> bool:
    """Whether a function that reads `bits` bits of an argument reads the same without
    this cast between whole numbers: the cast makes at least that many bits, and C
    gives its operand as that many, widened to an `int` where it is narrower."""
    inner, outer = cast.operand.type, cast.result.type
    if not isinstance(inner, c.IntType) or not isinstance(outer, c.IntType):
        return False
    return max(inner.bits.data, 32) == bits <= outer.bits.data


@register_pass
class Operators:
    """Writes C's operators where they say more: `x op= y`, `x++` or `x--` for an
    assignment that reads the place it writes, `&&` or `||` for a choice between a truth
    and 0 or 1, `!` taken into the comparisons it turns over, a number compared with
    something else on the right, and no cast where C makes it anyway, where the function
    of the printf family it is given to reads the same without it, on an index that
    keeps its number, or between a cast and what it is given where converting straight
    gives the same, and `p[i]` for `*(p + i)`."""

    name = "c_operators"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        returns = next(op for op in module.ops if isinstance(op, c.FuncOp)).returns
        for op in list(module.walk()):
            if op.parent_block() is None:
                continue  # taken away by the rewrite of an expression it was in
            if isinstance(op, c.AssignOp):
                compound(op)
                stepped(op)
            elif isinstance(op, c.SelectOp):
                logical(op)
            elif isinstance(op, c.UnaryOp):
                pushed(op)
            elif isinstance(op, c.BinaryOp):
                mirrored(op)
            elif isinstance(op, c.CastOp) and through(op):
                implied(op, returns)
            elif isinstance(op, c.SubscriptOp):
                indexed(op)
            elif isinstance(op, c.DerefOp):
                dereferenced(op)
            elif isinstance(op, c.CallOp):
                formatted(op, context)


# Loops


def untouched(statements: Sequence[Operation], place: SSAValue) -> bool:
    """Whether statements are expressions that neither read nor set `place`, so that one
    that only sets it from itself and numbers may move past them."""
    return all(
        isinstance(statement, c.ExprOp) and not any(place in op.operands for op in statement.walk())
        for statement in statements
    )


def step_of(statement: Operation) -> SSAValue | None:
    """The variable `x` of a statement `x = x + k;`, for `k` a number and `+` any
    operator a `for` steps by."""
    made = expression(statement.value) if isinstance(statement, c.ExprOp) else None
    if not isinstance(made, c.AssignOp):
        return None
    sum_ = made.value.owner
    if isinstance(sum_, c.BinaryOp) and sum_.op.data in STEPS and number(sum_.rhs) is not None:
        return made.place if reads(sum_.lhs, made.place) else None
    return None


def sunk(loop: c.WhileOp) -> None:
    """`while (t) { ...; x++; s; }` as `while (t) { ...; s; x++; }`, where `x` is a
    variable the test reads and `s` expressions that neither read nor set it: the step
    goes last, where a `for` has it."""
    block = loop.body.block
    tested = {op.place for op in loop.cond.walk() if isinstance(op, c.ReadOp)}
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


def starts(statement: Operation, counter: SSAValue) -> bool:
    """Whether a statement is `x = a;`, for `x` the variable `counter`."""
    made = expression(statement.value) if isinstance(statement, c.ExprOp) else None
    return isinstance(made, c.AssignOp) and not made.op.data and made.place is counter


def start_of(loop: c.WhileOp, counter: SSAValue) -> c.ExprOp | None:
    """The statement `x = a;` that starts a loop's counter `x`, for a `for` to take in:
    the one just before the loop, or an earlier `x = k;`, `k` a number, where the
    statements between neither read nor set `x`."""
    before: list[c.ExprOp] = []
    statement = loop.prev_op
    while isinstance(statement, c.ExprOp):
        before.append(statement)
        statement = statement.prev_op
    at = next((at for at, op in enumerate(before) if starts(op, counter)), None)
    if at is None or (at and (started(before[at]) is None or not untouched(before[:at], counter))):
        return None
    return before[at]


def counted(loop: c.WhileOp) -> None:
    """`x = a; while (t) { ...; x++; }` as `for (x = a; t; x++) { ... }`, where the test
    reads `x` and no `continue` would leave out the step."""
    step = loop.body.block.last_op
    if not isinstance(step, c.ExprOp):
        return
    last = expression(step.value)
    if not isinstance(last, c.StepOp | c.AssignOp):
        return
    if isinstance(last, c.AssignOp) and last.op.data not in STEPS:
        return
    counter = last.place
    tested = any(isinstance(op, c.ReadOp) and op.place is counter for op in loop.cond.walk())
    if not tested or jumps(loop, c.ContinueOp):
        return
    start = start_of(loop, counter)
    if start is not None:
        as_for(start, loop, step)


def as_for(start: c.ExprOp, loop: c.WhileOp, step: c.ExprOp) -> None:
    """`x = a; while (t) { ...; x++; }` as `for (x = a; t; x++) { ... }`, from the statement
    it starts with, the loop, and the last statement in it."""
    regions = [Region(), Region(), Region(), Region()]
    start.value.move_blocks(regions[0])
    loop.cond.move_blocks(regions[1])
    step.value.move_blocks(regions[2])
    Rewriter.erase_op(step)
    loop.body.move_blocks(regions[3])
    Rewriter.erase_op(start)
    Rewriter.replace_op(loop, c.ForOp(regions=regions))


def negated(value: SSAValue, truth: bool = True) -> SSAValue:
    """The opposite truth of `value`, made by changing its expression where it can. Where
    what is read is a number and not only a truth (`truth` false), `!x` turns over to
    `x` only where `x` is 0 or 1."""
    op = value.owner
    assert isinstance(op, Operation)
    if isinstance(op, c.UnaryOp) and op.op.data == "!" and (truth or op.operand.type == c.BOOL):
        return op.operand
    if isinstance(op, c.BinaryOp) and op.floating is None and op.op.data in OPPOSITE:
        op.properties["op"] = StringAttr(OPPOSITE[op.op.data])
        return value
    if isinstance(op, c.BinaryOp) and op.op.data in ("&&", "||"):
        # De Morgan: the negation goes to both sides and the operator turns over.
        old = list(op.operands)
        op.set_operands([negated(side) for side in old])
        for side in old:
            drop(side)
        op.properties["op"] = StringAttr("||" if op.op.data == "&&" else "&&")
        return value
    made = c.UnaryOp(operands=[value], properties={"op": StringAttr("!")}, result_types=[c.BOOL])
    block = op.parent_block()
    assert block is not None
    block.insert_op_after(made, op)
    return made.result


def guard_of(loop: c.WhileOp, last: bool) -> c.IfOp | None:
    """The `if (!t) { ...; break; }` a `while (1)` begins, or with `last` ends, with."""
    test = expression(loop.cond)
    if not isinstance(test, c.ConstOp) or not test.value.data:
        return None
    block = loop.body.block
    guard = block.last_op if last else block.first_op
    if not isinstance(guard, c.IfOp) or guard.otherwise.block.first_op is not None:
        return None
    leaving = guard.then.block.last_op
    if not isinstance(leaving, c.BreakOp) or jumps(loop, c.BreakOp) != [leaving]:
        return None
    if last and (guard is block.first_op or jumps(loop, c.ContinueOp)):
        # A `continue` in a `do` goes to the test, which in the `while (1)` it skips.
        return None
    return guard


def turned_test(guard: c.IfOp) -> Region:
    """The test of `guard`, the other way round, in a region of its own."""
    cond = Region()
    guard.cond.move_blocks(cond)
    old = c.expression_of(cond)
    yielded = cond.block.last_op
    assert old is not None and yielded is not None
    yielded.set_operands([negated(old)])
    drop(old)
    return cond


def promoted(loop: c.WhileOp) -> None:
    """`while (1) { if (!t) { a; break; } ... }` as `while (t) { ... } a;`, and
    `while (1) { ...; if (!t) { a; break; } }` as `do { ... } while (t); a;`, where
    nothing else leaves the loop."""
    guard = guard_of(loop, False)
    last = guard is None
    if last:
        guard = guard_of(loop, True)
    if guard is None:
        return
    cond = turned_test(guard)
    *leaving, out = list(guard.then.block.ops)
    Rewriter.erase_op(out)
    for op in leaving:
        op.detach()
    Rewriter.erase_op(guard)
    body = Region()
    loop.body.move_blocks(body)
    made = c.DoOp(regions=[body, cond]) if last else c.WhileOp(regions=[cond, body])
    block = loop.parent_block()
    assert block is not None
    block.insert_ops_after(leaving, loop)
    Rewriter.replace_op(loop, made)


def variable(place: SSAValue) -> bool:
    """Whether a place is a variable whose address is never taken, so that only the
    function's own statements read and write it."""
    return (
        isinstance(place.owner, c.LocalOp | c.ParamOp)
        and not isinstance(c.held(place), c.ArrayType)
        and not any(isinstance(use.operation, c.AddrOp) for use in place.uses)
    )


def started(op: Operation | None) -> c.AssignOp | None:
    """The `x = k` of a statement that sets a variable to a number of its own type."""
    assign = expression(op.value) if isinstance(op, c.ExprOp) else None
    if not isinstance(assign, c.AssignOp) or assign.op.data:
        return None
    if not variable(assign.place) or number(assign.value) is None:
        return None
    return assign if assign.value.type == c.held(assign.place) else None


def copied(loop: c.DoOp) -> dict[SSAValue, SSAValue]:
    """The place a `do` ends by copying another to, by that other, where nothing goes on
    to the test past the copy. Only a variable is one value in every expression, and
    reads of two types are never alike, so only a variable copied to one of its own type
    ever makes two tests alike."""
    last = loop.body.block.last_op
    assign = expression(last.value) if isinstance(last, c.ExprOp) else None
    if not isinstance(assign, c.AssignOp) or assign.op.data or jumps(loop, c.ContinueOp):
        return {}
    read = assign.value.owner
    return {read.place: assign.place} if isinstance(read, c.ReadOp) else {}


def opposite(test: SSAValue, tested: SSAValue, alias: Mapping[SSAValue, SSAValue]) -> bool:
    """Whether `test` asks the opposite of what `tested` asks, of the same values."""
    t, g = test.owner, tested.owner
    if not isinstance(t, c.BinaryOp) or not isinstance(g, c.BinaryOp) or t.floating or g.floating:
        return False
    sides = same(t.lhs, g.lhs, alias) and same(t.rhs, g.rhs, alias)
    return sides and OPPOSITE.get(g.op.data) == t.op.data


def given_back(late: c.ReturnOp, early: c.ReturnOp, starts: dict[SSAValue, c.AssignOp]) -> bool:
    """Whether `late` gives back what `early` does once each variable `starts` sets
    holds its number."""
    value, wanted = c.expression_of(late.value), c.expression_of(early.value)
    if value is None or wanted is None:
        return value is None and wanted is None
    read = value.owner
    if isinstance(read, c.ReadOp) and read.place in starts:
        return number(wanted) == number(starts[read.place].value)
    kept = not any(isinstance(op, c.ReadOp) and op.place in starts for op in late.value.walk())
    return kept and same(value, wanted)


def uninverted(loop: c.DoOp) -> None:
    """`if (!t) return v; x = k; ... do { ... } while (t); return w;` as
    `x = k; ... while (t) { ... } return w;`: the `while` a compiler tests once before
    it goes in, where `w`, with each such `x` at its `k`, is `v`."""
    starts: dict[SSAValue, c.AssignOp] = {}
    guard = loop.prev_op
    while guard is not None and (start := started(guard)) is not None:
        starts.setdefault(start.place, start)
        guard = guard.prev_op
    if not isinstance(guard, c.IfOp) or guard.otherwise.block.first_op is not None:
        return
    early, late = c.lone(guard.then.block), loop.next_op
    if not isinstance(early, c.ReturnOp) or not isinstance(late, c.ReturnOp):
        return
    test, tested = c.expression_of(loop.cond), c.expression_of(guard.cond)
    alias = copied(loop)
    if test is None or tested is None or not opposite(test, tested, alias):
        return
    read = {alias.get(op.place, op.place) for op in loop.cond.walk() if isinstance(op, c.ReadOp)}
    if read & starts.keys():
        return
    if given_back(late, early, starts):
        as_while(loop, guard, alias)


def as_while(loop: c.DoOp, guard: c.IfOp, alias: Mapping[SSAValue, SSAValue]) -> None:
    """Takes `guard` away and makes `loop` a `while`, whose test reads each place `alias`
    maps as the place it maps to."""
    for op in list(loop.cond.walk()):
        if isinstance(op, c.ReadOp) and op.place in alias:
            op.set_operands([alias[op.place]])
    Rewriter.erase_op(guard)
    cond, body = Region(), Region()
    loop.cond.move_blocks(cond)
    loop.body.move_blocks(body)
    Rewriter.replace_op(loop, c.WhileOp(regions=[cond, body]))


@register_pass
class Loops:
    """Writes loops as `for`, `while (t)` and `do ... while (t)` where their shape allows."""

    name = "c_loops"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        for op in list(module.walk()):
            if isinstance(op, c.WhileOp):
                promoted(op)
        for op in list(module.walk()):
            if isinstance(op, c.DoOp):
                uninverted(op)
        for op in list(module.walk()):
            if isinstance(op, c.WhileOp):
                counted(op)
