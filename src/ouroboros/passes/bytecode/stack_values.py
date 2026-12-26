"""Follows a stack machine's operand stack, so each instruction names the values it uses.

Bytecode as lifted says only which instruction comes next. Here each block is
walked with a stack of values: an instruction takes its operands off, and what
it puts back is its result. Instructions that only rearrange the stack (`dup`,
`swap`) then say nothing more and are dropped; the rearrangement is in who
uses which value.

How many values an instruction takes and what it gives is a table for each
machine: `jvm_effects.py` for Java and `python_effects.py` for Python.
"""

from __future__ import annotations

from collections.abc import Callable

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects.bytecode import (
    JvmFlow,
    JvmInstruction,
    PythonFlow,
    PythonInstruction,
    StackFlow,
    StackInstruction,
    ValueType,
)
from ouroboros.passes.bytecode.jvm_effects import OBJECT, jvm_effect
from ouroboros.passes.bytecode.python_effects import PYTHON, python_effect
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.graph.dominance import successors

# Instructions that only rearrange the stack.
SHUFFLES = ("dup", "dup_x1", "dup_x2", "dup2", "dup2_x1", "dup2_x2", "swap", "COPY", "SWAP")
# The value a handler block starts with: what was thrown.
CAUGHT = "caught"
# Made-up instructions for a value that stays on the stack from one block to
# the next: `keep N` leaves it in place N, `kept N` finds it there.
KEEP = "keep"
KEPT = "kept"
PLAIN: dict[type[StackInstruction], type[StackInstruction]] = {
    JvmInstruction: JvmInstruction,
    JvmFlow: JvmInstruction,
    PythonInstruction: PythonInstruction,
    PythonFlow: PythonInstruction,
}
# What the handler Python adds to every generator and coroutine looks like.
GENERATOR_GUARD = ("CALL_INTRINSIC_1 INTRINSIC_STOPITERATION_ERROR", "RERAISE 1")


class Unvalued(Exception):
    """The stack of a function could not be followed; the message says where and why."""


def _jvm(mnemonic: str, argument: str) -> tuple[int, list[str]]:
    takes, gives = jvm_effect(mnemonic, argument)
    return takes, [] if gives is None else [gives]


def _python(mnemonic: str, argument: str) -> tuple[int, list[str]]:
    takes, gives = python_effect(mnemonic, argument)
    return takes, [PYTHON] * gives


type Effect = Callable[[str, str], tuple[int, list[str]]]
EFFECTS: dict[str, Effect] = {"jvm": _jvm, "python": _python}


def _kind(value: SSAValue) -> str:
    kind = value.type
    return kind.descriptor.data if isinstance(kind, ValueType) else OBJECT


def _wide(value: SSAValue) -> bool:
    """Whether a value takes two places on Java's stack: a long or a double."""
    kind = value.type
    return isinstance(kind, ValueType) and kind.descriptor.data in ("J", "D")


def _group(stack: list[SSAValue], below: int) -> int:
    """How many values make up the two stack places that end `below` places from the top."""
    top = stack[len(stack) - 1 - below]
    return 1 if _wide(top) else 2


def _shuffle(mnemonic: str, stack: list[SSAValue], argument: str = "") -> None:
    """Rearrange `stack` as a stack instruction does. Java's count places, not values."""
    if mnemonic in ("COPY", "SWAP"):
        depth = int(argument)
        if not 0 < depth <= len(stack):
            raise LookupError("reaches below the stack")
        if mnemonic == "COPY":
            stack.append(stack[-depth])
        else:
            stack[-1], stack[-depth] = stack[-depth], stack[-1]
        return
    if mnemonic == "swap":
        stack[-2:] = stack[-1], stack[-2]
        return
    # What is copied, and how far below itself the copy goes.
    copied = 1 if mnemonic in ("dup", "dup_x1", "dup_x2") else _group(stack, 0)
    under = 0
    if mnemonic.endswith("_x1"):
        under = 1
    elif mnemonic.endswith("_x2"):
        under = _group(stack, copied)
    if len(stack) < copied + under:
        raise LookupError("needs more values than the stack holds")
    stack[len(stack) - copied - under : len(stack) - copied - under] = stack[-copied:]


