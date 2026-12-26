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
from functools import lru_cache

from lark import Tree
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.core.grammar import compiled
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
from ouroboros.passes.context import FunctionContext, body_of

OBJECT = "Ljava/lang/Object;"
STRING = "Ljava/lang/String;"
# The letter an instruction's name starts with, and the type it works on.
KINDS = {"i": "I", "l": "J", "f": "F", "d": "D", "a": OBJECT, "b": "I", "c": "I", "s": "I"}
# The letter a descriptor has for each type that is none of an object, by Java's word for it.
PRIMITIVE = {
    "boolean": "Z", "byte": "B", "char": "C", "short": "S", "int": "I", "long": "J",
    "float": "F", "double": "D", "void": "V",
}  # fmt: skip
ARITHMETIC = ("add", "sub", "mul", "div", "rem", "shl", "shr", "ushr", "and", "or", "xor")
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


# A method descriptor, as the Java virtual machine's specification writes it.
DESCRIPTOR = compiled(
    r"""
    start: "(" field* ")" (field | VOID)
    field: ARRAY* (BASE | "L" CLASS ";")
    ARRAY: "["
    BASE: "B" | "C" | "D" | "F" | "I" | "J" | "S" | "Z"
    VOID: "V"
    // A class's name runs to its semicolon; lark has no built-in for "any character but".
    CLASS: /[^;\[.]+/
    """,
    propagate_positions=True,
)


@lru_cache(maxsize=512)
def _fields(descriptor: str) -> tuple[tuple[str, ...], str | None]:
    """The text of each parameter's type, and of what comes back (None for nothing)."""
    *taken, back = DESCRIPTOR.parse(descriptor).children
    texts = [
        descriptor[field.meta.start_pos : field.meta.end_pos]
        for field in (*taken, back)
        if isinstance(field, Tree)
    ]
    return (tuple(texts[: len(taken)]), texts[-1] if isinstance(back, Tree) else None)


def parameters(descriptor: str) -> list[str]:
    """The type of each parameter in a method descriptor such as `(I[JLjava/lang/String;)V`."""
    return list(_fields(descriptor)[0])


def returned(descriptor: str) -> str | None:
    """What a method descriptor says comes back; None for nothing."""
    return _fields(descriptor)[1]


def of_class(name: str) -> str:
    """The descriptor of the class an instruction names; that of an array is its name."""
    return name if name.startswith("[") else f"L{name};"


def constant(mnemonic: str, argument: str) -> str:
    """The type of what a `ldc` puts on the stack, by how the loader writes it."""
    if argument.startswith('"'):
        return STRING
    if argument.startswith(("(", "handle ", "dynamic ")):
        return OBJECT
    if not (argument.lstrip("-")[:1].isdigit() or argument in ("nan", "inf", "-inf")):
        return "Ljava/lang/Class;"
    real = any(c in argument for c in ".en")
    return ("JD" if mnemonic == "ldc2_w" else "IF")[real]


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
            return 0, constant(mnemonic, argument)
        case "getstatic" | "getfield":
            return int(mnemonic == "getfield"), described
        case "putstatic" | "putfield":
            return 1 + int(mnemonic == "putfield"), None
        case _ if mnemonic.startswith("invoke"):
            receiver = mnemonic not in ("invokestatic", "invokedynamic")
            return len(parameters(described)) + receiver, returned(described)
        case "newarray" | "anewarray":
            return 1, "[" + (PRIMITIVE.get(argument) or of_class(argument))
        case "multianewarray":
            name, _, dimensions = argument.rpartition(" ")
            return int(dimensions), name
        case "arraylength" | "instanceof" | "lcmp" | "fcmpl" | "fcmpg" | "dcmpl" | "dcmpg":
            return 1 if mnemonic in ("arraylength", "instanceof") else 2, "I"
        case "checkcast":
            return 1, of_class(argument)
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


