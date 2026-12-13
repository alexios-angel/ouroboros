"""The `jsir` dialect: JavaScript as an IR that is its syntax tree, one operation a node.

The design follows Google's JSIR (github.com/google/jsir, Apache-2.0), read
from its `docs/intermediate_representation_design.md`; none of its code is
here. What is taken from it:

- every node of the tree (the ESTree shape) is one operation, and a run of
  straight-line code is the post-order walk of its tree;
- a child that is evaluated once, where its parent stands, is an operand; a
  child that may run later, many times or not at all (a loop's test, the
  right side of `&&`, a function's body) is a region;
- a name that is assigned to is a different operation (`jsir.identifier_ref`)
  from a name that is read (`jsir.identifier`);
- nothing is lost, so the IR lifts back to the tree: statements are found,
  and each one's operands are followed back into one expression.

Where it differs: JSIR generates a class with typed fields for each kind of
node. Here every kind has its own operation name, but one shape: the node's
own data is kept as text (JSON) in which each child is a placeholder naming
an operand or a region. A new kind of node a later edition adds is then a
name, not code.
"""

from __future__ import annotations

import json
from typing import Any

from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.ir import (
    Block,
    Dialect,
    Operation,
    ParametrizedAttribute,
    Region,
    SSAValue,
    TypeAttribute,
)
from xdsl.irdl import (
    IRDLOperation,
    irdl_attr_definition,
    irdl_op_definition,
    prop_def,
    traits_def,
    var_operand_def,
    var_region_def,
    var_result_def,
)
from xdsl.traits import IsTerminator, NoTerminator

Tree = dict[str, Any]


@irdl_attr_definition
class AnyType(ParametrizedAttribute, TypeAttribute):
    """The type of every JavaScript value: the language has no others to tell apart here."""

    name = "jsir.any"


ANY = AnyType()


class NodeOp(IRDLOperation):
    """One node of the tree. A subclass exists for each kind, differing only in name."""

    # The node as JSON, with each child replaced by a placeholder.
    node = prop_def(StringAttr)
    args = var_operand_def()
    # One value when the node is an expression, none when it is a statement.
    out = var_result_def()
    bodies = var_region_def()

    traits = traits_def(NoTerminator())

    @property
    def data(self) -> Tree:
        return json.loads(self.node.data)

    @property
    def kind(self) -> str:
        return str(self.data["type"])


@irdl_op_definition
class ExprRegionEnd(IRDLOperation):
    """Ends a region that holds expressions, and says which values they are."""

    name = "jsir.expr_region_end"

    args = var_operand_def()

    traits = traits_def(IsTerminator())


# Nodes that only group parts of another node; they are kept inside its data.
HELPERS = frozenset(
    [
        "Property",
        "VariableDeclarator",
        "SwitchCase",
        "CatchClause",
        "TemplateElement",
        "MethodDefinition",
        "PropertyDefinition",
        "ClassBody",
        "ImportSpecifier",
        "ImportDefaultSpecifier",
        "ImportNamespaceSpecifier",
        "ExportSpecifier",
    ]
)

# Children evaluated once, in order, where their parent stands. Every other
# expression child may run later or not at all, and is a region.
EAGER = frozenset(
    {
        ("BinaryExpression", "left"), ("BinaryExpression", "right"),
        ("UnaryExpression", "argument"), ("UpdateExpression", "argument"),
        ("AssignmentExpression", "left"), ("AssignmentExpression", "right"),
        ("LogicalExpression", "left"), ("ConditionalExpression", "test"),
        ("CallExpression", "callee"), ("CallExpression", "arguments"),
        ("NewExpression", "callee"), ("NewExpression", "arguments"),
        ("MemberExpression", "object"), ("MemberExpression", "property"),
        ("ChainExpression", "expression"), ("SequenceExpression", "expressions"),
        ("ArrayExpression", "elements"), ("ObjectExpression", "properties"),
        ("Property", "key"), ("Property", "value"), ("SpreadElement", "argument"),
        ("TemplateLiteral", "expressions"), ("TaggedTemplateExpression", "tag"),
        ("TaggedTemplateExpression", "quasi"), ("AwaitExpression", "argument"),
        ("YieldExpression", "argument"), ("ExpressionStatement", "expression"),
        ("ReturnStatement", "argument"), ("ThrowStatement", "argument"),
        ("IfStatement", "test"), ("SwitchStatement", "discriminant"),
        ("VariableDeclarator", "id"), ("VariableDeclarator", "init"),
        ("WithStatement", "object"), ("ImportExpression", "source"),
        ("ClassDeclaration", "superClass"), ("ClassExpression", "superClass"),
    }
)  # fmt: skip

# Children that name a place to store into, not a value to read.
PLACES = frozenset(
    {
        ("AssignmentExpression", "left"), ("UpdateExpression", "argument"),
        ("VariableDeclarator", "id"), ("ForInStatement", "left"), ("ForOfStatement", "left"),
        ("CatchClause", "param"), ("AssignmentPattern", "left"), ("RestElement", "argument"),
        ("ArrayPattern", "elements"), ("FunctionDeclaration", "params"),
        ("FunctionExpression", "params"), ("ArrowFunctionExpression", "params"),
    }
)  # fmt: skip

