"""Prints a Java method's bytecode as Java statements.

The operand stack is followed first (`passes/stack_values.py`), so that each
instruction knows the values it uses; a value used once is then written where
it is used, and what is left is statements. A method of more than one block
is printed as a loop over a `switch` on the block to run next, since Java has
no `goto`; structured `if` and `while` come with the lowering to the shared
middle form. This is what the bytecode does, written in Java: names of
locals, generics and the original layout are not in a class file's code.
"""

from __future__ import annotations

from dataclasses import dataclass

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, SSAValue

from ouroboros.core.registry import PluginError, register_emitter
from ouroboros.dialects.bytecode import StackFlow, StackInstruction, ValueType
from ouroboros.loaders.javaclass import SYNCHRONIZED, switch_cases
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.stack_values import (
    CAUGHT,
    KEEP,
    KEPT,
    KINDS,
    OBJECT,
    Unvalued,
    parameters,
    returned,
    to_values,
)

INDENT = "    "
PRIMITIVES = {
    "I": "int",
    "J": "long",
    "F": "float",
    "D": "double",
    "Z": "boolean",
    "B": "byte",
    "C": "char",
    "S": "short",
    "V": "void",
}
OPERATORS = {
    "add": "+",
    "sub": "-",
    "mul": "*",
    "div": "/",
    "rem": "%",
    "shl": "<<",
    "shr": ">>",
    "ushr": ">>>",
    "and": "&",
    "or": "|",
    "xor": "^",
}
TESTS = {"eq": "==", "ne": "!=", "lt": "<", "ge": ">=", "gt": ">", "le": "<="}
COMPARES = {
    "lcmp": "Long",
    "fcmpl": "Float",
    "fcmpg": "Float",
    "dcmpl": "Double",
    "dcmpg": "Double",
}
# What a conversion instruction's last letter converts to.
CONVERTS = {**{k: v for k, v in KINDS.items() if k in "ilfd"}, "b": "B", "c": "C", "s": "S"}
EMPTY = {"I": "0", "J": "0L", "F": "0f", "D": "0.0", "Z": "false", "B": "0", "C": "0", "S": "0"}


def class_name(name: str) -> str:
    """A class as Java source names it: `java/lang/String` is `String`."""
    return name.removeprefix("java/lang/").replace("/", ".").replace("$", ".")


def java_type(descriptor: str | None) -> str:
    """A field or return descriptor as a Java type: `[Ljava/lang/String;` is `String[]`."""
    if descriptor is None:
        return "void"
    depth = len(descriptor) - len(descriptor.lstrip("["))
    inner = descriptor[depth:]
    named = PRIMITIVES.get(inner) or class_name(inner.removeprefix("L").removesuffix(";"))
    return named + "[]" * depth


def member(argument: str) -> tuple[str, str, str]:
    """The class, name and descriptor in `java/io/PrintStream.println:(I)V`."""
    owner, _, rest = argument.removeprefix("dynamic ").rpartition(".")
    name, _, descriptor = rest.partition(":")
    return owner, name, descriptor


def described(value: SSAValue) -> str:
    kind = value.type
    return kind.descriptor.data if isinstance(kind, ValueType) else OBJECT


@dataclass(slots=True)
class Held:
    """A value not yet written anywhere: its text, and what could make that text stale."""

    text: str
    # Whether it can stand as an operand without parentheses.
    atom: bool
    # How many of its uses are still to come.
    left: int
    # The local it reads, when it is only that; None for anything computed.
    local: int | None = None
    # Whether it is the same wherever it is written: a constant, `this`, a named value.
    fixed: bool = False
    # The class of an object made by `new` whose constructor has not run yet; it has no text.
    fresh: str = ""


