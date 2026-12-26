"""Gives `main` the parameters C's standard gives it, by the names C programs have for them."""

from __future__ import annotations

import typing

from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.ir import Attribute, Operation, SSAValue, Use
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import emptied
from ouroboros.passes.clike.expressions import drop, handed_on, user
from ouroboros.passes.clike.statements import stands_alone
from ouroboros.passes.context import FunctionContext

# What C's standard gives `main`: `int main(int argc, char **argv)`, and `envp` after
# them where a system passes the environment too.
MAIN = ("argc", "argv", "envp")
# ponytail: `char` is taken as signed, as x86 has it; `handed_on` lets no character be
# read in `main`, so its sign is never asked.
STRINGS = clike.PointerType(
    clike.PointerType(clike.NamedType(StringAttr("char"), clike.IntType.of(8, True)))
)


def indexed(use: Use) -> bool:
    """Whether a read of `argv` is handed on, or indexes it only for a string handed on."""
    op = use.operation
    if isinstance(op, clike.CallOp | clike.CastOp):
        return True
    if not isinstance(op, clike.DerefOp) and not (
        isinstance(op, clike.SubscriptOp) and use.index == 0
    ):
        return False
    reads = [element.operation for element in op.results[0].uses]
    return all(isinstance(read, clike.ReadOp) and handed_on(read.result) for read in reads)


def strings(place: SSAValue, word: int) -> bool:
    """Whether a parameter can be `argv` as written: unused, or a number of a pointer's
    width or a pointer to one, only read, and each read handed on or indexed."""
    if not place.uses:
        return True
    kind = clike.held(place)
    element = kind.pointee if isinstance(kind, clike.PointerType) else kind
    if not isinstance(element, clike.IntType) or element.bits.data != word * 8:
        return False
    reads = [use.operation for use in place.uses]
    if not all(isinstance(read, clike.ReadOp) for read in reads):
        return False
    return all(indexed(use) for read in reads for use in read.results[0].uses)


def reads_retyped(place: SSAValue, kind: Attribute) -> list[SSAValue]:
    """A place that only reads read made to hold `kind`, and its reads, of that type."""
    made = Rewriter.replace_value_with_new_type(place, clike.LValueType(kind))
    reads = [use.operation for use in list(made.uses)]
    return [Rewriter.replace_value_with_new_type(read.results[0], kind) for read in reads]


def counts(place: SSAValue) -> bool:
    """Whether a parameter can be `argc` as written: unused, a signed number of 32 bits, or
    an unsigned one that is only read, as it is never negative."""
    held = clike.held(place)
    if not place.uses or held == clike.INT.canonical:
        return True
    return held == clike.IntType.of(32) and all(
        isinstance(use.operation, clike.ReadOp) for use in place.uses
    )


def retyped_count(place: SSAValue) -> None:
    """`argc` made an `int`, with its reads."""
    param = place.owner
    assert isinstance(param, clike.ParamOp)
    if clike.held(place) != clike.INT.canonical:
        reads_retyped(place, clike.INT.canonical)
    # Each new type is a new value, which the reads follow.
    Rewriter.replace_value_with_new_type(param.result, clike.LValueType(clike.INT))


def retyped_strings(place: SSAValue) -> None:
    """`argv` made a `char **`, with its reads and the strings read through them."""
    for use in [use for read in reads_retyped(place, STRINGS) for use in read.uses]:
        if isinstance(use.operation, clike.DerefOp | clike.SubscriptOp):
            reads_retyped(use.operation.results[0], STRINGS.pointee)


def passes_on(reader: Operation | None, value: SSAValue, called: tuple[str, int]) -> bool:
    """Whether what reads `value` copies it to a variable, or is a call of the function
    `called` names that takes it as its last argument, of that number."""
    if isinstance(reader, clike.CallOp):
        name, index = called
        own = reader.callee is not None and reader.callee.data == name
        return own and reader.arguments[index:] == (value,)
    if not isinstance(reader, clike.AssignOp) or reader.op.data or not stands_alone(reader):
        return False
    return isinstance(reader.place.owner, clike.LocalOp)


def reading(op: Operation, called: tuple[str, int]) -> Operation | None:
    """What a use of a variable comes to: what sets it, or what only passes on what it
    holds. None for anything else."""
    if isinstance(op, clike.AssignOp) and not op.op.data and stands_alone(op):
        return op
    reader = user(op.result) if isinstance(op, clike.ReadOp) else None
    return reader if reader and passes_on(reader, op.results[0], called) else None


def only_passed_on(param: clike.ParamOp, called: tuple[str, int]) -> list[Operation]:
    """The calls and copies that read a parameter and the variables that hold nothing else,
    where nothing else reads them."""
    places: dict[SSAValue, None] = {param.result: None}
    found: dict[Operation, None] = {}
    work = [param.result.uses]
    for uses in work:
        readers = [reading(use.operation, called) for use in uses]
        kept = [reader for reader in readers if reader is not None]
        if len(kept) < len(readers):
            return []
        found.update(dict.fromkeys(kept))
        new = {op.place: None for op in kept if isinstance(op, clike.AssignOp)}
        work += [place.uses for place in new if place not in places]
        places.update(new)
    sets = [op.value.owner for op in found if isinstance(op, clike.AssignOp)]
    alone = all(isinstance(op, clike.ReadOp) and op.place in places for op in sets)
    return list(found) if alone else []


def without(op: Operation, index: int) -> None:
    """Take the last argument, `index`, from a call, or take a copy out."""
    if isinstance(op, clike.CallOp):
        given = op.arguments[index]
        op.set_operands(op.arguments[:index])
        drop(given)
        return
    setting = op.parent_op()
    assert setting is not None
    block = setting.parent_block()
    Rewriter.erase_op(setting)
    emptied(block)


def taken_away(function: clike.FuncOp) -> None:
    """Take what a function only hands on to itself, and so nothing ever reads, from the end
    of what it takes."""
    params = [op for op in function.body.block.ops if isinstance(op, clike.ParamOp)]
    for index, param in reversed(list(enumerate(params))):
        readers = only_passed_on(param, (function.sym_name.data, index))
        if not readers:
            return
        copies = {op.place.owner: None for op in readers if isinstance(op, clike.AssignOp)}
        for op in readers:
            without(op, index)
        for held in (*copies, param):
            Rewriter.erase_op(typing.cast(Operation, held))


@register_pass
class Main:
    """Gives `main` the parameters C's standard gives it, named as C programs name them:
    `int main(int argc, char **argv)`. `argc` is an `int`, and `argv` and `envp` are
    `char **`, where nothing tells otherwise; a name the function already reads is not
    taken."""

    name = "c_main"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, clike.FuncOp))
        if function.sym_name.data != "main":
            return
        taken_away(function)
        if isinstance(function.returns, clike.IntType):
            function.properties["returns"] = clike.INT
        taken = {op.text.data for op in function.walk() if isinstance(op, clike.NameOp)}
        params = [op for op in function.body.block.ops if isinstance(op, clike.ParamOp)]
        for param, name in zip(params, MAIN, strict=False):
            if name in taken:
                continue
            param.properties["sym_name"] = StringAttr(name)
            place = param.result
            if name == "argc" and counts(place):
                retyped_count(place)
            elif name != "argc" and strings(place, context.analysis.pointer_size):
                retyped_strings(place)
