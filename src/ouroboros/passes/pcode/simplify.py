"""Tidies computations: folds constants, drops what does nothing, and turns the
processor's flag arithmetic back into comparisons.

These are the rules every later pass relies on having been applied, so the
pass is run again after each of them.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import cache
from typing import Any, NamedTuple

import xdsl
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.core import native
from ouroboros.core.bits import as_signed
from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import (
    COMPUTE,
    BoolOp,
    Compute,
    ConstOp,
    LoadOp,
    compute,
    constant,
    int_type,
    opcode_of,
    size_of,
)
from ouroboros.emulation.vm import evaluate
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.graph.dominance import DominatorTree
from ouroboros.passes.graph.edges import predecessors
from ouroboros.passes.graph.simplify_regions import clean_regions
from ouroboros.passes.pcode import flat, rebuild
from ouroboros.passes.pcode.rules import (
    COMMUTATIVE,
    Builder,
    Rule,
    is_truth,
    match,
    name_of,
    registered,
    rule,
    run_rules,
    same,
)
from ouroboros.sleigh.types import OPCODE_NUMBERS, OPCODES

SUBPIECE = OPCODE_NUMBERS["SUBPIECE"]

GROUP = "simplify"
# The bit of what `simplify_and_look` answers that says the function came to rest.
RESTED = 1
# The compiled twin's numbers for all of `simplify`, and for that with a look at what
# is left afterwards.
_WHOLE, _AND_LOOK = 0, 6
EVERY = tuple(OPCODES[number] for number in COMPUTE)
BINARY = ("INT_ADD", "INT_SUB", "INT_MULT", "INT_AND", "INT_OR", "INT_XOR", "INT_LEFT",
          "INT_RIGHT", "INT_SRIGHT", "BOOL_AND", "BOOL_OR", "BOOL_XOR")  # fmt: skip
COMPARISONS = ("INT_EQUAL", "INT_NOTEQUAL", "INT_LESS", "INT_LESSEQUAL", "INT_SLESS",
               "INT_SLESSEQUAL")  # fmt: skip
# What each comparison turns into when its answer is negated: a name, and
# whether the two sides change places.
NEGATED = {
    "INT_EQUAL": ("INT_NOTEQUAL", False),
    "INT_NOTEQUAL": ("INT_EQUAL", False),
    "INT_LESS": ("INT_LESSEQUAL", True),
    "INT_LESSEQUAL": ("INT_LESS", True),
    "INT_SLESS": ("INT_SLESSEQUAL", True),
    "INT_SLESSEQUAL": ("INT_SLESS", True),
    "FLOAT_EQUAL": ("FLOAT_NOTEQUAL", False),
    "FLOAT_NOTEQUAL": ("FLOAT_EQUAL", False),
}


def _mask(size: int) -> int:
    return (1 << (8 * size)) - 1


@rule(GROUP, *EVERY)
def fold_constants(op: Compute, b: Builder) -> SSAValue | None:
    values: list[int] = []
    for value in op.inputs:
        number = constant(value)
        if number is None:
            # Nearly always the first input already is no constant.
            return None
        values.append(number)
    if not values:
        return None
    number = opcode_of(op)
    assert number is not None
    known = evaluate(number, values, [size_of(v) for v in op.inputs], b.size)
    return None if known is None else b.const(known)


@rule(GROUP, "COPY")
def copy_is_its_input(op: Compute, b: Builder) -> SSAValue | None:
    return op.inputs[0]


@rule(GROUP, *BINARY)
def identities(op: Compute, b: Builder) -> SSAValue | None:
    name = name_of(op.result)
    x, y = op.inputs
    right = constant(y)
    if right == 0:
        if name in ("INT_ADD", "INT_SUB", "INT_OR", "INT_XOR", "INT_LEFT", "INT_RIGHT",
                    "INT_SRIGHT", "BOOL_OR", "BOOL_XOR"):  # fmt: skip
            return x
        if name in ("INT_AND", "INT_MULT", "BOOL_AND"):
            return b.const(0)
    if right == 1 and name == "INT_MULT":
        return x
    if right == 1 and name == "BOOL_AND" and is_truth(x):
        return x
    if right == _mask(b.size) and name == "INT_AND":
        return x
    if x is y:
        if name in ("INT_AND", "INT_OR", "BOOL_AND", "BOOL_OR"):
            return x
        if name in ("INT_XOR", "INT_SUB", "BOOL_XOR"):
            return b.const(0)
    return None


@rule(GROUP, *(OPCODES[number] for number in sorted(COMMUTATIVE)))
def constant_goes_right(op: Compute, b: Builder) -> SSAValue | None:
    x, y = op.inputs
    if constant(x) is not None and constant(y) is None:
        name = name_of(op.result)
        assert name is not None
        return b.op(name, y, x)
    return None


@rule(GROUP, "INT_SUB")
def subtracting_a_constant_adds_its_negative(op: Compute, b: Builder) -> SSAValue | None:
    x, y = op.inputs
    right = constant(y)
    return None if right is None else b.op("INT_ADD", x, b.const(-right))


@rule(GROUP, "INT_ADD")
def constants_added_twice_add_once(op: Compute, b: Builder) -> SSAValue | None:
    x, y = op.inputs
    right = constant(y)
    inner = match(x, "INT_ADD")
    if right is None or inner is None:
        return None
    left = constant(inner[1])
    return None if left is None else b.op("INT_ADD", inner[0], b.const(left + right))


def cut_changes(value: SSAValue, size: int) -> bool:
    """Whether a constant is another number, signed or not, once cut to `size` bytes."""
    known = constant(value)
    if known is None:
        return False
    return not -1 << 8 * size - 1 <= as_signed(known, 8 * size_of(value)) < 1 << 8 * size


def is_cut_by_parts(name: str, inner: Sequence[SSAValue], size: int) -> bool:
    """Whether to take the low part of each input of an operation for that of its result."""
    if name not in ("INT_ADD", "INT_SUB", "INT_MULT", "INT_AND", "INT_OR", "INT_XOR"):
        return False
    # An addend the cut would change may be an address, which has no name yet.
    if name in ("INT_ADD", "INT_SUB") and any(cut_changes(v, size) for v in inner):
        return False
    return any(
        name_of(v) in ("INT_ZEXT", "INT_SEXT", "PIECE") or constant(v) is not None for v in inner
    )


@rule(GROUP, "SUBPIECE")
def part_of_a_whole(op: Compute, b: Builder) -> SSAValue | None:
    whole, shift = op.inputs
    skip = constant(shift)
    if skip is None:
        return None
    size = b.size
    if skip == 0 and size == size_of(whole):
        return whole
    # What made the whole is asked once, and every case below is one answer to it.
    name = name_of(whole)
    if name is None:
        return None
    inner = match(whole, name)
    assert inner is not None
    if name == "PIECE":
        high, low = inner
        if skip + size <= size_of(low):
            return b.op("SUBPIECE", low, b.const(skip, 4))
        if skip >= size_of(low):
            return b.op("SUBPIECE", high, b.const(skip - size_of(low), 4))
    # A quotient or remainder of two widened values is that of the values.
    elif name in ("INT_DIV", "INT_REM"):
        if skip == 0:
            sides = [match(side, "INT_ZEXT") for side in inner]
            if all(s is not None and size_of(s[0]) == size for s in sides):
                return b.op(name, *(s[0] for s in sides if s is not None))
    elif name in ("INT_ZEXT", "INT_SEXT"):
        narrow = inner[0]
        if skip + size <= size_of(narrow):
            return b.op("SUBPIECE", narrow, b.const(skip, 4))
        if skip == 0:
            return b.op(name, narrow)
        if skip >= size_of(narrow) and name == "INT_ZEXT":
            return b.const(0)
    elif name == "SUBPIECE":
        if (first := constant(inner[1])) is not None:
            return b.op("SUBPIECE", inner[0], b.const(first + skip, 4))
    # The low part of a sum, product or bitwise result is that of the low parts.
    elif skip == 0 and is_cut_by_parts(name, inner, size):
        zero = b.const(0, 4)
        return b.op(name, *(b.op("SUBPIECE", v, zero) for v in inner))
    return None


@rule(GROUP, "PIECE")
def whole_of_its_parts(op: Compute, b: Builder) -> SSAValue | None:
    high, low = op.inputs
    if constant(high) == 0:
        return b.op("INT_ZEXT", low)
    top, bottom = match(high, "SUBPIECE"), match(low, "SUBPIECE")
    if (
        top is not None
        and bottom is not None
        and top[0] is bottom[0]
        and constant(bottom[1]) == 0
        and constant(top[1]) == size_of(low)
        and size_of(top[0]) == b.size
    ):
        return top[0]
    return None


@rule(GROUP, "INT_ZEXT", "INT_SEXT")
def widening_twice_widens_once(op: Compute, b: Builder) -> SSAValue | None:
    name = name_of(op.result)
    assert name is not None
    if (inner := match(op.inputs[0], "INT_ZEXT")) is not None:
        return b.op("INT_ZEXT", inner[0])
    if name == "INT_SEXT" and (inner := match(op.inputs[0], "INT_SEXT")) is not None:
        return b.op("INT_SEXT", inner[0])
    return None


@rule(GROUP, "BOOL_NEGATE")
def negation(op: Compute, b: Builder) -> SSAValue | None:
    inner = op.inputs[0]
    if (twice := match(inner, "BOOL_NEGATE")) is not None and is_truth(twice[0]):
        return twice[0]
    name = name_of(inner)
    if name in NEGATED:
        other, swap = NEGATED[name]
        sides = match(inner, name)
        assert sides is not None
        x, y = sides
        return b.op(other, y, x) if swap else b.op(other, x, y)
    return None


@rule(GROUP, "INT_EQUAL", "INT_NOTEQUAL")
def equality(op: Compute, b: Builder) -> SSAValue | None:
    name = name_of(op.result)
    assert name is not None
    x, y = op.inputs
    right = constant(y)
    if x is y:
        return b.const(int(name == "INT_EQUAL"))
    if right is not None and is_truth(x):
        # A truth value compared with zero or one is itself, or its negation.
        if right > 1:
            return b.const(int(name != "INT_EQUAL"))
        return x if (right == 1) == (name == "INT_EQUAL") else b.op("BOOL_NEGATE", x)
    if right is not None:
        # x + c == k is x == k - c, and x - y == 0 is x == y.
        if (inner := match(x, "INT_ADD")) is not None and (c := constant(inner[1])) is not None:
            return b.op(name, inner[0], b.const(right - c, size_of(x)))
        if right == 0 and (inner := match(x, "INT_SUB")) is not None:
            return b.op(name, inner[0], inner[1])
        if right == 0 and (inner := match(x, "INT_XOR")) is not None:
            return b.op(name, inner[0], inner[1])
    # The sign of a difference against its signed overflow says which is less.
    for first, second in ((x, y), (y, x)):
        borrow = match(first, "INT_SBORROW")
        sign = match(second, "INT_SLESS")
        if borrow is None or sign is None or constant(sign[1]) != 0:
            continue
        p, q = borrow
        if _is_difference(sign[0], p, q):
            return b.op("INT_SLESS", p, q) if name == "INT_NOTEQUAL" else (
                b.op("INT_SLESSEQUAL", q, p)
            )  # fmt: skip
    return None


def apart(value: SSAValue) -> tuple[SSAValue, int]:
    """A value as another one and the constant added to it."""
    added = match(value, "INT_ADD")
    number = None if added is None else constant(added[1])
    return (value, 0) if added is None or number is None else (added[0], number)


def _is_difference(value: SSAValue, x: SSAValue, y: SSAValue) -> bool:
    """Whether `value` is `x - y`, which is written as a sum where `y` is a constant."""
    if (sides := match(value, "INT_SUB")) is not None:
        return sides[0] is x and same(sides[1], y)
    if (k := constant(y)) is None:
        return False
    base, number = apart(x)
    return apart(value) == (base, number - k & _mask(size_of(x)))


def _is_equality(sides: Sequence[SSAValue], x: SSAValue, y: SSAValue) -> bool:
    """Whether the two of `sides` are equal just where `x` and `y` are: the same two, or
    what `equality` makes of them where one is a sum or a difference and the other a
    constant."""
    if (same(sides[0], x) and same(sides[1], y)) or (same(sides[0], y) and same(sides[1], x)):
        return True
    for whole, k in ((x, constant(y)), (y, constant(x))):
        if k is None:
            continue
        base, number = apart(whole)
        if sides[0] is base and constant(sides[1]) == k - number & _mask(size_of(whole)):
            return True
        parts = (match(whole, "INT_SUB") or match(whole, "INT_XOR")) if k == 0 else None
        if parts is not None:
            return _is_equality(sides, *parts)
    return False


@rule(GROUP, "INT_SBORROW", "INT_SCARRY", "INT_CARRY")
def nothing_overflows_from_zero(op: Compute, b: Builder) -> SSAValue | None:
    return b.const(0) if constant(op.inputs[1]) == 0 else None


@rule(GROUP, "INT_LESS")
def unsigned_less(op: Compute, b: Builder) -> SSAValue | None:
    x, y = op.inputs
    if constant(y) == 0 or x is y:
        return b.const(0)
    if constant(y) == 1:
        return b.op("INT_EQUAL", x, b.const(0, size_of(x)))
    if constant(x) == 0:
        return b.op("INT_NOTEQUAL", y, b.const(0, size_of(y)))
    return None


@rule(GROUP, "BOOL_OR")
def less_or_equal(op: Compute, b: Builder) -> SSAValue | None:
    for first, second in (op.inputs, reversed(op.inputs)):
        equal = match(first, "INT_EQUAL")
        if equal is None:
            continue
        for less, both in (("INT_SLESS", "INT_SLESSEQUAL"), ("INT_LESS", "INT_LESSEQUAL")):
            lower = match(second, less)
            if lower is not None and _is_equality(equal, *lower):
                return b.op(both, *lower)
    return None


@rule(GROUP, "BOOL_AND")
def less_and_not_equal(op: Compute, b: Builder) -> SSAValue | None:
    for first, second in (op.inputs, reversed(op.inputs)):
        differ = match(first, "INT_NOTEQUAL")
        if differ is None:
            continue
        for both, less in (("INT_SLESSEQUAL", "INT_SLESS"), ("INT_LESSEQUAL", "INT_LESS")):
            upto = match(second, both)
            if upto is not None and _is_equality(differ, *upto):
                return b.op(less, *upto)
    return None


def _key(op: Operation) -> tuple[object, ...] | None:
    if isinstance(op, ConstOp):
        return ("const", op.value)
    if isinstance(op, BoolOp):
        return ("bool", id(op.input))
    if isinstance(op, Compute):
        inputs = [id(value) for value in op.inputs]
        if opcode_of(op) in COMMUTATIVE:
            inputs.sort()
        return (op.name, op.result.type, *inputs)
    return None


def merge_repeats(region: Region) -> bool:
    """Where one computation is made twice, the second where the first is in
    reach, keep the first."""
    entry = region.first_block
    if entry is None:
        return False
    tree = DominatorTree(region)
    changed = False
    walk: list[tuple[Block, dict[tuple[object, ...], SSAValue]]] = [(entry, {})]
    while walk:
        block, reaching = walk.pop()
        seen = dict(reaching)
        for op in tuple(block.ops):
            key = _key(op)
            if key is None:
                continue
            if key in seen:
                op.results[0].replace_all_uses_with(seen[key])
                block.erase_op(op)
                changed = True
            else:
                seen[key] = op.results[0]
        walk.extend((child, seen) for child in tree.children[block])
    return changed


def drop_unused_loads(region: Region) -> bool:
    changed = False
    for op in tuple(region.walk()):
        if isinstance(op, LoadOp) and not op.result.uses:
            block = op.parent
            assert block is not None
            block.erase_op(op)
            changed = True
    return changed


def narrow_arguments(region: Region) -> bool:
    """Make a block argument as narrow as the widest part of it anyone reads.

    A 32 bit variable kept in a 64 bit register arrives widened and is read
    through its low half; this gives it its own width back.
    """
    changed = False
    for block in tuple(region.blocks)[1:]:
        for index, argument in enumerate(tuple(block.args)):
            widths = [
                size_of(use.operation.results[0])
                if match(use.operation.results[0], "SUBPIECE") is not None
                and use.index == 0
                and constant(use.operation.operands[1]) == 0
                else 0
                for use in argument.uses
                if use.operation.results
            ]
            if not widths or len(widths) != len(list(argument.uses)) or not min(widths):
                continue
            width = max(widths)
            if width >= size_of(argument):
                continue
            narrow = block.insert_arg(int_type(width), index)
            for edge in predecessors(block):
                # The edge still hands over the old, wide value at this position.
                values = list(edge.operands)
                zero = ConstOp.of(0, 4)
                cut = compute(SUBPIECE, [values[index], zero.result], width)
                last = edge.source.last_op
                assert last is not None
                edge.source.insert_ops_before([zero, cut], last)
                values[index] = cut.result
                edge.assign(values)
            for use in tuple(argument.uses):
                user = use.operation
                if size_of(user.results[0]) == width:
                    user.results[0].replace_all_uses_with(narrow)
                    holder = user.parent
                    assert holder is not None
                    holder.erase_op(user)
                else:
                    user.operands[0] = narrow
            block.erase_arg(argument)
            changed = True
    return changed


def simplify(region: Region, groups: tuple[str, ...] = (GROUP,)) -> bool:
    """Run the rule groups and the clean-ups until the function stops changing.

    True when the function came to rest: in the last round every rule of `groups` was
    asked of every computation and had nothing to say, and no clean-up touched
    anything. Run again on a function left like that, with the same groups or fewer,
    this would change nothing, so a caller that knows nothing changed since may leave
    the second run out.
    """
    return bool(_run(region, groups, _WHOLE) & RESTED)


def simplify_and_look(region: Region, groups: tuple[str, ...]) -> int:
    """`simplify`, and what the compiled twin saw of the function as it left it.

    The bit `RESTED` of the answer is what `simplify` returns. Each of the other bits
    says that one fold of `known_bits.settle` would look the function over and find
    nothing; that module says which bit is whose. None of them is set when the
    Python did the work.
    """
    return _run(region, groups, _AND_LOOK)


def _run(region: Region, groups: tuple[str, ...], step: int) -> int:
    """`simplify` by the twin, as its step of that number, or else by the Python."""
    answered = _by_twin(region, groups, step)
    if answered is None:
        return RESTED if _rounds(region, groups) else 0
    return answered


def _rounds(region: Region, groups: tuple[str, ...]) -> bool:
    """`simplify`, by the Python of this module."""
    for _ in range(64):
        changed = run_rules(region, groups)
        changed |= narrow_arguments(region)
        changed |= merge_repeats(region)
        changed |= drop_unused_loads(region)
        counted, uncounted = clean_regions([region])
        if not (changed or counted):
            # An argument nobody read may have gone without counting as a change. The
            # rounds end here as they always did, but the rules have not seen the
            # function as it now is.
            return not uncounted
    return False


def _compiled() -> Any:
    """The compiled twin of `simplify`, while it is built and repeats what runs here.

    It repeats xDSL's order of work as well as this module's, so it is only for the
    xDSL it was written against.
    """
    twin = native.twin("simplify")
    return twin if twin is not None and _its_xdsl() else None


@cache
def _its_xdsl() -> bool:
    # The version is asked only where there is a twin, and is no plain text itself.
    return str(xdsl.__version__) == "0.79.0"


class _Twinned(NamedTuple):
    """A rule group the compiled twin repeats."""

    # The number the twin knows the group by.
    number: int
    # The rules it repeats: the ones the group had when its module was loaded.
    rules: dict[int, tuple[Rule, ...]]
    # Gives what the twin is told with the group, and is asked before every run.
    setting: Callable[[], int]


_TWINNED: dict[str, _Twinned] = {}


def repeated_by_twin(group: str, number: int, setting: Callable[[], int] = lambda: 0) -> None:
    """Say that the compiled twin repeats every rule `group` now has.

    The module that defines a group's rules calls this once they are registered.
    `number` is the twin's name for the group, and `setting` gives what its rules read
    besides the function. Where a plugin adds a rule to the group later, the Python runs.
    """
    _TWINNED[group] = _Twinned(number, registered(group), setting)


def twin_repeats(groups: tuple[str, ...]) -> bool:
    """Whether a compiled twin may run `simplify` with `groups` where the Python would.

    It may while it was written against this xDSL and repeats every rule the groups now have.
    """
    return _its_xdsl() and _told(groups) is not None


def _told(groups: tuple[str, ...]) -> list[tuple[int, int]] | None:
    """What the twin is told so that it asks the rules of `groups`: each one's number and setting.

    None when it does not repeat them all, as they now stand.
    """
    told = []
    for group in groups:
        twinned = _TWINNED.get(group)
        if twinned is None or registered(group) != twinned.rules:
            return None
        told.append((twinned.number, twinned.setting()))
    return told


def _by_twin(region: Region, groups: tuple[str, ...], step: int) -> int | None:
    """Have the compiled twin run `simplify`. None when it does not, and the Python must.

    The twin works on the function written out as numbers, so the function is untouched
    until an answer is put onto it.
    """
    twin = _compiled()
    told = None if twin is None else _told(groups)
    if told is None:
        return None
    try:
        written = flat.write(region)
    except flat.NotWritten:
        return None
    answer = twin.simplify(written.numbers, step, evaluate, flat.extras_of(written), told)
    if isinstance(answer, str):
        # A reason in words says the twin left the function to the Python.
        return None
    rebuild.put(region, written, answer)
    return answer[1]


def held_fits(held: Any, groups: tuple[str, ...]) -> bool | None:
    """`any_fits`, of a function the compiled twins hold. None when they do not say."""
    told = None if _compiled() is None else _told(groups)
    if told is None:
        return None
    answer = held.fits(told, evaluate)
    # A reason in words says the twin left the question to the Python.
    return None if isinstance(answer, str) else answer


def simplify_held(held: Any, groups: tuple[str, ...], look: bool = False) -> tuple[int, Any] | None:
    """`simplify`, of a function the compiled twins hold, which they then hold as it is left.

    Gives what `simplify_and_look` answers, or without `look` its bit `RESTED` alone, and
    the function. None when the twin leaves it to the Python: the function is held as it
    was, and the Python's `simplify` is for whoever lays it out.
    """
    told = None if _compiled() is None else _told(groups)
    if told is None:
        return None
    answer = held.simplified(told, look, evaluate)
    return None if isinstance(answer, str) else answer


@register_pass
class Simplify:
    name = "simplify"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        simplify(body_of(module))


repeated_by_twin(GROUP, 0)
