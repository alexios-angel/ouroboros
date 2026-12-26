"""The edges between the blocks of a function, and what each hands on.

A block says at its end which blocks come next, and gives the arguments of each their
values. Structured control flow (`scf`) hands values on at the ends of its regions. This is
the same for every front end, as both dialects are MLIR's.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple, cast

from xdsl.dialects import cf, scf
from xdsl.dialects.builtin import DenseArrayBase, IntegerType, i32
from xdsl.ir import Block, Operation, SSAValue

from ouroboros.dialects.upstream import IndexCastUIOp
from ouroboros.passes.graph.dominance import successors

_SEGMENTS = "operandSegmentSizes"


def last_of(block: Block) -> Operation:
    last = block.last_op
    assert last is not None
    return last


def _successor_operand_counts(op: Operation) -> list[int]:
    match op:
        case cf.BranchOp():
            return [len(op.operands)]
        case cf.ConditionalBranchOp():
            return [len(op.then_arguments), len(op.else_arguments)]
        case cf.SwitchOp():
            return [len(op.default_operands), *op.case_operand_segments.get_values()]
        case _:
            # Any other branch names one operand group per successor and nothing else.
            sizes = op.properties.get(_SEGMENTS)
            if isinstance(sizes, DenseArrayBase) and len(sizes) == len(op.successors):
                return list(sizes.get_values())
            raise TypeError(f"{op.name} forwards no operands to its successors")


def predecessors(block: Block) -> list[Edge]:
    """The edges into `block`, newest first, which is the order MLIR keeps them in."""
    edges: list[Edge] = []
    for use in block.uses:
        source = use.operation.parent
        assert source is not None
        edges.append(Edge(source, use.index))
    return edges


class Edge(NamedTuple):
    """One successor of a block's terminator."""

    source: Block
    index: int

    @property
    def successor(self) -> Block:
        return last_of(self.source).successors[self.index]

    def set_successor(self, block: Block) -> None:
        last_of(self.source).successors[self.index] = block

    def _span(self) -> tuple[Operation, list[int], int]:
        op = last_of(self.source)
        counts = _successor_operand_counts(op)
        leading = 1 if isinstance(op, cf.ConditionalBranchOp | cf.SwitchOp) else 0
        return op, counts, leading + sum(counts[: self.index])

    @property
    def operands(self) -> tuple[SSAValue, ...]:
        op, counts, start = self._span()
        return tuple(op.operands[start : start + counts[self.index]])

    def assign(self, values: Sequence[SSAValue]) -> None:
        """Replaces the operands this edge forwards, in place."""
        op, counts, start = self._span()
        operands = list(op.operands)
        operands[start : start + counts[self.index]] = values
        counts[self.index] = len(values)
        op.set_operands(operands)
        match op:
            case cf.ConditionalBranchOp():
                op.properties[_SEGMENTS] = DenseArrayBase.from_list(i32, [1, *counts])
            case cf.SwitchOp():
                op.properties[_SEGMENTS] = DenseArrayBase.from_list(
                    i32, [1, counts[0], sum(counts[1:])]
                )
                op.properties["case_operand_segments"] = DenseArrayBase.from_list(i32, counts[1:])
            case cf.BranchOp():
                pass
            case _:
                op.properties[_SEGMENTS] = DenseArrayBase.from_list(i32, counts)

    def append(self, *values: SSAValue) -> None:
        self.assign([*self.operands, *values])


def successor_edges(block: Block) -> list[Edge]:
    return [Edge(block, index) for index in range(len(successors(block)))]


def bits_of(value: SSAValue) -> int:
    kind = value.type
    return kind.width.data if isinstance(kind, IntegerType) else 64


def numbered(op: cf.SwitchOp | scf.IndexSwitchOp) -> tuple[SSAValue, bool | None, list[int]]:
    """What a `switch` goes by, whether it is a signed number, and the number of each case read
    the same way. Where it has no mark that says `signed`, what was meant is the reading that
    has the cases closer together, or nearer to zero; None says that both readings are the
    same."""
    flag = op.operands[0]
    if isinstance(flag.owner, IndexCastUIOp):
        flag = flag.owner.operands[0]
    held = op.case_values if isinstance(op, cf.SwitchOp) else op.cases
    signed = [int(number) for number in held.get_values()] if held is not None else []
    plain = [number % (1 << bits_of(flag)) for number in signed]
    if signed == plain:
        return flag, None, plain
    closer = max(signed) < 0 or max(signed) - min(signed) < max(plain) - min(plain)
    keeps = closer or "signed" in op.attributes
    return flag, keeps, signed if keeps else plain


def handed_on(op: Operation) -> list[tuple[SSAValue, SSAValue]]:
    """What takes what from where control goes on from `op`: a branch's results from its
    arms, a loop's variables from what goes in and from each turn, a block's arguments."""
    pairs: list[tuple[SSAValue, SSAValue]] = []
    if isinstance(op, cf.BranchOp | cf.ConditionalBranchOp | cf.SwitchOp):
        assert op.parent is not None
        for edge in successor_edges(op.parent):
            pairs += zip(edge.successor.args, edge.operands, strict=True)
    elif isinstance(op, scf.IfOp | scf.IndexSwitchOp):
        lasts = [region.block.last_op for region in op.regions if region.blocks]
        for last in (last for last in lasts if isinstance(last, scf.YieldOp)):
            pairs += zip(op.results, last.operands, strict=True)
    elif isinstance(op, scf.WhileOp):
        before, after = op.before_region.block, op.after_region.block
        handed = cast(scf.ConditionOp, before.last_op).args
        pairs += zip(before.args, op.arguments, strict=True)
        pairs += zip(after.args, handed, strict=True)
        pairs += zip(op.results, handed, strict=True)
        pairs += zip(before.args, cast(scf.YieldOp, after.last_op).operands, strict=True)
    return pairs


def identity_loop(op: scf.WhileOp) -> tuple[Block, scf.ConditionOp] | None:
    """The body and closing condition of a loop whose second region only hands values back."""
    before, after = op.before_region.blocks.first, op.after_region.blocks.first
    assert before is not None and after is not None
    condition, forward = before.last_op, after.first_op
    if not isinstance(condition, scf.ConditionOp) or not isinstance(forward, scf.YieldOp):
        return None
    count = len(op.arguments)
    if tuple(forward.operands) != tuple(after.args) or len(op.results) != count:
        return None
    return (before, condition) if len(condition.operands) == count + 1 else None
