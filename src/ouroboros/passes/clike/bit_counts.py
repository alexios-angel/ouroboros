"""Counts of the bits of a number: of its ones, by p-code's own operator, by a sum over its bytes
or by a loop that takes the lowest one off until none is left, and of the zeros above its
highest one or below its lowest, which a loop that walks to that bit gives.
"""

from __future__ import annotations

from typing import NamedTuple

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike, cs
from ouroboros.passes.clike.build import binary, load, put
from ouroboros.passes.clike.expressions import (
    drop,
    expression,
    number,
    placed,
    reads,
    replaced,
    same,
    variable,
)
from ouroboros.passes.clike.liveness import read_later
from ouroboros.passes.clike.statements import assignment, away

# The counts of p-code that C has no operator for, and the abstraction each is.
COUNTS = {"POPCOUNT": "popcount", "LZCOUNT": "clz"}


def unsigned(value: SSAValue, before: Operation) -> SSAValue:
    """`value`, cast right before `before` to the unsigned number of its width where it is
    signed: the counts C23 and C++20 name take only unsigned numbers."""
    kind = value.type
    assert isinstance(kind, clike.IntType)
    if not kind.signed.data:
        return value
    made = clike.CastOp(operands=[value], result_types=[clike.IntType.of(kind.bits.data)])
    placed(made, before)
    return made.result


def count(op: clike.IntrinsicOp) -> None:
    """p-code's `POPCOUNT(x)` and `LZCOUNT(x)` as `popcount64(x)` and `clz64(x)`: the ones
    of `x`, and the zeros above its highest one, which are all of them where `x` is 0."""
    name = COUNTS.get(op.callee.data)
    if name is None or not isinstance(op.arguments[0].type, clike.IntType):
        return
    made = cs.applied(name, [unsigned(op.arguments[0], op)], op.result.type)
    placed(made, op)
    replaced(op, made.result, [])


