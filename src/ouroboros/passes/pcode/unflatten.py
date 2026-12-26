"""Control-flow unflattening.

An obfuscator hides a function's shape by control-flow flattening: it turns
the body into a state machine. One variable holds the state; a dispatcher
loop reads it and, through a tree of comparisons, hands control to the block
that handles that state; each handler does its work, sets the next state and
jumps back to the dispatcher. The real edges between blocks are gone, replaced
by writes of a number.

This pass puts them back. It finds the dispatcher, works out for each handler
which state it leaves in the variable and so which handler runs next, and
wires that edge directly, threading the loop-carried values along it. With
every handler joined to its real successor the dispatcher and its comparison
tree are no longer reached, and fall away. Structuring then recovers the
`if`s and loops as it would for code that was never flattened.

The pass only rewrites a function whose dispatcher it fully understands; any
shape it does not recognise is left exactly as it was, so ordinary code and
ordinary `switch`es are untouched.
"""

from __future__ import annotations

import operator
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import chain

from xdsl.dialects import cf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, BlockArgument, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import BoolOp, Compute, ConstOp, constant, size_of
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.graph.simplify_regions import erase_unreachable_blocks
from ouroboros.passes.pcode.dataflow import branch_operands
from ouroboros.passes.pcode.known_bits import GROUP, SIMPLIFY, settle
from ouroboros.passes.pcode.rules import name_of

# The comparisons a dispatcher tests the state with, and what each one asks.
_COMPARES = {
    "INT_EQUAL": operator.eq,
    "INT_NOTEQUAL": operator.ne,
    "INT_LESS": operator.lt,
    "INT_SLESS": operator.lt,
    "INT_LESSEQUAL": operator.le,
    "INT_SLESSEQUAL": operator.le,
}
_SIGNED = {"INT_SLESS", "INT_SLESSEQUAL"}
# How deep a chain of forwarding blocks the state may pass through.
_DEPTH = 16


def _signed(value: int, width: int) -> int:
    """`value`, read as a signed number `width` bytes wide."""
    bits = width * 8
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >> (bits - 1) else value


def _evaluate(name: str, state: int, bound: int, state_left: bool, width: int) -> bool:
    """Whether the comparison `name` of the state with `bound` holds."""
    if name in _SIGNED:
        state, bound = _signed(state, width), _signed(bound, width)
    else:
        mask = (1 << (width * 8)) - 1
        state, bound = state & mask, bound & mask
    left, right = (state, bound) if state_left else (bound, state)
    return bool(_COMPARES[name](left, right))


def _comparison(op: Operation) -> tuple[str, SSAValue, SSAValue] | None:
    """The comparison a conditional branch tests, as (name, left, right)."""
    if not isinstance(op, cf.ConditionalBranchOp):
        return None
    flag = op.cond.owner
    if not isinstance(flag, BoolOp):
        return None
    compare = flag.operands[0].owner
    if not isinstance(compare, Compute):
        return None
    name = name_of(flag.operands[0])
    if name not in _COMPARES:
        return None
    assert name is not None
    left, right = compare.operands
    return name, left, right


@dataclass(slots=True)
class _Router:
    """One block of the dispatcher: it tests the state and picks a successor."""

    name: str
    bound: int
    state_left: bool
    yes: Block  # taken when the comparison holds
    no: Block


def _router(block: Block, state: SSAValue) -> _Router | None:
    """Read `block` as a dispatcher router on `state`, or return None.

    A router only tests the state: every operation in it is a constant, a
    comparison or the boolean of one, and it ends in a branch on a comparison
    of the state with a constant.
    """
    last = block.last_op
    compared = _comparison(last) if last is not None else None
    if compared is None:
        return None
    name, left, right = compared
    if left is state and (bound := constant(right)) is not None:
        state_left = True
    elif right is state and (bound := constant(left)) is not None:
        state_left = False
    else:
        return None
    for op in block.ops:
        if op is last or isinstance(op, BoolOp) or _only_tests(op):
            continue
        return None  # a real computation: not a pure router
    assert isinstance(last, cf.ConditionalBranchOp)
    return _Router(name, bound, state_left, last.then_block, last.else_block)


def _only_tests(op: Operation) -> bool:
    """Whether `op` just makes a constant or compares two values."""
    if isinstance(op, ConstOp):
        return True
    name = name_of(op.results[0]) if op.results else None
    return name == "COPY" or name in _COMPARES


