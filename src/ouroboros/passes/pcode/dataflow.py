"""Sparse conditional constant propagation over a lifted function, on xDSL's solver.

Adapted from ctcompile's `analysis/dataflow.py` (compile-time-browser,
`ctcompile/python/ctcompile`), which ports MLIR's `DeadCodeAnalysis` and
`SparseConstantPropagation` to `xdsl.analysis.dataflow`. What that file does
for JavaScript functions, calls between them and structured regions is left
out: here one function is in memory, and it is still blocks and branches.

The two analyses feed each other. A block runs only if an edge into it can be
taken, and a block argument is a constant only over the edges that can be, so
a value that looks changeable on a path that never runs still comes out
constant.

Every rule here only ever lets more run, or takes a value from nothing seen to
one number to no constant. So what the solver ends with does not hang on the
order it asks the rules in, and the compiled twin (`constants.rs` of the crate
`ouro-ir`), which asks them block after block, ends with the same. Where it is
built, `propagate_constants` asks the twin and writes what it found.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from typing import Any, ClassVar

from xdsl.analysis.dataflow import (
    AnalysisState,
    ChangeResult,
    DataFlowAnalysis,
    DataFlowSolver,
    LatticeAnchor,
    ProgramPoint,
)
from xdsl.analysis.dead_code_analysis import CFGEdge
from xdsl.context import Context
from xdsl.dialects import cf
from xdsl.dialects.builtin import IntegerType
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.core import native
from ouroboros.dialects.pcode import BoolOp, Compute, ConstOp, opcode_of, size_of
from ouroboros.emulation.vm import evaluate
from ouroboros.passes.graph.simplify_regions import erase_unreachable_blocks
from ouroboros.passes.pcode import flat

# A value no path has given anything yet. None stands for "not a constant".
UNSEEN: Any = object()


class _Ordered(dict[Any, None]):
    """An insertion-ordered set with the one method xDSL's solver calls."""

    def add(self, item: Any) -> None:
        self[item] = None


class State(AnalysisState):
    def __init__(self, anchor: LatticeAnchor) -> None:
        super().__init__(anchor)
        # In insertion order, so two runs visit the function the same way.
        self.dependents = _Ordered()  # ty: ignore[invalid-assignment]

    def __str__(self) -> str:
        return type(self).__name__


class Executable(State):
    """Whether a block, or an edge between two blocks, can run."""

    def __init__(self, anchor: LatticeAnchor) -> None:
        super().__init__(anchor)
        self.live = False
        self.subscribers = _Ordered()

    def set_to_live(self) -> ChangeResult:
        if self.live:
            return ChangeResult.NO_CHANGE
        self.live = True
        return ChangeResult.CHANGE

    def on_update(self, solver: DataFlowSolver) -> None:
        super().on_update(solver)
        match self.anchor:
            case Block() as block:
                for analysis in self.subscribers:
                    solver.enqueue((ProgramPoint(block), analysis))
                    for op in block.ops:
                        solver.enqueue((ProgramPoint(op), analysis))
            case CFGEdge(to_block=target):
                for analysis in self.subscribers:
                    solver.enqueue((ProgramPoint(target), analysis))
            case _:
                pass


class Constant(State):
    """A value's constant: unseen, one number, or not a constant."""

    def __init__(self, anchor: LatticeAnchor) -> None:
        super().__init__(anchor)
        self.value: Any = UNSEEN
        self.use_def = _Ordered()

    def join(self, value: int | None) -> ChangeResult:
        if self.value is UNSEEN:
            combined = value
        elif value is UNSEEN or self.value == value:
            combined = self.value
        else:
            combined = None
        if combined is self.value or (combined == self.value and self.value is not UNSEEN):
            return ChangeResult.NO_CHANGE
        self.value = combined
        return ChangeResult.CHANGE

    def on_update(self, solver: DataFlowSolver) -> None:
        super().on_update(solver)
        assert isinstance(self.anchor, SSAValue)
        for use in self.anchor.uses:
            for analysis in self.use_def:
                solver.enqueue((ProgramPoint(use.operation), analysis))


def _switch_operands(op: cf.SwitchOp, index: int) -> Sequence[SSAValue]:
    if index == 0:
        return op.default_operands
    sizes = op.case_operand_segments.get_values()
    start = sum(sizes[: index - 1])
    return op.case_operands[start : start + sizes[index - 1]]