def _found(block: Block, entry: list[str], handler: bool) -> list[SSAValue]:
    """What a block finds on the stack, as given by made-up instructions at its start."""
    first = block.first_op
    assert isinstance(first, StackInstruction)
    found = [(f"{KEPT} {place}", kind) for place, kind in enumerate(entry)]
    if handler:
        found.append((CAUGHT, "Ljava/lang/Throwable;"))
    made = [PLAIN[type(first)](text, first.offset.data, gives=kind) for text, kind in found]
    Rewriter.insert_op(made, InsertPoint.before(first))
    return [op.outs[0] for op in made]


def _step(op: StackInstruction, stack: list[SSAValue], effect: Effect) -> None:
    """Have an instruction name the values it takes off the stack, and put there what it gives."""
    mnemonic, argument = op.mnemonic.data, op.argument.data
    if mnemonic in SHUFFLES:
        _shuffle(mnemonic, stack, argument)
        Rewriter.erase_op(op)
        return
    takes, gives = (_group(stack, 0), []) if mnemonic == "pop2" else effect(mnemonic, argument)
    if takes > len(stack):
        raise LookupError(f"takes {takes} values where the stack holds {len(stack)}")
    at = len(stack) - takes
    made = type(op)(op.text, op.offset.data, list(op.successors), stack[at:], gives)
    Rewriter.replace_op(op, made, [])
    stack[at:] = made.results


def _left(block: Block, stack: list[SSAValue]) -> None:
    """Keep what is on the stack for the next block, by instructions put before the last."""
    last = block.last_op
    assert isinstance(last, StackFlow)
    for place, value in enumerate(stack):
        owner = value.owner
        # A value the block found in this place and never moved is already there; one the last
        # instruction itself gives is for whoever prints that instruction to put there.
        found = isinstance(owner, StackInstruction) and owner.text == f"{KEPT} {place}"
        if owner is not last and not found:
            keep = PLAIN[type(last)](f"{KEEP} {place}", last.offset.data, args=[value])
            Rewriter.insert_op(keep, InsertPoint.before(last))


def follow(block: Block, effect: Effect, entry: list[str], handler: bool) -> list[str]:
    """Rewrite the instructions of `block` to name the values they take and give. `entry` is the
    type of each value the block finds on the stack; that of each it leaves there is returned."""
    ops = [op for op in block.ops if isinstance(op, StackInstruction)]
    stack = _found(block, entry, handler)
    for op in ops:
        try:
            _step(op, stack, effect)
        except LookupError as why:
            raise Unvalued(f"`{op.text}` at {op.offset.data}: {why}") from None
    _left(block, stack)
    return [_kind(value) for value in stack]


def _handlers(body: Region) -> list[Block]:
    """The blocks that handle an exception, which nothing jumps to: the table that says what each
    of them guards is not read."""
    reached = {dest for op in body.walk() for dest in op.successors}
    return [block for block in list(body.blocks)[1:] if block not in reached]


def _unguarded(body: Region) -> None:
    """Drop the handler that Python itself adds to every generator. What any other finds on the
    stack is in a table that is not read."""
    for block in _handlers(body):
        ops = tuple(op.text for op in block.ops if isinstance(op, StackInstruction))
        if ops != GENERATOR_GUARD:
            raise Unvalued("it handles exceptions, and Python's handlers are not followed yet")
        body.detach_block(block)


def to_values(module: ModuleOp, frontend: str) -> None:
    """Follow the operand stack of the one function in `module`. Raises `Unvalued`."""
    if frontend not in EFFECTS:
        raise Unvalued(f"the stack of {frontend} bytecode is not followed yet")
    body = body_of(module)
    if frontend == "python":
        _unguarded(body)
    handlers = _handlers(body)
    entry: dict[Block, list[str]] = {block: [] for block in (body.blocks[0], *handlers)}
    work, done = list(entry), set[Block]()
    while work:
        block = work.pop()
        if block in done:
            continue
        done.add(block)
        left = follow(block, EFFECTS[frontend], entry[block], block in handlers)
        if any(len(entry.setdefault(dest, left)) != len(left) for dest in successors(block)):
            raise Unvalued("two ways into a block leave stacks of different heights")
        work += successors(block)


@register_pass
class StackValues:
    name = "stack_values"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        to_values(module, context.analysis.frontend)