def _successor_args(term: Operation, index: int) -> Sequence[SSAValue]:
    """The operands a branch passes to its `index`-th successor block."""
    return branch_operands(term, index) or ()


def _edges_into(block: Block) -> list[tuple[Operation, int]]:
    """Every (terminator, successor index) that branches to `block`."""
    edges = []
    for use in tuple(block.uses):
        term = use.operation
        for index, successor in enumerate(term.successors):
            if successor is block:
                edges.append((term, index))
    return edges


def _find_hub(region: Region) -> tuple[Block, BlockArgument] | None:
    """The dispatcher's header block and the argument that holds the state."""
    best: tuple[Block, BlockArgument] | None = None
    most = 2  # a dispatcher is rejoined from at least three edges
    for block in region.blocks:
        compared = _comparison(block.last_op) if block.last_op is not None else None
        if compared is None:
            continue
        _, left, right = compared
        for state in block.args:
            if (left is state and constant(right) is not None) or (
                right is state and constant(left) is not None
            ):
                edges = len(_edges_into(block))
                if edges > most and _router(block, state) is not None:
                    best, most = (block, state), edges
    return best


def _routers(hub: Block, state: SSAValue) -> dict[Block, _Router] | None:
    """Every block of the dispatcher's comparison tree, read as a router."""
    routers: dict[Block, _Router] = {}
    stack = [hub]
    while stack:
        block = stack.pop()
        if block in routers:
            continue
        router = _router(block, state)
        if router is None:
            continue  # a handler or the exit: the edge of the tree ends here
        routers[block] = router
        stack += [router.yes, router.no]
    return routers if hub in routers else None


def _route(
    hub: Block, routers: dict[Block, _Router], state_width: int, number: int
) -> Block | None:
    """The block the dispatcher hands control to when the state is `number`."""
    current = hub
    seen: set[Block] = set()
    while (router := routers.get(current)) is not None:
        taken = _evaluate(router.name, number, router.bound, router.state_left, state_width)
        current = router.yes if taken else router.no
        if current is hub or current in seen:
            return None  # a default that re-dispatches the same state: no real target
        seen.add(current)
    return current


def _reaching_constants(
    term: Operation, index: int, values: Sequence[SSAValue], arg: int, depth: int = 0
) -> list[tuple[Operation, int, int, Sequence[SSAValue]]] | None:
    """The states that an edge handing `values` to the dispatcher leaves in its `arg`-th.

    A handler with a branch inside it merges two next-state constants before
    the back-edge; this follows the merge back to the blocks that set the
    constants, so each can be wired to its own target. A merge that does more
    than hand its arguments on cannot be left out, and is not followed.

    Each is a terminator, the successor of it that is taken, the state and
    what is handed on along that way.
    """
    if isinstance(term, cf.SwitchOp):
        return None  # A table of jumps, which `_rewire` leaves as it is.
    number = constant(values[arg])
    if number is not None:
        return [(term, index, number, values)]
    merge = term.parent_block()
    if merge is None or values[arg] not in merge.args or depth >= _DEPTH:
        return None
    if not all(isinstance(op, ConstOp | cf.BranchOp) for op in merge.ops):
        return None
    found: list[tuple[Operation, int, int, Sequence[SSAValue]]] = []
    for before, slot in _edges_into(merge):
        given = dict(zip(merge.args, _successor_args(before, slot), strict=True))
        handed = [given.get(value, value) for value in values]
        sub = _reaching_constants(before, slot, handed, arg, depth + 1)
        if sub is None:
            return None
        found += sub
    return found


def _forwards(term: Operation, routers: dict[Block, _Router]) -> bool:
    """Whether a block does nothing but go on from the dispatcher's tree to what `term`,
    its end, names."""
    block = term.parent_block()
    return (
        block is not None
        and all(isinstance(op, ConstOp | cf.BranchOp) for op in block.ops)
        and all(before.parent_block() in routers for before, _ in _edges_into(block))
    )


