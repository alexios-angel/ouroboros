"""Follows a stack machine's operand stack, so each instruction names the values it uses.

Bytecode as lifted says only which instruction comes next. Here each block is
walked with a stack of values: an instruction takes its operands off, and what
it puts back is its result. Instructions that only rearrange the stack (`dup`,
`swap`) then say nothing more and are dropped; the rearrangement is in who
uses which value.

How many values an instruction takes and what it gives is a table for each
machine. The Java table is here, read off the Java Virtual Machine
Specification, chapter 6.
"""

from __future__ import annotations

from collections.abc import Callable

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects.bytecode import (
    JvmFlow,
    JvmInstruction,
    StackFlow,
    StackInstruction,
    ValueType,
)
from ouroboros.passes.context import FunctionContext, body_of

OBJECT = "Ljava/lang/Object;"
STRING = "Ljava/lang/String;"
# The letter an instruction's name starts with, and the type it works on.
KINDS = {"i": "I", "l": "J", "f": "F", "d": "D", "a": OBJECT, "b": "I", "c": "I", "s": "I"}
ARITHMETIC = ("add", "sub", "mul", "div", "rem", "shl", "shr", "ushr", "and", "or", "xor")
# Instructions that only rearrange the stack.
SHUFFLES = ("dup", "dup_x1", "dup_x2", "dup2", "dup2_x1", "dup2_x2", "swap")
# The value a handler block starts with: what was thrown.
CAUGHT = "caught"
# Made-up instructions for a value that stays on the stack from one block to
# the next: `keep N` leaves it in place N, `kept N` finds it there.
KEEP = "keep"
KEPT = "kept"
PLAIN: dict[type[StackInstruction], type[StackInstruction]] = {
    JvmInstruction: JvmInstruction,
    JvmFlow: JvmInstruction,
}


class Unvalued(Exception):
    """The stack of a function could not be followed; the message says where and why."""


def parameters(descriptor: str) -> list[str]:
    """The type of each parameter in a method descriptor such as `(I[JLjava/lang/String;)V`."""
    found, at = [], 1
    while descriptor[at] != ")":
        start = at
        while descriptor[at] == "[":
            at += 1
        at = descriptor.index(";", at) + 1 if descriptor[at] == "L" else at + 1
        found.append(descriptor[start:at])
    return found


def returned(descriptor: str) -> str | None:
    """What a method descriptor says comes back; None for nothing."""
    back = descriptor[descriptor.index(")") + 1 :]
    return None if back == "V" else back


def jvm_effect(mnemonic: str, argument: str) -> tuple[int, str | None]:
    """How many values a Java instruction takes off the stack, and the type of what it puts on."""
    kind = KINDS.get(mnemonic[:1], OBJECT)
    described = argument.rpartition(":")[2]
    match mnemonic:
        case "nop" | "goto" | "goto_w" | "iinc" | "return" | "":
            return 0, None
        case "aconst_null" | "new":
            return 0, f"L{argument};" if mnemonic == "new" else OBJECT
        case "bipush" | "sipush":
            return 0, "I"
        case "ldc" | "ldc_w" | "ldc2_w":
            if argument.startswith('"'):
                return 0, STRING
            if not (argument.lstrip("-")[:1].isdigit() or argument in ("nan", "inf", "-inf")):
                return 0, OBJECT
            real = any(c in argument for c in ".en")
            return 0, ("JD" if mnemonic == "ldc2_w" else "IF")[real]
        case "getstatic" | "getfield":
            return int(mnemonic == "getfield"), described
        case "putstatic" | "putfield":
            return 1 + int(mnemonic == "putfield"), None
        case _ if mnemonic.startswith("invoke"):
            receiver = mnemonic not in ("invokestatic", "invokedynamic")
            return len(parameters(described)) + receiver, returned(described)
        case "newarray" | "anewarray":
            return 1, "[" + (f"L{argument};" if mnemonic == "anewarray" else argument)
        case "multianewarray":
            name, _, dimensions = argument.rpartition(" ")
            return int(dimensions), name
        case "arraylength" | "instanceof" | "lcmp" | "fcmpl" | "fcmpg" | "dcmpl" | "dcmpg":
            return 1 if mnemonic in ("arraylength", "instanceof") else 2, "I"
        case "checkcast":
            return 1, argument if argument.startswith("[") else f"L{argument};"
        case "athrow" | "monitorenter" | "monitorexit" | "tableswitch" | "lookupswitch":
            return 1, None
        case "ifnull" | "ifnonnull" | "pop":
            return 1, None
        case "jsr" | "jsr_w" | "ret":
            raise Unvalued(f"`{mnemonic}` (a subroutine inside a method) is not followed")
    if mnemonic.startswith("if_"):
        return 2, None
    if mnemonic.startswith("if"):
        return 1, None
    if "const_" in mnemonic:
        return 0, kind
    if len(mnemonic) == 3 and mnemonic[1] == "2":
        return 1, KINDS[mnemonic[2]]
    rest = mnemonic[1:].split("_")[0]
    if rest == "load":
        return 0, kind
    if rest == "store":
        return 1, None
    if rest == "aload":
        return 2, kind
    if rest == "astore":
        return 3, None
    if rest == "return":
        return 1, None
    if rest == "neg":
        return 1, kind
    if rest in ARITHMETIC:
        return 2, kind
    raise Unvalued(f"`{mnemonic}` is not an instruction this table knows")


