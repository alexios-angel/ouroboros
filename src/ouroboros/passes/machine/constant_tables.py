"""Tables of numbers in data of the program that nothing writes, declared as constant arrays with
what the program holds there, where a function reads them only at indices it bounds.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from itertools import chain
from typing import cast

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import steady
from ouroboros.passes.clike.expressions import drop, expression, number, placed, same, tree
from ouroboros.passes.clike.statements import away
from ouroboros.passes.machine.arrays import made_of

# How a test bounds the index of a subscript worked out after it: by its comparison, and
# whether it held, what is added to the number compared with to give how many elements from
# the first the index is below.
GUARDS = {("<", True): 0, ("<=", True): 1, (">", False): 1, (">=", False): 0}
# The most elements a table is declared with.
LONGEST_TABLE = 1024


def address_of(value: SSAValue) -> int | None:
    """The address in the program an expression is, whatever is in memory: a number, or how
    far past the start of a global."""
    op = value.owner
    if isinstance(op, clike.CastOp):
        return address_of(op.operand)
    if isinstance(op, clike.ReadOp | clike.AddrOp) and isinstance(
        op.operands[0].owner, clike.NameOp
    ):
        known = op.operands[0].owner.address
        starts = isinstance(op, clike.AddrOp) or isinstance(clike.held(op.place), clike.ArrayType)
        return known.data if known is not None and starts else None
    if (
        isinstance(op, clike.BinaryOp)
        and op.op.data == "+"
        and isinstance(value.type, clike.IntType)
    ):
        start, far = address_of(op.lhs), number(op.rhs)
        return None if start is None or far is None else start + far
    return number(value)


def table_address(subscript: clike.SubscriptOp, program: ProgramDB) -> int | None:
    """Where a subscript of an address cast to a pointer to whole numbers reads, where that
    is in a segment of the program nothing writes."""
    base = subscript.base.owner
    if not isinstance(base, clike.CastOp) or not isinstance(base.result.type, clike.PointerType):
        return None
    address = address_of(base.operand)
    segment = None if address is None else program.segment_at(address)
    if segment is None or segment.writable:
        return None
    return address if isinstance(base.result.type.pointee, clike.IntType) else None


def arms_around(op: Operation) -> list[tuple[clike.SelectOp, bool]]:
    """The choices an operation of an expression is in, the nearest first, each with
    whether it is in the arm taken where the test holds. One in a test is taken to be in
    the other arm, which bounds nothing: a test that bounds an index compares the index,
    which no subscript of it is in."""
    found = []
    uses = list(op.results[0].uses)
    while len(uses) == 1 and uses[0].operation.results:
        user = uses[0].operation
        if isinstance(user, clike.SelectOp):
            found.append((user, uses[0].index == 1))
        uses = list(user.results[0].uses)
    return found


def not_left_by(statement: Operation) -> Iterator[Operation | Block | None]:
    """The test of each `if` before a statement of its block that goes elsewhere where it
    holds, as `if (i > 7) return -1;` does, back to a label, which a jump past them may go
    to."""
    before = statement.prev_op
    while before is not None and not isinstance(before, clike.LabelOp):
        if isinstance(before, clike.IfOp) and away(before.then.block.last_op, set()):
            yield expression(before.cond)
        before = before.prev_op


def branches_past(op: Operation) -> Iterator[tuple[Operation | Block | None, bool]]:
    """The test of each `if` that has come out one way by the time `op` is worked out, and
    whether it held."""
    holder: Operation | None = op
    while holder is not None:
        yield from ((test, False) for test in not_left_by(holder))
        arm, holder = holder.parent_region(), holder.parent_op()
        if isinstance(holder, clike.IfOp):
            yield expression(holder.cond), arm is holder.then


def tests_past(subscript: clike.SubscriptOp) -> Iterable[tuple[Operation | Block | None, bool]]:
    """Each test that has come out one way where a subscript is read, and whether it held:
    of the choices it is in, and, where nothing in the function sets what its index
    reads, of the `if`s."""
    choices = ((select.cond.owner, then) for select, then in arms_around(subscript))
    read = [op.result for op in tree(subscript.index) if isinstance(op, clike.ReadOp)]
    return chain(choices, branches_past(subscript) if all(map(steady, read)) else ())


def bound(subscript: clike.SubscriptOp) -> int | None:
    """How many elements from the first a subscript's index is sure to be below: where a
    test before it leaves only an unsigned index below a number, as in `i > 7 ? d : t[i]`,
    or where the index is a mask by a number, `t[x & 0xff]`."""
    index = subscript.index
    kind = index.type
    unsigned = isinstance(kind, clike.IntType) and not kind.signed.data
    for test, then in tests_past(subscript):
        if not unsigned or not isinstance(test, clike.BinaryOp) or not same(test.lhs, index):
            continue
        added = GUARDS.get((test.op.data, then))
        limit = number(test.rhs)
        if added is not None and limit is not None and limit + added > 0:
            return limit + added
    op = index.owner
    mask = number(op.rhs) if isinstance(op, clike.BinaryOp) and op.op.data == "&" else None
    return None if mask is None or mask < 0 else mask + 1


def table_name(program: ProgramDB, address: int) -> str:
    """What a table is called: the program's name for where it is, made a C name, or
    `DAT_` and its address. A name that starts with `$` is a marker the assembler left."""
    name = program.name_at(address) or "$"
    made = "".join(char if char.isalnum() else "_" for char in name)
    return made if made.isidentifier() and name[0] != "$" else f"DAT_{address:08x}"


def constant_array(name: str, element: clike.IntType, values: list[int]) -> clike.LocalOp:
    """A constant array of the numbers `values`, declared with them; zeros at the end are
    left off its list, as the elements after a list start as zeros."""
    held = clike.ArrayType(element, IntAttr(len(values)))
    while len(values) > 1 and values[-1] == 0:
        values = values[:-1]
    elements = [made_of(value, element) for value in values]
    listed = clike.ListOp(operands=[elements], result_types=[held])
    start = [cast(Operation, value.owner) for value in elements]
    return clike.LocalOp(
        properties={"sym_name": StringAttr(name), "constant": IntAttr(1)},
        regions=[Region(Block([*start, listed, clike.YieldOp(operands=[listed.result])]))],
        result_types=[clike.LValueType(held)],
    )


def read_only_table(
    program: ProgramDB, address: int, subscripts: list[clike.SubscriptOp], bigendian: bool
) -> clike.LocalOp | None:
    """The constant array the table at `address` is, where `subscripts` read it as one
    type of whole number and only at indices they bound, and the program holds all of it."""
    kinds = {cast(clike.PointerType, op.base.type).pointee for op in subscripts}
    bounds = [bound(op) for op in subscripts]
    uses = [use.operation for op in subscripts for use in op.result.uses]
    if len(kinds) != 1 or None in bounds or not all(isinstance(op, clike.ReadOp) for op in uses):
        return None
    element = cast(clike.IntType, kinds.pop())
    count = max(cast(list[int], bounds))
    size = element.bits.data // 8
    data = program.read(address, count * size) if count <= LONGEST_TABLE else b""
    if len(data) != count * size:
        return None
    order = "big" if bigendian else "little"
    values = [int.from_bytes(data[at : at + size], order) for at in range(0, len(data), size)]
    return constant_array(table_name(program, address), element, values)


def declared_table(
    function: clike.FuncOp, local: clike.LocalOp, subscripts: list[clike.SubscriptOp]
) -> None:
    """`local` declared first in the function, and each of `subscripts` a subscript of it
    in place of the number its base was."""
    body = function.body.block
    body.insert_op_before(local, cast(Operation, body.first_op))
    for op in subscripts:
        read = clike.ReadOp(operands=[local.result], result_types=[op.base.type])
        placed(read, op)
        old = op.base
        op.operands[0] = read.result
        drop(old)


def tables(function: clike.FuncOp, program: ProgramDB | None, bigendian: bool) -> None:
    """Each table of whole numbers in data of the program nothing writes, that the function
    reads only at indices it bounds, declared as a constant array of what the program
    holds there and read as one: `static const uint32_t DAT_00102040[8] = {10, 21, 32};`."""
    if program is None:
        return
    found: dict[int, list[clike.SubscriptOp]] = {}
    for op in function.walk():
        if (
            isinstance(op, clike.SubscriptOp)
            and (address := table_address(op, program)) is not None
        ):
            found.setdefault(address, []).append(op)
    for address, subscripts in found.items():
        local = read_only_table(program, address, subscripts, bigendian)
        if local is not None:
            declared_table(function, local, subscripts)
