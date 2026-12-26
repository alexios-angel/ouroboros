"""Simplifies mixed boolean-arithmetic expressions.

An obfuscator hides `x + y` as `(x ^ y) + 2 * (x & y)`: arithmetic over
bitwise operations, true for every input and hard to read. The rules of the
`mba` group undo such things. A new rule is a function with the `rule`
decorator in any module that gets imported; nothing here needs to change.

The one rule defined here handles the whole linear family at once. A sum of
bitwise expressions of a few variables, each times a constant, is settled by
its values where every variable is all zeros or all ones. Those values give
its coefficients over the products `x`, `y`, `x & y`, ...; from them a short
expression with the same coefficients is built, and it replaces the original
when it is shorter.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import lru_cache
from itertools import combinations

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import SSAValue

from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import Compute, ConstOp, constant, size_of
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.pcode.known_bits import FOLDS, settle_held
from ouroboros.passes.pcode.known_bits import GROUP as KNOWN_BITS
from ouroboros.passes.pcode.rules import Builder, name_of, rule
from ouroboros.passes.pcode.simplify import GROUP as SIMPLIFY
from ouroboros.passes.pcode.simplify import repeated_by_twin

GROUP = "mba"
BITWISE = ("INT_AND", "INT_OR", "INT_XOR", "INT_NEGATE")
ARITHMETIC = ("INT_ADD", "INT_SUB", "INT_MULT", "INT_2COMP", "INT_LEFT")

# The most variables an expression may have; the work doubles with each.
variables = 3


class _Shape:
    """Reads an expression as a linear combination of bitwise expressions."""

    def __init__(self, root: SSAValue, kinds: dict[SSAValue, str], most: int) -> None:
        self.size = size_of(root)
        self.mask = (1 << (8 * self.size)) - 1
        # What each value is, in an expression of this width. It is the same whichever
        # expression the value is part of, so the expressions of one width share it.
        self.kinds = kinds
        # More leaves than this and the expression is given up, so the count stops there.
        self.most = most
        self.leaves: list[SSAValue] = []
        # Operations the expression is made of.
        self.cost = 0
        if self.kind(root) != "leaf":
            self.collect(root, set())

    def kind(self, value: SSAValue) -> str:
        """One of const, leaf, bits (bitwise over leaves) and linear."""
        if value in self.kinds:
            return self.kinds[value]
        found = "leaf"
        owner = value.owner
        name = name_of(value)
        if isinstance(owner, ConstOp):
            found = "const"
        elif isinstance(owner, Compute) and size_of(value) == self.size:
            inputs = owner.inputs
            kinds = [self.kind(v) for v in inputs]
            if name in BITWISE:
                plain = all(
                    k in ("leaf", "bits") or (k == "const" and constant(v) in (0, self.mask))
                    for k, v in zip(kinds, inputs, strict=True)
                )
                if plain:
                    found = "bits"
                elif name == "INT_NEGATE":
                    # Not e is minus e minus one.
                    found = "linear"
            elif (
                name in ("INT_ADD", "INT_SUB", "INT_2COMP")
                or (name == "INT_MULT" and "const" in kinds)
                or (name == "INT_LEFT" and kinds[1] == "const")
            ):
                found = "linear"
        self.kinds[value] = found
        return found

    def collect(self, value: SSAValue, seen: set[SSAValue]) -> None:
        if value in seen or len(self.leaves) > self.most:
            return
        seen.add(value)
        kind = self.kinds[value]
        if kind == "leaf":
            self.leaves.append(value)
        elif kind != "const":
            self.cost += 1
            owner = value.owner
            assert isinstance(owner, Compute)
            for v in owner.inputs:
                self.collect(v, seen)

    def at(self, value: SSAValue, given: dict[SSAValue, int]) -> int:
        """The expression's value where the leaves are as `given`."""
        if value in given:
            return given[value]
        owner = value.owner
        if isinstance(owner, ConstOp):
            return owner.number
        assert isinstance(owner, Compute)
        a = self.at(owner.inputs[0], given)
        b = self.at(owner.inputs[1], given) if len(owner.inputs) > 1 else 0
        found = _OPERATIONS[name_of(value) or ""](a, b) & self.mask
        given[value] = found
        return found