def branch_operands(terminator: Operation, index: int) -> Sequence[SSAValue] | None:
    """The values a branch passes to its successor `index`; None for a jump that passes none."""
    match terminator:
        case cf.BranchOp():
            return terminator.arguments
        case cf.ConditionalBranchOp():
            return terminator.then_arguments if index == 0 else terminator.else_arguments
        case cf.SwitchOp():
            return _switch_operands(terminator, index)
        case _:
            return None


def taken_successors(terminator: Operation, constants: Sequence[int | None]) -> list[Block]:
    """The successors that can be taken with the operands known to be `constants`."""
    match terminator:
        case cf.ConditionalBranchOp() if constants[0] is not None:
            return [terminator.then_block if constants[0] & 1 else terminator.else_block]
        case cf.SwitchOp() if terminator.case_values is not None and constants[0] is not None:
            width = terminator.flag.type
            assert isinstance(width, IntegerType)
            modulus = 1 << width.width.data
            for value, target in zip(
                terminator.case_values.get_values(), terminator.case_blocks, strict=True
            ):
                if value % modulus == constants[0] % modulus:
                    return [target]
            return [terminator.default_block]
        case _:
            return list(terminator.successors)


class DeadCode(DataFlowAnalysis):
    """Marks the blocks and edges that can run."""

    def _executable(self, anchor: Block | CFGEdge) -> Executable:
        return self.get_or_create_state(anchor, Executable)

    def initialize(self, op: Operation) -> None:
        for region in op.regions:
            if region.first_block is not None:
                state = self._executable(region.first_block)
                self.propagate_if_changed(state, state.set_to_live())
        for region in op.regions:
            for block in region.blocks:
                self._executable(block).subscribers.add(self)
                if block.last_op is not None:
                    self.visit(ProgramPoint(block.last_op))

    def visit(self, point: ProgramPoint) -> None:
        op = point.entity
        if isinstance(op, Block) or not op.successors or op.parent is None:
            return
        if not self._executable(op.parent).live:
            return
        constants: list[int | None] = []
        for operand in op.operands:
            state = self.get_or_create_state(operand, Constant)
            state.use_def.add(self)
            if state.value is UNSEEN:
                # Wait until the operand has been given something.
                return
            constants.append(state.value)
        for target in taken_successors(op, constants):
            for anchor in (target, CFGEdge(op.parent, target)):
                state = self._executable(anchor)
                self.propagate_if_changed(state, state.set_to_live())


def _incoming_edges(block: Block) -> Iterator[tuple[Block, int]]:
    """Each edge into `block`: the predecessor and the successor index it uses."""
    for predecessor in block.predecessors():
        terminator = predecessor.last_op
        assert terminator is not None
        for index, target in enumerate(terminator.successors):
            if target is block:
                yield predecessor, index


def fold(op: Operation, inputs: Sequence[int | None]) -> int | None:
    if isinstance(op, ConstOp):
        return op.number
    if None in inputs:
        return None
    numbers = [number for number in inputs if number is not None]
    if isinstance(op, BoolOp):
        return int(numbers[0] != 0)
    if isinstance(op, Compute) and (code := opcode_of(op)) is not None:
        return evaluate(code, numbers, [size_of(v) for v in op.inputs], size_of(op.result))
    return None


