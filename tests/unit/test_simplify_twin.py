"""The compiled `simplify` against the Python: one function after every step, to the reader.

It is held against the Python for each set of rule groups it repeats: `simplify` alone,
with `known_bits`, with `mba` as well, and with `double_prec`; and by each door it is asked
through, of a function written out for it and of one it holds itself.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from functools import partial
from itertools import product
from pathlib import Path
from typing import Any

import pytest
from tests.support import SPACES, copy_of, leave, shape_of, small, through_the_pipeline
from xdsl.dialects import cf, func
from xdsl.dialects.builtin import ModuleOp, i1
from xdsl.ir import Block, BlockArgument, Operation, Region, SSAValue

from ouroboros.core import native
from ouroboros.dialects.pcode import (
    COMPUTE,
    BoolOp,
    Compute,
    ConstOp,
    LoadOp,
    ReturnOp,
    StoreOp,
    compute,
    int_type,
    size_of,
)
from ouroboros.passes.context import body_of
from ouroboros.passes.graph.simplify_regions import clean_regions
from ouroboros.passes.pcode import double_prec, flat, known_bits, mba, rebuild, rules
from ouroboros.passes.pcode import simplify as simplify_module
from ouroboros.sleigh.types import OPCODE_NUMBERS

GROUPS = (simplify_module.GROUP,)
# The rules of one of the other groups alone, so that no other rule gets there first.
BITS = (known_bits.GROUP,)
MBA = (mba.GROUP,)
# The sets of groups the passes of the pipeline ask for, of those the twin repeats.
WITH_BITS = (simplify_module.GROUP, known_bits.GROUP)
WITH_MBA = (simplify_module.GROUP, known_bits.GROUP, mba.GROUP)
# The rules of `double_prec` alone, and with those of `simplify` as its pass asks for them.
HALVES = (double_prec.GROUP,)
WITH_HALVES = (simplify_module.GROUP, double_prec.GROUP)
ADD, SUB, COPY, PART, WIDEN, EQUAL = (
    OPCODE_NUMBERS[name]
    for name in ("INT_ADD", "INT_SUB", "COPY", "SUBPIECE", "INT_ZEXT", "INT_EQUAL")
)
AND, OR, XOR, MULT, MINUS, NOT, LEFT, RIGHT = (
    OPCODE_NUMBERS[name]
    for name in (
        "INT_AND", "INT_OR", "INT_XOR", "INT_MULT", "INT_2COMP", "INT_NEGATE", "INT_LEFT",
        "INT_RIGHT",
    )
)  # fmt: skip
SEXT, JOIN, NOTEQUAL = (OPCODE_NUMBERS[name] for name in ("INT_SEXT", "PIECE", "INT_NOTEQUAL"))
CARRY, SCARRY, LESS = (OPCODE_NUMBERS[name] for name in ("INT_CARRY", "INT_SCARRY", "INT_LESS"))
I4 = int_type(4)
# Numbers wider than 128 bits whose 64-bit words all differ. Added, the first two carry
# from one word into the next; the last two go round at 512 bits.
A256 = (0x1111 << 192) | (1 << 191) | 5
B256 = 1 << 191
K256 = (3 << 192) | (1 << 64) | 7
ONES512 = (1 << 512) - 1
B512 = (7 << 448) | (3 << 64) | 2


def cleaned(region: Region) -> int:
    changed, uncounted = clean_regions([region])
    return int(changed) | int(uncounted) << 1


# The Python each step of the twin repeats, by the step's number, giving what the twin
# gives as its second number. Only the first two ask rules, those of the groups given.
STEPS: dict[int, Callable[[Region, tuple[str, ...]], int]] = {
    0: lambda region, groups: int(simplify_module._rounds(region, groups)),
    1: lambda region, groups: int(rules.run_rules(region, groups)),
    2: lambda region, _: int(simplify_module.narrow_arguments(region)),
    3: lambda region, _: int(simplify_module.merge_repeats(region)),
    4: lambda region, _: int(simplify_module.drop_unused_loads(region)),
    5: lambda region, _: cleaned(region),
}


def twin() -> Any:
    module = native.twin("simplify")
    assert module is not None
    return module


def both_ways(
    module: ModuleOp,
    numbers: list[int],
    groups: tuple[str, ...] = GROUPS,
    only: tuple[int, ...] = tuple(STEPS),
) -> dict[int, tuple[int, ModuleOp]]:
    """Run each step by the Python and by the twin, each on a copy of a function.

    The two must leave one function, with every list of readers in one order. Gives what
    the Python said and what it left, by the step's number. `numbers` is the function,
    written, `groups` are the rule groups both ask, and `only` the steps to run.
    """
    compiled = twin()
    told = simplify_module._told(groups)
    assert told is not None, groups
    left = {}
    for step in only:
        ours, theirs = copy_of(module, numbers), copy_of(module, numbers)
        wanted = STEPS[step](body_of(theirs), groups)
        written = flat.write(body_of(ours))
        answer = compiled.simplify(written.numbers, step, told)
        assert not isinstance(answer, str), (groups, step, answer)
        rebuild.put(body_of(ours), written, answer)
        ours.verify()
        assert answer[1] == wanted, (groups, step)
        assert shape_of(ours) == shape_of(theirs), (groups, step)
        left[step] = wanted, theirs
    return left


def test_a_copy_has_its_readers_in_the_order_of_the_function() -> None:
    module, region = small()
    total = region.blocks[0].first_op.next_op  # ty: ignore[possibly-missing-attribute]
    assert total is not None
    # The doubling reads the sum twice; turned round, its readers are in another order.
    double = total.next_op
    assert double is not None
    first, second = double.operands
    double.operands[0], double.operands[1] = second, first
    double.operands[0], double.operands[1] = first, second
    assert shape_of(module.clone()) != shape_of(module)
    assert shape_of(copy_of(module, flat.write(region).numbers)) == shape_of(module)


def test_each_step_leaves_the_function_the_python_leaves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At every `simplify` of every function of the corpus, whichever pass asked, with the
    rule groups it asked for."""
    compiled = twin()
    changed: Counter[int] = Counter()
    calls: Counter[tuple[str, ...]] = Counter()
    not_repeated: Counter[tuple[str, ...]] = Counter()

    def both(
        module: ModuleOp, region: Region, groups: tuple[str, ...], run: Callable[[], bool]
    ) -> bool:
        if simplify_module._told(groups) is None:
            not_repeated[groups] += 1
            return run()
        calls[groups] += 1
        for step, (said, _) in both_ways(module, flat.write(region).numbers, groups).items():
            changed[step] += said & 1
        return run()

    faults = compiled.simplify_counts()[2]
    through_the_pipeline(tmp_path, monkeypatch, both, whole_corpus=True)
    assert compiled.simplify_counts()[2] == faults, "the twin failed and left it to the Python"
    # Each set of groups the passes ask for is met, and the twin repeats them all.
    # The pass `mba` settles with the rules of `known_bits` as well, so that pass seldom
    # has to ask for its own two groups; and the pass `double_prec` asks only for a
    # function one of its own rules fits.
    assert calls[GROUPS] > 1000 and calls[WITH_MBA] > 100 and calls[WITH_BITS], calls
    assert calls[WITH_HALVES], calls
    assert set(calls) == {GROUPS, WITH_BITS, WITH_MBA, WITH_HALVES}, calls
    assert not not_repeated, not_repeated
    # Each step on its own changes some function; the whole run says only whether it rested.
    assert all(changed[step] for step in STEPS if step), changed


def function(*blocks: Block) -> ModuleOp:
    """A function that gives one number, made of these blocks. It takes what the first takes."""
    taken = tuple(argument.type for argument in blocks[0].args)
    return ModuleOp([func.FuncOp("f", (taken, (I4,)), Region(list(blocks)))])