def byte_of(value: SSAValue) -> tuple[SSAValue, int] | None:
    """`(uint8_t)(x >> 8 * k)` as `x` and `k`, and `(uint8_t)x` as `x` and 0."""
    cut = value.owner
    if not isinstance(cut, clike.CastOp) or cut.result.type != clike.IntType.of(8):
        return None
    shift = cut.operand.owner
    if not isinstance(shift, clike.BinaryOp) or shift.op.data != ">>":
        return cut.operand, 0
    by = number(shift.rhs)
    return (shift.lhs, by // 8) if by is not None and by % 8 == 0 else None


def summed(value: SSAValue) -> list[SSAValue]:
    """The terms of a sum: `a + b + c` is `a`, `b` and `c`."""
    op = value.owner
    if not isinstance(op, clike.BinaryOp) or op.op.data != "+":
        return [value]
    return [*summed(op.lhs), *summed(op.rhs)]


def counted_byte(term: SSAValue) -> tuple[SSAValue, int] | None:
    """`popcount8((uint8_t)(x >> 8 * k))` as `x` and `k`."""
    op = term.owner
    if not isinstance(op, cs.ApplyOp) or op.abstraction.data != "popcount":
        return None
    return byte_of(op.arguments[0])


def bytes_counted(op: clike.BinaryOp) -> None:
    """A sum of the ones of each byte of a number, which is how AArch64 counts the ones of
    a number (`cnt`, then `addv`), as the count of its ones: `popcount64(x)`. The sum is
    64 at most, so a type of 8 bits holds it as well as a wider one."""
    terms = summed(op.result)
    found = [pair for term in terms if (pair := counted_byte(term)) is not None]
    if len(found) != len(terms):
        return
    x = found[0][0]
    kind = x.type
    if not isinstance(kind, clike.IntType) or not all(same(y, x) for y, _ in found):
        return
    if sorted(k for _, k in found) != list(range(kind.bits.data // 8)):
        return
    made = cs.applied("popcount", [unsigned(x, op)], op.result.type)
    placed(made, op)
    replaced(op, made.result, list(op.operands))


def cleared(statement: Operation) -> SSAValue | None:
    """For `x &= x - 1;`, which takes the lowest one off `x`, the variable `x`."""
    assign = expression(statement.value) if isinstance(statement, clike.ExprOp) else None
    if (
        not isinstance(assign, clike.AssignOp)
        or assign.op.data != "&"
        or not variable(assign.place)
    ):
        return None
    minus = assign.value.owner
    if not isinstance(minus, clike.BinaryOp) or minus.op.data != "-" or number(minus.rhs) != 1:
        return None
    return assign.place if reads(minus.lhs, assign.place) else None


def stepped_up(statement: Operation) -> SSAValue | None:
    """For `n++;`, `++n;` or `n += 1;`, the variable `n`."""
    found = expression(statement.value) if isinstance(statement, clike.ExprOp) else None
    if not isinstance(found, clike.Store) or found.op.data != "+":
        return None
    if isinstance(found, clike.AssignOp) and number(found.value) != 1:
        return None
    return found.place if variable(found.place) else None


def ones_of(loop: clike.WhileOp) -> tuple[SSAValue, SSAValue] | None:
    """For `while (x != 0) { x &= x - 1; n++; }`, its two statements either way round,
    `x` and `n`: a whole number read nowhere after the loop, and a count of a type of a
    byte or wider, which holds the 64 ones a number has at most."""
    statements = list(loop.body.block.ops)
    if len(statements) != 2:
        return None
    pairs = [(cleared(a), stepped_up(b)) for a, b in (statements, statements[::-1])]
    x, n = next(((x, n) for x, n in pairs if x is not None and n is not None), (None, None))
    test = expression(loop.cond)
    if x is None or n is None or x is n or not isinstance(test, clike.BinaryOp):
        return None
    if test.op.data != "!=" or number(test.rhs) != 0 or not reads(test.lhs, x):
        return None
    kinds = (clike.held(x), clike.held(n))
    if not all(isinstance(kind, clike.IntType) and kind.bits.data >= 8 for kind in kinds):
        return None
    after = (use.operation for use in x.uses if isinstance(use.operation, clike.ReadOp))
    return (x, n) if all(loop.is_ancestor(read) for read in after) else None


def ones_counted(loop: clike.WhileOp) -> None:
    """`while (x != 0) { x &= x - 1; n++; }` as `n += popcount64(x);`, and right after
    `n = 0;` as `n = popcount64(x);`."""
    found = ones_of(loop)
    if found is None:
        return
    x, n = found
    start = assignment(loop.prev_op)
    if start is None or start.place is not n or number(start.value) != 0:
        start = added_to(n, loop)
    read = clike.ReadOp(operands=[x], result_types=[clike.held(x)])
    placed(read, start)
    made = cs.applied("popcount", [unsigned(read.result, start)], clike.held(n))
    placed(made, start)
    old = start.value
    start.set_operands([n, made.result])
    drop(old)
    Rewriter.erase_op(loop)


def added_to(n: SSAValue, before: Operation) -> clike.AssignOp:
    """`n += 0;`, put right before `before`, for a count to be added to `n`."""
    zero = clike.ConstOp(properties={"value": IntAttr(0)}, result_types=[clike.held(n)])
    properties = {"op": StringAttr("+")}
    added = clike.AssignOp(
        operands=[n, zero.result], properties=properties, result_types=[clike.held(n)]
    )
    work = Block([zero, added, clike.YieldOp(operands=[added.result])])
    placed(clike.ExprOp(regions=[Region(work)]), before)
    return added


# How x86's `bsr` and `bsf` are lifted, by the way their index `i` steps: down from the top
# bit while `x >> i` is 0, to the highest one of `x`, whose number is its width less one
# less its leading zeros; or up from bit 0 while `x >> i & 1` is 0, to the lowest, whose
# number is its trailing zeros. Stepping down, the test may mask the bit or not, as both
# find the highest one; stepping up it must, as `x >> i` is not 0 from the start.
SCANS = {"-": "clz", "+": "ctz"}


def read_variable(value: SSAValue) -> SSAValue | None:
    """The variable `value` reads, if it is a read of one."""
    read = value.owner
    return read.place if isinstance(read, clike.ReadOp) and variable(read.place) else None


def bit_of(value: SSAValue) -> tuple[SSAValue, bool]:
    """`v & 1` as `v` and True, and anything else as itself and False."""
    mask = value.owner
    if isinstance(mask, clike.BinaryOp) and mask.op.data == "&" and number(mask.rhs) == 1:
        return mask.lhs, True
    return value, False


def bit_compared(
    test: Operation | Block | None, symbol: str
) -> tuple[SSAValue, SSAValue, bool] | None:
    """For `x >> i != 0`, where `symbol` is `!=`, the variables `x` and `i`, `x` a whole
    number, and False; for `(x >> i & 1) != 0` the same and True."""
    if not isinstance(test, clike.BinaryOp) or test.op.data != symbol or number(test.rhs) != 0:
        return None
    shifted, masked = bit_of(test.lhs)
    shift = shifted.owner
    if not isinstance(shift, clike.BinaryOp) or shift.op.data != ">>":
        return None
    x, i = read_variable(shift.lhs), read_variable(shift.rhs)
    if x is None or i is None or x is i:
        return None
    return (x, i, masked) if isinstance(clike.held(x), clike.IntType) else None


def bit_tested(statement: Operation) -> tuple[SSAValue, SSAValue, SSAValue, bool] | None:
    """For `t = x >> i != 0;`, the variable `t` and what `bit_compared` gives."""
    assign = assignment(statement)
    if assign is None or not variable(assign.place):
        return None
    found = bit_compared(assign.value.owner, "!=")
    return None if found is None else (assign.place, *found)


def negates(op: Operation | None, t: SSAValue) -> bool:
    """Whether `op` is `!t`."""
    return isinstance(op, clike.UnaryOp) and op.op.data == "!" and reads(op.operand, t)


def stepped_by_one(statement: Operation, t: SSAValue, i: SSAValue) -> tuple[SSAValue, str] | None:
    """For `if (!t) n = i - 1;`, with no `else`, the variable `n` and "-"; for `n = i + 1`
    in its place, `n` and "+"."""
    if not isinstance(statement, clike.IfOp) or statement.otherwise.block.first_op is not None:
        return None
    body = list(statement.then.block.ops)
    step = assignment(body[0]) if len(body) == 1 else None
    by = None if step is None else step.value.owner
    if step is None or not isinstance(by, clike.BinaryOp) or by.op.data not in SCANS:
        return None
    if not negates(expression(statement.cond), t) or number(by.rhs) != 1:
        return None
    return (step.place, by.op.data) if reads(by.lhs, i) and variable(step.place) else None


def index_read(keep: clike.AssignOp, i: SSAValue) -> clike.ReadOp | None:
    """For `r = i;`, where C may cast `i` to the type of `r`, the read of `i`."""
    value = keep.value
    if isinstance(value.owner, clike.CastOp):
        value = value.owner.operand
    read = value.owner
    return read if isinstance(read, clike.ReadOp) and same(read.place, i) else None


def moved_on(statement: Operation, i: SSAValue, n: SSAValue) -> bool:
    """Whether a statement is `i = n;`."""
    step = assignment(statement)
    return step is not None and same(step.place, i) and reads(step.value, n)


class Scan(NamedTuple):
    """A loop that finds a bit of `x`: the variables it sets that nothing reads after it,
    its index `i` first, the way the index steps, and the statement `r = i;`."""

    x: SSAValue
    temporaries: tuple[SSAValue, SSAValue, SSAValue]
    way: str
    keep: Operation


def scan_of(loop: clike.DoOp) -> Scan | None:
    """For `do { t = x >> i != 0; if (!t) n = i - 1; r = i; i = n; } while (!t);`, or the
    same with `(x >> i & 1) != 0` and `n = i + 1`, what the loop is made of: five
    variables `t`, `x`, `i`, `n` and `r`."""
    statements = list(loop.body.block.ops)
    found = bit_tested(statements[0]) if len(statements) == 4 else None
    if found is None or not negates(expression(loop.cond), found[0]):
        return None
    t, x, i, masked = found
    stepped = stepped_by_one(statements[1], t, i)
    keep = assignment(statements[2])
    if stepped is None or keep is None or (stepped[1] == "+" and not masked):
        return None
    n, way = stepped
    if len({t, x, i, n, keep.place}) != 5 or not variable(keep.place):
        return None
    if index_read(keep, i) is None or not moved_on(statements[3], i, n):
        return None
    return Scan(x, (i, t, n), way, statements[2])


def nonzero_at(statement: Operation, x: SSAValue) -> bool:
    """Whether the variable `x` is not 0 where `statement` is run, by the `if` right before
    it: it begins the `else` of `if (x == 0)` or what `if (x != 0)` runs, or comes right
    after an `if (x == 0) return;`, which has no `else`."""
    before = statement.prev_op
    guard = statement.parent_op() if before is None else before
    if not isinstance(guard, clike.IfOp):
        return False
    leaves = away(guard.then.block.last_op, set()) and guard.otherwise.block.first_op is None
    if before is not None and not leaves:
        return False
    test = expression(guard.cond)
    if not isinstance(test, clike.BinaryOp) or number(test.rhs) != 0 or not reads(test.lhs, x):
        return False
    held = statement.parent_region() is guard.then
    return (test.op.data, held) in (("==", False), ("!=", True))


def first_bit(x: SSAValue, way: str) -> int:
    """The number of the bit of `x` a walk starts at: its highest where the walk goes down,
    and 0 where it goes up."""
    kind = clike.held(x)
    assert isinstance(kind, clike.IntType)
    return kind.bits.data - 1 if way == "-" else 0


def bit_number(x: SSAValue, way: str, kind: Attribute, before: Operation) -> SSAValue:
    """The number of the bit of `x` a walk ends at, worked out right before `before` as a
    `kind`: `63 - clz64(x)`, for 64 bits, where the walk goes down, and `ctz64(x)` where it
    goes up."""
    ops: list[Operation] = []
    value = load(x, ops)
    put(ops, before)
    count = cs.applied(SCANS[way], [unsigned(value, before)], kind)
    ops = [count]
    found = count.result
    if way == "-":
        highest = clike.ConstOp(
            properties={"value": IntAttr(first_bit(x, way))}, result_types=[kind]
        )
        ops.append(highest)
        found = binary("-", highest.result, found, ops)
    put(ops, before)
    return found


def bit_walked_to(loop: clike.ForOp) -> None:
    """`for (i = 63; x >> i == 0; i--) {}`, for an `x` of 64 bits, as `i = 63 - clz64(x);`,
    and `for (i = 0; (x >> i & 1) == 0; i++) {}` as `i = ctz64(x);`: the walks of
    `bit_found` where their one test stands before each step. Where `x` is 0 they would not
    end either."""
    begin, step = expression(loop.init), expression(loop.step)
    found = bit_compared(expression(loop.cond), "==")
    if found is None or not isinstance(begin, clike.AssignOp) or not isinstance(step, clike.StepOp):
        return
    x, i, masked = found
    way = step.op.data
    if begin.op.data or begin.place is not i or step.place is not i:
        return
    if number(begin.value) != first_bit(x, way) or not (masked or way == "-"):
        return
    if loop.body.block.first_op is None and nonzero_at(loop, x):
        start = begin.value
        begin.set_operands([i, bit_number(x, way, start.type, begin)])
        drop(start)
        Rewriter.replace_op(loop, clike.ExprOp(regions=[loop.detach_region(loop.init)]))


def bit_found(loop: clike.DoOp) -> None:
    """The loop of `scan_of` as `r = 63 - clz64(x);`, the number of the highest one of an
    `x` of 64 bits, where its index steps down, and as `r = ctz64(x);`, the number of the
    lowest, where it steps up: how x86's `bsr` and `bsf` find them. The loop must not be
    run where `x` is 0, where it would not end. It comes right after its index is set to
    where it starts, 63 or 0, and none of `t`, `i` and `n` is read after it."""
    scan = scan_of(loop)
    begin = loop.prev_op
    start = assignment(begin)
    if scan is None or begin is None or start is None:
        return
    if number(start.value) != first_bit(scan.x, scan.way):
        return
    if not same(start.place, scan.temporaries[0]) or not nonzero_at(begin, scan.x):
        return
    if not any(read_later(place, loop) for place in scan.temporaries):
        scanned(scan, begin, loop)


def scanned(scan: Scan, begin: Operation, loop: clike.DoOp) -> None:
    """`r = i;` of a loop that finds a bit, with the bit `i` ends at worked out with no
    loop, put where the loop and the statement that starts `i` were."""
    keep = assignment(scan.keep)
    read = None if keep is None else index_read(keep, scan.temporaries[0])
    assert read is not None
    read.result.replace_all_uses_with(bit_number(scan.x, scan.way, read.result.type, read))
    Rewriter.erase_op(read)
    scan.keep.detach()
    placed(scan.keep, begin)
    Rewriter.erase_op(begin)
    Rewriter.erase_op(loop)
