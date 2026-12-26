"""Writes structured control flow as statements: MLIR's `scf`, and blocks as far as a region
still has several, with a label for each and a `goto` for each jump.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from typing import Any, ClassVar

from xdsl.dialects import cf, func, scf
from xdsl.dialects.builtin import ArrayAttr, IntAttr, StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.dialects import clike
from ouroboros.passes.clike.raiser import Raiser, mentions, moved
from ouroboros.passes.graph.edges import identity_loop, numbered

_ENDS_A_BODY = (scf.YieldOp, scf.ConditionOp, func.ReturnOp)


def numbers_of(op: cf.SwitchOp | scf.IndexSwitchOp) -> ArrayAttr[IntAttr]:
    """The number of each case of a `switch`."""
    return ArrayAttr([IntAttr(number) for number in numbered(op)[2]])


class Nested:
    """Writes the regions of one function with what `raiser` makes of each operation."""

    def __init__(self, raiser: Raiser) -> None:
        self.raiser = raiser

    def body(self, block: Block, results: Sequence[SSAValue] = ()) -> None:
        """The statements of a block, then its yielded values handed to `results`."""
        for op in block.ops:
            if not isinstance(op, _ENDS_A_BODY):
                self.statement(op)
            elif isinstance(op, scf.YieldOp):
                handed = zip(results, op.operands, strict=True)
                self.raiser.copies([(result, value) for result, value in handed if result.uses])

    def statement(self, op: Operation) -> None:
        """One operation: control flow as the statement it is, and any other as the front
        end has it."""
        write = self.FORMS.get(type(op))
        if write is None:
            self.raiser.statement(op)
        else:
            write(self, op)

    def statements(self, region: Region, results: Sequence[SSAValue] = ()) -> Block:
        """The statements of a region, in a block of their own."""
        first = region.blocks.first
        assert first is not None
        if first.next_block is None:
            return self.raiser.collected(partial(self.body, first, results))
        return self.raiser.collected(partial(self.blocks, region))

    def branch(self, op: scf.IfOp) -> None:
        then = self.statements(op.true_region, op.results)
        otherwise = self.statements(op.false_region, op.results)
        self.raiser.either(partial(self.raiser.condition, op.cond), op.cond, then, otherwise)

    def switch(self, op: scf.IndexSwitchOp) -> None:
        if tuple(op.cases.get_values()) == (0,):
            self.zero_or_not(op)
            return
        test = self.raiser.choice(op)
        cases = []
        for region in op.case_regions:
            case = self.statements(region, op.results)
            case.add_op(clike.BreakOp())
            cases.append(Region(case))
        default = Region(self.statements(op.default_region, op.results))
        self.raiser.emit(
            clike.SwitchOp(properties={"values": numbers_of(op)}, regions=[test, default, cases])
        )

    def zero_or_not(self, op: scf.IndexSwitchOp) -> None:
        """A `switch` with one case, for 0, as an `if` on its value as a truth: what the
        structuring makes of a flag that says which way to go on."""
        then = self.statements(op.default_region, op.results)
        otherwise = self.statements(op.case_regions[0], op.results)
        if then.first_op is None and otherwise.first_op is None:
            return
        negate = then.first_op is None
        if negate:
            then, otherwise = otherwise, Block()
        flag = partial(self.raiser.value, op.arg)
        test = self.raiser.expressed(lambda: self.raiser.unary("!", flag()) if negate else flag())
        self.raiser.emit(clike.IfOp(regions=[test, Region(then), Region(otherwise)]))

    def loop(self, op: scf.WhileOp) -> None:
        found = identity_loop(op)
        if found is None:
            self.tested_loop(op)
            return
        before, closing = found
        carried = list(before.args)
        for result, variable in zip(op.results, carried, strict=True):
            self.raiser.places[result] = self.raiser.variable(variable)
        self.raiser.copies(list(zip(carried, op.arguments, strict=True)))
        tests: list[Region] = []

        def turn() -> None:
            self.body(before)
            tests.append(self.closing_test(closing, carried))

        body = self.raiser.collected(turn)
        self.raiser.emit(clike.DoOp(regions=[Region(body), tests[0]]))

    def closing_test(self, closing: scf.ConditionOp, carried: Sequence[SSAValue]) -> Region:
        """The test of a loop that tests after it works, made before the copies that end
        a turn, which it must not see."""
        block, test = self.raiser.built(partial(self.raiser.condition, closing.operands[0]))
        handed = list(zip(carried, closing.operands[1:], strict=True))
        moving = [
            self.raiser.variable(t) for t, v in handed if not self.raiser.unset(v) and v is not t
        ]
        if any(mentions(block, place) for place in moving):
            # The copies below would change what the test reads.
            kept = self.raiser.fresh(clike.BOOL)
            self.raiser.assigned(kept, block, test)
            block, test = self.raiser.built(partial(self.raiser.read, kept))
        self.raiser.copies(handed)
        return self.raiser.region(block, test)

    def tested_loop(self, op: scf.WhileOp) -> None:
        """A loop that tests before it works."""
        before, after = op.before_region.blocks.first, op.after_region.blocks.first
        assert before is not None and after is not None
        closing = before.last_op
        assert isinstance(closing, scf.ConditionOp)
        handed = closing.operands[1:]
        self.raiser.copies(list(zip(before.args, op.arguments, strict=True)))
        head = self.raiser.collected(partial(self.body, before))
        entering = self.handed_on(after.args, handed)
        leaving = self.handed_on(op.results, handed)
        work = self.statements(op.after_region, before.args)
        if head.first_op is None and leaving.first_op is None:
            test = self.raiser.expressed(partial(self.raiser.condition, closing.operands[0]))
        else:
            # The work before the test, and on the way out the copies the loop leaves with.
            test = self.raiser.expressed(partial(self.raiser.const, 1, 32))
            leaving.add_op(clike.BreakOp())
            done = self.raiser.expressed(partial(self.raiser.condition, closing.operands[0], True))
            head.add_op(clike.IfOp(regions=[done, Region(leaving), Region(Block())]))
        moved(entering, head)
        moved(work, head)
        self.raiser.emit(clike.WhileOp(regions=[test, Region(head)]))

    def handed_on(self, targets: Sequence[SSAValue], values: Sequence[SSAValue]) -> Block:
        """The copies of `values` to those of `targets` that are read, as statements."""
        pairs = [(t, v) for t, v in zip(targets, values, strict=True) if t.uses]
        return self.raiser.collected(partial(self.raiser.copies, pairs))

    # Control flow that was not structured

    def blocks(self, region: Region) -> None:
        for index, block in enumerate(region.blocks):
            if index:
                self.raiser.emit(
                    clike.LabelOp(properties={"label": StringAttr(self.raiser.label(block))})
                )
            self.body(block)

    def go(self, block: Block, values: Sequence[SSAValue]) -> None:
        self.raiser.copies(list(zip(block.args, values, strict=True)))
        label = {"label": StringAttr(self.raiser.label(block))}
        self.raiser.emit(clike.GotoOp(properties=label, regions=[Region()]))

    def jump(self, op: cf.BranchOp) -> None:
        self.go(op.successor, op.arguments)

    def fork(self, op: cf.ConditionalBranchOp) -> None:
        test = self.raiser.expressed(partial(self.raiser.condition, op.cond))
        then = self.raiser.collected(partial(self.go, op.then_block, op.then_arguments))
        otherwise = self.raiser.collected(partial(self.go, op.else_block, op.else_arguments))
        self.raiser.emit(clike.IfOp(regions=[test, Region(then), Region(otherwise)]))

    def switched(self, op: cf.SwitchOp) -> None:
        test = self.raiser.choice(op)
        sizes = op.case_operand_segments.get_values() if op.case_values is not None else ()
        cases = []
        taken = 0
        for block, size in zip(op.case_blocks, sizes, strict=True):
            handed = op.case_operands[taken : taken + size]
            cases.append(Region(self.raiser.collected(partial(self.go, block, handed))))
            taken += size
        default = Region(
            self.raiser.collected(partial(self.go, op.default_block, op.default_operands))
        )
        self.raiser.emit(
            clike.SwitchOp(properties={"values": numbers_of(op)}, regions=[test, default, cases])
        )

    FORMS: ClassVar[dict[type[Operation], Callable[[Any, Any], None]]] = {
        scf.IfOp: branch, scf.IndexSwitchOp: switch, scf.WhileOp: loop,
        cf.BranchOp: jump, cf.ConditionalBranchOp: fork, cf.SwitchOp: switched,
    }  # fmt: skip
