"""Prints a JavaScript syntax tree (the ESTree shape) as source text.

Parentheses are written only where the grammar needs them, from a table of
how tightly each kind of expression binds. The places where JavaScript's
grammar needs more care than that are each named where they are handled: a
statement that would start with `{`, `function`, `class` or `let [`; `in`
inside the head of a `for`; an arrow whose body is an object; `-` beside `-`.
"""

from __future__ import annotations

import json
from typing import Any

from xdsl.dialects.builtin import ModuleOp

from ouroboros.codegen.js_lower import lower
from ouroboros.core.interfaces import CodeEmitter
from ouroboros.core.languages import Target
from ouroboros.core.registry import register_emitter
from ouroboros.dialects.jsir import to_tree
from ouroboros.passes.context import FunctionContext

Tree = dict[str, Any]

INDENT = "  "

# How tightly an expression binds; a child that binds less tightly than its
# place needs is parenthesised.
SEQUENCE, ASSIGN, CONDITIONAL, NULLISH, OR, AND, UNARY, POSTFIX, CALL, PRIMARY = (
    1, 2, 3, 4, 5, 6, 16, 17, 18, 20,
)  # fmt: skip
BINARY = {
    "??": NULLISH, "||": OR, "&&": AND, "|": 7, "^": 8, "&": 9,
    "==": 10, "!=": 10, "===": 10, "!==": 10,
    "<": 11, ">": 11, "<=": 11, ">=": 11, "in": 11, "instanceof": 11,
    "<<": 12, ">>": 12, ">>>": 12, "+": 13, "-": 13, "*": 14, "/": 14, "%": 14, "**": 15,
}  # fmt: skip


def level_of(node: Tree) -> int:
    kind = node["type"]
    if kind == "SequenceExpression":
        return SEQUENCE
    if kind in ("AssignmentExpression", "ArrowFunctionExpression", "YieldExpression"):
        return ASSIGN
    if kind == "ConditionalExpression":
        return CONDITIONAL
    if kind in ("BinaryExpression", "LogicalExpression"):
        return BINARY[node["operator"]]
    if kind in ("UnaryExpression", "AwaitExpression"):
        return UNARY
    if kind == "UpdateExpression":
        return UNARY if node["prefix"] else POSTFIX
    if kind in ("CallExpression", "NewExpression", "MemberExpression", "ChainExpression",
                "TaggedTemplateExpression", "ImportExpression"):  # fmt: skip
        return CALL
    return PRIMARY


def takes_else(node: Tree) -> bool:
    """Whether an `else` written after `node` would be taken by an `if` inside it."""
    while True:
        kind = node["type"]
        if kind == "IfStatement":
            if node.get("alternate") is None:
                return True
            node = node["alternate"]
        elif kind in ("ForStatement", "ForInStatement", "ForOfStatement", "WhileStatement",
                      "WithStatement", "LabeledStatement"):  # fmt: skip
            node = node["body"]
        else:
            return False