def forked(left: Block, right: Block, handed: int = 0) -> Block:
    """A first block that goes one of two ways on whether its number is set, and hands
    the number on `handed` times either way."""
    entry = Block(arg_types=[I4])
    flag = BoolOp.create(operands=(entry.args[0],), result_types=(i1,))
    give = [entry.args[0]] * handed
    entry.add_ops([flag, cf.ConditionalBranchOp(flag.result, left, give, right, give)])
    return entry


def returning() -> Block:
    end = Block(arg_types=[I4])
    end.add_op(func.ReturnOp(end.args[0]))
    return end


def giving(number: int, to: Block) -> Block:
    """A block that hands a constant on."""
    made = ConstOp.of(number, 4)
    return Block([made, cf.BranchOp(to, made.result)])


def alike() -> ModuleOp:
    """Two blocks that do the same become one."""
    end = returning()
    left, right = giving(1, end), giving(1, end)
    return function(forked(left, right), left, right, end)


def other_numbers() -> ModuleOp:
    """Blocks whose constants differ stay two."""
    end = returning()
    left, right = giving(1, end), giving(2, end)
    return function(forked(left, right), left, right, end)


def other_widths() -> ModuleOp:
    """Blocks that load another number of bytes, for nobody, stay two."""
    end = returning()
    ways = []
    for size in (4, 8):
        address = ConstOp.of(0x1000, 4)
        loaded = LoadOp.of(address.result, size)
        ways.append(Block([address, loaded, cf.BranchOp(end, address.result)]))
    return function(forked(*ways), *ways, end)


def other_places() -> ModuleOp:
    """Blocks that hand on what they made in another order stay two."""
    end = Block(arg_types=[I4, I4])
    less = compute(SUB, end.args, 4)
    end.add_ops([less, func.ReturnOp(less.result)])
    ways = []
    for turned in (False, True):
        one, two = ConstOp.of(1, 4), ConstOp.of(2, 4)
        handed = (two.result, one.result) if turned else (one.result, two.result)
        ways.append(Block([one, two, cf.BranchOp(end, *handed)]))
    return function(forked(*ways), *ways, end)


def read_outside() -> ModuleOp:
    """A block is not merged with another when what it made is read after it."""
    entry = Block(arg_types=[I4])
    again = Block()
    ones = [ConstOp.of(1, 4), ConstOp.of(1, 4)]
    first, second = (
        Block([one, StoreOp.of(entry.args[0], one.result), cf.BranchOp(again)]) for one in ones
    )
    out = Block([func.ReturnOp(ones[0].result)])
    flag = BoolOp.create(operands=(entry.args[0],), result_types=(i1,))
    again.add_ops([flag, cf.ConditionalBranchOp(flag.result, second, [], out, [])])
    entry.add_op(cf.BranchOp(first))
    return function(entry, first, again, second, out)


def arguments_read_elsewhere() -> ModuleOp:
    """Nor when what it takes is read after it."""
    entry = Block(arg_types=[I4])
    again = Block()
    first, second = Block(arg_types=[I4]), Block(arg_types=[I4])
    for block in (first, second):
        block.add_ops([StoreOp.of(block.args[0], block.args[0]), cf.BranchOp(again)])
    out = Block([func.ReturnOp(first.args[0])])
    flag = BoolOp.create(operands=(entry.args[0],), result_types=(i1,))
    again.add_ops([flag, cf.ConditionalBranchOp(flag.result, second, [entry.args[0]], out, [])])
    entry.add_op(cf.BranchOp(first, entry.args[0]))
    return function(entry, first, again, second, out)


def one_after_another() -> ModuleOp:
    """Two blocks that lead to blocks that become one become one in the same run."""
    end = returning()
    left, right = giving(1, end), giving(1, end)
    before = Block([cf.BranchOp(left)]), Block([cf.BranchOp(right)])
    return function(forked(*before), *before, left, right, end)


def read_whole() -> ModuleOp:
    """An argument whose reader takes all of it is as narrow as it gets."""
    entry = Block(arg_types=[I4])
    block = Block(arg_types=[I4])
    zero = ConstOp.of(0, 4)
    whole = compute(PART, (block.args[0], zero.result), 4)
    block.add_ops([zero, whole, func.ReturnOp(whole.result)])
    entry.add_op(cf.BranchOp(block, entry.args[0]))
    return function(entry, block)


def first_block() -> ModuleOp:
    """What the function itself takes is not narrowed, though only its low byte is read."""
    entry = Block(arg_types=[I4])
    zero = ConstOp.of(0, 4)
    low = compute(PART, (entry.args[0], zero.result), 1)
    wide = compute(WIDEN, (low.result,), 4)
    entry.add_ops([zero, low, wide, func.ReturnOp(wide.result)])
    return function(entry)


def late_before_early() -> tuple[Block, Block, Block, Compute]:
    """A block listed before the block that makes what it reads.

    It adds two to a sum, and the sum gets its constant only after the rules have looked
    at the block: the rule for two constants added one after the other fits only then.
    """
    entry = Block(arg_types=[I4])
    three, two = ConstOp.of(3, 4), ConstOp.of(2, 4)
    copied = compute(COPY, (three.result,), 4)
    total = compute(ADD, (entry.args[0], copied.result), 4)
    more = compute(ADD, (total.result, two.result), 4)
    late = Block([two, more])
    early = Block([three, copied, total, cf.BranchOp(late)])
    entry.add_op(cf.BranchOp(early))
    return entry, late, early, more


def twice_over() -> ModuleOp:
    """The rules go over a function again when the time before changed anything."""
    entry, late, early, more = late_before_early()
    late.add_op(func.ReturnOp(more.result))
    return function(entry, late, early)


def asked_again() -> ModuleOp:
    """What is left with one reader is asked again at once, before what comes after.

    The copy nobody reads is the last reader but one of the sum above; when it goes, the
    sum is looked at again and folded before the two additions after it are.
    """
    entry, late, early, more = late_before_early()
    one = ConstOp.of(1, 4)
    unread = compute(COPY, (more.result,), 4)
    first = compute(ADD, (entry.args[0], one.result), 4)
    second = compute(ADD, (first.result, one.result), 4)
    last = Block([unread, one, first, second, func.ReturnOp(second.result)])
    late.add_op(cf.BranchOp(last))
    return function(entry, late, early, last)


def both_ways_out() -> ModuleOp:
    """Both ways out of a block stop handing on what the blocks they lead to do not read."""
    left = Block(arg_types=[I4, I4])
    left.add_op(func.ReturnOp(left.args[0]))
    right = Block(arg_types=[I4, I4])
    one = ConstOp.of(1, 4)
    more = compute(ADD, (right.args[0], one.result), 4)
    right.add_ops([one, more, func.ReturnOp(more.result)])
    return function(forked(left, right, 2), left, right)


def widened(entry: Block, size: int) -> Compute:
    """The function's number, made `size` bytes wide."""
    return compute(WIDEN, (entry.args[0],), size)


def top_returned(value: SSAValue, size: int) -> list[Operation]:
    """Four bytes of the top 64-bit word of a value `size` bytes wide, returned."""
    skip = ConstOp.of(size - 8, 4)
    part = compute(PART, (value, skip.result), 4)
    return [skip, part, func.ReturnOp(part.result)]


def wide_constants_folded() -> ModuleOp:
    """Two constants 256 bits wide are added by the Python, which the twin asks."""
    a, b = ConstOp.of(A256, 32), ConstOp.of(B256, 32)
    total = compute(ADD, (a.result, b.result), 32)
    return function(Block([a, b, total, *top_returned(total.result, 32)], arg_types=[I4]))


def a_wide_constant_negated() -> ModuleOp:
    """Taking a constant 256 bits wide away adds its negative, which the twin makes."""
    entry = Block(arg_types=[I4])
    x, k = widened(entry, 32), ConstOp.of(K256, 32)
    less = compute(SUB, (x.result, k.result), 32)
    entry.add_ops([x, k, less, *top_returned(less.result, 32)])
    return function(entry)