_OPERATIONS: dict[str, Callable[[int, int], int]] = {
    "INT_AND": lambda a, b: a & b,
    "INT_OR": lambda a, b: a | b,
    "INT_XOR": lambda a, b: a ^ b,
    "INT_NEGATE": lambda a, b: ~a,
    "INT_ADD": lambda a, b: a + b,
    "INT_SUB": lambda a, b: a - b,
    "INT_MULT": lambda a, b: a * b,
    "INT_2COMP": lambda a, b: -a,
    "INT_LEFT": lambda a, b: a << b if b < 1024 else 0,
}


def coefficients(table: Sequence[int], mask: int) -> list[int]:
    """From an expression's values on all-zeros and all-ones inputs, its coefficients.

    `table[p]` is the value where the variables whose bits are set in `p` are
    all ones. Entry `s` of the answer is the coefficient of the product of the
    variables in `s`, and entry 0 is the constant.
    """
    # All ones is minus one, so each product counts once, negated.
    found = [(table[0] - value) & mask for value in table]
    bit = 1
    while bit < len(found):
        for point in range(len(found)):
            if point & bit:
                found[point] = (found[point] - found[point ^ bit]) & mask
        bit <<= 1
    found[0] = table[0] & mask
    return found


# A way of combining some variables, and its coefficients over their products.
_Part = tuple[str, tuple[int, ...], list[int]]


def _parts(count: int) -> list[_Part]:
    """What the answer may be built from: variables, and bitwise joins of two or more."""
    mask = (1 << 64) - 1
    found: list[_Part] = []
    for size in range(1, count + 1):
        for chosen in combinations(range(count), size):
            for name in ("INT_AND", "INT_OR", "INT_XOR") if size > 1 else ("INT_AND",):
                join = _OPERATIONS[name]
                table = []
                for point in range(1 << count):
                    values = [mask if point >> i & 1 else 0 for i in chosen]
                    joined = values[0]
                    for value in values[1:]:
                        joined = join(joined, value)
                    table.append(joined)
                signed = [c - (1 << 64) if c >> 63 else c for c in coefficients(table, mask)]
                found.append((name, chosen, signed))
    return found


_PARTS = {count: _parts(count) for count in (1, 2, 3, 4)}


def _signed(value: int, mask: int) -> int:
    return value - mask - 1 if value > mask >> 1 else value


def shortest(vector: list[int], count: int, mask: int) -> list[tuple[int, _Part]]:
    """Parts and multipliers that add up to the coefficients in `vector`."""
    left = [_signed(c, mask) for c in vector]
    left[0] = 0
    terms: list[tuple[int, _Part]] = []
    while any(left):
        best: tuple[int, int, _Part] | None = None
        for part in _PARTS[count]:
            top = (1 << count) - 1
            while not part[2][top]:
                top -= 1
            times, rest = divmod(left[top], part[2][top])
            if rest or not times:
                continue
            after = sum(1 for have, c in zip(left, part[2], strict=True) if have - times * c)
            if best is None or after < best[0]:
                best = (after, times, part)
        # A single product always takes one coefficient away, so there is a best.
        assert best is not None
        _, times, part = best
        left = [
            _signed((have - times * c) & mask, mask) for have, c in zip(left, part[2], strict=True)
        ]
        terms.append((times, part))
    return terms


def _form(
    table: Sequence[int], count: int, mask: int
) -> tuple[list[tuple[int, _Part]], int, bool, int]:
    """The shortest sum that has an expression's values.

    Its terms, its constant, whether it is the negation of one term, and how many
    operations it takes to write.
    """
    vector = coefficients(table, mask)
    terms = shortest(vector, count, mask)
    constant_part = vector[0]
    negation = len(terms) == 1 and terms[0][0] == -1 and constant_part == mask
    # Added parts first, so that the rest can be taken away from them.
    terms.sort(key=lambda term: term[0] < 0)
    cost = len(terms[0][1][1]) if negation else _cost(terms, constant_part)
    return terms, constant_part, negation, cost


# An input of a single operation: a variable by its number, or a constant.
_Input = tuple[bool, int]


