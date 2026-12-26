"""Passes over the `clike` dialect that write a raised function in C's own idioms: an
assignment that reads the place it writes as `x += y` or `x++`, a choice between a
truth and 0 or 1 as `&&` or `||`, a number compared with something else on the right,
and a cast C makes anyway left unwritten. After rev.ng's Clift transforms, read for
their ideas; none of their code is here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

import ouroboros.abi.printf as printf
from ouroboros.abi import prototypes
from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike, cs
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.pcode.prototype import library_function
from ouroboros.passes.pcode.statements import OPPOSITE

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
    clike.ReadOp, clike.DerefOp, clike.MemberOp, clike.SubscriptOp, clike.AddrOp,
    clike.BinaryOp, clike.UnaryOp, clike.CastOp, clike.ConstOp, clike.NameOp, clike.StringOp,
    clike.SelectOp, clike.IntrinsicOp, cs.ApplyOp,
)  # fmt: skip
LOOPS = (clike.WhileOp, clike.DoOp, clike.ForOp)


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
    return isinstance(owner, clike.ReadOp) and same(owner.place, place)


def bits(value: SSAValue) -> int:
    """How wide a whole number, or a place that holds one, is; 0 for anything else."""
    kind = clike.bare(clike.held(value))
    return kind.bits.data if isinstance(kind, clike.IntType) else 0


def number(value: SSAValue) -> int | None:
    """The whole number a constant is."""
    owner = value.owner
    whole = isinstance(owner, clike.ConstOp) and not isinstance(owner.result.type, clike.FloatType)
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
    if not isinstance(op, Operation) or isinstance(op, clike.LocalOp | clike.ParamOp):
        return []
    return [op, *(found for operand in op.operands for found in tree(operand))]


def taken(block: Block) -> list[Operation]:
    """The operations of a block, taken out of it."""
    ops = list(block.ops)
    for op in ops:
        op.detach()
    return ops


def expression(region: Region) -> Operation | None:
    """The operation an expression region ends in."""
    value = clike.expression_of(region)
    owner = None if value is None else value.owner
    return owner if isinstance(owner, Operation) else None


def target(jump: Operation) -> Operation | None:
    """The loop or `switch` a `break` leaves, or the loop a `continue` goes on with, or any
    other statement stands in."""
    catches = (*LOOPS, clike.SwitchOp) if isinstance(jump, clike.BreakOp) else LOOPS
    holder = jump.parent_op()
    while holder is not None and not isinstance(holder, catches):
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


# Operators


def compound(assign: clike.AssignOp) -> None:
    """`x = x op y` as `x op= y`, and `x = x + y - z` as `x += y - z`, which is the same
    in the arithmetic of whole numbers that wrap, and not in that of floating-point ones,
    where each sum is rounded."""
    top = assign.value.owner
    if assign.op.data or not isinstance(top, clike.BinaryOp) or top.op.data not in COMPOUND:
        return
    place = assign.place
    symbol = top.op.data
    if reads(top.lhs, place) or (symbol in COMMUTES and reads(top.rhs, place)):
        rest = top.rhs if reads(top.lhs, place) else top.lhs
        assign.set_operands([place, rest])
        drop(top.result)
    elif isinstance(top.result.type, clike.FloatType):
        return
    else:
        bottom = top
        while bottom.op.data in ("+", "-") and isinstance(bottom.lhs.owner, clike.BinaryOp):
            bottom = bottom.lhs.owner
        if bottom is top or bottom.op.data != "+" or not reads(bottom.lhs, place):
            return
        # (x + a) - b is x + (a - b): the place comes out from the foot of the chain.
        bottom.result.replace_all_uses_with(bottom.rhs)
        drop(bottom.result)
        symbol = "+"
    assign.properties["op"] = StringAttr(symbol)


def stepped(assign: clike.AssignOp) -> None:
    """`x += 1` as `x++`, or as `++x` where the value it gives is read."""
    one = cast(Operation, assign.value.owner)
    if assign.op.data not in ("+", "-") or number(assign.value) != 1:
        return
    users = [use.operation for use in assign.result.uses]
    alone = len(users) == 1 and isinstance(users[0], clike.YieldOp)
    alone = alone and isinstance(users[0].parent_op(), clike.ExprOp)
    properties = {"op": assign.op, "post": IntAttr(int(alone))}
    step = clike.StepOp(
        operands=[assign.place], properties=properties, result_types=[assign.result.type]
    )
    Rewriter.replace_op(assign, step)
    drop(one.results[0])


def stepped_first(total: clike.BinaryOp) -> None:
    """`p++ + 1` as `++p`, and `p-- - 1` as `--p`."""
    step = total.lhs.owner
    if not isinstance(step, clike.StepOp) or not step.post.data or total.op != step.op:
        return
    if number(total.rhs) == 1 and total.result.type == step.result.type:
        one = total.rhs
        step.properties["post"] = IntAttr(0)
        total.result.replace_all_uses_with(step.result)
        Rewriter.erase_op(total)
        drop(one)


def before_cast(value: SSAValue) -> SSAValue:
    """What a whole number of more than one bit was before it was cast: 0 and 1 stay what
    they were."""
    cut = value.owner
    return cut.operand if isinstance(cut, clike.CastOp) and bits(value) > 1 else value


def truth(value: SSAValue) -> SSAValue | None:
    """The truth a value is, by itself or as a whole number."""
    value = before_cast(value)
    return value if value.type == clike.BOOL else None


def logical(select: clike.SelectOp, returns: Attribute) -> None:
    """`t ? 1 : u` as `t || u` and `t ? u : 0` as `t && u`, and `t ? 0 : u` and
    `t ? u : 1` as the same with `t` turned over, where `u` is a truth: each works out
    `u` exactly when the choice would. It is made a number again where `u` was."""
    test, then, otherwise = select.operands
    if number(then) in (0, 1):
        constant, given = then, otherwise
    else:
        constant, given = otherwise, then
    other = truth(given)
    if number(constant) not in (0, 1) or other is None:
        return
    symbol = "||" if number(constant) else "&&"
    # `t ? 0 : u` and `t ? u : 1` work out `u` where `t` is false.
    left = negated(test) if (constant is then) == (symbol == "&&") else test
    made = clike.BinaryOp(
        operands=[left, other], properties={"op": StringAttr(symbol)}, result_types=[clike.BOOL]
    )
    if given is other:
        Rewriter.replace_op(select, made)
    else:
        whole = clike.CastOp(operands=[made.result], result_types=[select.result.type])
        Rewriter.replace_op(select, [made, whole])
        implied(whole, returns)
    drop(constant)
    drop(given)


def tested(op: clike.BinaryOp) -> None:
    """A truth made a number and compared with 0 as the truth, and a choice with 0 that
    is compared with 0 as `joined` writes it."""
    symbol = op.op.data
    if symbol not in ("==", "!=") or op.floating is not None or number(op.rhs) != 0:
        return
    if (held := truth(op.lhs)) is not None:
        op.result.replace_all_uses_with(held if symbol == "!=" else negated(held))
        drop(op.result)
    elif isinstance(select := op.lhs.owner, clike.SelectOp) and 0 in map(
        number, select.operands[1:]
    ):
        joined(op, select)


def joined(op: clike.BinaryOp, select: clike.SelectOp) -> None:
    """`(t ? x : 0) != 0` as `t && x != 0` and `(t ? x : 0) == 0` as `!t || x == 0`, and
    the same with the arms the other way round: each works out `x` exactly when the choice
    would."""
    symbol, zero = op.op.data, op.rhs
    test, then, otherwise = select.operands
    last = number(otherwise) == 0
    left = test if last == (symbol == "!=") else negated(test)
    right = clike.BinaryOp(
        operands=[then if last else otherwise, zero],
        properties={"op": StringAttr(symbol)}, result_types=[clike.BOOL],
    )  # fmt: skip
    both = StringAttr("&&" if symbol == "!=" else "||")
    made = clike.BinaryOp(
        operands=[left, right.result], properties={"op": both}, result_types=[clike.BOOL]
    )
    Rewriter.replace_op(op, [right, made])
    drop(select.result)


def turns_freely(value: SSAValue) -> bool:
    """Whether `negated` turns a truth over without making a `!`."""
    op = value.owner
    if isinstance(op, clike.UnaryOp):
        return op.op.data == "!"
    if not isinstance(op, clike.BinaryOp):
        return False
    if op.op.data in ("&&", "||"):
        return all(turns_freely(side) for side in op.operands)
    return op.floating is None and op.op.data in OPPOSITE


def pushed(op: clike.UnaryOp) -> None:
    """`!(a < b)` as `a >= b`, and `!(a < b || !c)` as `a >= b && c`: a `!` taken into
    what it turns over, where that makes no other."""
    inner = op.operand
    if op.op.data != "!" or not isinstance(inner.owner, clike.BinaryOp) or not turns_freely(inner):
        return
    op.result.replace_all_uses_with(negated(inner))
    Rewriter.erase_op(op)


def mirrored(op: clike.BinaryOp) -> None:
    """`1 < x` as `x > 1`: a number compared with something else goes on the right,
    where a reader looks for it. A number reads nothing and changes nothing, so which
    side is worked out first tells nothing."""
    symbol = op.op.data
    if symbol in MIRRORED and number(op.lhs) is not None and number(op.rhs) is None:
        op.set_operands([op.rhs, op.lhs])
        op.properties["op"] = StringAttr(MIRRORED[symbol])


def implied(op: clike.CastOp, returns: Attribute) -> None:
    """A cast from one whole number to another marked as one C makes anyway, so that it
    is not written: of all of what is assigned to a place, or given back by a function,
    where converting straight to the type of the place, or of what the function gives
    back, gives the same, which C then does; and of one side of an operator, widened to
    at least an `int` of the type of a variable on the other side, which C widens in the
    same way before it works the operator out."""
    inner, kind = clike.bare(op.operand.type), op.result.type
    if not isinstance(inner, clike.IntType) or not isinstance(kind, clike.IntType):
        return
    user = next((use.operation for use in op.result.uses), None)
    if isinstance(user, clike.AssignOp) and not user.op.data:
        wanted = clike.held(user.place)
    elif isinstance(user, clike.YieldOp) and isinstance(user.parent_op(), clike.ReturnOp):
        wanted = returns
    elif isinstance(user, clike.BinaryOp) and inner.bits.data < kind.bits.data >= 32:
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
    if not isinstance(kind, clike.IntType) or not isinstance(given, clike.IntType):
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
    if not isinstance(kind, clike.IntType) or not isinstance(middle, clike.IntType):
        return False
    if kind == clike.BOOL or not isinstance(given, clike.IntType):
        return False
    return middle.bits.data >= kind.bits.data or keeps_every(middle, given)


def through(op: clike.CastOp) -> bool:
    """A cast of a cast made one where `straight` says it converts the same, and no cast
    at all where what the inner cast is given is of the outer type. Whether `op` is
    still there."""
    inner = op.operand.owner
    if not isinstance(inner, clike.CastOp):
        return True
    given = clike.bare(inner.operand.type)
    if not straight(op.result.type, inner.result.type, given):
        return True
    op.operands[0] = inner.operand
    drop(inner.result)
    if given != op.result.type:
        return True
    op.result.replace_all_uses_with(op.operand)
    Rewriter.erase_op(op)
    return False


def kept(cast: clike.CastOp) -> bool:
    """Whether a cast between whole numbers keeps the number it is given: of a type every
    number of which is one of its own, or masked to fewer bits than make it negative."""
    kind, given = cast.result.type, clike.bare(cast.operand.type)
    if keeps_every(kind, given):
        return True
    masked = cast.operand.owner
    if not isinstance(kind, clike.IntType) or not isinstance(given, clike.IntType):
        return False
    if not isinstance(masked, clike.BinaryOp) or masked.op.data != "&":
        return False
    mask = number(masked.rhs)
    return mask is not None and 0 <= mask < 1 << (kind.bits.data - kind.signed.data)


def dereferenced(op: clike.DerefOp) -> None:
    """`*(p + i)` as `p[i]`, for a whole number `i`: what it is added to is the pointer."""
    sum_ = op.pointer.owner
    if not isinstance(sum_, clike.BinaryOp) or sum_.op.data != "+":
        return
    if not isinstance(sum_.rhs.type, clike.IntType):
        return
    made = clike.SubscriptOp(operands=[sum_.lhs, sum_.rhs], result_types=[op.result.type])
    Rewriter.replace_op(op, made)
    Rewriter.erase_op(sum_)
    indexed(made)


def indexed(op: clike.SubscriptOp) -> None:
    """No cast on an index that keeps the number it is given, as C indexes by the
    number."""
    while isinstance(cast := op.index.owner, clike.CastOp) and kept(cast):
        op.operands[1] = cast.operand
        drop(cast.result)


def beside(user: clike.BinaryOp, side: SSAValue) -> Attribute | None:
    """What a variable on the other side of `user` from `side` holds, where `user` is an
    operator C works out with both sides converted to one type."""
    if user.op.data not in CONVERTED or user.floating is not None:
        return None
    other = (user.rhs if user.lhs is side else user.lhs).owner
    return clike.held(other.place) if isinstance(other, clike.ReadOp) else None


def read_of(op: clike.CallOp, context: FunctionContext) -> dict[int, int]:
    """How many bits a function of the printf family reads of each argument after its
    format, by where that is, as the format's text says: `printf.REAL` of a floating-point
    number. Nothing for any other call, or where the text is not known."""
    name = op.callee.data if op.callee else ""
    known = prototypes.known(name)
    if known is None or known.format is None or known.scans:
        return {}
    analysis, arguments = context.analysis, op.arguments
    template = arguments[known.format].owner if known.format < len(arguments) else None
    if not isinstance(template, clike.StringOp) or not library_function(analysis.program, name):
        return {}
    windows = analysis.program.meta("os") == "windows"
    read = printf.takes(template.text.data, word=analysis.pointer_size, windows=windows)
    return dict(enumerate(read or (), known.format + 1))


def formatted(op: clike.CallOp, context: FunctionContext) -> None:
    """No cast on an argument that a function of the printf family reads at as many
    bits without it."""
    read = read_of(op, context)
    # A call may be given fewer arguments than its format asks for, or more.
    for index, value in enumerate(op.arguments):
        bits = read.get(index, printf.REAL)
        while isinstance(cast := value.owner, clike.CastOp) and unneeded(cast, bits):
            value = cast.operand
            cast.result.replace_all_uses_with(value)
            Rewriter.erase_op(cast)


def unneeded(cast: clike.CastOp, bits: int) -> bool:
    """Whether a function that reads `bits` bits of an argument reads the same without
    this cast between whole numbers: the cast makes at least that many bits, and C
    gives its operand as that many, widened to an `int` where it is narrower."""
    inner, outer = cast.operand.type, cast.result.type
    if not isinstance(inner, clike.IntType) or not isinstance(outer, clike.IntType):
        return False
    return max(inner.bits.data, 32) == bits <= outer.bits.data


@register_pass
class Operators:
    """Writes C's operators where they say more: `x op= y`, `x++` or `x--` for an
    assignment that reads the place it writes, `&&` or `||` for a choice between a truth
    and 0 or 1 or for one with 0 that is compared with 0, a truth for one compared with
    0, `!` taken into the comparisons it turns over, a number compared with
    something else on the right, and no cast where C makes it anyway, where the function
    of the printf family it is given to reads the same without it, on an index that
    keeps its number, or between a cast and what it is given where converting straight
    gives the same, and `p[i]` for `*(p + i)`."""

    name = "c_operators"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        returns = next(op for op in module.ops if isinstance(op, clike.FuncOp)).returns
        for op in list(module.walk()):
            if op.parent_block() is None:
                continue  # taken away by the rewrite of an expression it was in
            if isinstance(op, clike.AssignOp):
                compound(op)
                stepped(op)
            elif isinstance(op, clike.SelectOp):
                logical(op, returns)
            elif isinstance(op, clike.UnaryOp):
                pushed(op)
            elif isinstance(op, clike.BinaryOp):
                mirrored(op)
                stepped_first(op)
                tested(op)
            elif isinstance(op, clike.CastOp) and through(op):
                implied(op, returns)
            elif isinstance(op, clike.SubscriptOp):
                indexed(op)
            elif isinstance(op, clike.DerefOp):
                dereferenced(op)
            elif isinstance(op, clike.CallOp):
                formatted(op, context)


# Loops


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


def negated(value: SSAValue, truth: bool = True) -> SSAValue:
    """The opposite truth of `value`, made by changing its expression where it can. Where
    what is read is a number and not only a truth (`truth` false), `!x` turns over to
    `x` only where `x` is 0 or 1."""
    op = value.owner
    assert isinstance(op, Operation)
    if (
        isinstance(op, clike.UnaryOp)
        and op.op.data == "!"
        and (truth or op.operand.type == clike.BOOL)
    ):
        return op.operand
    if isinstance(op, clike.BinaryOp) and op.floating is None and op.op.data in OPPOSITE:
        op.properties["op"] = StringAttr(OPPOSITE[op.op.data])
        return value
    if isinstance(op, clike.BinaryOp) and op.op.data in ("&&", "||"):
        # De Morgan: the negation goes to both sides and the operator turns over.
        old = list(op.operands)
        op.set_operands([negated(side) for side in old])
        for side in old:
            drop(side)
        op.properties["op"] = StringAttr("||" if op.op.data == "&&" else "&&")
        return value
    made = clike.UnaryOp(
        operands=[value], properties={"op": StringAttr("!")}, result_types=[clike.BOOL]
    )
    block = op.parent_block()
    assert block is not None
    block.insert_op_after(made, op)
    return made.result


def turned_test(guard: clike.IfOp) -> Region:
    """The test of `guard`, the other way round, in a region of its own."""
    cond = Region()
    guard.cond.move_blocks(cond)
    old = clike.expression_of(cond)
    yielded = cond.block.last_op
    assert old is not None and yielded is not None
    yielded.set_operands([negated(old)])
    drop(old)
    return cond


def variable(place: SSAValue) -> bool:
    """Whether a place is a variable whose address is never taken, so that only the
    function's own statements read and write it."""
    return (
        isinstance(place.owner, clike.LocalOp | clike.ParamOp)
        and not isinstance(clike.held(place), clike.ArrayType)
        and not any(isinstance(use.operation, clike.AddrOp) for use in place.uses)
    )
