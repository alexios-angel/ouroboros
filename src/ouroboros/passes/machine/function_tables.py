"""Tables of the program's functions: their entries written by name, a call through one given
only as many values as the functions take, and the table typed as pointers to what they are.
"""

from __future__ import annotations

from typing import TypeGuard, cast

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Attribute, Block, Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike
from ouroboros.dialects.clike import CODE
from ouroboros.passes.c.casts import implied
from ouroboros.passes.clike.effects import effects, unread
from ouroboros.passes.clike.expressions import drop, number, placed, size_of, tree
from ouroboros.passes.clike.signatures import takes, typed
from ouroboros.passes.clike.statements import written_in
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.machine.arrays import array_of


def set_once(place: SSAValue) -> SSAValue | None:
    """What a local variable is set to by the one statement that sets it, where all else
    reads it: a read before it reads what was never given a value."""
    sets = [use.operation for use in place.uses if not isinstance(use.operation, clike.ReadOp)]
    assign = sets[0] if len(sets) == 1 else None
    if not isinstance(assign, clike.AssignOp) or assign.op.data:
        return None
    return assign.value


def only_read(array: SSAValue) -> bool:
    """Whether a local array's address goes only to subscripts whose elements are read."""
    decayed = [use.operation for use in array.uses]
    if not all(isinstance(op, clike.ReadOp) for op in decayed):
        return False
    uses = [use for op in decayed for use in op.results[0].uses]
    if not all(isinstance(use.operation, clike.SubscriptOp) for use in uses):
        return False
    elements = [use.operation.results[0] for use in uses]
    return all(isinstance(use.operation, clike.ReadOp) for value in elements for use in value.uses)


def table_of(value: SSAValue) -> clike.ListOp | None:
    """The list a local array that is only read is declared with, where `value` is one
    of its elements, read through casts and a local variable set once."""
    while isinstance(value.owner, clike.CastOp):
        value = value.owner.operand
    owner = value.owner
    if isinstance(owner, clike.ReadOp) and isinstance(owner.place.owner, clike.LocalOp):
        given = set_once(owner.place)
        owner = None if given is None else given.owner
    if not isinstance(owner, clike.ReadOp) or not isinstance(owner.place.owner, clike.SubscriptOp):
        return None
    array = array_of(owner.place.owner.base)
    return None if array is None or not only_read(array) else list_declared(array.owner)


def list_declared(local: Operation | Block) -> clike.ListOp | None:
    """The list a local array is declared with."""
    start = local.init if isinstance(local, clike.LocalOp) and local.init.blocks else None
    last = None if start is None else start.block.last_op
    listed = last.operands[0].owner if isinstance(last, clike.YieldOp) else None
    return listed if isinstance(listed, clike.ListOp) else None


def function_of(value: SSAValue, program: ProgramDB) -> str | None:
    """The name of the function of the program a value is: by its name, or by a number
    where the function starts."""
    owner, known = value.owner, number(value)
    if isinstance(owner, clike.NameOp):
        found = program.function_named(owner.text.data)
    else:
        found = None if known is None else program.function_at(known)
    return None if found is None else found.name


def entries_named(listed: clike.ListOp, program: ProgramDB, address: int) -> None:
    """A list of whole numbers as wide as an address, two or more of which are functions of
    the program and the rest zeros, with each number where a function starts written as
    its name, as a store of several at once loses them."""
    values = list(listed.elements)
    names = [function_of(value, program) for value in values]
    kept = [name for name, value in zip(names, values, strict=True) if number(value) != 0]
    width = size_of(cast(clike.ArrayType, listed.result.type).element)
    if width != address or len(kept) < 2 or None in kept:
        return
    for index, (value, name) in enumerate(zip(values, names, strict=True)):
        entry = number(value)
        if name is not None and entry is not None:
            properties = {"text": StringAttr(name), "address": IntAttr(entry)}
            made = clike.NameOp(properties=properties, result_types=[CODE])
            placed(made, listed)
            listed.operands[index] = made.result
            drop(value)


def lists_named(function: clike.FuncOp, context: FunctionContext | None) -> None:
    """Each list a local array of `function` is declared with, with the functions it holds
    named by `entries_named`."""
    program = None if context is None else context.analysis.program
    if context is None or program is None:
        return
    for op in function.body.block.ops:
        listed = list_declared(op)
        if listed is not None:
            entries_named(listed, program, context.analysis.pointer_size)


def taken_by_all(program: ProgramDB, listed: clike.ListOp) -> int | None:
    """How many values each function a table lists takes, where it lists only functions
    of the program and they all take as many."""
    named = [value.owner for value in listed.elements]
    counts = {takes(program, op.text.data) for op in named if isinstance(op, clike.NameOp)}
    if len(counts) != 1 or not all(isinstance(op, clike.NameOp) for op in named):
        return None
    return counts.pop()


def table_call_cut(call: clike.CallOp, program: ProgramDB) -> Block | None:
    """A call through a table of the program's functions given only as many values as
    they take, which is all they read, with a variable only what was cut read taken away
    by `unread`; the block of statements it is written in, where it was cut."""
    listed = None if call.callee is not None else table_of(call.arguments[0])
    count = None if listed is None else taken_by_all(program, listed)
    if count is None or len(call.arguments) <= 1 + count:
        return None
    extra = call.arguments[1 + count :]
    if any(effects(tree(value)) for value in extra):
        return None
    read = [op.place for value in extra for op in tree(value) if isinstance(op, clike.ReadOp)]
    call.set_operands(call.operands[: 1 + count])
    for value in dict.fromkeys(extra):
        drop(value)
    for place in dict.fromkeys(read):
        unread(place)
    return written_in(call)


