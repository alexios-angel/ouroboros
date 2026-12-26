"""Writes what a processor does atomically as the C11 call it is.

On x86 an instruction under a bus lock reads a place, works something out and
writes it back; the lifter brackets it with `LOCK` and `UNLOCK`. On AArch64
the same thing is a loop: read the place exclusively, try to write it, go
round again if another core got in between. Both become one call:
`atomic_fetch_add(&x, n)`, `atomic_exchange(&x, v)`,
`atomic_compare_exchange_strong(&x, &expected, new)`. A sequence that fits
none of these is left exactly as it was.
"""

from __future__ import annotations

from xdsl.dialects import cf
from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue
from xdsl.traits import Pure

from ouroboros.core.registry import register_pass
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    AT,
    BoolOp,
    CallOtherOp,
    LoadOp,
    StoreOp,
    compute,
)
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.graph.simplify_regions import erase_unreachable_blocks
from ouroboros.passes.pcode.rules import match
from ouroboros.sleigh.types import OPCODE_NUMBERS

# What is stored, worked out of what was there, and the call that does both.
FETCH = {
    "INT_ADD": "atomic_fetch_add",
    "INT_SUB": "atomic_fetch_sub",
    "INT_AND": "atomic_fetch_and",
    "INT_OR": "atomic_fetch_or",
    "INT_XOR": "atomic_fetch_xor",
}
EXCHANGE = "atomic_exchange"
# Gives whether the exchange happened.
COMPARE_EXCHANGE = "atomic_compare_exchange_strong"
# Gives what was there, for code that goes on to read it.
COMPARE_EXCHANGE_VALUE = "__sync_val_compare_and_swap"
# How far back a stored value is followed to see whether it comes from what was read.
DEPTH = 8


def _is(op: Operation | None, name: str) -> bool:
    return isinstance(op, CallOtherOp) and op.userop.data == name


def _call(name: str, arguments: list[SSAValue], kind: Attribute, like: Operation) -> high.CallOp:
    made = high.CallOp.build(
        operands=[arguments], properties={"callee": StringAttr(name)}, result_types=[[kind]]
    )
    if AT in like.attributes:
        made.attributes[AT] = like.attributes[AT]
    return made


def _comes_from(value: SSAValue, old: set[SSAValue], depth: int = DEPTH) -> bool:
    if value in old:
        return True
    owner = value.owner
    if not isinstance(owner, Operation):
        return False
    # ponytail: past the depth limit the answer is "yes", which only means
    # the sequence is left alone.
    return depth == 0 or any(_comes_from(v, old, depth - 1) for v in owner.operands)


def _hoist(value: SSAValue, before: Operation) -> bool:
    """Move what makes `value` to in front of `before`, if it sits after it. False if it cannot."""
    owner = value.owner
    block = before.parent_block()
    if not isinstance(owner, Operation) or owner.parent_block() is not block or block is None:
        return True
    if block.get_operation_index(owner) < block.get_operation_index(before):
        return True
    if not owner.has_trait(Pure) or not all(_hoist(v, before) for v in owner.operands):
        return False
    owner.detach()
    block.insert_op_before(owner, before)
    return True


def _update(address: SSAValue, loads: list[LoadOp], store: StoreOp) -> high.CallOp | None:
    """The call for "read the place, then store this", or None when it is not one."""
    old: set[SSAValue] = {load.result for load in loads}
    value = store.value
    for name, callee in FETCH.items():
        sides = match(value, name)
        if sides is None:
            continue
        first, second = sides
        if first in old and not _comes_from(second, old):
            return _call(callee, [address, second], value.type, store)
        if name != "INT_SUB" and second in old and not _comes_from(first, old):
            return _call(callee, [address, first], value.type, store)
    if not _comes_from(value, old):
        return _call(EXCHANGE, [address, value], value.type, store)
    return None


def _put(made: high.CallOp, loads: list[LoadOp], fallback: Operation) -> bool:
    """Put the call where the place was first read and give its result to the readers."""
    first = loads[0] if loads else fallback
    if not all(_hoist(v, first) for v in made.operands):
        return False
    block = first.parent_block()
    assert block is not None
    block.insert_op_before(made, first)
    for load in loads:
        load.result.replace_all_uses_with(made.results[0])
        load.detach()
        load.erase()
    return True