def the_widest_constants_added() -> ModuleOp:
    """Two constants 512 bits wide, added one after the other, are added once: their sum
    goes round at the width of the widest number the twin has."""
    entry = Block(arg_types=[I4])
    x, a, b = widened(entry, 64), ConstOp.of(ONES512, 64), ConstOp.of(B512, 64)
    first = compute(ADD, (x.result, a.result), 64)
    second = compute(ADD, (first.result, b.result), 64)
    entry.add_ops([x, a, b, first, second, *top_returned(second.result, 64)])
    return function(entry)


def a_wide_constant_moved_across_an_equality() -> ModuleOp:
    """`x + c == k` is `x == k - c`, which borrows through every word of 256 bits."""
    entry = Block(arg_types=[I4])
    x, c, k = widened(entry, 32), ConstOp.of(7, 32), ConstOp.of(5, 32)
    total = compute(ADD, (x.result, c.result), 32)
    same = compute(EQUAL, (total.result, k.result), 1)
    answer = compute(WIDEN, (same.result,), 4)
    entry.add_ops([x, c, k, total, same, answer, func.ReturnOp(answer.result)])
    return function(entry)


def one_block(build: Callable[[Block], list[Operation]], takes: int = 1) -> ModuleOp:
    """A function of one block, which takes so many numbers and holds what `build` makes."""
    entry = Block(arg_types=[I4] * takes)
    entry.add_ops(build(entry))
    return function(entry)


def every_bit_known() -> ModuleOp:
    """`(x | 0xff) & 0xff` is 0xff whatever `x` is: every bit of it is known."""

    def build(entry: Block) -> list[Operation]:
        low = ConstOp.of(0xFF, 4)
        filled = compute(OR, (entry.args[0], low.result), 4)
        kept = compute(AND, (filled.result, low.result), 4)
        return [low, filled, kept, func.ReturnOp(kept.result)]

    return one_block(build)


def a_mask_that_clears_nothing() -> ModuleOp:
    """A byte made four bytes wide has nothing above its low byte for a mask to clear."""

    def build(entry: Block) -> list[Operation]:
        zero, mask = ConstOp.of(0, 4), ConstOp.of(0xFFFF, 4)
        low = compute(PART, (entry.args[0], zero.result), 1)
        wide = compute(WIDEN, (low.result,), 4)
        kept = compute(AND, (wide.result, mask.result), 4)
        return [zero, mask, low, wide, kept, func.ReturnOp(kept.result)]

    return one_block(build)


def never_equal() -> ModuleOp:
    """`x | 1` has its low bit set, so it is never zero."""

    def build(entry: Block) -> list[Operation]:
        one, zero = ConstOp.of(1, 4), ConstOp.of(0, 4)
        odd = compute(OR, (entry.args[0], one.result), 4)
        same = compute(EQUAL, (odd.result, zero.result), 1)
        answer = compute(WIDEN, (same.result,), 4)
        return [one, zero, odd, same, answer, func.ReturnOp(answer.result)]

    return one_block(build)


def a_sum_of_settled_low_bits() -> ModuleOp:
    """`(x << 2) + 5` ends in the bits 01, which the twin asks the Python to add up."""

    def build(entry: Block) -> list[Operation]:
        two, five, three = ConstOp.of(2, 4), ConstOp.of(5, 4), ConstOp.of(3, 4)
        shifted = compute(LEFT, (entry.args[0], two.result), 4)
        total = compute(ADD, (shifted.result, five.result), 4)
        low = compute(AND, (total.result, three.result), 4)
        return [two, five, three, shifted, total, low, func.ReturnOp(low.result)]

    return one_block(build)


def neighbours_multiplied() -> ModuleOp:
    """`x * (x + 1)` is even, the opaque predicate obfuscators like best."""

    def build(entry: Block) -> list[Operation]:
        one = ConstOp.of(1, 4)
        next_one = compute(ADD, (entry.args[0], one.result), 4)
        product = compute(MULT, (entry.args[0], next_one.result), 4)
        low = compute(AND, (product.result, one.result), 4)
        return [one, next_one, product, low, func.ReturnOp(low.result)]

    return one_block(build)


def wide_bits_known() -> ModuleOp:
    """Four bytes made 32 bytes wide are zero above, which a mask up there finds out."""

    def build(entry: Block) -> list[Operation]:
        x, mask = widened(entry, 32), ConstOp.of(0xFF << 200, 32)
        kept = compute(AND, (x.result, mask.result), 32)
        return [x, mask, kept, *top_returned(kept.result, 32)]

    return one_block(build)


def hidden_sum(size: int = 4) -> ModuleOp:
    """`(x ^ y) + 2 * (x & y)`, which is `x + y`, of numbers `size` bytes wide."""

    def build(entry: Block) -> list[Operation]:
        wide = [compute(WIDEN, (argument,), size) for argument in entry.args] if size > 4 else []
        x, y = (made.result for made in wide) if wide else entry.args
        two = ConstOp.of(2, size)
        either = compute(XOR, (x, y), size)
        both = compute(AND, (x, y), size)
        twice = compute(MULT, (both.result, two.result), size)
        total = compute(ADD, (either.result, twice.result), size)
        ending = top_returned(total.result, size) if wide else [func.ReturnOp(total.result)]
        return [*wide, two, either, both, twice, total, *ending]

    return one_block(build, takes=2)


def a_wide_hidden_sum() -> ModuleOp:
    """The same at 256 bits, where the multiplier and the values at all ones are wide."""
    return hidden_sum(32)


def minus_and_one_less(size: int = 4) -> ModuleOp:
    """`-x - 1` is `~x`: a sum that is the negation of one term."""

    def build(entry: Block) -> list[Operation]:
        wide = [widened(entry, size)] if size > 4 else []
        x = wide[0].result if wide else entry.args[0]
        minus, one = compute(MINUS, (x,), size), ConstOp.of(1, size)
        less = compute(SUB, (minus.result, one.result), size)
        ending = top_returned(less.result, size) if wide else [func.ReturnOp(less.result)]
        return [*wide, minus, one, less, *ending]

    return one_block(build)


def the_widest_negation() -> ModuleOp:
    """The same at 512 bits, the widest the twin's numbers get."""
    return minus_and_one_less(64)


def a_multiplier_and_a_constant() -> ModuleOp:
    """`((x + y) + y + 2) + 3` is `x + 2 * y + 5`: the answer has a multiplier and a
    constant, made in the order the Python makes them."""

    def build(entry: Block) -> list[Operation]:
        x, y = entry.args
        two, three = ConstOp.of(2, 4), ConstOp.of(3, 4)
        total = compute(ADD, (x, y), 4)
        more = compute(ADD, (total.result, y), 4)
        above = compute(ADD, (more.result, two.result), 4)
        last = compute(ADD, (above.result, three.result), 4)
        return [two, three, total, more, above, last, func.ReturnOp(last.result)]

    return one_block(build, takes=2)


def taken_away_first() -> ModuleOp:
    """`0 - x - y - y - y` is `-x - 3 * y`: every term is taken away, so the first is negated.

    One `y` fewer and the answer would take as many operations as the three it has.
    """

    def build(entry: Block) -> list[Operation]:
        x, y = entry.args
        zero = ConstOp.of(0, 4)
        made = [compute(SUB, (zero.result, x), 4)]
        for _ in range(3):
            made.append(compute(SUB, (made[-1].result, y), 4))
        return [zero, *made, func.ReturnOp(made[-1].result)]

    return one_block(build, takes=2)


def no_operation_at_all() -> ModuleOp:
    """`x ^ x` is nothing and `x & x` is `x`: single operations that are none."""

    def build(entry: Block) -> list[Operation]:
        x = entry.args[0]
        nothing, itself = compute(XOR, (x, x), 4), compute(AND, (x, x), 4)
        total = compute(OR, (nothing.result, itself.result), 4)
        return [nothing, itself, total, func.ReturnOp(total.result)]

    return one_block(build)