# What Python's values are called where a type is wanted: it has one kind.
PYTHON = "object"
# Python instructions that push or pop nothing.
PY_NOTHING = (
    "RESUME", "NOP", "NOT_TAKEN", "CACHE", "COPY_FREE_VARS", "MAKE_CELL", "SETUP_ANNOTATIONS",
    "JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT", "EXTENDED_ARG",
    "DELETE_FAST", "DELETE_NAME", "DELETE_GLOBAL", "DELETE_DEREF", "",
)  # fmt: skip
# How many values each of the others takes and gives, where its argument does not matter.
PY_FIXED = {
    "LOAD_CONST": (0, 1), "LOAD_SMALL_INT": (0, 1), "LOAD_FAST": (0, 1),
    "LOAD_FAST_BORROW": (0, 1), "LOAD_FAST_CHECK": (0, 1), "LOAD_FAST_AND_CLEAR": (0, 1),
    "LOAD_NAME": (0, 1), "LOAD_DEREF": (0, 1), "LOAD_LOCALS": (0, 1),
    "LOAD_BUILD_CLASS": (0, 1), "PUSH_NULL": (0, 1), "LOAD_COMMON_CONSTANT": (0, 1),
    "RETURN_GENERATOR": (0, 1), "LOAD_FAST_LOAD_FAST": (0, 2),
    "LOAD_FAST_BORROW_LOAD_FAST_BORROW": (0, 2),
    "LOAD_FROM_DICT_OR_DEREF": (1, 1), "LOAD_FROM_DICT_OR_GLOBALS": (1, 1),
    "STORE_FAST": (1, 0), "STORE_NAME": (1, 0), "STORE_GLOBAL": (1, 0), "STORE_DEREF": (1, 0),
    "POP_TOP": (1, 0), "POP_ITER": (1, 0), "END_FOR": (1, 0), "DELETE_ATTR": (1, 0),
    "STORE_FAST_STORE_FAST": (2, 0), "STORE_FAST_LOAD_FAST": (1, 1), "STORE_ATTR": (2, 0),
    "STORE_SUBSCR": (3, 0), "DELETE_SUBSCR": (2, 0), "STORE_SLICE": (4, 0),
    "BINARY_SLICE": (3, 1), "BINARY_OP": (2, 1), "COMPARE_OP": (2, 1), "CONTAINS_OP": (2, 1),
    "IS_OP": (2, 1), "UNARY_NEGATIVE": (1, 1), "UNARY_NOT": (1, 1), "UNARY_INVERT": (1, 1),
    "TO_BOOL": (1, 1), "GET_ITER": (1, 1), "GET_YIELD_FROM_ITER": (1, 1),
    "GET_AWAITABLE": (1, 1), "CONVERT_VALUE": (1, 1), "FORMAT_SIMPLE": (1, 1),
    "FORMAT_WITH_SPEC": (2, 1), "CALL_INTRINSIC_1": (1, 1), "CALL_INTRINSIC_2": (2, 1),
    "CALL_FUNCTION_EX": (4, 1), "MAKE_FUNCTION": (1, 1), "SET_FUNCTION_ATTRIBUTE": (2, 1),
    "IMPORT_NAME": (2, 1), "RETURN_VALUE": (1, 0), "YIELD_VALUE": (1, 1),
    "POP_JUMP_IF_FALSE": (1, 0), "POP_JUMP_IF_TRUE": (1, 0), "POP_JUMP_IF_NONE": (1, 0),
    "POP_JUMP_IF_NOT_NONE": (1, 0), "RERAISE": (1, 0),
    # These give back what they took as well as something new: the iterator
    # and its next value, the module and one name from it, a thing and its length.
    "FOR_ITER": (1, 2), "IMPORT_FROM": (1, 2), "GET_LEN": (1, 2),
    "SEND": (2, 2), "END_SEND": (2, 1), "CLEANUP_THROW": (3, 2),
}  # fmt: skip
# Instructions that add to a collection lying deeper on the stack. One that
# reaches just below itself takes the collection and gives the larger one.
PY_GROWS = ("LIST_EXTEND", "SET_UPDATE", "DICT_UPDATE", "DICT_MERGE")


def python_effect(mnemonic: str, argument: str) -> tuple[int, int]:
    """How many values an instruction of Python 3.14 takes off the stack and puts on it."""
    if mnemonic in PY_NOTHING:
        return 0, 0
    if mnemonic in PY_FIXED:
        return PY_FIXED[mnemonic]
    extra = int(argument.endswith(("+ NULL", "+ NULL|self")))
    if mnemonic in ("LOAD_GLOBAL", "LOAD_ATTR", "LOAD_SUPER_ATTR"):
        return {"LOAD_GLOBAL": 0, "LOAD_ATTR": 1, "LOAD_SUPER_ATTR": 3}[mnemonic], 1 + extra
    if not argument.isdecimal():
        raise Unvalued(f"`{mnemonic}` is not an instruction this table knows")
    number = int(argument)
    match mnemonic:
        case "BUILD_LIST" | "BUILD_TUPLE" | "BUILD_SET" | "BUILD_STRING" | "BUILD_SLICE":
            return number, 1
        case "BUILD_MAP":
            return 2 * number, 1
        case "CALL" | "CALL_KW":
            return number + 2 + int(mnemonic == "CALL_KW"), 1
        case "UNPACK_SEQUENCE":
            return 1, number
        case "UNPACK_EX":
            return 1, (number & 0xFF) + (number >> 8) + 1
        case "RAISE_VARARGS":
            return number, 0
        case _ if mnemonic in PY_GROWS and number == 1:
            return 2, 1
    raise Unvalued(f"`{mnemonic} {argument}` is not an instruction this table knows")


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
            raise Unvalued(f"`{mnemonic} {argument}` reaches below the stack")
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
        mnemonic = op.mnemonic.data
        where = f"at {op.offset.data}"
        if mnemonic in SHUFFLES:
            _shuffle(mnemonic, stack, op.argument.data)
            Rewriter.erase_op(op)
            continue
        if mnemonic == "pop2":
            takes, gives = (1 if _wide(stack[-1]) else 2) if stack else 1, []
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
        # A value the block found in this place and never moved is already
        # there; one the last instruction itself gives is for whoever prints
        # that instruction to put there.
        if owner is last or (
            isinstance(owner, StackInstruction) and owner.text == f"{KEPT} {place}"
        ):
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
    if frontend == "python":
        # What a Python handler finds on the stack is in that table, so only
        # the one every generator has, which the language adds itself, is dropped.
        for block in handlers:
            if tuple(op.text for op in block.ops if isinstance(op, StackInstruction)) != (
                GENERATOR_GUARD
            ):
                raise Unvalued("it handles exceptions, and Python's handlers are not followed yet")
            body_of(module).detach_block(block)
            blocks.remove(block)
        handlers = set()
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
