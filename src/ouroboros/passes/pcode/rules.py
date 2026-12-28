"""Rewrite rules over p-code computations, and the registry that holds them.

A rule is a function. It is given one computation and a builder, and returns
the value that should stand in for the computation's result, or None when it
has nothing to say. Rules are kept in named groups, and a pass runs the groups
it wants until nothing changes:

    @rule("idioms", "INT_ADD")
    def add_of_quotient_and_sign(op, b):
        ...

Registering a rule is all that is needed to bring it into play: import the
module that defines it. The groups in `COMPILED` are the exception. Their
rules are in the crate `ouro-ir`, in a file of the group's name (`rules.rs`
for `simplify`), and `simplify.simplify` runs them.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, cast

from xdsl.ir import Operation, Region, SSAValue
from xdsl.pattern_rewriter import (
    PatternRewriter,
    PatternRewriterListener,
    PatternRewriteWalker,
    RewritePattern,
)

from ouroboros.dialects.pcode import (
    COMPUTE,
    NUMBER_OF,
    Compute,
    ConstOp,
    compute,
    constant,
    size_of,
)
from ouroboros.sleigh.types import OPCODE_NUMBERS, OPCODES

Rule = Callable[[Compute, "Builder"], SSAValue | None]

# Per group, per p-code operation name, the rules in the order they were registered.
_GROUPS: dict[str, dict[int, list[Rule]]] = {}

# The groups that take no rule from here.
COMPILED = frozenset(("simplify", "known_bits", "mba", "double_prec"))


def rule(group: str, *names: str) -> Callable[[Rule], Rule]:
    """Register a rule in `group` for the p-code operations named."""
    if group in COMPILED:
        raise ValueError(f"the rules of the group {group} are compiled")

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

    __slots__ = ("made", "size")

    def __init__(self, size: int) -> None:
        self.made: list[Operation] = []
        # The width in bytes of the computation being rewritten.
        self.size = size

    def const(self, value: int, size: int | None = None) -> SSAValue:
        made = ConstOp.of(value, self.size if size is None else size)
        self.made.append(made)
        return made.result

    def op(self, name: str, *inputs: SSAValue, size: int | None = None) -> SSAValue:
        made = compute(OPCODE_NUMBERS[name], inputs, self.size if size is None else size)
        self.made.append(made)
        return made.result


# Only the class of a computation has a number, so these ask the class of what made a
# value and need not first ask whether that is a computation.
_number = NUMBER_OF.get


def match(value: SSAValue, name: str) -> Sequence[SSAValue] | None:
    """The inputs of the computation that made `value`, if it is the one named."""
    owner: Any = value.owner
    if _number(type(owner)) == OPCODE_NUMBERS[name]:
        return owner.inputs
    return None


def name_of(value: SSAValue) -> str | None:
    """The p-code name of the computation that made `value`."""
    number = _number(type(value.owner))
    return None if number is None else OPCODES[number]


def same(a: SSAValue, b: SSAValue) -> bool:
    """Whether two values are surely equal: one value, or one constant."""
    if a is b:
        return True
    x, y = constant(a), constant(b)
    return x is not None and x == y and size_of(a) == size_of(b)


def apart(value: SSAValue) -> tuple[SSAValue, int]:
    """A value as another one and the constant added to it."""
    added = match(value, "INT_ADD")
    number = None if added is None else constant(added[1])
    return (value, 0) if added is None or number is None else (added[0], number)


class _Apply(RewritePattern):
    def __init__(self, groups: Sequence[str]) -> None:
        # The rules for each class of computation. A name that is no computation's has
        # no class, and its rules are never asked.
        self.table: dict[type[Operation], list[Rule]] = {}
        for group in groups:
            for number, rules in _GROUPS.get(group, {}).items():
                if number in COMPUTE:
                    self.table.setdefault(COMPUTE[number], []).extend(rules)

    def match_and_rewrite(self, op: Operation, rewriter: PatternRewriter) -> None:
        # Only a computation's class has rules, so this passes over everything else.
        functions = self.table.get(type(op))
        if functions is None:
            return
        op = cast("Compute", op)
        # One builder serves every rule that builds nothing, which is nearly all of them.
        builder = Builder(size_of(op.result))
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
            return


class _Walker(PatternRewriteWalker):
    """xDSL's walker, less what it readies for every operation and `_Apply` never uses.

    Its own loop gives the rewriter a place to insert at and clears its name hint before
    each operation it comes to. `_Apply` replaces an operation where it stands and names
    nothing, so those two are left out. The order of work is xDSL's, to the operation.
    """

    def _process_worklist(self, listener: PatternRewriterListener) -> bool:
        worklist = self._worklist
        try:
            op = worklist.pop()
        except IndexError:
            return False
        rewriter = PatternRewriter(op)
        rewriter.extend_from_listener(listener)
        apply = self.pattern.match_and_rewrite
        changed = False
        while True:
            rewriter.has_done_action = False
            rewriter.current_operation = op
            try:
                apply(op, rewriter)
            except Exception as error:
                op.emit_error(f"Error while applying pattern: {error}", underlying_error=error)
            changed |= rewriter.has_done_action
            try:
                op = worklist.pop()
            except IndexError:
                return changed


def run_rules(region: Region, groups: Sequence[str]) -> bool:
    """Apply the rules of `groups` all over `region` until none fits. True if any did."""
    return _Walker(_Apply(groups), apply_recursively=True).rewrite_region(region)