def a_term_taken_away_alone() -> ModuleOp:
    """`(y - x) - y` is `-x`, which is no negation of `x`: nothing is left over to make it one."""

    def build(entry: Block) -> list[Operation]:
        x, y = entry.args
        less = compute(SUB, (y, x), 4)
        least = compute(SUB, (less.result, y), 4)
        return [less, least, func.ReturnOp(least.result)]

    return one_block(build, takes=2)


def added_parts_go_first() -> ModuleOp:
    """`0 - x + y + y - y` is `y - x`: `x` is met first and taken away last."""

    def build(entry: Block) -> list[Operation]:
        x, y = entry.args
        zero = ConstOp.of(0, 4)
        minus = compute(SUB, (zero.result, x), 4)
        more = compute(ADD, (minus.result, y), 4)
        most = compute(ADD, (more.result, y), 4)
        last = compute(SUB, (most.result, y), 4)
        return [zero, minus, more, most, last, func.ReturnOp(last.result)]

    return one_block(build, takes=2)


def three_variables() -> ModuleOp:
    """`(x & y) + (z + z) - z` is `z + (x & y)`: of the parts that fit as well, the one
    that comes first in the Python's order is taken first, a variable before a pair."""

    def build(entry: Block) -> list[Operation]:
        x, y, z = entry.args
        both, twice = compute(AND, (x, y), 4), compute(ADD, (z, z), 4)
        total = compute(ADD, (both.result, twice.result), 4)
        less = compute(SUB, (total.result, z), 4)
        return [both, twice, total, less, func.ReturnOp(less.result)]

    return one_block(build, takes=3)


def kept_bits_forgotten() -> ModuleOp:
    """What the rules kept about a value is dropped when a rule changes the function.

    The last block is listed before the one that makes what it reads, so the bits of its
    values are kept before the mask they are read through is dropped. The mask stood one
    computation too far back to see the byte behind it. With the mask gone the byte is in
    sight, and what was kept before must not be said again.
    """
    entry = Block(arg_types=[int_type(1)])
    wide = compute(WIDEN, (entry.args[0],), 4)
    every = ConstOp.of(0xFFFFFFFF, 4)
    masked = compute(AND, (wide.result, every.result), 4)
    zero, high = ConstOp.of(0, 4), ConstOp.of(0xFF00, 4)
    chain = [masked]
    for _ in range(6):
        chain.append(compute(OR, (chain[-1].result, zero.result), 4))
    none = compute(AND, (chain[-1].result, high.result), 4)
    late = Block([zero, *chain[1:], high, none, func.ReturnOp(none.result)])
    early = Block([wide, every, masked, cf.BranchOp(late)])
    entry.add_op(cf.BranchOp(early))
    return function(entry, late, early)


def kept_shapes_forgotten() -> ModuleOp:
    """The same for what the rule of `mba` keeps.

    `masked` is read while it masks a sum, which makes it a variable of `joined`. Then
    the sum turns out to be `x`, and `masked` is bitwise over `x` and `q`: `x | (x & q)`,
    which is `x`.
    """
    entry = Block(arg_types=[I4, I4, I4])
    x, y, q = entry.args
    total = compute(ADD, (x, y), 4)
    back = compute(SUB, (total.result, y), 4)
    masked = compute(AND, (back.result, q), 4)
    joined = compute(OR, (masked.result, x), 4)
    late = Block([masked, joined, func.ReturnOp(joined.result)])
    early = Block([total, back, cf.BranchOp(late)])
    entry.add_op(cf.BranchOp(early))
    return function(entry, late, early)


def an_argument_found_to_be_a_constant() -> ModuleOp:
    """Nor is anything kept from one round of the rules to the next.

    The clean-ups between two rounds put the one constant a block is handed in the place
    of its argument, and the rules of the next round find the bits of what reads it anew.
    """
    entry, block = Block(arg_types=[I4]), Block(arg_types=[I4])
    five, high = ConstOp.of(5, 4), ConstOp.of(0xFF00, 4)
    none = compute(AND, (block.args[0], high.result), 4)
    block.add_ops([high, none, func.ReturnOp(none.result)])
    entry.add_ops([five, cf.BranchOp(block, five.result)])
    return function(entry, block)


def four_variables() -> ModuleOp:
    """`((a + b) + (c + d)) - d` is `a + b + c`, an expression of four variables."""

    def build(entry: Block) -> list[Operation]:
        a, b, c, d = entry.args
        first, second = compute(ADD, (a, b), 4), compute(ADD, (c, d), 4)
        total = compute(ADD, (first.result, second.result), 4)
        less = compute(SUB, (total.result, d), 4)
        return [first, second, total, less, func.ReturnOp(less.result)]

    return one_block(build, takes=4)


class Made:
    """The operations of a function of one block, in the order they are asked for."""

    def __init__(self, *sizes: int) -> None:
        self.entry = Block(arg_types=[int_type(size) for size in sizes])
        self.ops: list[Operation] = []

    def const(self, number: int, size: int) -> SSAValue:
        made = ConstOp.of(number, size)
        self.ops.append(made)
        return made.result

    def op(self, opcode: int, first: SSAValue, *others: SSAValue | int, size: int = 4) -> SSAValue:
        """A computation `size` bytes wide. A number among its inputs is a constant as
        wide as the first of them."""
        inputs = [first]
        for other in others:
            inputs.append(self.const(other, size_of(first)) if isinstance(other, int) else other)
        made = compute(opcode, inputs, size)
        self.ops.append(made)
        return made.result

    def returning(self, value: SSAValue) -> ModuleOp:
        self.entry.add_ops([*self.ops, func.ReturnOp(value)])
        return function(self.entry)

    def leaving(self, value: SSAValue) -> ModuleOp:
        """The function, ended as a decoded one is: such a one can be written whole."""
        self.entry.add_ops([*self.ops, leave(value)])
        return function(self.entry)


def always_unequal() -> ModuleOp:
    """`(x | 1) != 0` is true whatever `x` is."""
    m = Made(4)
    differs = m.op(NOTEQUAL, m.op(OR, m.entry.args[0], 1), 0, size=1)
    return m.returning(m.op(WIDEN, differs))


def equal_to_a_bit_it_has_not() -> ModuleOp:
    """`x & ~1` is never 1: the bit asked for is known to be clear."""
    m = Made(4)
    same = m.op(EQUAL, m.op(AND, m.entry.args[0], 0xFFFFFFFE), 1, size=1)
    return m.returning(m.op(WIDEN, same))


def a_negated_variable_among_the_bits() -> ModuleOp:
    """`(~x & y) + (x & y)` is `y`: a negation is bitwise, over what it negates."""
    m = Made(4, 4)
    x, y = m.entry.args
    return m.returning(m.op(ADD, m.op(AND, m.op(NOT, x), y), m.op(AND, x, y)))


def all_ones_among_the_bits() -> ModuleOp:
    """`(x ^ -1) + x` is -1: all ones is a constant a bitwise operation may have."""
    m = Made(4)
    x = m.entry.args[0]
    return m.returning(m.op(ADD, m.op(XOR, x, 0xFFFFFFFF), x))


def an_or_before_an_exclusive_or() -> ModuleOp:
    """`x + x + y - (x & y) - (x & y)` is `2 * (x | y) - y`.

    `(x ^ y) + x` is the same and shorter, but `x | y` fits as well as `x ^ y` does and
    comes before it in the Python's order, so it is what both ways take.
    """
    m = Made(4, 4)
    x, y = m.entry.args
    both = m.op(AND, x, y)
    less = m.op(SUB, m.op(ADD, m.op(ADD, x, x), y), both)
    return m.returning(m.op(SUB, less, both))


def values_wider_than_a_number() -> ModuleOp:
    """`x ^ x` is nothing, `x + 3 + 5` is `x + 8` and `x + 3 == 5` is `x == 2`, where
    `x` has 1024 bits and so more than the longest number there is."""
    m = Made(4)
    x = m.op(WIDEN, m.entry.args[0], size=128)
    more = m.op(ADD, x, 3, size=128)
    both = m.op(OR, m.op(XOR, x, x, size=128), m.op(ADD, more, 5, size=128), size=128)
    m.ops.append(StoreOp.of(m.entry.args[0], both))
    return m.returning(m.op(WIDEN, m.op(EQUAL, more, 5, size=1)))