class Method:
    """One method being printed."""

    def __init__(self, module: ModuleOp, context: FunctionContext) -> None:
        program = context.analysis.program
        function = program.function_at(context.entry)
        assert function is not None and function.signature
        self.static = function.signature.startswith("static ")
        self.owner, _, self.descriptor = function.signature.removeprefix("static ").partition(":")
        # Two methods of one name are told apart by a number the loader adds.
        last = function.name.rpartition(".")[2]
        self.name = last.split(">")[0] + ">" if last.startswith("<") else last
        self.blocks = list(body_of(module).blocks)
        rows = program.execute(
            "SELECT start, stop FROM blocks WHERE function = ? ORDER BY start", (context.entry,)
        ).fetchall()
        # Where each block starts in the method, to find the block a switch case names.
        self.at = {start - context.entry: index for index, (start, _) in enumerate(rows)}
        self.code = program.read(context.entry, rows[-1][1] - context.entry)
        self.synchronized = bool(
            program.execute(
                "SELECT 1 FROM findings WHERE function = ? AND detail = ?",
                (context.entry, SYNCHRONIZED),
            ).fetchone()
        )
        # The type of each local: parameters from the descriptor, others from what is stored.
        self.locals: dict[int, str] = {}
        self.given: list[int] = []
        slot = 0
        if not self.static:
            self.locals[0] = f"L{self.owner};"
            slot = 1
        for kind in parameters(self.descriptor):
            self.locals[slot] = kind
            self.given.append(slot)
            slot += 2 if kind in ("J", "D") else 1
        self.stored: set[int] = set()
        # The type of each value that stays on the stack from one block to the next.
        self.kept: dict[int, str] = {}
        for op in (op for block in self.blocks for op in block.ops):
            assert isinstance(op, StackInstruction)
            index = self.local_of(op)
            name = op.mnemonic.data.removeprefix("wide ")
            if name in (KEEP, KEPT):
                value = op.args[0] if name == KEEP else op.outs[0]
                self.kept.setdefault(int(op.argument.data), described(value))
            if index is None:
                continue
            if "store" in name:
                self.stored.add(index)
                self.locals.setdefault(index, described(op.args[0]))
            else:
                self.locals.setdefault(index, KINDS.get(name[0], OBJECT))
        self.lines: list[str] = []
        self.depth = 1
        self.held: dict[SSAValue, Held] = {}
        self.named = 0
        self.notes: list[str] = []

    @staticmethod
    def local_of(op: StackInstruction) -> int | None:
        """The local an instruction loads, stores or steps; None for any other instruction."""
        name = op.mnemonic.data.removeprefix("wide ")
        if name == "iinc":
            return int(op.argument.data.split()[0])
        head, _, number = name.partition("_")
        if len(head) > 1 and head[1:] in ("load", "store"):
            return int(number or op.argument.data)
        return None

    def local(self, index: int) -> str:
        receiver = index == 0 and not self.static and 0 not in self.stored
        return "this" if receiver else f"local_{index}"

    def line(self, text: str) -> None:
        self.lines.append(INDENT * self.depth + text)

    # Values

    def take(self, value: SSAValue, tight: bool = False) -> str:
        """The text of `value` for the use being written now."""
        held = self.held[value]
        held.left -= 1
        if held.left <= 0:
            del self.held[value]
        return f"({held.text})" if tight and not held.atom else held.text

    def settle(self, writes: int | None = None, calls: bool = True) -> None:
        """Before a statement: write out what it could change the meaning of.

        Something computed is given a name before any statement that does not
        use it up, so it is still worked out first; a plain read of a local
        only before a statement that writes that local.
        """
        for value, held in list(self.held.items()):
            if held.fixed or held.fresh:
                continue
            if (held.local is None and calls) or (held.local is not None and held.local == writes):
                self.name_it(value, held)

    def name_it(self, value: SSAValue, held: Held) -> None:
        """Give a held value a name of its own, and work it out here."""
        kind = described(value)
        if held.local is not None:
            kind = self.locals.get(held.local, kind)
        name = f"value_{self.named}"
        self.named += 1
        self.line(f"{java_type(kind)} {name} = {held.text};")
        self.held[value] = Held(name, True, held.left, fixed=True)

    def hold(
        self,
        op: StackInstruction,
        text: str,
        atom: bool = False,
        local: int | None = None,
        fixed: bool = False,
        fresh: str = "",
    ) -> None:
        value = op.outs[0]
        uses = sum(1 for _ in value.uses)
        held = Held(text, atom, uses, local, fixed, fresh)
        self.held[value] = held
        # Something computed and used more than once is worked out once, here.
        if uses != 1 and local is None and not fixed and not fresh:
            self.settle()
            if not self.held[value].fixed:
                self.name_it(value, held)

    # Instructions

    def expression(self, op: StackInstruction) -> None:
        """Hold the value an instruction gives, as text."""
        name = op.mnemonic.data.removeprefix("wide ")
        argument = op.argument.data
        gives = described(op.outs[0])
        index = self.local_of(op)
        rest = name[1:].split("_")[0]
        if name == CAUGHT:
            self.hold(op, "caught", True, fixed=True)
        elif name == KEPT:
            self.hold(op, f"kept_{argument}", True, local=-1 - int(argument))
        elif index is not None:
            text = self.local(index)
            self.hold(op, text, True, local=index, fixed=text == "this")
        elif name == "aconst_null":
            self.hold(op, "null", True, fixed=True)
        elif "const_" in name or name in ("bipush", "sipush"):
            number = name.rpartition("_")[2].replace("m1", "-1") if "const_" in name else argument
            suffix = {"J": "L", "F": "f", "D": ".0"}.get(gives, "")
            self.hold(op, number + suffix, not number.startswith("-"), fixed=True)
        elif name.startswith("ldc"):
            suffix = {"J": "L", "F": "f"}.get(gives, "")
            text = argument + suffix if gives != OBJECT else f"{class_name(argument)}.class"
            self.hold(op, text, not text.startswith("-"), fixed=True)
        elif name == "new":
            self.hold(op, "", True, fresh=class_name(argument))
        elif name == "getstatic":
            owner, field, _ = member(argument)
            self.hold(op, f"{class_name(owner)}.{field}", True)
        elif name == "getfield":
            self.hold(op, f"{self.take(op.args[0], True)}.{member(argument)[1]}", True)
        elif name.startswith("invoke"):
            self.hold(op, self.call(op), True)
        elif name in ("newarray", "anewarray"):
            self.hold(op, f"new {class_name(argument)}[{self.take(op.args[0])}]", True)
        elif name == "multianewarray":
            sizes = "".join(f"[{self.take(arg)}]" for arg in op.args)
            element = java_type(argument.rpartition(" ")[0].lstrip("["))
            self.hold(op, f"new {element}{sizes}", True)
        elif name == "arraylength":
            self.hold(op, f"{self.take(op.args[0], True)}.length", True)
        elif name == "checkcast":
            self.hold(op, f"({java_type(gives)}) {self.take(op.args[0], True)}")
        elif name == "instanceof":
            self.hold(op, f"{self.take(op.args[0], True)} instanceof {class_name(argument)}")
        elif name in COMPARES:
            left, right = self.take(op.args[0]), self.take(op.args[1])
            # ponytail: `fcmpl` and `fcmpg` differ from this only when a side is not a number.
            self.hold(op, f"{COMPARES[name]}.compare({left}, {right})", True)
        elif len(name) == 3 and name[1] == "2":
            self.hold(op, f"({java_type(CONVERTS[name[2]])}) {self.take(op.args[0], True)}")
        elif rest == "aload":
            array, at = self.take(op.args[0], True), self.take(op.args[1])
            self.hold(op, f"{array}[{at}]", True)
        elif rest == "neg":
            self.hold(op, f"-{self.take(op.args[0], True)}")
        elif rest in OPERATORS:
            left, right = self.take(op.args[0], True), self.take(op.args[1], True)
            self.hold(op, f"{left} {OPERATORS[rest]} {right}")
        else:
            raise PluginError(f"`{op.text}` has no Java spelling here yet")

    def call(self, op: StackInstruction) -> str:
        """A call as text. Its receiver and arguments are used up."""
        name = op.mnemonic.data
        owner, method, _ = member(op.argument.data)
        values = list(op.args)
        receiver = values.pop(0) if name not in ("invokestatic", "invokedynamic") else None
        fresh = self.held[receiver].fresh if receiver is not None else ""
        target = ""
        if receiver is not None and fresh:
            self.held[receiver].left -= 1
        elif receiver is not None:
            target = self.take(receiver, True)
        given = ", ".join(self.take(value) for value in values)
        if name == "invokedynamic":
            self.notes.append(
                "an `invokedynamic` is shown by the name it asks for; what it binds to is not read"
            )
            return f"/* invokedynamic */ {method}({given})"
        if name == "invokestatic":
            return f"{class_name(owner)}.{method}({given})"
        if method != "<init>":
            ours = name == "invokespecial" and target == "this" and owner != self.owner
            return f"{'super' if ours else target}.{method}({given})"
        if fresh:
            return f"new {fresh}({given})"
        return f"{'this' if owner == self.owner else 'super'}({given})"

    def statement(self, op: StackInstruction) -> None:
        """Write an instruction that gives no value."""
        name = op.mnemonic.data.removeprefix("wide ")
        argument = op.argument.data
        index = self.local_of(op)
        if name in ("nop", ""):
            return
        if name == "iinc":
            assert index is not None
            self.settle(index, calls=False)
            step = int(argument.split()[1])
            self.line(f"{self.local(index)} {'+' if step >= 0 else '-'}= {abs(step)};")
        elif index is not None:
            value = self.take(op.args[0])
            self.settle(index, calls=False)
            self.line(f"{self.local(index)} = {value};")
        elif name == KEEP:
            value = self.take(op.args[0])
            self.settle(-1 - int(argument), calls=False)
            self.line(f"kept_{argument} = {value};")
        elif name in ("pop", "pop2"):
            texts = [self.take(arg) for arg in op.args]
            self.settle()
            for text in texts:
                self.line(f"{text};")
        elif name in ("putstatic", "putfield"):
            owner, field, _ = member(argument)
            place = class_name(owner) if name == "putstatic" else self.take(op.args[0], True)
            value = self.take(op.args[-1])
            self.settle()
            self.line(f"{place}.{field} = {value};")
        elif name[1:] == "astore":
            array, at, value = (self.take(arg, n == 0) for n, arg in enumerate(op.args))
            self.settle()
            self.line(f"{array}[{at}] = {value};")
        elif name in ("monitorenter", "monitorexit"):
            value = self.take(op.args[0])
            self.settle()
            does = "taken" if name == "monitorenter" else "given back"
            self.line(f"// the monitor of {value} is {does} here (a synchronized block)")
        elif name.startswith("invoke"):
            self.constructor_or_call(op)
        else:
            raise PluginError(f"`{op.text}` has no Java spelling here yet")

    def constructor_or_call(self, op: StackInstruction) -> None:
        """A call that gives nothing back: a statement, or the making of a `new` object."""
        receiver = op.args[0] if op.args and op.mnemonic.data != "invokestatic" else None
        made = self.held.get(receiver) if receiver is not None else None
        text = self.call(op)
        if receiver is None or made is None or not made.fresh:
            self.settle()
            self.line(f"{text};")
            return
        # The object is used after its constructor: `new C(...)` is its text from here.
        self.held[receiver] = Held(text, True, made.left)
        if made.left != 1:
            self.settle()
            self.name_it(receiver, self.held[receiver])

    def goes(self, block: Block) -> str:
        return f"block = {self.blocks.index(block)}; continue;"

    def ending(self, op: StackFlow) -> None:
        """Write the instruction that ends a block: where control goes next."""
        name = op.mnemonic.data
        dests = list(op.successors)
        if name.endswith("return") or name == "athrow":
            value = self.take(op.args[0]) if op.args else ""
            self.settle()
            self.line(f"{'throw' if name == 'athrow' else 'return'} {value}".strip() + ";")
        elif name.endswith("switch"):
            value = self.take(op.args[0])
            self.settle()
            cases, otherwise = switch_cases(self.code, op.offset.data)
            self.line(f"switch ({value}) {{")
            for key, target in cases:
                self.line(f"case {key}: {self.goes(self.blocks[self.at[target]])}")
            self.line(f"default: {self.goes(self.blocks[self.at[otherwise]])}")
            self.line("}")
        elif name.startswith("if"):
            if name in ("ifnull", "ifnonnull"):
                test = f"{self.take(op.args[0], True)} {'==' if name == 'ifnull' else '!='} null"
            elif "cmp" in name:
                left, right = self.take(op.args[0], True), self.take(op.args[1], True)
                test = f"{left} {TESTS[name[-2:]]} {right}"
            else:
                test = f"{self.take(op.args[0], True)} {TESTS[name[2:]]} 0"
            self.settle()
            self.line(f"if ({test}) {{ {self.goes(dests[0])} }}")
            self.line(self.goes(dests[-1]))
        elif name in ("goto", "goto_w", ""):
            self.settle()
            self.line(self.goes(dests[0]))
        else:
            raise PluginError(f"`{op.text}` has no Java spelling here yet")

    def block(self, block: Block) -> None:
        self.held.clear()
        for op in block.ops:
            assert isinstance(op, StackInstruction)
            if isinstance(op, StackFlow):
                self.ending(op)
            elif op.outs:
                self.expression(op)
            else:
                self.statement(op)

    def heading(self) -> str:
        kinds = parameters(self.descriptor)
        takes = ", ".join(
            f"{java_type(kind)} local_{slot}" for kind, slot in zip(kinds, self.given, strict=True)
        )
        words = ("static " if self.static else "") + ("synchronized " if self.synchronized else "")
        if self.name == "<clinit>":
            return "static {"
        if self.name == "<init>":
            return f"{class_name(self.owner).rpartition('.')[2]}({takes}) {{"
        return f"{words}{java_type(returned(self.descriptor))} {self.name}({takes}) {{"

    def text(self) -> str:
        machine = len(self.blocks) > 1
        handlers = False
        for index, block in enumerate(self.blocks):
            first = block.first_op
            handler = isinstance(first, StackInstruction) and first.mnemonic.data == CAUGHT
            handlers |= handler
            if machine:
                self.depth = 2
                why = "  // a handler; what it guards is not read" if handler else ""
                self.line(f"case {index}:{why}")
            self.depth = 3 if machine else 1
            self.block(block)
        body, self.lines, self.depth = self.lines, [], 1
        # A method that gives nothing back ends without saying so.
        if not machine and body and body[-1] == INDENT + "return;":
            body.pop()
        for slot in sorted(self.locals.keys() - set(self.given) - ({0} - {int(self.static) - 1})):
            kind = self.locals[slot]
            self.line(f"{java_type(kind)} local_{slot} = {EMPTY.get(kind, 'null')};")
        for place, kind in sorted(self.kept.items()):
            self.line(f"{java_type(kind)} kept_{place} = {EMPTY.get(kind, 'null')};")
        if handlers:
            self.line("Throwable caught = null;")
        if machine:
            self.line("int block = 0;  // not structured yet: the blocks run by number")
            self.line("while (true) {")
            self.line(INDENT + "switch (block) {")
            body += [INDENT * 2 + "}", INDENT + "}"]
        notes = [f"// {note}" for note in dict.fromkeys(self.notes)]
        return "\n".join([*notes, self.heading(), *self.lines, *body, "}"]) + "\n"


@register_emitter
class JavaPrinter:
    """Prints a method of Java bytecode as Java."""

    name = "java"
    reads = ("jvm",)

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        try:
            to_values(module, context.analysis.frontend)
        except Unvalued as why:
            raise PluginError(f"cannot be printed as Java yet: {why}") from None
        return Method(module, context).text()
