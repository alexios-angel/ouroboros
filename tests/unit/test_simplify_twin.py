"""The compiled `simplify` against the Python: one function after every step, to the reader.

These tests need `tools/build_native.py` to have been run; without a build they are
skipped, and the Python is what every other test uses.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from tests.support import shape_of, small, through_the_pipeline, unchanged
from xdsl.dialects import cf, func
from xdsl.dialects.builtin import ModuleOp, i1
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.core import native
from ouroboros.dialects.pcode import (
    COMPUTE,
    BoolOp,
    Compute,
    ConstOp,
    LoadOp,
    StoreOp,
    compute,
    int_type,
    size_of,
)
from ouroboros.emulation.vm import evaluate
from ouroboros.passes import flat, rules
from ouroboros.passes import simplify as simplify_module
from ouroboros.passes.context import body_of
from ouroboros.passes.simplify_regions import clean_regions
from ouroboros.sleigh.types import OPCODE_NUMBERS

pytestmark = pytest.mark.skipif(
    native.twin("simplify") is None, reason="the compiled simplify is not built"
)

GROUPS = (simplify_module.GROUP,)
ADD, SUB, COPY, PART, WIDEN, EQUAL = (
    OPCODE_NUMBERS[name]
    for name in ("INT_ADD", "INT_SUB", "COPY", "SUBPIECE", "INT_ZEXT", "INT_EQUAL")
)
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
# gives as its second number.
STEPS: dict[int, Callable[[Region], int]] = {
    0: lambda region: int(simplify_module._rounds(region, GROUPS)),
    1: lambda region: int(rules.run_rules(region, GROUPS)),
    2: lambda region: int(simplify_module.narrow_arguments(region)),
    3: lambda region: int(simplify_module.merge_repeats(region)),
    4: lambda region: int(simplify_module.drop_unused_loads(region)),
    5: cleaned,
}


def twin() -> Any:
    module = native.twin("simplify")
    assert module is not None
    return module


def copy_of(module: ModuleOp, numbers: list[int]) -> ModuleOp:
    """A copy of a function with every list of readers in the function's own order.

    Cloning alone lists a value's readers in the order the clone was built, and the
    order of work goes by the lists. `numbers` is the function, written.
    """
    copy = module.clone()
    region = body_of(copy)
    flat.put(region, flat.write(region), unchanged(numbers))
    return copy


def both_ways(module: ModuleOp, numbers: list[int]) -> dict[int, tuple[int, ModuleOp]]:
    """Run each step by the Python and by the twin, each on a copy of a function.

    The two must leave one function, with every list of readers in one order. Gives what
    the Python said and what it left, by the step's number. `numbers` is the function,
    written.
    """
    compiled = twin()
    left = {}
    for step, python in STEPS.items():
        ours, theirs = copy_of(module, numbers), copy_of(module, numbers)
        wanted = python(body_of(theirs))
        written = flat.write(body_of(ours))
        answer = compiled.simplify(written.numbers, step, evaluate, flat.extras_of(written))
        assert not isinstance(answer, str), (step, answer)
        flat.put(body_of(ours), written, answer)
        ours.verify()
        assert answer[1] == wanted, step
        assert shape_of(ours) == shape_of(theirs), step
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
    """At every `simplify` of every function of the corpus, whichever pass asked."""
    compiled = twin()
    changed: Counter[int] = Counter()
    calls = 0

    def both(module: ModuleOp, region: Region, run: Callable[[], bool]) -> bool:
        nonlocal calls
        calls += 1
        for step, (said, _) in both_ways(module, flat.write(region).numbers).items():
            changed[step] += said & 1
        return run()

    faults = compiled.simplify_counts()[2]
    through_the_pipeline(tmp_path, monkeypatch, both, whole_corpus=True)
    assert compiled.simplify_counts()[2] == faults, "the twin failed and left it to the Python"
    # Each step on its own changes some function; the whole run says only whether it rested.
    assert calls > 1000 and all(changed[step] for step in STEPS if step), (calls, changed)


def function(*blocks: Block) -> ModuleOp:
    """A function of one number that gives one number, made of these blocks."""
    return ModuleOp([func.FuncOp("f", ((I4,), (I4,)), Region(list(blocks)))])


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


# What no function of the corpus makes `simplify` do, each by a function built for it:
# the step that shows it, how many blocks the Python leaves and whether it changed any.
BUILT = (
    (alike, 5, 3, True),
    (other_numbers, 5, 4, False),
    (other_widths, 5, 4, False),
    (other_places, 5, 4, False),
    (read_outside, 5, 5, False),
    (arguments_read_elsewhere, 5, 5, True),
    (one_after_another, 5, 4, True),
    (read_whole, 2, 2, False),
    (first_block, 2, 1, False),
    (twice_over, 1, 3, True),
    (asked_again, 1, 4, True),
    (both_ways_out, 5, 3, True),
    (wide_constants_folded, 1, 1, True),
    (a_wide_constant_negated, 1, 1, True),
    (the_widest_constants_added, 1, 1, True),
    (a_wide_constant_moved_across_an_equality, 1, 1, True),
)


@pytest.mark.parametrize(
    ("build", "step", "blocks", "moved"), BUILT, ids=lambda at: getattr(at, "__name__", None)
)
def test_what_no_corpus_function_does_is_done_alike(
    build: Callable[[], ModuleOp], step: int, blocks: int, moved: bool
) -> None:
    module = build()
    module.verify()
    _, left = both_ways(module, flat.write(body_of(module)).numbers)[step]
    assert (len(body_of(left).blocks), str(left) != str(module)) == (blocks, moved)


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
    assert all(OPCODE_NUMBERS[name] == number for name, number in compiled.OPCODE_NAMES)
    for number in COMPUTE:
        asked, commutative, truth = compiled.simplify_knows(number)
        names = [rule.__name__ for rule in simplify_module._OWN.get(number, ())]  # ty: ignore[unresolved-attribute]
        assert asked == names, number
        assert commutative == (number in rules.COMMUTATIVE), number
        assert truth == (number in rules.TRUTH), number
    # What is no computation has no rules.
    for kind in (flat.CONST, flat.BOOL, flat.LOAD, flat.BRANCH, flat.SPLIT, flat.OTHER):
        assert compiled.simplify_knows(kind) == ([], False, False), kind


def test_simplify_is_run_by_the_twin_unless_a_rule_was_added(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compiled = twin()
    described = compiled.simplify_counts()[0]
    module, region = small()
    assert simplify_module.simplify(region) is True
    assert compiled.simplify_counts()[0] == described + 1
    theirs, other = small()
    assert simplify_module._rounds(other, GROUPS) is True
    assert shape_of(module) == shape_of(theirs)

    # A rule the twin knows nothing of: the Python runs, and asks it.
    asked: list[str] = []

    def extra(op: Any, b: Any) -> None:
        asked.append(op.name)

    with monkeypatch.context() as patched:
        patched.setitem(rules._GROUPS, simplify_module.GROUP, dict(rules._GROUPS["simplify"]))
        rules.rule(simplify_module.GROUP, "INT_ADD")(extra)
        module, region = small()
        assert simplify_module.simplify(region) is True
        assert shape_of(module) == shape_of(theirs)
    assert asked and compiled.simplify_counts()[0] == described + 1
    # And with other groups than its own.
    module, region = small()
    assert simplify_module.simplify(region, (simplify_module.GROUP, "nothing")) is True
    assert compiled.simplify_counts()[0] == described + 1