# What no function of the corpus makes `simplify` do, each by a function built for it:
# the rule groups asked, the step that shows it, how many blocks the Python leaves and
# whether it changed any.
BUILT = (
    (alike, GROUPS, 5, 3, True),
    (other_numbers, GROUPS, 5, 4, False),
    (other_widths, GROUPS, 5, 4, False),
    (other_places, GROUPS, 5, 4, False),
    (read_outside, GROUPS, 5, 5, False),
    (arguments_read_elsewhere, GROUPS, 5, 5, True),
    (one_after_another, GROUPS, 5, 4, True),
    (read_whole, GROUPS, 2, 2, False),
    (first_block, GROUPS, 2, 1, False),
    (twice_over, GROUPS, 1, 3, True),
    (asked_again, GROUPS, 1, 4, True),
    (both_ways_out, GROUPS, 5, 3, True),
    (wide_constants_folded, GROUPS, 1, 1, True),
    (a_wide_constant_negated, GROUPS, 1, 1, True),
    (the_widest_constants_added, GROUPS, 1, 1, True),
    (a_wide_constant_moved_across_an_equality, GROUPS, 1, 1, True),
    (values_wider_than_a_number, GROUPS, 1, 1, True),
    # Each rule of `known_bits`, and each way the bits of a value are found.
    (every_bit_known, BITS, 1, 1, True),
    (a_mask_that_clears_nothing, BITS, 1, 1, True),
    (never_equal, BITS, 1, 1, True),
    (a_sum_of_settled_low_bits, BITS, 1, 1, True),
    (neighbours_multiplied, BITS, 1, 1, True),
    (wide_bits_known, BITS, 1, 1, True),
    # The rule of `mba`, and each shape its answer takes.
    (hidden_sum, MBA, 1, 1, True),
    (a_wide_hidden_sum, MBA, 1, 1, True),
    (minus_and_one_less, MBA, 1, 1, True),
    (the_widest_negation, MBA, 1, 1, True),
    (a_multiplier_and_a_constant, MBA, 1, 1, True),
    (taken_away_first, MBA, 1, 1, True),
    (a_term_taken_away_alone, MBA, 1, 1, True),
    (added_parts_go_first, MBA, 1, 1, True),
    (three_variables, MBA, 1, 1, True),
    (no_operation_at_all, MBA, 1, 1, True),
    # What the rules keep is of the function as it stands, and of one run of the rules.
    (kept_bits_forgotten, BITS, 1, 3, True),
    (kept_shapes_forgotten, MBA, 1, 3, True),
    (an_argument_found_to_be_a_constant, BITS, 0, 2, True),
    # The rules of a group are not asked unless the group is.
    (hidden_sum, WITH_BITS, 1, 1, False),
    (every_bit_known, GROUPS, 1, 1, False),
    # The groups together, as the passes ask for them, with the clean-ups between.
    (hidden_sum, WITH_MBA, 0, 1, True),
    (neighbours_multiplied, WITH_BITS, 0, 1, True),
    (neighbours_multiplied, WITH_MBA, 0, 1, True),
)


@pytest.mark.parametrize(
    ("build", "groups", "step", "blocks", "moved"),
    BUILT,
    ids=lambda at: getattr(at, "__name__", None) or ("+".join(at) if type(at) is tuple else None),
)
def test_what_no_corpus_function_does_is_done_alike(
    build: Callable[[], ModuleOp], groups: tuple[str, ...], step: int, blocks: int, moved: bool
) -> None:
    module = build()
    module.verify()
    _, left = both_ways(module, flat.write(body_of(module)).numbers, groups)[step]
    assert (len(body_of(left).blocks), str(left) != str(module)) == (blocks, moved)


def returned(module: ModuleOp) -> SSAValue:
    """The number a function returns, from the one block of it that returns."""
    ends = (func.ReturnOp, ReturnOp)
    (last,) = (op for op in body_of(module).walk() if isinstance(op, ends))
    return last.operands[0]


def left_by(build: Callable[[], ModuleOp], groups: tuple[str, ...], step: int = 0) -> ModuleOp:
    module = build()
    return both_ways(module, flat.write(body_of(module)).numbers, groups)[step][1]


def written_out(value: SSAValue) -> str:
    """A value as an expression over what the function takes: `x`, `y`, `z`, `w`, `u`, `v`."""
    if isinstance(value, BlockArgument):
        return "xyzwuv"[value.index]
    owner = value.owner
    if isinstance(owner, ConstOp):
        return str(owner.number)
    assert isinstance(owner, Compute)
    return f"{rules.name_of(value)}({', '.join(written_out(read) for read in owner.inputs)})"


# What the rules make of the functions above: the groups asked, the step, and what the
# function then returns.
FOUND = (
    # Each rule of `known_bits`, with the rules and the clean-ups of `simplify` about.
    (every_bit_known, WITH_BITS, 0, "255"),
    (a_mask_that_clears_nothing, WITH_BITS, 0, "INT_ZEXT(SUBPIECE(x, 0))"),
    (never_equal, WITH_BITS, 0, "0"),
    (a_sum_of_settled_low_bits, WITH_BITS, 0, "1"),
    (neighbours_multiplied, WITH_BITS, 0, "0"),
    # Each shape the answer of the rule of `mba` takes, written as the Python writes it.
    (hidden_sum, WITH_MBA, 0, "INT_ADD(x, y)"),
    (minus_and_one_less, WITH_MBA, 0, "INT_NEGATE(x)"),
    (a_multiplier_and_a_constant, MBA, 1, "INT_ADD(INT_ADD(x, INT_MULT(y, 2)), 5)"),
    (taken_away_first, MBA, 1, "INT_SUB(INT_2COMP(x), INT_MULT(y, 3))"),
    (a_term_taken_away_alone, MBA, 1, "INT_2COMP(x)"),
    (added_parts_go_first, MBA, 1, "INT_SUB(y, x)"),
    (three_variables, MBA, 1, "INT_ADD(z, INT_AND(x, y))"),
    # `x ^ x` is nothing and `x & x` is `x`, and then `0 | x` is `x` as well.
    (no_operation_at_all, MBA, 1, "x"),
    # What the rules keep is forgotten: the bits above the byte are known to be zero
    # once the mask that hid it is gone, `x | (x & q)` is `x` once the sum behind it is,
    # and the constant a block is handed is seen through its argument a round later.
    # The two answers of the rule for a value that cannot be what it is compared with.
    (always_unequal, BITS, 1, "1"),
    (equal_to_a_bit_it_has_not, BITS, 1, "0"),
    # What an expression of `mba` may be made of, and which of two parts that fit as
    # well is taken.
    (a_negated_variable_among_the_bits, MBA, 1, "y"),
    (all_ones_among_the_bits, MBA, 1, "4294967295"),
    (an_or_before_an_exclusive_or, MBA, 1, "INT_SUB(INT_MULT(INT_OR(x, y), 2), y)"),
    (kept_bits_forgotten, BITS, 1, "0"),
    (kept_shapes_forgotten, MBA, 1, "x"),
    (an_argument_found_to_be_a_constant, BITS, 0, "0"),
)


@pytest.mark.parametrize(
    ("build", "groups", "step", "wanted"),
    FOUND,
    ids=lambda at: getattr(at, "__name__", None) or ("+".join(at) if type(at) is tuple else None),
)
def test_the_other_groups_find_what_they_are_for(
    build: Callable[[], ModuleOp], groups: tuple[str, ...], step: int, wanted: str
) -> None:
    """By either way, since the twin is held to leave what the Python leaves."""
    assert written_out(returned(left_by(build, groups, step))) == wanted