class JsPrinter:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.depth = 0
        # Set while the head of a `for` is printed, where a bare `in` would end it.
        self.no_in = False

    # Statements

    def line(self, text: str) -> None:
        self.lines.append(INDENT * self.depth + text if text else "")

    def program(self, tree: Tree) -> str:
        for statement in tree["body"]:
            self.statement(statement)
        return "\n".join(self.lines) + "\n"

    def body(self, node: Tree, head: str, tail: str = "") -> None:
        """`head`, then what it governs: a block on the same line, or one statement below."""
        if node["type"] == "BlockStatement":
            self.line(f"{head} {{")
            self.block(node["body"])
            self.line("}" + tail)
        else:
            self.line(head)
            self.depth += 1
            self.statement(node)
            self.depth -= 1
            if tail:
                self.line(tail.strip())

    def block(self, statements: list[Tree]) -> None:
        self.depth += 1
        for statement in statements:
            self.statement(statement)
        self.depth -= 1

    def statement(self, node: Tree) -> None:
        getattr(self, f"s_{node['type']}")(node)

    def s_ExpressionStatement(self, node: Tree) -> None:
        text = self.expr(node["expression"], SEQUENCE)
        # At the start of a statement these would be read as something else.
        if text.startswith(("{", "function", "class", "let [", "async function")):
            text = f"({text})"
        self.line(text + ";")

    def s_BlockStatement(self, node: Tree) -> None:
        self.line("{")
        self.block(node["body"])
        self.line("}")

    def s_EmptyStatement(self, node: Tree) -> None:
        self.line(";")

    def s_DebuggerStatement(self, node: Tree) -> None:
        self.line("debugger;")

    def declaration(self, node: Tree) -> str:
        parts = []
        for one in node["declarations"]:
            text = self.expr(one["id"], PRIMARY)
            if one.get("init") is not None:
                text += " = " + self.expr(one["init"], ASSIGN)
            parts.append(text)
        return f"{node['kind']} {', '.join(parts)}"

    def s_VariableDeclaration(self, node: Tree) -> None:
        self.line(self.declaration(node) + ";")

    def function(self, node: Tree, name: str = "", method: bool = False) -> list[str]:
        """The lines of a function: its heading and `{`, its body, and `}`."""
        words = ("async " if node.get("async") else "") + ("" if method else "function")
        star = "*" if node.get("generator") else ""
        if method:
            head = f"{words}{star}{name}"
        else:
            head = f"{words}{star}{' ' + name if name else (' ' if not star else '')}".rstrip()
            head += "" if name else " "
        inner = JsPrinter()
        inner.depth = self.depth
        inner.block(node["body"]["body"])
        opens = f"{head.rstrip() if name else head}({self.params(node['params'])}) {{"
        return [opens, *inner.lines, INDENT * self.depth + "}"]

    def params(self, params: list[Tree]) -> str:
        return ", ".join(self.expr(param, ASSIGN) for param in params)

    def joined(self, lines: list[str]) -> str:
        """Lines made for an expression, as text that continues the line being written."""
        return "\n".join(lines)

    def s_FunctionDeclaration(self, node: Tree) -> None:
        name = node["id"]["name"] if node.get("id") else ""
        first, *rest = self.function(node, name)
        self.line(first)
        self.lines += rest

    def klass(self, node: Tree) -> list[str]:
        head = "class"
        if node.get("id"):
            head += " " + node["id"]["name"]
        if node.get("superClass"):
            head += " extends " + self.expr(node["superClass"], CALL)
        lines = [head + " {"]
        self.depth += 1
        for member in node["body"]["body"]:
            static = "static " if member.get("static") else ""
            if member["type"] == "StaticBlock":
                inner = JsPrinter()
                inner.depth = self.depth
                inner.block(member["body"])
                lines += [INDENT * self.depth + "static {", *inner.lines, INDENT * self.depth + "}"]
                continue
            key = self.key(member)
            if member["type"] == "PropertyDefinition":
                value = (
                    ""
                    if member.get("value") is None
                    else " = " + self.expr(member["value"], ASSIGN)
                )
                lines.append(INDENT * self.depth + f"{static}{key}{value};")
                continue
            kind = member["kind"] + " " if member["kind"] in ("get", "set") else ""
            first, *rest = self.function(member["value"], key, method=True)
            lines += [INDENT * self.depth + static + kind + first, *rest]
        self.depth -= 1
        lines.append(INDENT * self.depth + "}")
        return lines

    def s_ClassDeclaration(self, node: Tree) -> None:
        first, *rest = self.klass(node)
        self.line(first)
        self.lines += rest

    def s_ReturnStatement(self, node: Tree) -> None:
        argument = node.get("argument")
        self.line("return;" if argument is None else f"return {self.expr(argument, SEQUENCE)};")

    def s_ThrowStatement(self, node: Tree) -> None:
        self.line(f"throw {self.expr(node['argument'], SEQUENCE)};")

    def s_BreakStatement(self, node: Tree) -> None:
        self.line("break" + (f" {node['label']['name']}" if node.get("label") else "") + ";")

    def s_ContinueStatement(self, node: Tree) -> None:
        self.line("continue" + (f" {node['label']['name']}" if node.get("label") else "") + ";")

    def s_LabeledStatement(self, node: Tree) -> None:
        self.line(f"{node['label']['name']}:")
        self.statement(node["body"])

    def s_IfStatement(self, node: Tree) -> None:
        head = f"if ({self.expr(node['test'], SEQUENCE)})"
        while True:
            then: Tree = node["consequent"]
            other = node.get("alternate")
            if other is None:
                self.body(then, head)
                return
            if takes_else(then):
                # Without braces the `else` would join the `if` inside.
                then = {"type": "BlockStatement", "body": [then]}
            braces = then["type"] == "BlockStatement"
            if braces:
                self.line(f"{head} {{")
                self.block(list(then["body"]))
            else:
                self.body(then, head)
            close = "} else" if braces else "else"
            if other["type"] == "IfStatement":
                head = f"{close} if ({self.expr(other['test'], SEQUENCE)})"
                node = other
                continue
            self.body(other, close)
            return

    def s_WhileStatement(self, node: Tree) -> None:
        self.body(node["body"], f"while ({self.expr(node['test'], SEQUENCE)})")

    def s_DoWhileStatement(self, node: Tree) -> None:
        tail = f" while ({self.expr(node['test'], SEQUENCE)});"
        self.body(node["body"], "do", tail)

    def head(self, node: Tree | None) -> str:
        """A declaration or an expression in the head of a `for`."""
        if node is None:
            return ""
        self.no_in = True
        try:
            if node["type"] == "VariableDeclaration":
                return self.declaration(node)
            return self.expr(node, SEQUENCE)
        finally:
            self.no_in = False

    def s_ForStatement(self, node: Tree) -> None:
        test = "" if node.get("test") is None else " " + self.expr(node["test"], SEQUENCE)
        update = "" if node.get("update") is None else " " + self.expr(node["update"], SEQUENCE)
        self.body(node["body"], f"for ({self.head(node.get('init'))};{test};{update})")

    def s_ForInStatement(self, node: Tree) -> None:
        head = f"for ({self.head(node['left'])} in {self.expr(node['right'], SEQUENCE)})"
        self.body(node["body"], head)

    def s_ForOfStatement(self, node: Tree) -> None:
        word = "for await" if node.get("await") else "for"
        head = f"{word} ({self.head(node['left'])} of {self.expr(node['right'], ASSIGN)})"
        self.body(node["body"], head)

    def s_SwitchStatement(self, node: Tree) -> None:
        self.line(f"switch ({self.expr(node['discriminant'], SEQUENCE)}) {{")
        self.depth += 1
        for case in node["cases"]:
            test = case.get("test")
            self.line("default:" if test is None else f"case {self.expr(test, SEQUENCE)}:")
            self.block(case["consequent"])
        self.depth -= 1
        self.line("}")

    def s_TryStatement(self, node: Tree) -> None:
        self.line("try {")
        self.block(node["block"]["body"])
        handler = node.get("handler")
        if handler is not None:
            param = handler.get("param")
            self.line(
                "} catch {" if param is None else f"}} catch ({self.expr(param, PRIMARY)}) {{"
            )
            self.block(handler["body"]["body"])
        if node.get("finalizer") is not None:
            self.line("} finally {")
            self.block(node["finalizer"]["body"])
        self.line("}")

    def specifier(self, node: Tree) -> str:
        if node["type"] == "ImportDefaultSpecifier":
            return self.expr(node["local"], PRIMARY)
        if node["type"] == "ImportNamespaceSpecifier":
            return f"* as {self.expr(node['local'], PRIMARY)}"
        first = node["imported"] if node["type"] == "ImportSpecifier" else node["local"]
        second = node["local"] if node["type"] == "ImportSpecifier" else node["exported"]
        a, b = self.expr(first, PRIMARY), self.expr(second, PRIMARY)
        return a if a == b else f"{a} as {b}"

    def s_ImportDeclaration(self, node: Tree) -> None:
        plain = [
            self.specifier(one) for one in node["specifiers"] if one["type"] != "ImportSpecifier"
        ]
        named = [
            self.specifier(one) for one in node["specifiers"] if one["type"] == "ImportSpecifier"
        ]
        if named or not plain:
            plain.append("{ " + ", ".join(named) + " }" if named else "{}")
        source = self.expr(node["source"], PRIMARY)
        self.line(
            f"import {', '.join(plain)} from {source};"
            if node["specifiers"]
            else f"import {source};"
        )

    def s_ExportNamedDeclaration(self, node: Tree) -> None:
        if node.get("declaration") is not None:
            start = len(self.lines)
            self.statement(node["declaration"])
            self.lines[start] = INDENT * self.depth + "export " + self.lines[start].lstrip()
            return
        names = ", ".join(self.specifier(one) for one in node["specifiers"])
        source = f" from {self.expr(node['source'], PRIMARY)}" if node.get("source") else ""
        self.line(f"export {{ {names} }}{source};" if names else f"export {{}}{source};")

    def s_ExportDefaultDeclaration(self, node: Tree) -> None:
        inner = node["declaration"]
        start = len(self.lines)
        if inner["type"] in ("FunctionDeclaration", "ClassDeclaration"):
            self.statement(inner)
        else:
            self.line(self.expr(inner, ASSIGN) + ";")
        self.lines[start] = INDENT * self.depth + "export default " + self.lines[start].lstrip()

    def s_ExportAllDeclaration(self, node: Tree) -> None:
        self.line(f"export * from {self.expr(node['source'], PRIMARY)};")

    def s_WithStatement(self, node: Tree) -> None:
        self.body(node["body"], f"with ({self.expr(node['object'], SEQUENCE)})")

    # Expressions

    def expr(self, node: Tree, level: int) -> str:
        """`node` as text, in parentheses when it binds less tightly than `level`."""
        text = getattr(self, f"e_{node['type']}")(node)
        mine = level_of(node)
        if mine < level or (self.no_in and node.get("operator") == "in"):
            return f"({text})"
        return text

    def e_Identifier(self, node: Tree) -> str:
        return str(node["name"])

    def e_PrivateIdentifier(self, node: Tree) -> str:
        return "#" + str(node["name"])

    def e_Literal(self, node: Tree) -> str:
        # What the source wrote says the most: a regular expression, a big
        # number and the base of a number are only there.
        if node.get("raw") is not None:
            return str(node["raw"])
        value = node.get("value")
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return json.dumps(value)

    def e_ThisExpression(self, node: Tree) -> str:
        return "this"

    def e_Super(self, node: Tree) -> str:
        return "super"

    def e_Import(self, node: Tree) -> str:
        return "import"

    def e_MetaProperty(self, node: Tree) -> str:
        return f"{node['meta']['name']}.{node['property']['name']}"

    def e_ArrayExpression(self, node: Tree) -> str:
        items = ["" if item is None else self.expr(item, ASSIGN) for item in node["elements"]]
        # A hole at the end needs its comma kept.
        tail = "," if items and items[-1] == "" else ""
        return f"[{', '.join(items)}{tail}]"

    e_ArrayPattern = e_ArrayExpression

    def key(self, node: Tree) -> str:
        text = self.expr(node["key"], ASSIGN)
        return f"[{text}]" if node.get("computed") else text

    def property(self, node: Tree) -> str:
        if node["type"] in ("SpreadElement", "RestElement"):
            return "..." + self.expr(node["argument"], ASSIGN)
        key, value = self.key(node), node["value"]
        if node.get("method") or node.get("kind") in ("get", "set"):
            kind = node["kind"] + " " if node.get("kind") in ("get", "set") else ""
            return kind + self.joined(self.function(value, key, method=True))
        if node.get("shorthand"):
            return self.expr(value, ASSIGN)
        return f"{key}: {self.expr(value, ASSIGN)}"

    def e_ObjectExpression(self, node: Tree) -> str:
        if not node["properties"]:
            return "{}"
        self.depth += 1
        pad = "\n" + INDENT * self.depth
        text = "{" + pad + ("," + pad).join(self.property(one) for one in node["properties"])
        self.depth -= 1
        return text + "\n" + INDENT * self.depth + "}"

    def e_ObjectPattern(self, node: Tree) -> str:
        return "{" + ", ".join(self.property(one) for one in node["properties"]) + "}"

    def e_FunctionExpression(self, node: Tree) -> str:
        name = node["id"]["name"] if node.get("id") else ""
        return self.joined(self.function(node, name))

    def e_ArrowFunctionExpression(self, node: Tree) -> str:
        head = ("async " if node.get("async") else "") + f"({self.params(node['params'])}) =>"
        body = node["body"]
        if body["type"] == "BlockStatement":
            inner = JsPrinter()
            inner.depth = self.depth
            inner.block(body["body"])
            return "\n".join([head + " {", *inner.lines, INDENT * self.depth + "}"])
        text = self.expr(body, ASSIGN)
        # A body that starts with `{` would be read as a block.
        return f"{head} ({text})" if text.startswith("{") else f"{head} {text}"

    def e_ClassExpression(self, node: Tree) -> str:
        return self.joined(self.klass(node))

    def e_TemplateLiteral(self, node: Tree) -> str:
        text = "`"
        for index, quasi in enumerate(node["quasis"]):
            text += quasi["value"]["raw"]
            if index < len(node["expressions"]):
                text += "${" + self.expr(node["expressions"][index], SEQUENCE) + "}"
        return text + "`"

    def e_TaggedTemplateExpression(self, node: Tree) -> str:
        return self.expr(node["tag"], CALL) + self.e_TemplateLiteral(node["quasi"])

    def e_MemberExpression(self, node: Tree) -> str:
        target = self.expr(node["object"], CALL)
        if node["object"]["type"] == "Literal" and target.isdigit():
            target = f"({target})"
        if node["object"]["type"] == "NewExpression" and not node["object"]["arguments"]:
            target = f"({target})"
        chain = "?." if node.get("optional") else ""
        if node.get("computed"):
            return f"{target}{chain}[{self.expr(node['property'], SEQUENCE)}]"
        return f"{target}{chain or '.'}{self.expr(node['property'], PRIMARY)}"

    def arguments(self, node: Tree) -> str:
        return ", ".join(self.expr(one, ASSIGN) for one in node["arguments"])

    def e_CallExpression(self, node: Tree) -> str:
        chain = "?." if node.get("optional") else ""
        return f"{self.expr(node['callee'], CALL)}{chain}({self.arguments(node)})"

    def e_NewExpression(self, node: Tree) -> str:
        callee = self.expr(node["callee"], CALL)
        # A call inside what is constructed would take the arguments for itself.
        if "(" in callee and not callee.startswith("("):
            callee = f"({callee})"
        return f"new {callee}({self.arguments(node)})"

    def e_ChainExpression(self, node: Tree) -> str:
        return self.expr(node["expression"], CALL)

    def e_ImportExpression(self, node: Tree) -> str:
        return f"import({self.expr(node['source'], ASSIGN)})"

    def e_SpreadElement(self, node: Tree) -> str:
        return "..." + self.expr(node["argument"], ASSIGN)

    e_RestElement = e_SpreadElement

    def e_AssignmentPattern(self, node: Tree) -> str:
        return f"{self.expr(node['left'], PRIMARY)} = {self.expr(node['right'], ASSIGN)}"

    def e_UnaryExpression(self, node: Tree) -> str:
        operator, argument = node["operator"], self.expr(node["argument"], UNARY)
        # A word needs a space after it, and `- -x` must not become `--x`.
        gap = " " if operator.isalpha() or argument.startswith(operator[-1]) else ""
        return f"{operator}{gap}{argument}"

    def e_UpdateExpression(self, node: Tree) -> str:
        argument = self.expr(node["argument"], UNARY if node["prefix"] else POSTFIX)
        return node["operator"] + argument if node["prefix"] else argument + node["operator"]

    def e_BinaryExpression(self, node: Tree) -> str:
        operator, mine = node["operator"], BINARY[node["operator"]]
        # `**` groups to the right and may not have a unary on its left; the rest group left.
        if operator == "**":
            left = self.expr(node["left"], POSTFIX)
            return f"{left} ** {self.expr(node['right'], mine)}"
        left, right = self.expr(node["left"], mine), self.expr(node["right"], mine + 1)
        return f"{left} {operator} {right}"

    def e_LogicalExpression(self, node: Tree) -> str:
        operator, mine = node["operator"], BINARY[node["operator"]]

        def side(child: Tree, level: int) -> str:
            # `??` may not be mixed with `||` or `&&` without parentheses.
            other = child["type"] == "LogicalExpression" and (
                (operator == "??") != (child["operator"] == "??")
            )
            return f"({self.expr(child, SEQUENCE)})" if other else self.expr(child, level)

        return f"{side(node['left'], mine)} {operator} {side(node['right'], mine + 1)}"

    def e_AssignmentExpression(self, node: Tree) -> str:
        left = self.expr(node["left"], CALL)
        if node["left"]["type"] == "ObjectPattern":
            left = left  # The statement printer adds the parentheses a leading `{` needs.
        return f"{left} {node['operator']} {self.expr(node['right'], ASSIGN)}"

    def e_ConditionalExpression(self, node: Tree) -> str:
        test = self.expr(node["test"], NULLISH)
        then = self.expr(node["consequent"], ASSIGN)
        return f"{test} ? {then} : {self.expr(node['alternate'], ASSIGN)}"

    def e_SequenceExpression(self, node: Tree) -> str:
        return ", ".join(self.expr(one, ASSIGN) for one in node["expressions"])

    def e_YieldExpression(self, node: Tree) -> str:
        word = "yield*" if node.get("delegate") else "yield"
        argument = node.get("argument")
        return word if argument is None else f"{word} {self.expr(argument, ASSIGN)}"

    def e_AwaitExpression(self, node: Tree) -> str:
        return f"await {self.expr(node['argument'], UNARY)}"


def print_tree(tree: Tree) -> str:
    """The source text of a whole program's tree."""
    return JsPrinter().program(tree)


@register_emitter
class JavaScriptPrinter(CodeEmitter):
    """Prints JavaScript's IR as JavaScript, for the edition asked for."""

    name = "javascript"
    reads = ("tree",)
    language = "javascript"

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        target = Target.of("javascript", context.version)
        return print_tree(lower(to_tree(module), target))
