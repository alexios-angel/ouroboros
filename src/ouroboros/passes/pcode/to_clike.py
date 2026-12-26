"""Raises a function of p-code to the `clike` dialect, the syntax tree of C's family, where
the passes after this one make it read better before it is printed. After Trail of Bits' VAST
and rev.ng's Clift, read for their ideas; none of their code is here.

What is written in place, the casts and the places memory is reached through are decided as
the C printer decides them. The blocks are written as statements by `clike/structure.py`,
with a loop that is entered in more than one place given one first, by `entries`. A function
with a computed jump is left to the lifting the default output has (`structuring` and
`merge`), which numbers the ways on, and is raised from that.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from functools import partial
from itertools import chain

from xdsl.dialects import func
from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.ir import Attribute, Operation, Region, SSAValue

from ouroboros.core.registry import register_pass, registry
from ouroboros.dialects import clike
from ouroboros.dialects.pcode import BranchIndOp, ReturnOp, StoreOp, constant
from ouroboros.passes.clike.nested import Nested
from ouroboros.passes.clike.structure import Shaper, Unshaped
from ouroboros.passes.context import FunctionContext, ops_of
from ouroboros.passes.graph.edges import bits_of, handed_on
from ouroboros.passes.graph.simplify_regions import simplify_regions
from ouroboros.passes.pcode.answered import answer_tests
from ouroboros.passes.pcode.characters import name_characters
from ouroboros.passes.pcode.entries import WAYS, entered_twice, single_entries
from ouroboros.passes.pcode.expressions import Expressions
from ouroboros.passes.pcode.late_reads import read_late
from ouroboros.passes.pcode.loop_tests import free_tests, restore
from ouroboros.passes.pcode.merge import Merge
from ouroboros.passes.pcode.simplify import simplify
from ouroboros.passes.pcode.statements import CALLS, Joined, fork_sides, is_held, real_places
from ouroboros.passes.pcode.stored import follow_stored
from ouroboros.passes.pcode.straighten import straighten
from ouroboros.passes.pcode.structuring import Structuring
from ouroboros.passes.pcode.unthread import spell_out, unthread

# How many loops of a function have each way tried.
TRIED = 3
# The passes that settle how many tests and jumps are left.
SETTLE = ("copies", "returns", "coalesce", "loops", "branches", "guards")


class PcodeRaiser(Expressions):
    """Builds the `clike` form of one function of p-code: of its blocks as they are, or when
    `nested` is set of the structured form that `merge` leaves."""

    def __init__(
        self, context: FunctionContext, function: func.FuncOp, nested: bool = False
    ) -> None:
        super().__init__(context)
        self.function = function
        self.nested = nested
        # The block that is all there is of the function, where one is.
        blocks = function.body.blocks
        self.only = blocks.first if len(blocks) == 1 else None

    def webs(self, ops: Sequence[Operation]) -> Joined:
        """What a value is handed on to is one variable with it, and has the sign it has. Those
        that `merge` made one have one name."""
        webs = Joined()
        for target, source in chain.from_iterable(map(handed_on, () if self.nested else ops)):
            if is_held(source):
                webs.join(self.sign_key(target), self.sign_key(source))
        return webs

    def remarks(self, asked: SSAValue) -> tuple[str, ...]:
        """After a fork the same code runs twice; the test tells which copy each side is."""
        forks = getattr(self.context.analysis.abi, "forks", ())
        return tuple(f"in the {side} process" for side in fork_sides(asked, forks) or ())

    def statement(self, op: Operation) -> None:
        if not self.is_statement(op):
            self.kept(op)  # most operations, and none of the classes asked about below
        elif isinstance(op, StoreOp):
            real = self.stores_real(op)
            read = self.real if real else self.value
            self.compute(
                lambda: self.assignment(
                    self.place(op.address, bits_of(op.value), real), read(op.value)
                )
            )
        elif isinstance(op, CALLS):
            self.called(op)
        elif isinstance(op, ReturnOp):
            self.returned(op)
        elif isinstance(op, BranchIndOp):
            label = {"label": StringAttr("")}
            target = self.expressed(partial(self.value, op.target))
            self.emit(clike.GotoOp(properties=label, regions=[target]))
        else:
            self.kept(op)

    def called(self, op: Operation) -> None:
        used = [result for result in op.results if result.uses]
        if not used:
            self.compute(partial(self.call, op))
            return
        place = self.variable(used[0])
        self.compute(lambda: self.assignment(place, self.fitted(self.call(op), clike.held(place))))
        for extra in used[1:]:
            block, value = self.built(partial(self.undefined, bits_of(extra)))
            self.assigned(self.variable(extra), block, value)

    def returned(self, op: ReturnOp) -> None:
        if not op.values:
            self.emit(clike.ReturnOp(regions=[Region()]))
        elif not self.unset(op.values[0]) or op.parent_block() is not self.only:
            # Nothing is said of a value nobody set, but where more follows the way out counts.
            read = self.value if op.returns_real is None else self.real
            self.emit(clike.ReturnOp(regions=[self.expressed(partial(read, op.values[0]))]))

    def copied(self, target: SSAValue, source: SSAValue) -> SSAValue:
        if isinstance(clike.held(self.variable(target)), clike.FloatType):
            return self.real(source)
        known = constant(source)
        if known is not None and self.is_signed(target):
            bits = bits_of(source)
            return self.const(known - (1 << bits) if known >> (bits - 1) else known, bits, True)
        return self.value(source)

    def returns(self, ops: Sequence[Operation]) -> Attribute:
        returned = next(
            (op.values[0] for op in ops if isinstance(op, ReturnOp) and op.values), None
        )
        if returned is None:
            return clike.VoidType()
        signature = self.context.notes.get("signature", {})
        if signature.get("returns_real"):
            return clike.FloatType.of(bits_of(returned))
        return clike.IntType.of(bits_of(returned), bool(signature.get("return_signed")))

    def raised(self) -> clike.FuncOp:
        region = self.function.body
        ops = ops_of(region)
        self.classify(ops)
        self.find_signs(ops)
        self.find_reals(ops, real_places(self.context))
        self.make_parameters(ops)
        statements = (
            Nested(self).statements(region) if self.nested else Shaper(self, region).statements()
        )
        return self.finished(statements, self.function.sym_name, self.returns(ops))


_NESTS = (clike.IfOp, clike.WhileOp, clike.DoOp, clike.ForOp, clike.SwitchOp)


def tangle(region: Region, depth: int = 0) -> tuple[int, int]:
    """How hard statements are to follow: one for each jump, and for each test and loop one
    and one more for each it stands in; and how many operations they are."""
    points = 0
    size = 0
    for op in chain.from_iterable(block.ops for block in region.blocks):
        size += 1
        deeper = isinstance(op, _NESTS)
        points += 1 + depth if deeper else isinstance(op, clike.GotoOp)
        for inner in op.regions:
            more = tangle(inner, depth + deeper)
            points, size = points + more[0], size + more[1]
    return points, size


def settled(made: clike.FuncOp, context: FunctionContext) -> tuple[int, int]:
    """The `tangle` of a function once the passes after this one had their go at it."""
    module = ModuleOp([made.clone()])
    apart = replace(context, notes=dict(context.notes))
    for name in SETTLE:
        registry.get("passes", name).apply(module, apart)
    return tangle(module.body)


def shaped(function: func.FuncOp, context: FunctionContext) -> clike.FuncOp | None:
    """The function with its blocks written as statements, or None where that is not done
    here. A loop entered in two places is given the one that leaves least to follow."""
    body = function.body
    simplify_regions([body])
    if any(isinstance(op, BranchIndOp) for op in body.walk()):
        return None
    straighten(body)
    told = follow_stored(body, context.analysis.program) | name_characters(body)
    if told | answer_tests(body) | spell_out(body):
        simplify(body)
        straighten(body)
    while unthread(body):
        straighten(body)
    if entered_twice(body) is None:
        return written(function, [], context)
    asked = single_entries(function.clone().body) or 0
    plan: list[int] = []
    best = written(function.clone(), plan, context)
    for _ in range(min(asked, TRIED)):
        tried = [(best, 0)]
        tried += [(written(function.clone(), [*plan, way], context), way) for way in range(1, WAYS)]
        found = [(made, way) for made, way in tried if made is not None]
        if not found:
            return None
        best, way = min(found, key=lambda each: settled(each[0], context))
        plan.append(way)
    return best


def written(
    function: func.FuncOp, plan: Sequence[int], context: FunctionContext
) -> clike.FuncOp | None:
    """The function as statements, each loop entered in two places given one by `plan`."""
    body = function.body
    if single_entries(body, plan) is None:
        return None
    restore(body)
    free_tests(body)
    read_late(body, context.analysis.program)
    try:
        return PcodeRaiser(context, function).raised()
    except Unshaped:
        return None


@register_pass
class RaiseToC:
    """Raises a function to the `clike` dialect."""

    name = "to_clike"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, func.FuncOp))
        raised = shaped(function, context)
        if raised is None:
            Structuring().apply(module, context)
            Merge().apply(module, context)
            raised = PcodeRaiser(context, function, nested=True).raised()
        block = module.body.block
        block.insert_op_before(raised, function)
        block.erase_op(function, safe_erase=False)
