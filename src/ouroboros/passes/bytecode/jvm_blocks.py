"""Has the blocks of a Java method end as those of every front end do: in a `cf` branch that
hands each block it may go to the values for its arguments.

By then the operand stack has been followed (`stack_values.py`). What a block leaves on it for
another is made an argument of that one, and an object is made where its constructor is called,
not where `new` puts it on the stack with nothing in it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from xdsl.dialects import cf
from xdsl.dialects.builtin import (
    DenseIntElementsAttr,
    StringAttr,
    UnitAttr,
    VectorType,
    i1,
    i32,
)
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.dialects.bytecode import JvmAskOp, JvmFlow, JvmInstruction, StackInstruction
from ouroboros.loaders.javaclass import switch_cases
from ouroboros.passes.bytecode.stack_values import CAUGHT, KEEP, KEPT
from ouroboros.passes.graph.dominance import DominatorTree, successors
from ouroboros.passes.graph.edges import predecessors
from ouroboros.passes.graph.simplify_regions import drop_redundant_arguments


def named(op: Operation | None, name: str) -> bool:
    return isinstance(op, StackInstruction) and op.mnemonic.data == name


def arguments(blocks: Sequence[Block]) -> dict[Block, list[SSAValue]]:
    """Make what each block finds on the stack its arguments, and give what each leaves there."""
    for block in blocks:
        for op in [op for op in block.ops if named(op, KEPT)]:
            argument = block.insert_arg(op.results[0].type, len(block.args))
            op.results[0].replace_all_uses_with(argument)
            Rewriter.erase_op(op)
    left: dict[Block, list[SSAValue]] = {}
    for block in blocks:
        left[block] = list(block.args)
        for op in [op for op in block.ops if named(op, KEEP)]:
            assert isinstance(op, StackInstruction)
            place = int(op.argument.data)
            left[block][place : place + 1] = [op.operands[0]]
            Rewriter.erase_op(op)
    return left


def asks(mnemonic: str, args: Sequence[SSAValue], kind: Attribute) -> JvmAskOp:
    """What a branch goes by."""
    name = {"mnemonic": StringAttr(mnemonic)}
    return JvmAskOp(operands=[list(args)], properties=name, result_types=[kind])


def handed(to: Block, left: Sequence[SSAValue]) -> Sequence[SSAValue]:
    """What a block takes of what another leaves on the stack."""
    return left[: len(to.args)]


def forked(last: JvmFlow, left: Sequence[SSAValue]) -> list[Operation]:
    """The branch an `if` instruction is."""
    test = asks(last.mnemonic.data, last.args, i1)
    then, other = last.successors[0], last.successors[-1]
    ways = (then, handed(then, left), other, handed(other, left))
    return [test, cf.ConditionalBranchOp(test.result, *ways)]


def chosen(
    last: JvmFlow, cases: Sequence[tuple[int, Block]], default: Block, left: Sequence[SSAValue]
) -> list[Operation]:
    """The branch a `switch` instruction is, with the block of each number."""
    by = asks(last.mnemonic.data, last.args, i32)
    to = [block for _, block in cases]
    numbers = DenseIntElementsAttr.from_list(VectorType(i32, [len(to)]), [at for at, _ in cases])
    given = [handed(block, left) for block in to]
    rest = handed(default, left)
    made = cf.SwitchOp(by.result, default, rest, numbers, to, given)
    made.attributes["signed"] = UnitAttr()
    return [by, made]


def ended(last: JvmFlow, code: bytes, at: Mapping[int, Block], left: Sequence[SSAValue]) -> None:
    """The branch in the place of the instruction that ends a block, but for one that leaves
    the method."""
    name = last.mnemonic.data
    if name.endswith("return") or name == "athrow":
        return
    if name.startswith("if"):
        made = forked(last, left)
    elif name.endswith("switch"):
        cases, default = switch_cases(code, last.offset.data)
        made = chosen(last, [(number, at[to]) for number, to in cases], at[default], left)
    else:
        to = last.successors[0]
        made = [cf.BranchOp(to, *handed(to, left))]
    Rewriter.replace_op(last, made, [])


def only_through(handler: Block, tree: DominatorTree) -> list[Block]:
    """A handler and the blocks that nothing else leads to."""
    found = {handler: None}
    work = [handler]
    while work:
        new = [to for to in successors(work.pop()) if to not in tree and to not in found]
        found.update(dict.fromkeys(new))
        work += new
    return list(found)


def goes_on(handler: Block, tree: DominatorTree) -> Block | None:
    """Where a handler goes on in what is reached without it: of several places, the one most
    blocks come before, as a loop's others are left to from within."""
    places = (to for block in only_through(handler, tree) for to in successors(block))

    def before(place: Block) -> int:
        return sum(tree.properly_dominates(block, place) for block in tree.order)

    return max(dict.fromkeys(to for to in places if to in tree), key=before, default=None)


def dispatched(body: Region) -> dict[Block, Block]:
    """Go to each handler, if there is anything it caught, from a block made for it, and give
    the handlers with those. What each guards is not read from the class file, so this says no
    more than that they may run. The block stands before the place the handler goes on to,
    which is where what it guards ends, or where the method starts if it goes on to none."""
    found: dict[Block, Block] = {}
    for handler in list(body.blocks):
        caught = next((op for op in handler.ops if named(op, CAUGHT)), None)
        if not isinstance(caught, StackInstruction):
            continue
        tree, start = DominatorTree(body), body.blocks.first
        assert start is not None
        to = goes_on(handler, tree) or start
        ways = [
            edge
            for edge in predecessors(to)
            if edge.source is not to and not tree.properly_dominates(to, edge.source)
        ]
        caught.properties["argument"] = StringAttr(str(len(found) + 1))
        caught.detach()
        test = asks("ifnonnull", caught.outs, i1)
        gate = Block([caught, test], arg_types=[arg.type for arg in to.args])
        gate.add_op(cf.ConditionalBranchOp(test.result, handler, [], to, list(gate.args)))
        for edge in ways:
            edge.set_successor(gate)
        body.insert_block_before(gate, to if ways else start)
        found[handler] = gate
    return found


def made_whole(body: Region) -> None:
    """One instruction `new C.<init>:(...)V` in the place of `new C` and the call that makes
    the object, which takes what the constructor does and gives the object."""
    for op in list(body.walk()):
        fresh = op.operands[0].owner if named(op, "invokespecial") else None
        if not isinstance(op, StackInstruction) or not isinstance(fresh, StackInstruction):
            continue
        if not named(fresh, "new") or "<init>" not in op.argument.data:
            continue
        kind = f"L{fresh.argument.data};"
        made = JvmInstruction(
            f"new {op.argument.data}", op.offset.data, args=list(op.args)[1:], gives=kind
        )
        Rewriter.insert_op(made, InsertPoint.before(op))
        Rewriter.erase_op(op)
        fresh.outs[0].replace_all_uses_with(made.outs[0])
        Rewriter.erase_op(fresh)


def to_branches(body: Region, code: bytes, at: Mapping[int, Block]) -> dict[Block, Block]:
    """Rewrite the blocks of a method whose stack was followed, and give those that handle an
    exception, each with the block it is gone to from. `at` has the block at each offset in
    `code`, the method's own."""
    blocks = list(body.blocks)
    left = arguments(blocks)
    for block in blocks:
        last = block.last_op
        assert isinstance(last, JvmFlow)
        ended(last, code, at, left[block])
    handlers = dispatched(body)
    drop_redundant_arguments(body)
    made_whole(body)
    return handlers
