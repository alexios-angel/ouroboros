"""Folds operations on constants in JavaScript's IR.

Obfuscated scripts build numbers, text and truths out of pieces:
`"ev" + "al"`, `3 * 7 + 2`, `!0`, `"1" - -1`. Where every operand of an
operator is a constant, its result is written in its place, computed as
JavaScript computes it (`js_primitives`). Operands come before the operation
that uses them, so one walk folds a whole expression from the inside out.
"""

from __future__ import annotations

import json
import math

from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.ir import Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects.jsir import ANY, NodeOp, operation
from ouroboros.passes import js_primitives as js

type Found = tuple[js.Primitive] | None


def _is_number(value: js.Primitive) -> bool:
    return isinstance(value, float) and not isinstance(value, bool)


def constant(op: object) -> Found:
    """The primitive an operation is, in a 1-tuple. A negative number is `-` on a literal."""
    if not isinstance(op, NodeOp):
        return None
    data = op.data
    if op.kind == "UnaryExpression" and data["operator"] == "-":
        inner = constant(op.args[0].owner)
        if inner is not None and isinstance(inner[0], float) and _is_number(inner[0]):
            return (-inner[0],)
        return None
    if op.kind != "Literal" or "regex" in data or "bigint" in data:
        return None
    value = data.get("value")
    if isinstance(value, bool) or value is None:
        return (value,)
    if isinstance(value, (int, float)):
        return (float(value),)
    return (value,) if isinstance(value, str) and len(value) <= js.LONGEST_STRING else None


def folded(op: NodeOp) -> Found:
    """What an operator applied to constants gives, in a 1-tuple."""
    values = [found[0] for arg in op.args if (found := constant(arg.owner)) is not None]
    if not values or len(values) != len(op.args):
        return None
    how = op.data.get("operator", "")
    result: js.Primitive | tuple[()] = ()
    if op.kind == "BinaryExpression" and len(values) == 2:
        result = js.binary(how, values[0], values[1])
    # A minus sign on a number is how a negative number is written already.
    elif op.kind == "UnaryExpression" and not (how == "-" and _is_number(values[0])):
        result = js.unary(how, values[0])
    return None if isinstance(result, tuple) else (result,)


def _literal(value: js.Primitive) -> list[Operation]:
    """The operations that write `value`, the last one giving it; none when it has no spelling."""
    node: dict[str, object]
    if isinstance(value, float) and not isinstance(value, bool):
        # `NaN` and `Infinity` are names a program may shadow, not literals.
        if not math.isfinite(value):
            return []
        size = abs(value)
        node = {
            "type": "Literal",
            "value": int(size) if size.is_integer() and size < 2**53 else size,
            "raw": js.number_to_string(size),
        }
    elif isinstance(value, (bool, str)) or value is None:
        node = {"type": "Literal", "value": value, "raw": json.dumps(value)}
    else:
        # `undefined` is a name too.
        return []
    made = [_node(node, [])]
    if isinstance(value, float) and not isinstance(value, bool) and math.copysign(1, value) < 0:
        minus = {"type": "UnaryExpression", "operator": "-", "prefix": True}
        made.append(_node({**minus, "argument": {"$value": 0}}, [made[0].results[0]]))
    return made


def _node(data: dict[str, object], args: list[SSAValue]) -> Operation:
    return operation(str(data["type"])).create(
        operands=args,
        result_types=[ANY],
        properties={"node": StringAttr(json.dumps(data, sort_keys=True))},
    )


@register_pass
class JsFold:
    name = "js_fold"

    def apply(self, module: ModuleOp, context: object) -> None:
        for op in list(module.walk()):
            if not isinstance(op, NodeOp) or op.parent is None:
                continue
            value = folded(op)
            if value is None or not (made := _literal(value[0])):
                continue
            sides = [arg.owner for arg in op.args]
            Rewriter.replace_op(op, made, [made[-1].results[0]])
            while sides:
                side = sides.pop()
                if isinstance(side, NodeOp) and side.parent and not side.results[0].uses:
                    sides += [arg.owner for arg in side.args]
                    Rewriter.erase_op(side)
