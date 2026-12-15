"""Rewrite rules over p-code computations, and the registry that holds them.

A rule is a function. It is given one computation and a builder, and returns
the value that should stand in for the computation's result, or None when it
has nothing to say. Rules are kept in named groups, and a pass runs the groups
it wants until nothing changes:

    @rule("mba", "INT_ADD")
    def add_of_xor_and_and(op, b):
        ...

Registering a rule is all that is needed to bring it into play, which is how
a plugin adds its own: import the module that defines them.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, cast

from xdsl.ir import Operation, Region, SSAValue
from xdsl.pattern_rewriter import PatternRewriter, PatternRewriteWalker, RewritePattern

from ouroboros.dialects.pcode import Compute, ConstOp, compute, constant, opcode_of, size_of
from ouroboros.sleigh.types import OPCODE_NUMBERS, OPCODES

Rule = Callable[[Compute, "Builder"], SSAValue | None]

# Per group, per p-code operation name, the rules in the order they were registered.
_GROUPS: dict[str, dict[int, list[Rule]]] = {}

COMMUTATIVE = frozenset(
    OPCODE_NUMBERS[name]
    for name in (
        "INT_ADD", "INT_MULT", "INT_AND", "INT_OR", "INT_XOR", "INT_EQUAL", "INT_NOTEQUAL",
        "BOOL_AND", "BOOL_OR", "BOOL_XOR", "INT_CARRY", "INT_SCARRY",
    )
)  # fmt: skip
# Operations whose result is a truth value, zero or one.
TRUTH = frozenset(
    OPCODE_NUMBERS[name]
    for name in (
        "INT_EQUAL", "INT_NOTEQUAL", "INT_LESS", "INT_LESSEQUAL", "INT_SLESS",
        "INT_SLESSEQUAL", "INT_CARRY", "INT_SCARRY", "INT_SBORROW", "BOOL_NEGATE",
        "BOOL_AND", "BOOL_OR", "BOOL_XOR", "FLOAT_EQUAL", "FLOAT_NOTEQUAL", "FLOAT_LESS",
        "FLOAT_LESSEQUAL", "FLOAT_NAN",
    )
)  # fmt: skip


def rule(group: str, *names: str) -> Callable[[Rule], Rule]:
    """Register a rule in `group` for the p-code operations named."""

    def register(function: Rule) -> Rule:
        for name in names:
            _GROUPS.setdefault(group, {}).setdefault(OPCODE_NUMBERS[name], []).append(function)
        return function

    return register


def _name(function: Rule) -> str:
    return str(getattr(function, "__name__", "rule"))


def rules_in(group: str) -> list[str]:
    """The names of the rules of a group, for listing."""
    found = {_name(fn) for rules in _GROUPS.get(group, {}).values() for fn in rules}
    return sorted(found)


class Builder:
    """Makes the operations a rule's answer is built from."""

    __slots__ = ("kept", "made", "size")

    def __init__(self, size: int, kept: dict[Any, Any] | None = None) -> None:
        self.made: list[Operation] = []
        # The width in bytes of the computation being rewritten.
        self.size = size
        # What rules have worked out about the function as it stands, for the next rule
        # that asks: each keeps its own under a name of its own. It is emptied when a
        # rule changes the function, so nothing in it is ever about a function that was.
        self.kept: dict[Any, Any] = {} if kept is None else kept

    def const(self, value: int, size: int | None = None) -> SSAValue:
        made = ConstOp.of(value, self.size if size is None else size)
        self.made.append(made)
        return made.result

    def op(self, name: str, *inputs: SSAValue, size: int | None = None) -> SSAValue:
        made = compute(OPCODE_NUMBERS[name], inputs, self.size if size is None else size)
        self.made.append(made)
        return made.result


def match(value: SSAValue, name: str) -> Sequence[SSAValue] | None:
    """The inputs of the computation that made `value`, if it is the one named."""
    owner = value.owner
    if isinstance(owner, Compute) and opcode_of(owner) == OPCODE_NUMBERS[name]:
        return owner.inputs
    return None


def name_of(value: SSAValue) -> str | None:
    """The p-code name of the computation that made `value`."""
    owner = value.owner
    number = opcode_of(owner) if isinstance(owner, Operation) else None
    return None if number is None else OPCODES[number]


def is_truth(value: SSAValue) -> bool:
    """Whether a value can only be zero or one."""
    owner = value.owner
    if isinstance(owner, ConstOp):
        return owner.number in (0, 1)
    return isinstance(owner, Compute) and opcode_of(owner) in TRUTH


def same(a: SSAValue, b: SSAValue) -> bool:
    """Whether two values are surely equal: one value, or one constant."""
    if a is b:
        return True
    x, y = constant(a), constant(b)
    return x is not None and x == y and size_of(a) == size_of(b)


class _Apply(RewritePattern):
    def __init__(self, groups: Sequence[str]) -> None:
        self.kept: dict[Any, Any] = {}
        self.table: dict[int, list[Rule]] = {}
        for group in groups:
            for number, rules in _GROUPS.get(group, {}).items():
                self.table.setdefault(number, []).extend(rules)

    def match_and_rewrite(self, op: Operation, rewriter: PatternRewriter) -> None:
        # Only a computation has a number, so this passes over everything else as well.
        number = opcode_of(op)
        functions = None if number is None else self.table.get(number)
        if functions is None:
            return
        op = cast("Compute", op)
        # One builder serves every rule that builds nothing, which is nearly all of them.
        builder = Builder(size_of(op.result), self.kept)
        for function in functions:
            answer = function(op, builder)
            if answer is None:
                if builder.made:
                    # What a rule built and then gave up on must let go of the
                    # values it reads, or it stays among their users.
                    for made in reversed(builder.made):
                        made.erase(safe_erase=False)
                    builder.made = []
                continue
            assert answer.type == op.result.type, (_name(function), answer.type, op.result.type)
            rewriter.replace(op, builder.made, [answer])
            self.kept.clear()
            return


def run_rules(region: Region, groups: Sequence[str]) -> bool:
    """Apply the rules of `groups` all over `region` until none fits. True if any did."""
    return PatternRewriteWalker(_Apply(groups), apply_recursively=True).rewrite_region(region)
