"""Raises a Java method's bytecode to the `clike` dialect, the syntax tree of C's family.

The operand stack is followed first (`stack_values.py`), then the blocks are ended as those of
every front end are (`jvm_blocks.py`), the variables that share a local are told apart
(`jvm_locals.py`) and given types (`jvm_kinds.py`), and it is settled which values are written
where they are read (`in_place.py`). What is left is what each instruction is written as: here
those that do something, and in `jvm_expressions.py` those that work something out.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial

from xdsl.dialects import func
from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.core.registry import PluginError, register_pass
from ouroboros.dialects import clike
from ouroboros.dialects.bytecode import JvmAskOp, StackInstruction
from ouroboros.passes.bytecode.in_place import InPlace
from ouroboros.passes.bytecode.jvm_blocks import to_branches
from ouroboros.passes.bytecode.jvm_effects import returned
from ouroboros.passes.bytecode.jvm_expressions import (
    COMPARES,
    DOES,
    INVOKES,
    TESTS,
    JvmExpressions,
    family,
)
from ouroboros.passes.bytecode.jvm_kinds import Kinds
from ouroboros.passes.bytecode.jvm_locals import Locals, plain
from ouroboros.passes.bytecode.jvm_types import Method, typed
from ouroboros.passes.bytecode.stack_values import CAUGHT, Unvalued, to_values
from ouroboros.passes.clike.raiser import prepend
from ouroboros.passes.clike.structure import Shaper, Unshaped
from ouroboros.passes.context import FunctionContext


class JvmRaiser(JvmExpressions):
    """Builds the `clike` form of one method."""

    # Tests

    def compared(self, op: JvmAskOp) -> StackInstruction | None:
        """The instruction whose three-way answer a test is on, where that is written in place."""
        made = op.args[0].owner
        inside = op.args[0] in self.inline and isinstance(made, StackInstruction)
        return made if inside and plain(made)[0] in COMPARES else None

    def condition(self, value: SSAValue, negate: bool = False) -> SSAValue:
        op = value.owner
        assert isinstance(op, JvmAskOp)
        test = op.mnemonic.data
        symbol = TESTS[test.removeprefix("if_icmp").removeprefix("if_acmp").removeprefix("if")]
        between = self.compared(op)
        if between is not None:
            return self.ordered(between, symbol, negate)
        kind = self.kind_of(op.args[0])
        left = self.value(op.args[0])
        right = self.taken_as(op.args[1], kind) if len(op.args) > 1 else self.nothing(kind)
        return self.binary(clike.OPPOSITE[symbol] if negate else symbol, left, right, clike.BOOL)

    def ordered(self, op: StackInstruction, symbol: str, negate: bool) -> SSAValue:
        """A test on what comparing two numbers of 64 bits, or two floating-point ones, gives.
        Where that holds for a number that is none too, it is that the opposite does not."""
        name = plain(op)[0]
        if symbol in COMPARES[name][1]:
            symbol, negate = clike.OPPOSITE[symbol], not negate
        real = name != "lcmp"
        turns = negate and symbol not in ("==", "!=")
        if negate and not turns:
            symbol = clike.OPPOSITE[symbol]
        sides = [self.value(side) for side in op.args]
        made = self.binary(symbol, *sides, clike.BOOL, floating=real)
        return self.unary("!", made) if turns else made

    def remarks(self, asked: SSAValue) -> tuple[str, ...]:
        op = asked.owner
        found = op.args[0].owner if isinstance(op, JvmAskOp) else None
        if isinstance(found, StackInstruction) and found.mnemonic.data == CAUGHT:
            return ("a handler; what it guards is not read",)
        return ()

    # Statements

    def is_statement(self, op: Operation) -> bool:
        if not isinstance(op, StackInstruction):
            return False
        return not op.outs or (family(op) in DOES and not op.outs[0].uses)

    def statement(self, op: Operation) -> None:
        if not self.is_statement(op):
            self.kept(op)
            return
        assert isinstance(op, StackInstruction)
        if op.mnemonic.data in INVOKES or op.outs:
            self.compute(partial(self.written, op))
        else:
            self.method_for("s", op)(op)

    def put(self, place: Callable[[], SSAValue], value: SSAValue) -> None:
        """A statement that sets a place, worked out before the value it is set to."""

        def made() -> SSAValue:
            into = place()
            return self.assignment(into, self.taken_as(value, clike.held(into)))

        self.compute(made)

    def s_nop(self, op: StackInstruction) -> None:
        """Nothing is written."""

    def s_store(self, op: StackInstruction) -> None:
        self.put(partial(self.slot, op), op.args[0])

    def s_iinc(self, op: StackInstruction) -> None:
        place, step = self.slot(op), int(op.argument.data.split()[1])

        def made() -> SSAValue:
            by = self.const(abs(step), 32, True)
            kind = clike.held(place)
            return self.assignment(
                place, self.binary("+" if step >= 0 else "-", self.read(place), by, kind)
            )

        self.compute(made)

    def s_putfield(self, op: StackInstruction) -> None:
        self.put(partial(self.field, op), op.args[-1])

    s_putstatic = s_putfield

    def s_astore(self, op: StackInstruction) -> None:
        self.put(partial(self.element, op), op.args[2])

    def s_pop(self, op: StackInstruction) -> None:
        """What is not asked for is worked out for what it does, if that is anything."""
        # ponytail: reading a field of no object throws, and that is not shown.
        for value in op.args:
            made = value.owner
            if value in self.inline and isinstance(made, StackInstruction) and family(made) in DOES:
                self.compute(partial(self.value, value))

    s_pop2 = s_pop

    def s_monitorenter(self, op: StackInstruction) -> None:
        self.compute(lambda: self.invoke(op.mnemonic.data, [self.value(op.args[0])], VOID))

    s_monitorexit = s_monitorenter

    def s_return(self, op: StackInstruction) -> None:
        kind = typed(returned(self.method.descriptor) or "V")
        made = self.expressed(partial(self.taken_as, op.args[0], kind)) if op.args else Region()
        self.emit(clike.ReturnOp(regions=[made]))

    def s_athrow(self, op: StackInstruction) -> None:
        self.emit(clike.ThrowOp(regions=[self.expressed(partial(self.value, op.args[0]))]))


VOID: Attribute = typed("V")
UNREAD = "an `invokedynamic` is shown by the name it asks for; what it binds to is not read"


def in_branches(module: ModuleOp, body: Region, context: FunctionContext) -> dict[Block, Block]:
    """Follow the stack of a method and have its blocks end in branches; what handles an
    exception is given as `to_branches` gives it."""
    program, entry = context.analysis.program, context.entry
    rows = program.spans(entry)
    at = {start - entry: block for (start, _), block in zip(rows, body.blocks, strict=True)}
    to_values(module, context.analysis.frontend)
    return to_branches(body, program.read(entry, rows[-1][1] - entry), at)


def raised(method: Method, body: Region, handlers: Mapping[Block, Block]) -> clike.FuncOp:
    """A method as a function of the tree, from its blocks and those that handle an exception,
    each with the block it is gone to from."""
    gives = returned(method.descriptor) or "V"
    variables = Locals(body, method.given, handlers)
    raiser = JvmRaiser(method, variables, Kinds(body, variables, gives))
    raiser.make_parameters()
    places = InPlace(raiser.touch, raiser.free)
    for block in body.blocks:
        places.block(block)
    raiser.inline = places.inline
    statements = Shaper(raiser, body).statements()
    if any("invokedynamic" in op.text for op in body.walk() if isinstance(op, StackInstruction)):
        prepend(statements, clike.CommentOp(properties={"text": StringAttr(UNREAD)}))
    return raiser.finished(statements, StringAttr(method.name), typed(gives))


@register_pass
class RaiseMethod:
    """Raises a Java method to the `clike` dialect."""

    name = "jvm_to_clike"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next((op for op in module.ops if isinstance(op, func.FuncOp)), None)
        if function is None:
            return  # Java source comes as a tree
        try:
            handlers = in_branches(module, function.body, context)
            made = raised(Method.of(context), function.body, handlers)
        except (Unvalued, Unshaped) as why:
            raise PluginError(f"cannot be printed as Java yet: {why}") from None
        module.body.block.insert_op_before(made, function)
        module.body.block.erase_op(function, safe_erase=False)