def _drop(*ops: Operation) -> None:
    for op in ops:
        op.detach()
        op.erase()


def _unused(op: Operation) -> None:
    """Drop `op` and what was worked out of its result for a branch that is gone."""
    for result in op.results:
        for use in tuple(result.uses):
            if use.operation.has_trait(Pure) or isinstance(use.operation, BoolOp):
                _unused(use.operation)
    if not any(result.uses for result in op.results):
        _drop(op)


def _reads(ops: list[Operation], address: SSAValue) -> list[LoadOp]:
    return [op for op in ops if isinstance(op, LoadOp) and op.address is address]


def _compare(flag: SSAValue, loads: list[LoadOp]) -> tuple[Operation, SSAValue, bool] | None:
    """The comparison a branch tests: the operation, what the place is compared with, and
    whether the flag is set when they are equal."""
    owner = flag.owner
    if not isinstance(owner, BoolOp):
        return None
    old = {load.result for load in loads}
    for name, equal in (("INT_EQUAL", True), ("INT_NOTEQUAL", False)):
        sides = match(owner.input, name)
        if sides is None:
            continue
        assert isinstance(owner.input.owner, Operation)
        if sides[0] in old and sides[1] not in old:
            return owner.input.owner, sides[1], equal
        if sides[1] in old and sides[0] not in old:
            return owner.input.owner, sides[0], equal
    return None


def _compare_exchange(
    address: SSAValue,
    loads: list[LoadOp],
    test: Operation,
    expected: SSAValue,
    equal: bool,
    new: SSAValue,
) -> bool:
    """Replace the reads and the test by one call. `test` keeps its meaning."""
    old = {load.result for load in loads}
    only_tested = all(use.operation is test for value in old for use in value.uses)
    result = test.results[0]
    if only_tested:
        made = _call(COMPARE_EXCHANGE, [address, expected, new], result.type, test)
        if not all(_hoist(v, test) for v in made.operands):
            return False
        block = test.parent_block()
        assert block is not None
        block.insert_op_before(made, test)
        happened = made.results[0]
        if not equal:
            flipped = compute(OPCODE_NUMBERS["BOOL_NEGATE"], [happened], 1)
            block.insert_op_before(flipped, test)
            happened = flipped.result
        result.replace_all_uses_with(happened)
        _drop(test, *loads)
        return True
    made = _call(COMPARE_EXCHANGE_VALUE, [address, expected, new], loads[0].result.type, test)
    return _put(made, loads, test)


def locked(block: Block) -> bool:
    """Rewrite one x86 instruction under a bus lock that starts in `block`."""
    ops = list(block.ops)
    start = next((op for op in ops if _is(op, "LOCK")), None)
    if start is None:
        return False
    inside = ops[ops.index(start) + 1 :]
    end = next((op for op in inside if _is(op, "UNLOCK")), None)
    if end is not None:
        inside = inside[: inside.index(end)]
        stores = [op for op in inside if isinstance(op, StoreOp)]
        if len(stores) != 1 or any(isinstance(op, CallOtherOp | high.CallOp) for op in inside):
            return False
        (store,) = stores
        loads = _reads(inside, store.address)
        made = _update(store.address, loads, store)
        if made is None or not _put(made, loads, store):
            return False
        _drop(store, start, end)
        return True
    # Compare and exchange: the store happens on one of two ways to the unlock.
    last = block.last_op
    if not isinstance(last, cf.ConditionalBranchOp):
        return False
    for stored, other in ((last.then_block, last.else_block), (last.else_block, last.then_block)):
        body = list(stored.ops)
        if len(body) != 2 or not isinstance(body[0], StoreOp):
            continue
        store = body[0]
        join = body[1].successors[0] if isinstance(body[1], cf.BranchOp) else None
        skip = other.first_op
        if join is None or not isinstance(skip, cf.BranchOp) or skip.successors[0] is not join:
            continue
        end = join.first_op
        loads = _reads(inside, store.address)
        found = _compare(last.cond, loads)
        if not _is(end, "UNLOCK") or found is None or not loads:
            continue
        assert end is not None
        test, expected, equal = found
        # The store sits on the way taken when the two were equal.
        if (stored is last.then_block) != equal:
            continue
        if not _compare_exchange(store.address, loads, test, expected, equal, store.value):
            continue
        _drop(store, start, end)
        return True
    return False


