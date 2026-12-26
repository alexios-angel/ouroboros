"""What the rules of `simplify` make of the flags a processor leaves when it compares two
numbers: one comparison, whatever was compared.

Each is held to what the flags say on numbers near the edges. Where the compiled twin is
built, it has to leave what the Python leaves.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from itertools import permutations, product

import pytest
from tests.unit.test_simplify_twin import Made, both_ways, returned, written_out
from xdsl.ir import BlockArgument, SSAValue

from ouroboros.core import native
from ouroboros.dialects.pcode import Compute, ConstOp, opcode_of, size_of
from ouroboros.emulation.vm import evaluate
from ouroboros.passes.context import body_of
from ouroboros.passes.pcode import flat
from ouroboros.passes.pcode import simplify as simplify_module
from ouroboros.sleigh.types import OPCODE_NUMBERS

ADD, SUB, XOR, PART, WIDEN, EQUAL, NOTEQUAL, LESS, SLESS, BORROWS = (
    OPCODE_NUMBERS[name]
    for name in (
        "INT_ADD", "INT_SUB", "INT_XOR", "SUBPIECE", "INT_ZEXT", "INT_EQUAL", "INT_NOTEQUAL",
        "INT_LESS", "INT_SLESS", "INT_SBORROW",
    )
)  # fmt: skip
IS_NOT, BOTH, EITHER = (OPCODE_NUMBERS[f"BOOL_{name}"] for name in ("NEGATE", "AND", "OR"))
# What is compared with another such, or with a constant.
COMPARED: dict[str, Callable[[Made], SSAValue]] = {
    "x": lambda m: m.entry.args[0],
    "y": lambda m: m.entry.args[1],
    "x + 3": lambda m: m.op(ADD, m.entry.args[0], 3),
    "x - 100": lambda m: m.op(SUB, m.entry.args[0], 100),
    "x + y": lambda m: m.op(ADD, *m.entry.args),
    "x - y": lambda m: m.op(SUB, *m.entry.args),
    "x ^ y": lambda m: m.op(XOR, *m.entry.args),
    "(uint8_t)x": lambda m: m.op(WIDEN, m.op(PART, m.entry.args[0], 0, size=1)),
}
# Numbers at which one of those is another, and the ends of the signed range.
NEAR = (0, 4, 7, 100, 107, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFD)


def flags(m: Made, first: str, second: str | int, exchanged: bool = False) -> list[SSAValue]:
    """What a processor notes of two it compares: below, equal, the sign, the overflow.

    `exchanged` is for an equality that was worked out before with the two the other way
    round, and is shared.
    """
    x = COMPARED[first](m)
    y = m.const(second, 4) if isinstance(second, int) else COMPARED[second](m)
    difference = m.op(SUB, x, y)
    equal = m.op(EQUAL, y, x, size=1) if exchanged else m.op(EQUAL, difference, 0, size=1)
    sign = m.op(SLESS, difference, 0, size=1)
    return [m.op(LESS, x, y, size=1), equal, sign, m.op(BORROWS, x, y, size=1)]


def conditions(
    m: Made, below: SSAValue, equal: SSAValue, sign: SSAValue, overflow: SSAValue
) -> dict[str, SSAValue]:
    """The conditions that take two flags or more: `hi` is of AArch64, the others of x86."""
    asked = partial(m.op, size=1)
    other = asked(IS_NOT, equal)
    less, no_less = asked(NOTEQUAL, overflow, sign), asked(EQUAL, overflow, sign)
    return {
        "be": asked(EITHER, below, equal),
        "hi": asked(BOTH, asked(IS_NOT, below), other),
        "l": less,
        "ge": no_less,
        "le": asked(EITHER, equal, less),
        "g": asked(BOTH, other, no_less),
    }


def worth(value: SSAValue, given: tuple[int, ...]) -> int:
    """What a value is where the function is given these numbers."""
    if isinstance(value, BlockArgument):
        return given[value.index]
    owner = value.owner
    if isinstance(owner, ConstOp):
        return owner.number
    assert isinstance(owner, Compute)
    numbers = [worth(read, given) for read in owner.inputs]
    sizes = [size_of(read) for read in owner.inputs]
    made = evaluate(opcode_of(owner), numbers, sizes, size_of(value))
    assert made is not None
    return made


def folded(m: Made, truth: SSAValue) -> str:
    """What the rules make of a truth, which must be the same truth of any two numbers."""
    module = m.returning(m.op(WIDEN, truth))
    given = list(product(NEAR, repeat=2))
    before = [worth(returned(module), pair) for pair in given]
    if native.twin("simplify") is None:
        simplify_module.simplify(body_of(module))
    else:
        written = flat.write(body_of(module)).numbers
        _, module = both_ways(module, written, only=(0,))[0]
    text = written_out(returned(module))
    assert [worth(returned(module), pair) for pair in given] == before, text
    return text


@pytest.mark.parametrize("asked", ("be", "hi", "l", "ge", "le", "g"))
def test_a_condition_of_a_compare_is_one_comparison(asked: str) -> None:
    """The rules write `x + 3 == 7` as `x == 4`, and `x + 3 - 7` as `x - 4`, before they
    meet the flags that go with them."""
    pairs = [*permutations(COMPARED, 2), *product(COMPARED, (0, 7, -7))]
    for (first, second), exchanged in product(pairs, (False, True)):
        m = Made(4, 4)
        text = folded(m, conditions(m, *flags(m, first, second, exchanged))[asked])
        found = sum(text.count(f"{name}(") for name in simplify_module.COMPARISONS)
        assert found <= 1 and "BORROW" not in text, (first, second, exchanged, text)


@pytest.mark.parametrize(
    ("asked", "strange"),
    (("be", 1), ("hi", 1), ("le", 1), ("g", 1), ("l", 2), ("ge", 2)),
)
def test_flags_of_two_compares_say_what_they_said(asked: str, strange: int) -> None:
    """One flag is of another compare: they are not joined as if all were of one."""
    compares = product(("x", "x + 3", "x - 100", "x + y", "x - y", "x ^ y"), (0, 7, "y"))
    for one, other in permutations(compares, 2):
        m = Made(4, 4)
        given = flags(m, *one)
        given[strange] = flags(m, *other)[strange]
        folded(m, conditions(m, *given)[asked])
