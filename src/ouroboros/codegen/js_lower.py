"""Rewrites a JavaScript tree so that an older edition can say it.

Each lowering is one function, named for the construct it removes and run
only when the edition asked for is older than that construct. A docstring
says what the rewrite does not keep. A construct with no lowering is refused
by name: the table of constructs and editions in `loaders/javascript.py` is
asked again after lowering, and whatever is still too new stops the printing.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from ouroboros.core.languages import Target
from ouroboros.core.registry import PluginError
from ouroboros.loaders.javascript import LOGICAL_ASSIGNMENT, constructs, nodes

Tree = dict[str, Any]


def _name(name: str) -> Tree:
    return {"type": "Identifier", "name": name}


def _text(value: str) -> Tree:
    return {"type": "Literal", "value": value, "raw": json.dumps(value)}


def power(node: Tree) -> Tree:
    """`a ** b` as `Math.pow(a, b)`. Wrong for big integers, and if `Math.pow` was replaced."""
    if node["type"] == "BinaryExpression" and node["operator"] == "**":
        callee = {
            "type": "MemberExpression",
            "computed": False,
            "object": _name("Math"),
            "property": _name("pow"),
        }
        return {
            "type": "CallExpression",
            "callee": callee,
            "arguments": [node["left"], node["right"]],
        }
    named = node["type"] == "AssignmentExpression" and node["left"]["type"] == "Identifier"
    if named and node["operator"] == "**=":
        raised = power({**node, "type": "BinaryExpression", "operator": "**"})
        return {**node, "operator": "=", "right": raised}
    return node


def template(node: Tree) -> Tree:
    """A template literal as `"..." + a + "..."`.

    A value is turned to text as `+` does it (`valueOf` first), not as a
    template does (`toString` first); they differ for objects that have both.
    """
    if node["type"] != "TemplateLiteral":
        return node
    made = _text(node["quasis"][0]["value"]["cooked"])
    for value, quasi in zip(node["expressions"], node["quasis"][1:], strict=True):
        made = {"type": "BinaryExpression", "operator": "+", "left": made, "right": value}
        if quasi["value"]["cooked"]:
            made = {
                "type": "BinaryExpression",
                "operator": "+",
                "left": made,
                "right": _text(quasi["value"]["cooked"]),
            }
    return made


def shorthand(node: Tree) -> Tree:
    """`{a, f() {}}` as `{a: a, f: function () {}}`. A method that uses `super` is left alone."""
    if node["type"] != "Property" or node.get("kind", "init") != "init":
        return node
    if node.get("method") and not _uses(node["value"]["body"], ("Super",)):
        return {**node, "method": False}
    return {**node, "shorthand": False} if node.get("shorthand") else node


def catch(node: Tree) -> Tree:
    """`catch {` as `catch (_unused) {`. The name is visible in the handler; nothing reads it."""
    if node["type"] == "CatchClause" and node.get("param") is None:
        return {**node, "param": _name("_unused")}
    return node


def _uses(body: Tree, kinds: tuple[str, ...], names: tuple[str, ...] = ()) -> bool:
    """Whether `body` mentions one of these, outside functions that have their own."""
    if body["type"] in kinds or (body["type"] == "Identifier" and body["name"] in names):
        return True
    for field, child in body.items():
        if body["type"] in ("FunctionExpression", "FunctionDeclaration") and field == "body":
            continue
        for item in child if isinstance(child, list) else [child]:
            if isinstance(item, dict) and "type" in item and _uses(item, kinds, names):
                return True
    return False


def arrow(node: Tree) -> Tree:
    """An arrow function as a function expression.

    Only one that mentions none of `this`, `arguments`, `super` and
    `new.target` is rewritten, since those mean the enclosing function's in
    an arrow. Unlike an arrow, the result can be called with `new`.
    """
    if node["type"] != "ArrowFunctionExpression":
        return node
    if _uses(node["body"], ("ThisExpression", "Super", "MetaProperty"), ("arguments",)):
        return node
    body = node["body"]
    if node.get("expression") or body["type"] != "BlockStatement":
        body = {"type": "BlockStatement", "body": [{"type": "ReturnStatement", "argument": body}]}
    return {**node, "type": "FunctionExpression", "id": None, "expression": False, "body": body}


def logical(node: Tree) -> Tree:
    """`a ||= b` as `a || (a = b)`, for a plain name on the left."""
    named = node["type"] == "AssignmentExpression" and node["left"]["type"] == "Identifier"
    if not named or node["operator"] not in LOGICAL_ASSIGNMENT:
        return node
    return {
        "type": "LogicalExpression",
        "operator": node["operator"][:-1],
        "left": node["left"],
        "right": {**node, "operator": "="},
    }


# Each lowering with the edition its construct came in with, newest construct first,
# since what one writes (a `||` from `||=`) another may still have to lower.
LOWERINGS: tuple[tuple[str, Callable[[Tree], Tree]], ...] = (
    ("es2021", logical),
    ("es2019", catch),
    ("es2016", power),
    ("es2015", template),
    ("es2015", shorthand),
    ("es2015", arrow),
)


def _rewritten(tree: Any, rewrite: Callable[[Tree], Tree]) -> Any:
    """`tree` with `rewrite` applied to every node, innermost first."""
    if isinstance(tree, list):
        return [_rewritten(item, rewrite) for item in tree]
    if not isinstance(tree, dict):
        return tree
    made = {field: _rewritten(child, rewrite) for field, child in tree.items()}
    return rewrite(made) if "type" in made else made


def lower(tree: Tree, target: Target) -> Tree:
    """`tree` for `target`, or a refusal that names what `target` cannot say yet."""
    for came_in, rewrite in LOWERINGS:
        if not target.at_least(came_in):
            tree = _rewritten(tree, rewrite)
    for came_in, name in constructs(tree):
        if not target.at_least(came_in):
            raise PluginError(
                f"{name} ({came_in}) has no lowering to {target.version} yet; "
                f"print it for {came_in} or later"
            )
    assert all(node["type"] for node, _ in nodes(tree))
    return tree