type Effect = Callable[[str, str], tuple[int, str | None]]
EFFECTS: dict[str, Effect] = {"jvm": jvm_effect}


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


def _shuffle(mnemonic: str, stack: list[SSAValue]) -> None:
    """Rearrange `stack` as a Java stack instruction does, in places not values."""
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
        raise Unvalued(f"`{mnemonic}` needs more values than the stack holds")
    stack[len(stack) - copied - under : len(stack) - copied - under] = stack[-copied:]


def follow(block: Block, effect: Effect, entry: list[str], handler: bool) -> list[str]:
    """Rewrite the instructions of `block` to name the values they take and give.

    `entry` is the type of each value the block finds on the stack. What it
    leaves there for the next block is returned, and stored by `keep`
    instructions put before the block's last one.
    """
    stack: list[SSAValue] = []
    first = block.first_op
    assert isinstance(first, StackInstruction)
    plain = PLAIN[type(first)]
    found = [(f"{KEPT} {place}", kind) for place, kind in enumerate(entry)]
    if handler:
        found.append((CAUGHT, "Ljava/lang/Throwable;"))
    for text, kind in found:
        made = plain(text, first.offset.data, gives=kind)
        Rewriter.insert_op(made, InsertPoint.before(first))
        stack.append(made.outs[0])
    for op in list(block.ops):
        if not isinstance(op, StackInstruction) or op.mnemonic.data in (CAUGHT, KEPT):
            continue
        mnemonic = op.mnemonic.data.removeprefix("wide ")
        where = f"at {op.offset.data}"
        if mnemonic in SHUFFLES:
            _shuffle(mnemonic, stack)
            Rewriter.erase_op(op)
            continue
        if mnemonic == "pop2":
            takes, gives = (1 if _wide(stack[-1]) else 2) if stack else 1, None
        else:
            takes, gives = effect(mnemonic, op.argument.data)
        if takes > len(stack):
            raise Unvalued(
                f"`{op.text}` {where} takes {takes} values; the stack holds {len(stack)}"
            )
        args = stack[len(stack) - takes :]
        del stack[len(stack) - takes :]
        made = type(op)(op.text, op.offset.data, list(op.successors), args, gives)
        Rewriter.replace_op(op, made, [])
        stack.extend(made.results)
    last = block.last_op
    assert isinstance(last, StackFlow)
    for place, value in enumerate(stack):
        owner = value.owner
        # A value the block found in this place and never moved is already there.
        if isinstance(owner, StackInstruction) and owner.text == f"{KEPT} {place}":
            continue
        keep = plain(f"{KEEP} {place}", last.offset.data, args=[value])
        Rewriter.insert_op(keep, InsertPoint.before(last))
    return [_kind(value) for value in stack]


def to_values(module: ModuleOp, frontend: str) -> None:
    """Follow the operand stack of the one function in `module`. Raises `Unvalued`."""
    if frontend not in EFFECTS:
        raise Unvalued(f"the stack of {frontend} bytecode is not followed yet")
    blocks = list(body_of(module).blocks)
    reached = {dest for block in blocks for op in block.ops for dest in op.successors}
    # Nothing jumps to a handler; the table that says what it guards is not read.
    handlers = {block for block in blocks[1:] if block not in reached}
    entry: dict[Block, list[str]] = {block: [] for block in (blocks[0], *handlers)}
    work, done = list(entry), set[Block]()
    while work:
        block = work.pop()
        if block in done:
            continue
        done.add(block)
        left = follow(block, EFFECTS[frontend], entry[block], block in handlers)
        last = block.last_op
        assert last is not None
        for dest in last.successors:
            if len(entry.setdefault(dest, left)) != len(left):
                raise Unvalued("two ways into a block leave stacks of different heights")
            work.append(dest)


@register_pass
class StackValues:
    name = "stack_values"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        to_values(module, context.analysis.frontend)