@pytest.mark.parametrize(
    ("opcode", "number", "wanted"),
    [
        # What is no other number in a byte, signed or not, is cut.
        (ADD, 255, "INT_ADD(SUBPIECE(x, 0), 255)"),
        (ADD, -128, "INT_ADD(SUBPIECE(x, 0), 128)"),
        # Any other may be an address, and `(char)(p - a)` is asked for with all of it.
        (ADD, 256, "SUBPIECE(INT_ADD(x, 256), 0)"),
        (ADD, -129, "SUBPIECE(INT_ADD(x, 4294967167), 0)"),
        # No address is a mask.
        (AND, 0x1FF, "SUBPIECE(x, 0)"),
    ],
)
def test_an_addend_is_cut_only_where_it_stays_the_same_number(
    opcode: int, number: int, wanted: str
) -> None:
    def build(entry: Block) -> list[Operation]:
        zero, by = ConstOp.of(0, 4), ConstOp.of(number, 4)
        total = compute(opcode, (entry.args[0], by.result), 4)
        low = compute(PART, (total.result, zero.result), 1)
        wide = compute(WIDEN, (low.result,), 4)
        return [zero, by, total, low, wide, func.ReturnOp(wide.result)]

    assert written_out(returned(left_by(lambda: one_block(build), GROUPS))) == f"INT_ZEXT({wanted})"


def high_half(
    top: int = ADD,
    inner: int = ADD,
    overflow: int = CARRY,
    low: int = 4,
    high: int = 4,
    widened: bool = True,
    flag_first: bool = False,
) -> ModuleOp:
    """How a compiler leaves the high half of a wide sum: `(z + w) + zext(carry(x, y))`,
    of the low halves `x` and `y` and the high halves `z` and `w`.

    Each argument changes one thing about it: what is done to the high halves and the
    flag, what to the two high halves, what the flag says of the two low ones, how many
    bytes the low halves and the high ones have, whether the flag is widened, and
    whether it comes first.
    """
    m = Made(low, low, high, high)
    x, y, z, w = m.entry.args
    flag = m.op(overflow, x, y, size=1)
    if widened:
        flag = m.op(WIDEN, flag, size=high)
    halves = m.op(inner, z, w, size=high)
    inputs = (flag, halves) if flag_first else (halves, flag)
    return m.leaving(m.op(top, *inputs, size=high))


def halves_joined(
    wide: int = ADD,
    low: int = ADD,
    skipped: int | None = 4,
    high: int = 4,
    exchanged: bool = False,
    second_is_joined: bool = True,
    top_is_cut: bool = True,
) -> ModuleOp:
    """The two halves of one wide sum joined again: the top of `(z:x) + (w:y)` to `x + y`.

    The function also takes a count `u` and a wide number `v`, for what an argument
    puts where a constant or a join would be. Each argument changes one thing: what is
    done to the wide numbers and what to their low halves, how many bytes of the wide
    result are skipped for its top (None for the count, which nobody knows), how many
    bytes the high halves have, whether the low halves are computed the other way
    round, whether the second wide number is joined of halves, and whether the top is
    cut from the wide result at all.
    """
    m = Made(4, 4, high, high, 4, high + 4)
    x, y, z, w, count, other = m.entry.args
    first = m.op(JOIN, z, x, size=high + 4)
    second = m.op(JOIN, w, y, size=high + 4) if second_is_joined else other
    total = m.op(wide, first, second, size=high + 4)
    by = count if skipped is None else m.const(skipped, 4)
    top = m.op(PART, total, by) if top_is_cut else z
    sides = (y, x) if exchanged else (x, y)
    return m.leaving(m.op(JOIN, top, m.op(low, *sides), size=8))


DIFFERENCE = partial(high_half, top=SUB, inner=SUB, overflow=LESS)
# Each way a compiler leaves a wide sum or difference in halves, with what the rules of
# `double_prec` make of it; and each thing about one that makes it no such thing, which
# they leave as it is.
HALVED: dict[str, tuple[Callable[[], ModuleOp], str | None]] = {
    "the high half of a sum": (high_half, "SUBPIECE(INT_ADD(PIECE(z, x), PIECE(w, y)), 4)"),
    "the carry first": (
        partial(high_half, flag_first=True),
        "SUBPIECE(INT_ADD(PIECE(z, x), PIECE(w, y)), 4)",
    ),
    "a carry that is not widened": (
        partial(high_half, low=1, high=1, widened=False),
        "SUBPIECE(INT_ADD(PIECE(z, x), PIECE(w, y)), 1)",
    ),
    # Sixteen bytes are the widest that is put together.
    "halves of eight bytes": (
        partial(high_half, low=8, high=8),
        "SUBPIECE(INT_ADD(PIECE(z, x), PIECE(w, y)), 8)",
    ),
    "halves of sixteen bytes": (partial(high_half, low=16, high=16), None),
    "a signed carry": (partial(high_half, overflow=SCARRY), None),
    "a borrow added": (partial(high_half, overflow=LESS), None),
    "high halves that are not added": (partial(high_half, inner=SUB), None),
    "low halves narrower than the high": (partial(high_half, low=2), None),
    "the high half of a difference": (
        DIFFERENCE,
        "SUBPIECE(INT_SUB(PIECE(z, x), PIECE(w, y)), 4)",
    ),
    "a borrow that is not widened": (
        partial(DIFFERENCE, low=1, high=1, widened=False),
        "SUBPIECE(INT_SUB(PIECE(z, x), PIECE(w, y)), 1)",
    ),
    "a difference of halves of eight bytes": (
        partial(DIFFERENCE, low=8, high=8),
        "SUBPIECE(INT_SUB(PIECE(z, x), PIECE(w, y)), 8)",
    ),
    "a difference of halves of sixteen bytes": (partial(DIFFERENCE, low=16, high=16), None),
    "the borrow taken from": (partial(DIFFERENCE, flag_first=True), None),
    "a carry taken away": (partial(DIFFERENCE, overflow=CARRY), None),
    "high halves that are not taken apart": (partial(DIFFERENCE, inner=ADD), None),
    "a difference of low halves narrower than the high": (partial(DIFFERENCE, low=2), None),
    "the halves of a sum": (halves_joined, "INT_ADD(PIECE(z, x), PIECE(w, y))"),
    "the halves of a difference": (
        partial(halves_joined, wide=SUB, low=SUB),
        "INT_SUB(PIECE(z, x), PIECE(w, y))",
    ),
    "a top cut from nothing": (partial(halves_joined, top_is_cut=False), None),
    "a top that skips less than the low half": (partial(halves_joined, skipped=2), None),
    "a top that skips nobody knows how much": (partial(halves_joined, skipped=None), None),
    "a join of a part of a wider sum": (partial(halves_joined, high=12), None),
    "low halves taken apart and wide numbers added": (partial(halves_joined, low=SUB), None),
    "low halves added and wide numbers taken apart": (partial(halves_joined, wide=SUB), None),
    "low halves the other way round": (partial(halves_joined, exchanged=True), None),
    "a second number that is no join": (partial(halves_joined, second_is_joined=False), None),
}


def held_of(module: ModuleOp) -> Any:
    """A function as the twin holds one: written whole, as the pass before leaves it."""
    return twin().Held(flat.write(body_of(module), SPACES).numbers)


def held_ways(build: Callable[[], ModuleOp], groups: tuple[str, ...]) -> bool:
    """Ask the twin of a function it holds what the Python is asked of one laid out.

    Whether a rule of `groups` fits, which is given back, and then `simplify` with
    them: the same answers, and one function once what the twin holds is laid out.
    """
    told = simplify_module._told(groups)
    assert told is not None, groups
    module, theirs = build(), build()
    held = held_of(module)
    fits = rules.any_fits(body_of(theirs), groups)
    assert held.fits(told) is fits, groups
    rested = simplify_module._rounds(body_of(theirs), groups)
    answered, left = held.simplified(told, False)
    assert answered == int(rested), groups
    rebuild.build(body_of(module), left.numbers(), SPACES)
    module.verify()
    assert shape_of(module) == shape_of(theirs), groups
    return fits


