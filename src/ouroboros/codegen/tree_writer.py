"""Writes the syntax tree of C's family as text: what its languages write alike.

A function was raised to the tree of `dialects/clike.py` by an earlier pass and made to read
better by the passes over it, so what is left is spelling: brackets where precedence needs
them, indentation, how a loop or a choice looks. That is here; a subclass says how its
language spells a type, a constant and a heading.

One method writes one operation and is named after it: `e_binary` writes a `clike.binary` as
an expression, `p_subscript` a `clike.subscript` as a place and `s_if` a `clike.if` as a
statement. A language with an operation the others lack has one method more, and one that
lacks an operation has none: what is met without a method is refused by name.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.codegen.spelling import (
    AND,
    EQUALITY,
    INDENT,
    LEVEL_OF,
    LOGIC_OR,
    LOOSEST,
    OR,
    PRIMARY,
    RELATION,
    SHIFT,
    UNARY,
    UNDEFINED,
    XOR,
    quote,
)
from ouroboros.core.languages import LANGUAGES, Target
from ouroboros.core.registry import PluginError
from ouroboros.core.text import Length
from ouroboros.dialects import clike, cs

SELECT = LOGIC_OR + 1
ASSIGN = SELECT + 1
BITWISE = (SHIFT, AND, XOR, OR)


class TreeWriter(ABC):
    """Writes one raised function. The text of an expression comes with the precedence level
    of its outermost operator, so that whoever puts it into another knows of the brackets."""

    # The language this writes, as `core/languages.py` names it.
    speaks: str
    # What stands before a variable that is only read and starts alike on every call.
    fixed: str

    def __init__(
        self,
        function: clike.FuncOp,
        version: str = "",
        taken: Callable[[str], bool] = lambda name: False,
        unstructured: str = "",
    ) -> None:
        self.function = function
        self.target = Target.of(self.speaks, version)
        # Whether the program has something of its own by a name.
        self.taken = taken
        # Why the function has a `goto`, where it has one.
        self.unstructured = unstructured or "a jump leaves several loops or passes what comes next"
        self.lines: list[str] = []
        self.length = Length()
        self.depth = 1

    # What each language says for itself

    @abstractmethod
    def heading(self) -> list[str]:
        """The lines above the body: what the function gives, its name and what it takes."""

    @abstractmethod
    def declared(self, kind: Attribute, name: str) -> str:
        """`name` declared as a `kind`."""

    @abstractmethod
    def constant(self, op: clike.ConstOp) -> str: ...

    def identifier(self, name: str) -> str:
        """A name the program gives, as the language can write it."""
        return LANGUAGES[self.speaks].fitting(name)

    def abstraction(self, name: str) -> str:
        """What an abstraction the language has by `name` is called here."""
        return name

    def symbol(self, op: clike.BinaryOp) -> str:
        """How an operator is written, which binds as the tree's own does."""
        return op.op.data

    def through(self, value: SSAValue) -> str:
        """What is called where the function is a value."""
        return self.wrap(value, PRIMARY)

    def opening(self) -> list[str]:
        """The declarations above those of the function's own variables."""
        return []

    # Expressions

    def method(self, letter: str, op: Operation | Block) -> Callable[[Any], Any]:
        """The method that writes an operation: as an expression, a place or a statement."""
        name = op.name if isinstance(op, Operation) else "a block's argument"
        found = getattr(self, f"{letter}_{name.partition('.')[2]}", None)
        if found is None:
            raise PluginError(f"the high-level printer cannot write {name}")
        return found

    def expression(self, value: SSAValue) -> tuple[str, int]:
        return self.method("e", value.owner)(value.owner)

    def place(self, value: SSAValue) -> tuple[str, int]:
        return self.method("p", value.owner)(value.owner)

    def wrap(self, value: SSAValue, level: int) -> str:
        """An expression, in brackets where it binds more loosely than `level`."""
        text, own = self.expression(value)
        return f"({text})" if own > level else text

    def wrap_place(self, value: SSAValue, level: int) -> str:
        text, own = self.place(value)
        return f"({text})" if own > level else text

    def loose(self, region: Region) -> str:
        """The expression of a region, or nothing for an empty one."""
        value = clike.expression_of(region)
        return "" if value is None else self.wrap(value, LOOSEST)

    def listed(self, values: Any) -> str:
        return ", ".join(self.wrap(value, LOOSEST) for value in values)

    def e_read(self, op: clike.ReadOp) -> tuple[str, int]:
        return self.place(op.place)

    def e_const(self, op: clike.ConstOp) -> tuple[str, int]:
        text = self.constant(op)
        negative = text[0] == "-" and isinstance(op.result.type, clike.FloatType)
        return text, UNARY if negative else PRIMARY

    def e_string(self, op: clike.StringOp) -> tuple[str, int]:
        return quote(op.text.data), PRIMARY

    def e_name(self, op: clike.NameOp) -> tuple[str, int]:
        # A named constant may be several joined with `|`.
        text = self.p_name(op)[0]
        return text, OR if " | " in text else PRIMARY

    def e_list(self, op: clike.ListOp) -> tuple[str, int]:
        return f"{{{self.listed(op.elements)}}}", PRIMARY

    def e_undefined(self, op: clike.UndefinedOp) -> tuple[str, int]:
        return UNDEFINED, PRIMARY

    def e_binary(self, op: clike.BinaryOp) -> tuple[str, int]:
        symbol, level = self.symbol(op), LEVEL_OF[op.op.data]
        if symbol in ("&&", "||"):
            return f"{self.wrap(op.lhs, level)} {symbol} {self.wrap(op.rhs, level - 1)}", level
        if level in (RELATION, EQUALITY):
            # A comparison of comparisons reads like a chain, which it is not.
            return f"{self.wrap(op.lhs, SHIFT)} {symbol} {self.wrap(op.rhs, SHIFT)}", level
        # Bitwise operators and shifts bind in ways people misread, so their
        # operands are bracketed unless they are simple.
        inner = UNARY if level in BITWISE else level
        return f"{self.wrap(op.lhs, inner)} {symbol} {self.wrap(op.rhs, inner - 1)}", level

    def e_unary(self, op: clike.UnaryOp) -> tuple[str, int]:
        text = self.wrap(op.operand, UNARY)
        symbol = op.op.data
        # Two minus signs together would be read as a decrement.
        return f"{symbol}({text})" if symbol == text[:1] == "-" else symbol + text, UNARY

    def e_assign(self, op: clike.AssignOp) -> tuple[str, int]:
        place = self.place(op.place)[0]
        return f"{place} {op.op.data}= {self.wrap(op.value, ASSIGN)}", ASSIGN

    def e_step(self, op: clike.StepOp) -> tuple[str, int]:
        twice = op.op.data * 2
        if op.post.data:
            # `*p++` would step the pointer.
            return self.wrap_place(op.place, PRIMARY) + twice, PRIMARY
        return twice + self.wrap_place(op.place, UNARY), UNARY

    def e_select(self, op: clike.SelectOp) -> tuple[str, int]:
        then, otherwise = self.wrap(op.then, SELECT), self.wrap(op.otherwise, SELECT)
        return f"{self.wrap(op.cond, SELECT - 1)} ? {then} : {otherwise}", SELECT

    def e_call(self, op: clike.CallOp) -> tuple[str, int]:
        arguments = list(op.arguments)
        if op.callee is None:
            name = self.through(arguments.pop(0))
        else:
            name = self.identifier(op.callee.data)
        return f"{name}({self.listed(arguments)})", PRIMARY

    def e_apply(self, op: cs.ApplyOp) -> tuple[str, int]:
        first = op.arguments[0].type
        bits = first.bits.data if isinstance(first, clike.IntType) else 0
        name = op.row.spelled(self.target, bits, cs.kind_of(op.result.type))
        return f"{self.abstraction(name)}({self.listed(op.arguments)})", PRIMARY

    # Places

    def p_local(self, op: clike.Variable) -> tuple[str, int]:
        return self.identifier(op.sym_name.data), PRIMARY

    p_param = p_local

    def p_name(self, op: clike.NameOp) -> tuple[str, int]:
        text = op.text.data
        return text if op.address is None else self.identifier(text), PRIMARY

    def p_member(self, op: clike.MemberOp) -> tuple[str, int]:
        return f"{self.wrap_place(op.base, PRIMARY)}.{op.field.data}", PRIMARY

    def p_subscript(self, op: clike.SubscriptOp) -> tuple[str, int]:
        return f"{self.wrap(op.base, PRIMARY)}[{self.wrap(op.index, LOOSEST)}]", PRIMARY

    # Statements

    def line(self, text: str) -> None:
        self.lines.append(self.length.of(INDENT * self.depth + text))

    def statement(self, op: Operation) -> None:
        self.method("s", op)(op)

    def block(self, block: Block) -> None:
        self.depth += 1
        for op in block.ops:
            self.statement(op)
        self.depth -= 1

    def declaration(self, op: clike.LocalOp) -> str:
        text = self.declared(clike.held(op.result), self.identifier(op.sym_name.data))
        if op.constant is not None:
            text = f"{self.fixed} {text}"
        start = clike.expression_of(op.init)
        return f"{text};" if start is None else f"{text} = {self.wrap(start, ASSIGN)};"

    def s_local(self, op: clike.LocalOp) -> None:
        self.line(self.declaration(op))

    def s_expr(self, op: clike.ExprOp) -> None:
        self.line(f"{self.loose(op.value)};")

    def s_return(self, op: clike.ReturnOp) -> None:
        value = self.loose(op.value)
        self.line(f"return {value};" if value else "return;")

    def s_break(self, op: clike.BreakOp) -> None:
        self.line("break;")

    def s_continue(self, op: clike.ContinueOp) -> None:
        self.line("continue;")

    def s_comment(self, op: clike.CommentOp) -> None:
        self.line(f"/* {op.text.data} */")

    def leaving(self, block: Block) -> str | None:
        """The one statement of a block, as text, where it goes elsewhere."""
        op = clike.lone(block)
        if not isinstance(op, clike.Leave):
            return None
        self.statement(op)
        return self.lines.pop().strip()

    def s_if(self, op: clike.IfOp) -> None:
        otherwise = op.otherwise.block
        leaving = self.leaving(op.then.block) if otherwise.first_op is None else None
        if leaving is not None:
            self.line(f"if ({self.loose(op.cond)}) {leaving}")
            return
        self.line(f"if ({self.loose(op.cond)}) {{")
        self.block(op.then.block)
        while otherwise.first_op is not None:
            chained = clike.lone(otherwise)
            if not isinstance(chained, clike.IfOp):
                self.line("} else {")
                self.block(otherwise)
                break
            # An `if` alone in an `else` reads as one more arm of a chain.
            self.line(f"}} else if ({self.loose(chained.cond)}) {{")
            self.block(chained.then.block)
            otherwise = chained.otherwise.block
        self.line("}")

    def s_while(self, op: clike.WhileOp) -> None:
        self.line(f"while ({self.loose(op.cond)}) {{")
        self.block(op.body.block)
        self.line("}")

    def s_do(self, op: clike.DoOp) -> None:
        self.line("do {")
        self.block(op.body.block)
        self.line(f"}} while ({self.loose(op.cond)});")

    def s_for(self, op: clike.ForOp) -> None:
        self.line(f"for ({self.start(op)}; {self.loose(op.cond)}; {self.loose(op.step)}) {{")
        self.block(op.body.block)
        self.line("}")

    def start(self, op: clike.ForOp) -> str:
        """What a `for` does before its first turn: an expression, or a declaration."""
        first = op.init.block.first_op if op.init.blocks else None
        if isinstance(first, clike.LocalOp):
            return self.declaration(first).removesuffix(";")
        return self.loose(op.init)

    def s_switch(self, op: clike.SwitchOp) -> None:
        self.line(f"switch ({self.loose(op.value)}) {{")
        for value, case in zip(op.values.data, op.cases, strict=True):
            self.line(f"case {value.data}:")
            self.case(case.block)
        if op.default.block.first_op is not None:
            self.line("default:")
            self.case(op.default.block)
        self.line("}")

    def case(self, block: Block) -> None:
        """A case's statements; braced when it declares a variable, which a label
        cannot stand right before in C, and a jump to the next label must not cross."""
        if not any(isinstance(op, clike.LocalOp) for op in block.ops):
            self.block(block)
            return
        self.line(INDENT + "{")
        self.depth += 1
        self.block(block)
        self.depth -= 1
        self.line(INDENT + "}")

    # The function

    def text(self) -> str:
        # The parameters are declared in the heading.
        ops = [op for op in self.function.body.block.ops if not isinstance(op, clike.ParamOp)]
        work = next((i for i, op in enumerate(ops) if not declares(op)), len(ops))
        for text in self.opening():
            self.line(text)
        for op in ops[:work]:
            self.statement(op)
        if self.lines and work < len(ops):
            # A blank line between the declarations and the work.
            self.lines.append("")
        if any(isinstance(op, clike.GotoOp) for op in self.function.walk()):
            self.line(f"/* not structured: {self.unstructured} */")
        for op in ops[work:]:
            self.statement(op)
        return "\n".join([*self.heading(), *self.lines, "}"]) + "\n"


def declares(op: Operation) -> bool:
    """Whether a statement only declares: a variable with no first value, or an array, which
    starts as a constant where it starts as anything."""
    return isinstance(op, clike.LocalOp) and (
        not op.init.blocks or isinstance(clike.held(op.result), clike.ArrayType)
    )