def _resolved(
    hub: Block, state: BlockArgument, routers: dict[Block, _Router]
) -> list[tuple[Operation, int, Block, Sequence[SSAValue]]] | None:
    """The edges that enter the dispatcher from outside its own tree, the entry and the
    handlers' back-edges: each with the block that really runs next, and the values it
    carries there. None if one of them is not understood."""
    # A router's own default edge, and a forwarder that hands the same state back, go with
    # the tree. A handler that does so is dispatched as it was, and has no other target.
    entered = [
        _reaching_constants(term, index, _successor_args(term, index), state.index)
        for term, index in _edges_into(hub)
        if term.parent_block() not in routers
        and not (_successor_args(term, index)[state.index] is state and _forwards(term, routers))
    ]
    if None in entered:
        return None
    found = []
    for producer, slot, number, handed in chain.from_iterable(ways or () for ways in entered):
        target = _route(hub, routers, size_of(state), number)
        if target is None or target in routers:
            return None
        live = [*handed[: state.index], *handed[state.index + 1 :]]
        found.append((producer, slot, target, live))
    return found


def _apart(hub: Block, routers: dict[Block, _Router], targets: set[Block]) -> bool:
    """Whether each handler is entered from the dispatcher alone and shares no block with
    another: only then is what the dispatcher holds one handler's own copy in each block."""
    seen: set[Block] = set()
    for target in targets:
        if target.args or any(
            term.parent_block() not in routers for term, _ in _edges_into(target)
        ):
            return False
        inside = _region(target, frozenset({hub, *(targets - {target})}))
        if inside & seen:
            return False
        seen |= inside
    return True


def _region(start: Block, stop: frozenset[Block]) -> set[Block]:
    """The blocks reachable from `start` without entering a block in `stop`."""
    seen: set[Block] = set()
    stack = [start]
    while stack:
        block = stack.pop()
        if block in seen or block in stop:
            continue
        seen.add(block)
        if block.last_op is not None:
            stack += list(block.last_op.successors)
    return seen


def _rewire(term: Operation, new: dict[int, tuple[Block, Sequence[SSAValue]]]) -> None:
    """Replace `term` with one whose successors in `new` go to their targets."""
    if isinstance(term, cf.BranchOp):
        block, args = new[0]
        Rewriter.replace_op(term, cf.BranchOp(block, *args))
    elif isinstance(term, cf.ConditionalBranchOp):
        then_block, then_args = new.get(0, (term.then_block, tuple(term.then_arguments)))
        else_block, else_args = new.get(1, (term.else_block, tuple(term.else_arguments)))
        Rewriter.replace_op(
            term, cf.ConditionalBranchOp(term.cond, then_block, then_args, else_block, else_args)
        )


def _unflatten(region: Region) -> bool:
    """Undo one dispatcher in a function body. True if the body changed."""
    found = _find_hub(region)
    if found is None:
        return False
    hub, state = found
    routers = _routers(hub, state)
    if routers is None:
        return False
    live_indices = [i for i in range(len(hub.args)) if i != state.index]
    resolved = _resolved(hub, state, routers)
    targets = {target for _, _, target, _ in resolved or ()}
    if not targets or not _apart(hub, routers, targets):
        return False

    # Give each real target block the loop-carried values as fresh arguments,
    # and point the handler's reads of the hub's values at its own copy.
    new_args: dict[Block, list[SSAValue]] = {}
    for target in targets:
        args = [target.insert_arg(hub.args[i].type, n) for n, i in enumerate(live_indices)]
        new_args[target] = list(args)
    for target in targets:
        inside = _region(target, frozenset({hub, *(targets - {target})}))
        for n, i in enumerate(live_indices):
            hub.args[i].replace_uses_with_if(
                new_args[target][n],
                lambda use, inside=inside: use.operation.parent_block() in inside,
            )

    # The live values each edge carries are now the handler's own arguments;
    # read them and wire every producer straight to its target.
    grouped: dict[Operation, dict[int, tuple[Block, Sequence[SSAValue]]]] = {}
    for producer, slot, target, live in _resolved(hub, state, routers) or ():
        grouped.setdefault(producer, {})[slot] = (target, live)
    for term, successors in grouped.items():
        _rewire(term, successors)

    # The dispatcher holds constants the handlers use; move them to the entry
    # so erasing the dispatcher does not leave those uses pointing at nothing.
    entry = region.first_block
    if entry is not None and entry.first_op is not None:
        for block in list(region.blocks):
            if block is entry:
                continue
            for op in list(block.ops):
                if isinstance(op, ConstOp):
                    op.detach()
                    entry.insert_op_before(op, entry.first_op)

    erase_unreachable_blocks([region])
    return True


@register_pass
class Unflatten:
    name = "unflatten"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        region = body_of(module)
        changed = False
        for _ in range(8):  # a function may hold more than one dispatcher
            if not _unflatten(region):
                break
            changed = True
        if changed:
            settle(region, context, (SIMPLIFY, GROUP))