def test_what_the_twin_cannot_read_of_what_it_holds_is_left_to_the_python() -> None:
    held = twin().Held([flat.VERSION + 1])
    told = simplify_module._told(GROUPS)
    why = "not a written function: another version of the layout"
    assert held.fits(told) == held.simplified(told, False) == why
    # A reason in words is no answer, and the pass that asked lays the function out.
    assert simplify_module.held_fits(held, GROUPS) is None
    assert simplify_module.simplify_held(held, GROUPS) is None


@pytest.mark.parametrize("shown", HALVED)
def test_double_precision_is_put_back_as_the_python_puts_it(shown: str) -> None:
    build, wanted = HALVED[shown]
    module = build()
    module.verify()
    written = flat.write(body_of(module)).numbers
    said, left = both_ways(module, written, HALVES, only=(1,))[1]
    assert (written_out(returned(left)) if said else None) == wanted
    assert said or str(left) == str(module)
    # With the rules and the clean-ups of `simplify` about, as the pass asks for them.
    both_ways(module, written, WITH_HALVES)
    # And by the other door: of a function the twin holds, whether a rule fits, and
    # `simplify` of it.
    assert held_ways(build, HALVES) is (wanted is not None)
    held_ways(build, WITH_HALVES)
    # The rules of a group are not asked unless the group is.
    assert not both_ways(module, written, BITS, only=(1,))[1][0]
    assert not held_ways(build, BITS)


Make = Callable[[Made, SSAValue, SSAValue], SSAValue]

# One-byte values of which more or less is known, each made from one nothing is known of.
KNOWN: dict[str, Callable[[Made, SSAValue], SSAValue]] = {
    "nothing": lambda m, value: value,
    "every bit": lambda m, value: m.const(0x5A, 1),
    # The low four bits clear and the top one set.
    "the ends": lambda m, value: m.op(OR, m.op(AND, value, 0xF0, size=1), 0x80, size=1),
    # The lowest bit and the third set and the top one clear; the second is not known.
    "a gap": lambda m, value: m.op(AND, m.op(OR, value, 0x05, size=1), 0x7F, size=1),
}


def of_two(opcode: int, first: str, second: str, size: int, m: Made, x: SSAValue, y: SSAValue):
    return m.op(opcode, KNOWN[first](m, x), KNOWN[second](m, y), size=size)


def of_one(opcode: int, known: str, size: int, m: Made, x: SSAValue, y: SSAValue) -> SSAValue:
    return m.op(opcode, KNOWN[known](m, x), size=size)


def shifted(opcode: int, known: str, by: int | None, m: Made, x: SSAValue, y: SSAValue):
    """A value shifted by a constant, or by a number nothing is known of."""
    return m.op(opcode, KNOWN[known](m, x), y if by is None else by, size=1)


def cut(high: str, low: str, skipped: int | None, m: Made, x: SSAValue, y: SSAValue) -> SSAValue:
    """One byte of two that were joined, the bytes skipped being a constant or not."""
    joined = m.op(JOIN, KNOWN[high](m, x), KNOWN[low](m, y), size=2)
    return m.op(PART, joined, y if skipped is None else skipped, size=1)


def stepped(first: bool, opcode: int, step: int | None, m: Made, x: SSAValue, y: SSAValue):
    """`x` times a value a step away from it, on either side of the product."""
    other = m.op(opcode, x, y if step is None else step, size=1)
    return m.op(MULT, other, x, size=1) if first else m.op(MULT, x, other, size=1)


def step_first(m: Made, x: SSAValue, y: SSAValue) -> SSAValue:
    """`x * (1 + x)`, the step standing before what it is added to."""
    return m.op(MULT, x, m.op(ADD, m.const(1, 1), x, size=1), size=1)


def far(truth: bool, count: int, m: Made, x: SSAValue, y: SSAValue) -> SSAValue:
    """A value something is known of, behind so many computations that change nothing."""
    value = m.op(EQUAL, x, y, size=1) if truth else m.op(AND, x, 0x0F, size=1)
    for _ in range(count):
        value = m.op(OR, value, 0, size=1)
    return value


def probes() -> dict[str, list[tuple[str, Make]]]:
    """Values to ask about bit by bit, by what they show: each computation the bits of
    a value are followed through, over inputs of which more or less is known."""
    found: dict[str, list[tuple[str, Make]]] = {}
    two = (("and", AND), ("or", OR), ("xor", XOR), ("sum", ADD), ("difference", SUB))
    for name, opcode, size in (
        *((*pair, 1) for pair in two),
        ("product", MULT, 1),
        ("join", JOIN, 2),
    ):
        found[name] = [
            (f"{first}, {second}", partial(of_two, opcode, first, second, size))
            for first in KNOWN
            for second in KNOWN
        ]
    one = (("copy", COPY, 1), ("negation", NOT, 1), ("widened", WIDEN, 2), ("sign", SEXT, 2))
    for name, opcode, size in one:
        found[name] = [(known, partial(of_one, opcode, known, size)) for known in KNOWN]
    for name, opcode in (("left", LEFT), ("right", RIGHT)):
        found[name] = [
            (f"{known} by {by}", partial(shifted, opcode, known, by))
            for known in KNOWN
            # A shift by eight or more leaves nothing of a byte.
            for by in (0, 3, 8, None)
        ]
    found["part"] = [
        (f"{high}, {low} from {skipped}", partial(cut, high, low, skipped))
        for high, low in (("the ends", "a gap"), ("nothing", "every bit"))
        for skipped in (0, 1, None)
    ]
    found["step"] = [
        ("a square", lambda m, x, y: m.op(MULT, x, x, size=1)),
        ("the step first", step_first),
        *(
            (f"{first} {opcode} {step}", partial(stepped, first, opcode, step))
            for first in (False, True)
            for opcode in (ADD, SUB)
            for step in (1, 2, 3, None)
        ),
    ]
    # Eight computations back is as far as the bits are followed. The bit asked about is
    # the first, so six more leave the value in sight and seven do not.
    found["far"] = [
        (f"{truth} behind {count}", partial(far, truth, count))
        for truth in (False, True)
        for count in (6, 7)
    ]
    return found


PROBED = probes()


def probed(make: Make) -> ModuleOp:
    """A function that stores each bit of a value on its own.

    A bit the rules know is then stored as a constant, so what is known of the value
    shows bit by bit in what the function is left as.
    """
    m = Made(4, 1, 1)
    where, x, y = m.entry.args
    value = make(m, x, y)
    for bit in range(8 * size_of(value)):
        m.ops.append(StoreOp.of(where, m.op(AND, value, 1 << bit, size=size_of(value))))
    return m.returning(where)


@pytest.mark.parametrize("shown", PROBED)
def test_what_is_known_of_a_value_is_known_bit_by_bit(shown: str) -> None:
    known = 0
    total = 0
    for name, make in PROBED[shown]:
        module = probed(make)
        module.verify()
        try:
            _, left = both_ways(module, flat.write(body_of(module)).numbers, BITS, only=(1,))[1]
        except AssertionError as error:
            raise AssertionError(f"{shown}: {name}") from error
        stores = [op for op in body_of(left).walk() if isinstance(op, StoreOp)]
        known += sum(isinstance(op.value.owner, ConstOp) for op in stores)
        total += len(stores)
    # Some bits are known and some are not, and what is left of the function shows which.
    assert 0 < known < total, (shown, known, total)