@lru_cache(maxsize=1024)
def _alone(name: str, mask: int, inputs: tuple[_Input, ...]) -> bool:
    """Whether one operation over variables and constants can be written with none.

    Nearly every expression the rule is asked about is a single operation, `x + 8` or
    `x & y`, and next to none of those is a variable or a constant in disguise. The
    answer hangs only on the operation, the width and which input is what, so it is
    worked out from those and kept: a function asks the same ones in every sweep.
    """
    count = 1 + max(number for variable, number in inputs if variable)
    table = []
    for point in range(1 << count):
        given = [
            (mask if point >> number & 1 else 0) if variable else number
            for variable, number in inputs
        ]
        table.append(_OPERATIONS[name](given[0], given[1] if len(given) > 1 else 0) & mask)
    return _form(table, count, mask)[3] < 1


@rule(GROUP, *BITWISE, *ARITHMETIC)
def linear_combination(op: Compute, b: Builder) -> SSAValue | None:
    most = min(variables, 4)
    shape = _Shape(op.result, b.kept.setdefault((GROUP, size_of(op.result)), {}), most)
    count = len(shape.leaves)
    if not 0 < count <= most:
        return None
    mask = shape.mask
    if shape.cost == 1:
        inputs = tuple(
            (True, shape.leaves.index(value))
            if (number := constant(value)) is None
            else (False, number)
            for value in op.inputs
        )
        if not _alone(name_of(op.result) or "", mask, inputs):
            return None
    table = [
        shape.at(
            op.result, {leaf: mask if point >> i & 1 else 0 for i, leaf in enumerate(shape.leaves)}
        )
        for point in range(1 << count)
    ]
    terms, constant_part, negation, cost = _form(table, count, mask)
    # Nearly every expression is as short as it can be already. That is told from the
    # terms, before anything is built that would only be taken apart again.
    if cost >= shape.cost:
        return None
    if negation:
        return _fewer(b, shape, b.op("INT_NEGATE", _join(b, shape, terms[0][1])))
    total: SSAValue | None = None
    for times, part in terms:
        joined = _join(b, shape, part)
        if abs(times) != 1:
            joined = b.op("INT_MULT", joined, b.const(abs(times)))
        if total is None:
            total = joined if times > 0 else b.op("INT_2COMP", joined)
        else:
            total = b.op("INT_ADD" if times > 0 else "INT_SUB", total, joined)
    if total is None:
        total = b.const(constant_part)
    elif constant_part:
        total = b.op("INT_ADD", total, b.const(constant_part))
    return _fewer(b, shape, total)


def _join(b: Builder, shape: _Shape, part: _Part) -> SSAValue:
    name, chosen, _ = part
    joined = shape.leaves[chosen[0]]
    for index in chosen[1:]:
        joined = b.op(name, joined, shape.leaves[index])
    return joined


def _cost(terms: list[tuple[int, _Part]], constant_part: int) -> int:
    """How many operations the sum of `terms` and the constant takes, constants aside."""
    if not terms:
        return 0
    # Joining some variables takes one operation fewer than there are of them, and a
    # multiplier other than one takes one more.
    cost = sum(len(chosen) - 1 + (abs(times) != 1) for times, (_, chosen, _) in terms)
    # Every term after the first is added or taken away. A first term that is taken
    # away is negated, and only when all are, since the added ones go first.
    return cost + len(terms) - 1 + (terms[0][0] < 0) + bool(constant_part)


def _fewer(b: Builder, shape: _Shape, answer: SSAValue) -> SSAValue:
    """The answer, which was found beforehand to take fewer operations than it replaces."""
    assert sum(1 for made in b.made if not isinstance(made, ConstOp)) < shape.cost
    return answer


@register_pass
class MixedBooleanArithmetic:
    name = "mba"
    # A function the compiled twins hold is settled where it is.
    takes_held = True

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        global variables
        before = variables
        variables = int(context.options.get(self.name, {}).get("variables", before))
        groups = (SIMPLIFY, KNOWN_BITS, GROUP)
        try:
            if settle_held(module, context, groups):
                context.left_at_rest = frozenset((*groups, FOLDS))
        finally:
            variables = before


# The twin is told how many variables an expression may have at every run. More than
# four is four to the rule, and one number below zero is as good as another, so what it
# is told is a small number whatever `variables` was set to.
repeated_by_twin(GROUP, 2, lambda: max(-1, min(variables, 4)))