# Kinds of node that are a place only when they stand in one.
REFERENCES = {"Identifier": "IdentifierRef", "MemberExpression": "MemberExpressionRef"}

OPERATIONS: dict[str, type[NodeOp]] = {}


def _snake(kind: str) -> str:
    return "".join("_" + c.lower() if c.isupper() else c for c in kind).lstrip("_")


def operation(kind: str) -> type[NodeOp]:
    """The operation for a kind of node, made the first time the kind is met."""
    if kind not in OPERATIONS:
        made = type(f"{kind}Op", (NodeOp,), {"name": f"jsir.{_snake(kind)}"})
        OPERATIONS[kind] = irdl_op_definition(made)
    return OPERATIONS[kind]


def is_statement(node: Tree) -> bool:
    kind = str(node["type"])
    return kind == "Program" or kind.endswith(("Statement", "Declaration"))


def is_node(value: object) -> bool:
    return isinstance(value, dict) and "type" in value


class _Builder:
    """Turns a tree into operations, appending them to the block being filled."""

    def __init__(self) -> None:
        self.block = Block()

    def statement(self, node: Tree) -> None:
        self.emit(node, place=False)

    def emit(self, node: Tree, place: bool) -> SSAValue | None:
        """Add the operation for `node`, after those of its eager children."""
        args: list[SSAValue] = []
        regions: list[Region] = []
        data = self.fill(node, args, regions)
        kind = str(node["type"])
        if place and kind in REFERENCES:
            kind = REFERENCES[kind]
        op = operation(kind).create(
            operands=args,
            result_types=[] if is_statement(node) else [ANY],
            properties={"node": StringAttr(json.dumps(data, sort_keys=True))},
            regions=regions,
        )
        self.block.add_op(op)
        return op.results[0] if op.results else None

    def fill(self, node: Tree, args: list[SSAValue], regions: list[Region]) -> Tree:
        """The node's own data, its children taken out into `args` and `regions`."""
        kind = str(node["type"])
        data: Tree = {}
        for field, child in node.items():
            where = (kind, field)
            if is_node(child):
                data[field] = self.child(child, where, args, regions)
            elif isinstance(child, list) and any(is_node(item) for item in child):
                if all(is_node(item) and is_statement(item) for item in child):
                    data[field] = {"$region": len(regions), "holds": "statements"}
                    regions.append(self.region(child, where, many=True))
                else:
                    data[field] = [
                        self.child(item, where, args, regions) if is_node(item) else item
                        for item in child
                    ]
            else:
                data[field] = child
        return data

    def child(
        self, node: Tree, where: tuple[str, str], args: list[SSAValue], regions: list[Region]
    ) -> Tree:
        if node["type"] in HELPERS:
            return self.fill(node, args, regions)
        if is_statement(node):
            regions.append(self.region([node], where, many=False))
            return {"$region": len(regions) - 1, "holds": "statement"}
        if where in EAGER:
            value = self.emit(node, where in PLACES)
            assert value is not None
            args.append(value)
            return {"$value": len(args) - 1}
        regions.append(self.region([node], where, many=False))
        return {"$region": len(regions) - 1, "holds": "expression"}

    def region(self, nodes: list[Tree], where: tuple[str, str], many: bool) -> Region:
        outer, self.block = self.block, Block()
        values: list[SSAValue] = []
        for node in nodes:
            if is_statement(node):
                self.statement(node)
            else:
                value = self.emit(node, where in PLACES)
                assert value is not None
                values.append(value)
        if values:
            self.block.add_op(ExprRegionEnd.create(operands=values))
        made, self.block = self.block, outer
        return Region([made])


def to_ir(tree: Tree) -> ModuleOp:
    """The IR of a whole program's tree."""
    builder = _Builder()
    builder.statement(tree)
    return ModuleOp(Region([builder.block]))


def to_tree(op: Operation) -> Tree:
    """The tree of one operation: its own data, with every child lifted back into place."""
    if isinstance(op, ModuleOp):
        (program,) = op.ops
        return to_tree(program)
    assert isinstance(op, NodeOp)

    def back(value: Any) -> Any:
        if isinstance(value, list):
            return [back(item) for item in value]
        if not isinstance(value, dict):
            return value
        if "$value" in value:
            return to_tree(op.args[value["$value"]].owner)  # type: ignore[arg-type]
        if "$region" in value:
            block = op.bodies[value["$region"]].block
            if value["holds"] == "expression":
                return to_tree(block.last_op.operands[0].owner)  # type: ignore[union-attr,arg-type]
            found = [
                to_tree(inner)
                for inner in block.ops
                if isinstance(inner, NodeOp) and not inner.results
            ]
            return found if value["holds"] == "statements" else found[0]
        return {field: back(child) for field, child in value.items()}

    tree = back(op.data)
    kind = tree["type"]
    tree["type"] = next((plain for plain, ref in REFERENCES.items() if ref == kind), kind)
    return tree


Jsir = Dialect("jsir", [ExprRegionEnd], [AnyType])