def test_the_twin_is_told_how_many_variables_an_expression_may_have(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    number = simplify_module._TWINNED[mba.GROUP].number
    assert simplify_module._told(MBA) == [(number, 3)]
    # Three by default: an expression of four is left as it is, by either way.
    module = four_variables()
    written = flat.write(body_of(module)).numbers
    assert str(both_ways(module, written, MBA)[1][1]) == str(module)
    # With four allowed it is rewritten, and with one the hidden sum of two is not.
    monkeypatch.setattr(mba, "variables", 4)
    assert simplify_module._told(MBA) == [(number, 4)]
    assert str(both_ways(module, written, MBA)[1][1]) != str(module)
    monkeypatch.setattr(mba, "variables", 1)
    module = hidden_sum()
    assert str(both_ways(module, flat.write(body_of(module)).numbers, MBA)[1][1]) == str(module)
    # More than four is four to the rule, and any number below zero does what -1 does.
    for set_to, told in ((5, 4), (10**30, 4), (0, 0), (-1, -1), (-(10**30), -1)):
        monkeypatch.setattr(mba, "variables", set_to)
        assert simplify_module._told(MBA) == [(number, told)]
        both_ways(module, flat.write(body_of(module)).numbers, MBA)


def test_an_expression_nested_too_deep_is_left_to_the_python() -> None:
    """The twin follows an expression less far than the Python can, and says so."""
    compiled = twin()
    entry = Block(arg_types=[I4])
    made: list[Operation] = []
    total: SSAValue = entry.args[0]
    # A sum of values that are all different, each added to the sum before it.
    for by in range(1, 520):
        shift = ConstOp.of(by, 4)
        part = compute(RIGHT, (entry.args[0], shift.result), 4)
        added = compute(ADD, (total, part.result), 4)
        made += [shift, part, added]
        total = added.result
    entry.add_ops([*made, func.ReturnOp(total)])
    module = function(entry)
    module.verify()
    before = str(module)
    written = flat.write(body_of(module))
    told = simplify_module._told(MBA)
    answer = compiled.simplify(written.numbers, 1, told)
    assert answer == "left to the Python: an expression nested deeper than it is followed"
    # The Python follows it to its end, and finds nothing to do.
    described, left, faults = compiled.simplify_counts()
    assert simplify_module.simplify(body_of(module), MBA) is True
    assert compiled.simplify_counts() == (described, left + 1, faults)
    assert str(module) == before


def test_wide_constants_are_what_the_python_makes_them() -> None:
    """Each wide function comes to the constant worked out here, by either way."""
    wanted = {
        wide_constants_folded: ((A256 + B256) >> 192 & 0xFFFFFFFF, 4),
        a_wide_constant_negated: (-K256 % (1 << 256), 32),
        the_widest_constants_added: ((ONES512 + B512) % (1 << 512), 64),
        a_wide_constant_moved_across_an_equality: ((5 - 7) % (1 << 256), 32),
    }
    for build, (number, size) in wanted.items():
        module = build()
        _, left = both_ways(module, flat.write(body_of(module)).numbers)[1]
        made = [op for op in body_of(left).blocks[0].ops if isinstance(op, ConstOp)]
        assert (number, size) in [(op.number, size_of(op.result)) for op in made], build


def test_a_function_of_wide_constants_is_run_by_the_twin() -> None:
    compiled = twin()
    described = compiled.simplify_counts()[0]
    module, theirs = the_widest_constants_added(), the_widest_constants_added()
    simplify_module.simplify(body_of(module))
    assert compiled.simplify_counts()[0] == described + 1
    simplify_module._rounds(body_of(theirs), GROUPS)
    assert shape_of(module) == shape_of(theirs)


def test_the_twin_takes_each_operation_for_what_the_python_does() -> None:
    compiled = twin()
    assert dict(compiled.OPCODES) == OPCODE_NUMBERS
    twinned = simplify_module._TWINNED
    groups = {simplify_module.GROUP, known_bits.GROUP, mba.GROUP, double_prec.GROUP}
    assert set(twinned) == groups
    assert sorted(group.number for group in twinned.values()) == [0, 1, 2, 3]
    for name, group in twinned.items():
        # The rules the twin repeats are the ones the group has, and it asks them in order.
        assert rules.registered(name) == group.rules and group.rules, name
        for number in COMPUTE:
            asked, commutative, truth = compiled.simplify_knows(number, group.number)
            assert asked == [rules._name(rule) for rule in group.rules.get(number, ())], (
                name,
                number,
            )
            assert commutative == (number in rules.COMMUTATIVE), number
            assert truth == (number in rules.TRUTH), number
    # What is no computation has no rules.
    others = (
        *set(range(80)) - set(COMPUTE),
        flat.CONST,
        flat._NAMED[cf.ConditionalBranchOp],
        flat.OTHER,
    )
    for number, group in product(others, twinned.values()):
        assert number not in group.rules
        with pytest.raises(ValueError, match="no such computation"):
            compiled.simplify_knows(number, group.number)
    with pytest.raises(ValueError, match="no such group"):
        compiled.simplify_knows(ADD, 4)
    with pytest.raises(ValueError, match="no such group"):
        compiled.simplify(flat.write(small()[1]).numbers, 0, [(4, 0)])
    held = held_of(high_half())
    with pytest.raises(ValueError, match="no such group"):
        held.fits([(4, 0)])
    with pytest.raises(ValueError, match="no such group"):
        held.simplified([(4, 0)], False)


@pytest.mark.parametrize(
    "groups", [GROUPS, WITH_BITS, WITH_MBA, MBA, WITH_HALVES, HALVES, ()], ids="+".join
)
def test_simplify_is_run_by_the_twin_for_the_groups_it_repeats(groups: tuple[str, ...]) -> None:
    compiled = twin()
    described = compiled.simplify_counts()[0]
    module, region = small()
    assert simplify_module.simplify(region, groups) is True
    assert compiled.simplify_counts()[0] == described + 1
    theirs, other = small()
    assert simplify_module._rounds(other, groups) is True
    assert shape_of(module) == shape_of(theirs)


@pytest.mark.parametrize(
    "group", [simplify_module.GROUP, known_bits.GROUP, mba.GROUP, double_prec.GROUP]
)
def test_simplify_is_run_by_the_python_once_a_rule_was_added(
    group: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    compiled = twin()
    # The groups a pass asks for that this one is among.
    asked_for = WITH_HALVES if group == double_prec.GROUP else WITH_MBA
    theirs, other = small()
    assert simplify_module._rounds(other, asked_for) is True
    described = compiled.simplify_counts()[0]
    # A rule the twin knows nothing of, in any one of its groups: the Python runs, and
    # asks it.
    asked: list[str] = []

    def extra(op: Any, b: Any) -> None:
        asked.append(op.name)

    with monkeypatch.context() as patched:
        # The group's own lists are copied, so that the rule is gone again afterwards.
        own = {number: list(found) for number, found in rules._GROUPS[group].items()}
        patched.setitem(rules._GROUPS, group, own)
        rules.rule(group, "INT_ADD")(extra)
        module, region = small()
        assert simplify_module.simplify(region, asked_for) is True
        assert shape_of(module) == shape_of(theirs)
        # Nor is a function the twin holds asked about or simplified by it.
        held = held_of(high_half())
        assert simplify_module.held_fits(held, asked_for) is None
        assert simplify_module.simplify_held(held, asked_for) is None
    assert asked and compiled.simplify_counts()[0] == described
    # Afterwards the group is as it was, and the twin runs again.
    assert rules.registered(group) == simplify_module._TWINNED[group].rules
    module, region = small()
    assert simplify_module.simplify(region, asked_for) is True
    assert compiled.simplify_counts()[0] == described + 1
    region = body_of(high_half())
    assert simplify_module.held_fits(held, asked_for) is rules.any_fits(region, asked_for)
    simplified = simplify_module.simplify_held(held, asked_for)
    assert simplified is not None
    assert simplified[0] == int(simplify_module._rounds(region, asked_for))


def test_simplify_is_run_by_the_python_for_a_group_the_twin_does_not_repeat() -> None:
    compiled = twin()
    described = compiled.simplify_counts()[0]
    theirs, other = small()
    assert simplify_module._rounds(other, GROUPS) is True
    module, region = small()
    assert simplify_module.simplify(region, (simplify_module.GROUP, "nothing")) is True
    assert shape_of(module) == shape_of(theirs)
    assert compiled.simplify_counts()[0] == described