def kind_listed(program: ProgramDB, listed: clike.ListOp) -> clike.FunctionType | None:
    """The type each function a table lists has by its stored signature, where it lists
    only functions of the program and they all have one type."""
    named = [value.owner for value in listed.elements]
    kinds = {typed(program, op.text.data) if isinstance(op, clike.NameOp) else None for op in named}
    return kinds.pop() if len(kinds) == 1 else None


def elements_of(listed: clike.ListOp) -> list[list[Operation]]:
    """The local array a table is declared with, its reads, the subscripts of what they
    give, and the reads of those, which are the elements read."""
    levels = [[cast(Operation, listed.parent_op())]]
    for _ in range(3):
        levels.append([use.operation for op in levels[-1] for use in op.results[0].uses])
    return levels


def called_with(
    read: Operation, targets: dict[SSAValue, clike.CallOp], count: int
) -> clike.CallOp | None:
    """The call an element of a table is read for, cast to the code it calls, of the
    calls `targets` gives by what each calls through, where nothing else is done with
    the element and the call is given `count` whole numbers, which C converts to what a
    function of the table takes."""
    use = read.results[0].get_unique_use()
    code = None if use is None else use.operation
    call = targets.get(code.result) if isinstance(code, clike.CastOp) else None
    if call is None or len(call.arguments) != 1 + count:
        return None
    return (
        call if all(isinstance(value.type, clike.IntType) for value in call.arguments[1:]) else None
    )


def widens(widened: Operation | Block, param: Attribute) -> TypeGuard[clike.CastOp]:
    """Whether `widened` casts a whole number to one of at least the bits of `param`, so
    that C converting the number or what the cast makes of it to `param` gives the same."""
    if not isinstance(widened, clike.CastOp) or not isinstance(param, clike.IntType):
        return False
    kind = widened.result.type
    whole = isinstance(clike.bare(widened.operand.type), clike.IntType) and isinstance(
        kind, clike.IntType
    )
    return whole and kind.bits.data >= param.bits.data


def returned_as(call: clike.CallOp, kind: Attribute, returns: Attribute) -> None:
    """A call made to give back a value of `kind`, converted to the type it gave before
    by a cast written only where C would not make it."""
    before = call.result.type
    if before == kind:
        return
    uses = [(use.operation, use.index) for use in call.result.uses]
    given = Rewriter.replace_value_with_new_type(call.result, kind)
    back = clike.CastOp(operands=[given], result_types=[before])
    cast(Block, call.parent_block()).insert_op_after(back, call)
    for op, index in uses:
        op.operands[index] = back.result
    implied(back, returns)


def fitted(call: clike.CallOp, kind: clike.FunctionType, returns: Attribute) -> None:
    """A call through a pointer to a function of `kind`: called as it is, not as code;
    handed each value as C converts it, without a cast that keeps every bit the function
    takes; and giving back what the function gives."""
    code = cast(clike.CastOp, call.arguments[0].owner)
    code.result.replace_all_uses_with(code.operand)
    Rewriter.erase_op(code)
    for index, param in enumerate(kind.params, start=1):
        widened = call.operands[index].owner
        if widens(widened, param):
            call.operands[index] = widened.operand
            drop(widened.result)
    returned_as(call, kind.returns, returns)


def retyped(listed: clike.ListOp, kind: clike.FunctionType) -> None:
    """A table of functions, its declaration, and each read of it and of its elements,
    typed as an array of pointers to functions of `kind`."""
    pointer = clike.PointerType(kind)
    whole = clike.ArrayType(pointer, cast(clike.ArrayType, listed.result.type).count)
    names = [cast(Operation, value.owner) for value in listed.elements]
    kinds = [
        clike.LValueType(whole),
        clike.PointerType(pointer),
        clike.LValueType(pointer),
        pointer,
    ]
    levels = [names, [listed], *elements_of(listed)]
    for ops, made in zip(levels, [pointer, whole, *kinds], strict=True):
        for op in ops:
            Rewriter.replace_value_with_new_type(op.results[0], made)


def table_typed(
    listed: clike.ListOp,
    program: ProgramDB,
    targets: dict[SSAValue, clike.CallOp],
    returns: Attribute,
) -> None:
    """A table of the program's functions that is only called through, typed as an array
    of pointers to the type they all have, so that a call through it reads `t[i](a, b)`;
    each call must be given as many values as they take."""
    kind = kind_listed(program, listed)
    if kind is None:
        return
    calls = [called_with(read, targets, len(kind.params)) for read in elements_of(listed)[-1]]
    if any(call is None for call in calls):
        return
    retyped(listed, kind)
    for call in calls:
        fitted(cast(clike.CallOp, call), kind, returns)


def tables_typed(function: clike.FuncOp, program: ProgramDB) -> None:
    """Each table of the program's functions that a call of `function` goes through,
    typed by `table_typed`."""
    calls = [op for op in function.walk() if isinstance(op, clike.CallOp) and op.callee is None]
    targets = {op.arguments[0]: op for op in calls}
    for listed in dict.fromkeys(table_of(op.arguments[0]) for op in calls):
        if listed is not None:
            table_typed(listed, program, targets, function.returns)
