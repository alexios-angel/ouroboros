"""Prints a function of Python bytecode as Python statements.

The operand stack is followed first (`passes/bytecode/stack_values.py`), and
each value is written where it is used. A function of more than one block is a
loop over a chain of `if block == N`: Python is not raised to the syntax tree
that has the loops and choices of C's family.

This is what the bytecode does, written in Python, and not the file it was
compiled from: every function, class body and nested function is printed on
its own at the top level, named after where it sat (`total.<locals>.double`
is `total_double`), so closures and the order of definitions are not kept and
the output is for reading, not for running.

The stack table is Python 3.14's, so only a file compiled by 3.14 is printed.
"""

from __future__ import annotations

import ast
import keyword
from dataclasses import dataclass

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, SSAValue

from ouroboros.core.interfaces import CodeEmitter
from ouroboros.core.registry import PluginError, register_emitter
from ouroboros.core.text import Length
from ouroboros.dialects.bytecode import StackFlow, StackInstruction
from ouroboros.passes.bytecode.stack_values import KEEP, KEPT, Unvalued, to_values
from ouroboros.passes.context import FunctionContext, body_of

INDENT = "    "
# The Python whose stack table `passes/bytecode/python_effects.py` holds.
TABLE_FOR = "CPython 3.14"
# The value `next` gives back when an iterator has no more.
STOP = "kept_stop"
READS = (
    "LOAD_FAST",
    "LOAD_FAST_BORROW",
    "LOAD_FAST_CHECK",
    "LOAD_NAME",
    "LOAD_DEREF",
    "LOAD_GLOBAL",
    "LOAD_FROM_DICT_OR_DEREF",
    "LOAD_FROM_DICT_OR_GLOBALS",
)
WRITES = ("STORE_FAST", "STORE_NAME", "STORE_GLOBAL", "STORE_DEREF")
DELETES = ("DELETE_FAST", "DELETE_NAME", "DELETE_GLOBAL", "DELETE_DEREF")
SILENT = ("RESUME", "NOP", "NOT_TAKEN", "CACHE", "COPY_FREE_VARS", "MAKE_CELL", "")
UNARY = {"UNARY_NEGATIVE": "-", "UNARY_NOT": "not ", "UNARY_INVERT": "~"}
MEMBERSHIP = {"CONTAINS_OP": ("in", "not in"), "IS_OP": ("is", "is not")}
BRACKETS = {"BUILD_TUPLE": "()", "BUILD_LIST": "[]", "BUILD_SET": "{}"}
GROWN = {"LIST_EXTEND": ("[", "*", "]"), "SET_UPDATE": ("{", "*", "}")}
GROWN |= {"DICT_UPDATE": ("{", "**", "}"), "DICT_MERGE": ("{", "**", "}")}
CONVERSIONS = {"1": "str", "2": "repr", "3": "ascii", "str": "str", "repr": "repr"}
INTRINSICS = {"INTRINSIC_LIST_TO_TUPLE": "tuple({})", "INTRINSIC_UNARY_POSITIVE": "+{}"}
JUMPS_IF = {
    "POP_JUMP_IF_FALSE": "not {}",
    "POP_JUMP_IF_TRUE": "{}",
    "POP_JUMP_IF_NONE": "{} is None",
    "POP_JUMP_IF_NOT_NONE": "{} is not None",
}


def identifier(qualified: str) -> str:
    """A name for a function printed at the top level: `a.<locals>.b` is `a_b`."""
    plain = qualified.replace(".<locals>", "").replace("<", "").replace(">", "")
    name = "".join(c if c.isalnum() or c == "_" else "_" for c in plain)
    return name + "_" if keyword.iskeyword(name) or not name else name


def variable_name(name: str) -> str:
    """A variable as Python can write it: the compiler's own `.0` is `implicit_0`."""
    return "implicit_" + name[1:] if name.startswith(".") else name


def spliced(more: str) -> str:
    """What `*more` adds to a list being built: the items themselves when it is a constant."""
    try:
        items = ast.literal_eval(more)
    except (ValueError, SyntaxError):
        return "*" + more
    return repr(list(items))[1:-1] if isinstance(items, tuple) else "*" + more


@dataclass(slots=True)
class Held:
    """A value not yet written anywhere: its text, and what could make that text stale."""

    text: str
    # Whether it can stand as an operand without parentheses.
    atom: bool
    # How many of its uses are still to come.
    left: int
    # The variable it reads, when it is only that; None for anything computed.
    local: str | None = None
    # Whether it is the same wherever it is written: a constant, a named value.
    fixed: bool = False
    # Set for a value that has no text of its own: the nothing Python puts before a call.
    fresh: str = ""