def _retry(block: Block) -> tuple[Block, StoreOp, Block] | None:
    """The parts of an exclusive store that starts at the end of `block`.

    `block` ends by asking whether the place is still held. Gives the block
    that goes round again, the store, and where control goes when it worked.
    """
    last = block.last_op
    if not isinstance(last, cf.ConditionalBranchOp):
        return None
    for stored in (last.then_block, last.else_block):
        body = list(stored.ops)
        if (
            len(body) != 3
            or not isinstance(body[0], StoreOp)
            or not _is(body[1], "ExclusiveMonitorsStatus")
            or not isinstance(body[2], cf.BranchOp)
        ):
            continue
        again = body[2].successors[0]
        decide = again.last_op
        if not isinstance(decide, cf.ConditionalBranchOp) or len(again.args) != 1:
            continue
        if not all(op.has_trait(Pure) or op is decide for op in again.ops):
            continue
        return again, body[0], stored
    return None


def exclusive(block: Block, region: Region) -> bool:
    """Rewrite one AArch64 exclusive read, write and retry whose write starts in `block`."""
    ask = next((op for op in block.ops if _is(op, "ExclusiveMonitorPass")), None)
    if ask is None:
        return False
    address = ask.operands[0]
    found = _retry(block)
    if found is None:
        return False
    again, store, _ = found
    decide = again.last_op
    assert isinstance(decide, cf.ConditionalBranchOp)
    if store.address is not address:
        return False
    loads = _reads(list(block.ops), address)
    if loads:
        # Read, work out, write, go round: the loop starts at this block.
        if decide.then_block is block and not decide.then_arguments:
            done, handed = decide.else_block, decide.else_arguments
        elif decide.else_block is block and not decide.else_arguments:
            done, handed = decide.then_block, decide.then_arguments
        else:
            return False
        made = _update(address, loads, store)
        if made is None or handed or not _put(made, loads, store):
            return False
        last = block.last_op
        assert last is not None
        block.insert_op_before(cf.BranchOp(done), last)
        _drop(last)
        _unused(ask)
        erase_unreachable_blocks([region])
        return True
    # Compare and exchange: the read and the test are in the block before.
    before = {use.operation.parent for use in block.uses}
    if len(before) != 1 or block.args:
        return False
    head = next(iter(before))
    test_branch = head.last_op if head is not None else None
    if head is None or not isinstance(test_branch, cf.ConditionalBranchOp):
        return False
    loads = _reads(list(head.ops), address)
    compared = _compare(test_branch.cond, loads)
    if compared is None or not loads:
        return False
    test, expected, equal = compared
    if (test_branch.then_block is block) != equal:
        return False
    if decide.then_block is head and not decide.then_arguments:
        done, handed = decide.else_block, decide.else_arguments
    elif decide.else_block is head and not decide.else_arguments:
        done, handed = decide.then_block, decide.then_arguments
    else:
        return False
    if handed or not _compare_exchange(address, loads, test, expected, equal, store.value):
        return False
    failed = test_branch.else_block if equal else test_branch.then_block
    failed_arguments = test_branch.else_arguments if equal else test_branch.then_arguments
    then = (done, []) if equal else (failed, list(failed_arguments))
    other = (failed, list(failed_arguments)) if equal else (done, [])
    head.insert_op_before(
        cf.ConditionalBranchOp(test_branch.cond, then[0], then[1], other[0], other[1]),
        test_branch,
    )
    _drop(test_branch)
    # Giving up the hold on the place is part of the same call.
    clear = failed.first_op
    if clear is not None and _is(clear, "ClearExclusiveLocal"):
        _drop(clear)
    erase_unreachable_blocks([region])
    return True


def name_atomics(region: Region) -> bool:
    changed = False
    again = True
    while again:
        again = False
        for block in tuple(region.blocks):
            if block.parent is None:
                continue
            if locked(block) or exclusive(block, region):
                changed = True
                again = True
    return changed


@register_pass
class Atomics:
    name = "atomics"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        name_atomics(body_of(module))