class ConstantPropagation(DataFlowAnalysis):
    """Carries constants along values, over the edges that can be taken."""

    lattice: ClassVar[type[Constant]] = Constant

    def element(self, value: SSAValue) -> Constant:
        return self.get_or_create_state(value, Constant)

    def _unknown(self, states: Sequence[Constant]) -> None:
        for state in states:
            self.propagate_if_changed(state, state.join(None))

    def _live(self, block: Block) -> bool:
        return self.get_or_create_state(block, Executable).live

    def initialize(self, op: Operation) -> None:
        for region in op.regions:
            if region.first_block is not None:
                self._unknown([self.element(argument) for argument in region.first_block.args])
            for block in region.blocks:
                self.get_or_create_state(block, Executable).subscribers.add(self)
                self._visit_block(block)
                for inner in block.ops:
                    self._visit_operation(inner)

    def visit(self, point: ProgramPoint) -> None:
        if isinstance(point.entity, Block):
            self._visit_block(point.entity)
        else:
            self._visit_operation(point.entity)

    def _visit_operation(self, op: Operation) -> None:
        if not op.results or (op.parent is not None and not self._live(op.parent)):
            return
        results = [self.element(result) for result in op.results]
        operands = [self.element(operand) for operand in op.operands]
        for state in operands:
            state.use_def.add(self)
        if any(state.value is UNSEEN for state in operands):
            return
        folded = fold(op, [state.value for state in operands])
        if folded is None:
            self._unknown(results)
        else:
            self.propagate_if_changed(results[0], results[0].join(folded))

    def _visit_block(self, block: Block) -> None:
        region = block.parent
        if not block.args or not self._live(block):
            return
        if region is not None and region.first_block is block:
            return
        arguments = [self.element(argument) for argument in block.args]
        point = ProgramPoint(block)
        for predecessor, index in _incoming_edges(block):
            edge = self.get_or_create_state(CFGEdge(predecessor, block), Executable)
            edge.subscribers.add(self)
            if not edge.live:
                continue
            terminator = predecessor.last_op
            assert terminator is not None
            passed = branch_operands(terminator, index)
            if passed is None:
                self._unknown(arguments)
                return
            for state, value in zip(arguments, passed, strict=True):
                given = self.element(value)
                self.add_dependency(given, point)
                self.propagate_if_changed(state, state.join(given.value))


def run(function: Operation, *analyses: type[DataFlowAnalysis]) -> DataFlowSolver:
    """Run dead-code analysis, constant propagation and `analyses` to a fixed point."""
    solver = DataFlowSolver(Context())
    for analysis in (DeadCode, ConstantPropagation, *analyses):
        solver.load(analysis)
    solver.initialize_and_run(function)
    return solver


# What the analyses found: whether a block can run, and the number a value is on
# every way that can be taken, or None where it is not one number.
Found = tuple[Callable[[Block], bool], Callable[[SSAValue], int | None]]


def _found_by_twin(region: Region) -> Found | None:
    """What `run` finds in `region`, asked of the compiled twin. None when it does not say.

    The twin works on the function written out as numbers, and changes nothing.
    """
    twin = native.twin("simplify")
    if twin is None:
        return None
    try:
        written = flat.write(region)
    except flat.NotWritten:
        return None
    answer = twin.constants(written.numbers, evaluate)
    if isinstance(answer, str):
        # A reason in words says the twin left the function to the solver.
        return None
    runs, _, numbers = answer
    live = {block for block, ran in zip(written.blocks, runs, strict=True) if ran}
    known = dict(zip(written.values, numbers, strict=True))
    return live.__contains__, known.get


def _found_by_solver(function: Operation) -> Found:
    """What `run` finds in `function`, read from the solver as it is asked."""
    state = run(function).get_or_create_state

    def number_of(value: SSAValue) -> int | None:
        number = state(value, Constant).value
        return None if number is UNSEEN else number

    return (lambda block: state(block, Executable).live), number_of


def propagate_constants(region: Region) -> bool:
    """Write the constants the analysis proves into `region`, and cut what cannot run."""
    function = region.parent
    if function is None:
        return False
    runs, number_of = _found_by_twin(region) or _found_by_solver(function)
    changed = False
    for block in tuple(region.blocks):
        if not runs(block):
            continue
        for value in (*block.args, *(r for op in block.ops for r in op.results)):
            number = number_of(value)
            kind = value.type
            if number is None or isinstance(value.owner, ConstOp):
                continue
            if not isinstance(kind, IntegerType) or kind.width.data % 8 or not value.uses:
                continue
            made = ConstOp.of(number, size_of(value))
            if isinstance(value.owner, Block):
                Rewriter.insert_op(made, InsertPoint.at_start(block))
            else:
                Rewriter.insert_op(made, InsertPoint.before(value.owner))
            value.replace_all_uses_with(made.result)
            changed = True
        last = block.last_op
        if isinstance(last, cf.ConditionalBranchOp):
            flag = number_of(last.cond)
            if flag is not None and last.then_block is not last.else_block:
                if flag & 1:
                    jump = cf.BranchOp(last.then_block, *last.then_arguments)
                else:
                    jump = cf.BranchOp(last.else_block, *last.else_arguments)
                jump.attributes.update(last.attributes)
                Rewriter.replace_op(last, jump)
                changed = True
    if changed:
        erase_unreachable_blocks([region])
    return changed