class Values:
    """The values of one function being printed, and the lines written so far. Each value is held
    as text until its use is written, and gets a name of its own only when a statement in between
    could change what that text means."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.length = Length()
        self.depth = 1
        self.held: dict[SSAValue, Held] = {}
        self.named = 0
        self.notes: list[str] = []

    def line(self, text: str) -> None:
        self.lines.append(self.length.of(INDENT * self.depth + text))

    def take(self, value: SSAValue, tight: bool = False) -> str:
        """The text of `value` for the use being written now."""
        held = self.held[value]
        held.left -= 1
        if held.left <= 0:
            del self.held[value]
        return f"({held.text})" if tight and not held.atom else held.text

    def settle(self, writes: str | None = None, calls: bool = True) -> None:
        """Before a statement: write out what it could change the meaning of.

        Something computed is given a name before any statement that does not
        use it up, so it is still worked out first; a plain read of a variable
        only before a statement that writes that variable.
        """
        for value, held in list(self.held.items()):
            if held.fixed or held.fresh:
                continue
            if (held.local is None and calls) or (held.local is not None and held.local == writes):
                self.name_it(value, held)

    def name_it(self, value: SSAValue, held: Held) -> str:
        """Give a held value a name of its own, and work it out here."""
        name = f"value_{self.named}"
        self.named += 1
        self.line(f"{name} = {held.text}")
        self.held[value] = Held(name, True, held.left, fixed=True)
        return name

    def hold(
        self,
        value: SSAValue,
        text: str,
        atom: bool = False,
        local: str | None = None,
        fixed: bool = False,
        fresh: str = "",
    ) -> None:
        uses = sum(1 for _ in value.uses)
        held = Held(text, atom, uses, local, fixed, fresh)
        self.held[value] = held
        # Something computed and used more than once is worked out once, here.
        if uses != 1 and local is None and not fixed and not fresh:
            self.settle()
            if not self.held[value].fixed:
                self.name_it(value, held)


class Function(Values):
    """One code object being printed."""

    def __init__(self, module: ModuleOp, context: FunctionContext) -> None:
        super().__init__()
        function = context.analysis.program.function_at(context.entry)
        assert function is not None
        self.name = function.name
        signature = function.signature or "()"
        self.coroutine = signature.startswith("async ")
        takes = signature.removeprefix("async ")[1:-1].split(", ")
        self.takes = f"({', '.join(variable_name(name) for name in takes)})"
        self.top = function.name == "<module>"
        self.blocks = list(body_of(module).blocks)
        self.machine = len(self.blocks) > 1
        self.stops = False
        self.globals: list[str] = []

    # Values

    def passed(self, op: StackInstruction, out: int = 0) -> None:
        """An instruction that gives back the value it took, unchanged."""
        held = self.held[op.args[0]]
        local, fixed, fresh = held.local, held.fixed, held.fresh
        self.hold(op.outs[out], self.take(op.args[0]), held.atom, local, fixed, fresh)

    def once(self, value: SSAValue) -> str:
        """The text of a value that is about to be written more than once."""
        held = self.held[value]
        if held.fixed or held.local is not None:
            return self.take(value)
        name = self.name_it(value, held)
        self.take(value)
        return name

    def given(self, values: list[SSAValue]) -> list[str]:
        return [self.take(value) for value in values]

    def call(self, op: StackInstruction) -> str:
        """A call as text. `args` are the callable, itself or nothing, then what is passed."""
        name = op.mnemonic.data
        callee = self.take(op.args[0], tight=True)
        passed = list(op.args[1:])
        if self.held[passed[0]].fresh:
            # Nothing, or the object a method was looked up on, which `callee` already says.
            self.take(passed.pop(0))
        if name == "CALL_FUNCTION_EX":
            # ponytail: a first value that is not nothing (an unbound method
            # called with its object) is not told apart here.
            many, named = passed[-2:]
            stars = [f"*{self.take(many, tight=True)}"]
            if self.held[named].fresh:
                self.take(named)
            else:
                stars.append(f"**{self.take(named, tight=True)}")
            return f"{callee}({', '.join(stars)})"
        names: tuple[str, ...] = ()
        if name == "CALL_KW":
            names = ast.literal_eval(self.take(passed.pop()))
        texts = self.given(passed)
        first = len(texts) - len(names)
        named = zip(map(identifier, names), texts[first:], strict=True)
        texts[first:] = [f"{key}={text}" for key, text in named]
        return f"{callee}({', '.join(texts)})"

    def expression(self, op: StackInstruction) -> None:
        """Hold the values an instruction gives, as text."""
        name, argument = op.mnemonic.data, op.argument.data
        out = op.outs[0]
        if name == KEPT:
            self.hold(out, f"kept_{argument}", True, local=f"kept_{argument}")
        elif name in READS:
            variable = variable_name(argument.split(" + ")[0])
            self.hold(out, variable, True, local=variable)
            if len(op.outs) > 1:
                self.hold(op.outs[1], "", fresh="nothing")
        elif name in ("LOAD_FAST_LOAD_FAST", "LOAD_FAST_BORROW_LOAD_FAST_BORROW"):
            for value, variable in zip(op.outs, argument.split(", "), strict=True):
                self.hold(value, variable_name(variable), True, local=variable_name(variable))
        elif name in ("LOAD_CONST", "LOAD_SMALL_INT", "LOAD_COMMON_CONSTANT"):
            self.hold(out, argument, not argument.startswith("-"), fixed=True)
        elif name in ("PUSH_NULL", "RETURN_GENERATOR"):
            self.hold(out, "", fresh="nothing")
        elif name == "LOAD_BUILD_CLASS":
            self.hold(out, "__build_class__", True, fixed=True)
        elif name == "LOAD_LOCALS":
            self.hold(out, "locals()", True)
        elif name == "LOAD_ATTR":
            attribute = argument.split(" + ")[0]
            self.hold(out, f"{self.take(op.args[0], tight=True)}.{attribute}", True)
            if len(op.outs) > 1:
                self.hold(op.outs[1], "", fresh="itself")
        elif name == "BINARY_OP":
            left = self.take(op.args[0], tight=True)
            if argument == "[]":
                self.hold(out, f"{left}[{self.take(op.args[1])}]", True)
            else:
                # ponytail: `a += b` is printed as `a + b`, which is the same
                # for numbers and text and not for a list changed in place.
                right = self.take(op.args[1], tight=True)
                self.hold(out, f"{left} {argument.removesuffix('=')} {right}")
        elif name == "COMPARE_OP":
            sign = argument.removeprefix("bool(").removesuffix(")")
            left, right = self.take(op.args[0], tight=True), self.take(op.args[1], tight=True)
            self.hold(out, f"{left} {sign} {right}")
        elif name in MEMBERSHIP:
            word = MEMBERSHIP[name][argument in ("1", MEMBERSHIP[name][1])]
            left, right = self.take(op.args[0], tight=True), self.take(op.args[1], tight=True)
            self.hold(out, f"{left} {word} {right}")
        elif name in UNARY:
            self.hold(out, f"{UNARY[name]}{self.take(op.args[0], tight=True)}")
        elif name in ("TO_BOOL", "GET_AWAITABLE", "GET_YIELD_FROM_ITER"):
            self.passed(op)
        elif name == "GET_ITER":
            self.hold(out, f"iter({self.take(op.args[0])})", True)
        elif name in BRACKETS:
            texts = self.given(list(op.args))
            if name == "BUILD_SET" and not texts:
                self.hold(out, "set()", True)
            else:
                lone = "," if name == "BUILD_TUPLE" and len(texts) == 1 else ""
                self.hold(
                    out, f"{BRACKETS[name][0]}{', '.join(texts)}{lone}{BRACKETS[name][1]}", True
                )
        elif name == "BUILD_MAP":
            texts = self.given(list(op.args))
            pairs = [f"{key}: {value}" for key, value in zip(texts[::2], texts[1::2], strict=True)]
            self.hold(out, f"{{{', '.join(pairs)}}}", True)
        elif name == "BUILD_STRING":
            self.hold(out, f'"".join(({", ".join(self.given(list(op.args)))},))', True)
        elif name == "BUILD_SLICE":
            self.hold(out, f"slice({', '.join(self.given(list(op.args)))})", True)
        elif name == "BINARY_SLICE":
            whole, start, stop = self.take(op.args[0], tight=True), *self.given(list(op.args[1:]))
            self.hold(out, f"{whole}[{start}:{stop}]", True)
        elif name in GROWN:
            opening, star, closing = GROWN[name]
            had, more = self.take(op.args[0]), self.take(op.args[1], tight=True)
            inside = had[1:-1] if had[:1] == opening and had[-1:] == closing else star + had
            added = spliced(more) if star == "*" else star + more
            parts = [part for part in (inside, added) if part not in ("", star + "set()")]
            self.hold(out, f"{opening}{', '.join(parts)}{closing}", True)
        elif name in ("FORMAT_SIMPLE", "FORMAT_WITH_SPEC"):
            self.hold(out, f"format({', '.join(self.given(list(op.args)))})", True)
        elif name == "CONVERT_VALUE" and argument in CONVERSIONS:
            self.hold(out, f"{CONVERSIONS[argument]}({self.take(op.args[0])})", True)
        elif name == "CALL_INTRINSIC_1" and argument in INTRINSICS:
            self.hold(out, INTRINSICS[argument].format(self.take(op.args[0], tight=True)))
        elif name in ("CALL", "CALL_KW", "CALL_FUNCTION_EX"):
            self.hold(out, self.call(op), True)
        elif name == "MAKE_FUNCTION":
            code = self.take(op.args[0])
            self.hold(
                out, identifier(code.removeprefix("<code ").removesuffix(">")), True, fixed=True
            )
        elif name == "SET_FUNCTION_ATTRIBUTE":
            what = self.take(op.args[0])
            made = self.take(op.args[1])
            self.line(f"# {made} is made with {argument or 'something set'}: {what}")
            self.hold(out, made, True, fixed=True)
        elif name == "IMPORT_NAME":
            self.given(list(op.args))
            self.hold(out, f'__import__("{argument}")', True)
        elif name == "IMPORT_FROM":
            whole = self.once(op.args[0])
            self.hold(out, whole, True, fixed=True)
            self.hold(op.outs[1], f"{whole}.{argument}", True)
        elif name == "GET_LEN":
            whole = self.once(op.args[0])
            self.hold(out, whole, True, fixed=True)
            self.hold(op.outs[1], f"len({whole})", True)
        elif name == "YIELD_VALUE":
            self.hold(out, f"(yield {self.take(op.args[0])})", True)
        elif name == "STORE_FAST_LOAD_FAST":
            stored, read = argument.split(", ")
            self.store(stored, op.args[0])
            self.hold(out, read, True, local=read)
        elif name == "UNPACK_SEQUENCE":
            whole = self.take(op.args[0])
            self.settle()
            names = [f"value_{self.named_count()}" for _ in op.outs]
            self.line(f"{', '.join(names)}{',' if len(names) == 1 else ''} = {whole}")
            # The first item is the one left on top.
            for value, text in zip(reversed(op.outs), names, strict=True):
                self.hold(value, text, True, fixed=True)
        else:
            raise PluginError(f"`{op.text}` has no Python spelling here yet")

    def named_count(self) -> int:
        self.named += 1
        return self.named - 1

    # Statements

    def store(self, variable: str, value: SSAValue) -> None:
        text = self.take(value)
        self.settle(variable, calls=False)
        if text == f'__import__("{variable}")':
            self.line(f"import {variable}")
        elif text != variable:
            self.line(f"{variable} = {text}")
        else:
            # A function printed at the top level under the name it is stored as.
            self.line(f"# {variable} is defined here; it is printed on its own")

    def dropped(self, value: SSAValue) -> None:
        """A value taken off the stack unused: written only if working it out does something."""
        held = self.held[value]
        text = self.take(value)
        if held.fresh or held.fixed or held.local is not None or "(" not in text:
            return
        self.settle()
        lone = text.startswith("(yield ") and text.endswith(")")
        self.line(text[1:-1] if lone else text)

    def statement(self, op: StackInstruction) -> None:
        """Write an instruction that gives no value."""
        name, argument = op.mnemonic.data, op.argument.data
        if name in SILENT:
            return
        if name == KEEP:
            self.store(f"kept_{argument}", op.args[0])
        elif name in WRITES:
            if name == "STORE_GLOBAL" and not self.top and argument not in self.globals:
                self.globals.append(argument)
            self.store(variable_name(argument), op.args[0])
        elif name == "STORE_FAST_STORE_FAST":
            # The first name gets the value on top.
            texts = self.given(list(op.args))[::-1]
            for variable in argument.split(", "):
                self.settle(variable, calls=False)
            self.line(f"{argument} = {', '.join(texts)}")
        elif name == "STORE_ATTR":
            value, owner = self.take(op.args[0]), self.take(op.args[1], tight=True)
            self.settle()
            self.line(f"{owner}.{argument} = {value}")
        elif name == "STORE_SUBSCR":
            value, whole, at = (
                self.take(op.args[0]),
                self.take(op.args[1], tight=True),
                self.take(op.args[2]),
            )
            self.settle()
            self.line(f"{whole}[{at}] = {value}")
        elif name in DELETES:
            self.settle(argument, calls=False)
            self.line(f"del {argument}")
        elif name == "DELETE_ATTR":
            owner = self.take(op.args[0], tight=True)
            self.settle()
            self.line(f"del {owner}.{argument}")
        elif name == "DELETE_SUBSCR":
            whole, at = self.take(op.args[0], tight=True), self.take(op.args[1])
            self.settle()
            self.line(f"del {whole}[{at}]")
        elif name in ("POP_TOP", "END_FOR", "POP_ITER"):
            self.dropped(op.args[0])
        elif name == "SETUP_ANNOTATIONS":
            self.line("__annotations__ = {}")
        else:
            raise PluginError(f"`{op.text}` has no Python spelling here yet")

    def goes(self, block: Block) -> None:
        self.line(f"block = {self.blocks.index(block)}")
        self.line("continue")

    def ending(self, op: StackFlow) -> None:
        """Write the instruction that ends a block: where control goes next."""
        name = op.mnemonic.data
        dests = list(op.successors)
        if name in JUMPS_IF:
            test = JUMPS_IF[name].format(self.take(op.args[0], tight=True))
            self.settle()
            self.line(f"if {test}:")
            self.depth += 1
            self.goes(dests[0])
            self.depth -= 1
            self.goes(dests[-1])
        elif name == "FOR_ITER":
            # The iterator and its next value are left in the two top places,
            # which are the last two the block that follows finds.
            found = sum(
                isinstance(first, StackInstruction) and first.mnemonic.data == KEPT
                for first in dests[-1].ops
            )
            source, item = f"kept_{found - 2}", f"kept_{found - 1}"
            iterator = self.take(op.args[0])
            self.settle()
            if iterator != source:
                self.line(f"{source} = {iterator}")
            self.line(f"{item} = next({source}, {STOP})")
            self.stops = True
            self.line(f"if {item} is {STOP}:")
            self.depth += 1
            self.goes(dests[0])
            self.depth -= 1
            self.goes(dests[-1])
        elif name == "RETURN_VALUE":
            value = self.take(op.args[0])
            self.settle()
            if not self.top:
                self.line(f"return {value}")
            elif self.machine:
                self.line("break")
        elif name == "RAISE_VARARGS":
            texts = self.given(list(op.args))
            self.settle()
            self.line(" ".join(["raise", " from ".join(texts)]).strip())
        elif name in ("", "JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT") and dests:
            self.settle()
            self.goes(dests[0])
        else:
            raise PluginError(f"`{op.text}` has no Python spelling here yet")

    def text(self) -> str:
        base = 0 if self.top else 1
        for index, block in enumerate(self.blocks):
            if self.machine:
                self.depth = base + 1
                self.line(f"{'if' if index == 0 else 'elif'} block == {index}:")
            self.depth = base + 2 if self.machine else base
            before = len(self.lines)
            self.held.clear()
            for op in block.ops:
                assert isinstance(op, StackInstruction)
                if isinstance(op, StackFlow):
                    self.ending(op)
                elif op.outs:
                    self.expression(op)
                else:
                    self.statement(op)
            if len(self.lines) == before:
                self.line("pass")
        body, self.lines, self.depth = self.lines, [], base
        if self.globals:
            self.line(f"global {', '.join(self.globals)}")
        if self.stops:
            self.line(f"{STOP} = object()")
        if self.machine:
            self.line("block = 0  # not structured yet: the blocks run by number")
            self.line("while True:")
        if self.top:
            head = ["# the module's own code"]
        else:
            word = "async def" if self.coroutine else "def"
            head = [f"{word} {identifier(self.name)}{self.takes}:  # {self.name}"]
        return "\n".join([*head, *self.lines, *body]) + "\n"


@register_emitter
class PythonPrinter(CodeEmitter):
    """Prints a function of Python bytecode as Python."""

    name = "python"
    reads = ("pybc",)
    language = "python"

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        made_by = str(context.analysis.program.meta("toolchain", ""))
        if TABLE_FOR not in made_by:
            raise PluginError(
                f"cannot be printed as Python yet: the stack table is {TABLE_FOR}'s, "
                f"and this was compiled by {made_by or 'something unknown'}"
            )
        try:
            to_values(module, context.analysis.frontend)
        except Unvalued as why:
            raise PluginError(f"cannot be printed as Python yet: {why}") from None
        return Function(module, context).text()
