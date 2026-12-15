"""A function written out as numbers and put back: nothing moves but what the answer moves."""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from tests.support import CORPUS, analysed
from xdsl.dialects import cf, func
from xdsl.dialects.builtin import FileLineColLoc, IntAttr, ModuleOp, StringAttr, i1
from xdsl.ir import Block, Operation, Region

from ouroboros.core.registry import registry
from ouroboros.dialects.pcode import BoolOp, ConstOp, compute, int_type
from ouroboros.passes import flat, simplify_regions
from ouroboros.passes import simplify as simplify_module
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pipeline import DEFAULT_PASSES, PassPipeline
from ouroboros.sleigh.types import OPCODE_NUMBERS

ADD = OPCODE_NUMBERS["INT_ADD"]
# A number 128 bits wide whose low half has its top bit set, and its halves as written.
WIDE = (3 << 64) | (1 << 63) | 5
WIDE_HALVES = (-(1 << 63) + 5, 3)


def unchanged(numbers: Sequence[int], rested: bool = False) -> list[int]:
    """The answer that describes a written function exactly as it was written.

    It is made from the numbers alone, as the twin makes its answers, so it also shows
    that the numbers hold all an answer needs.
    """
    read = iter(numbers)
    take = read.__next__
    assert take() == flat.VERSION
    for _ in range(take()):
        take()
    for _ in range(take()):
        take(), take()
    blocks: list[tuple[list[int], list[int]]] = []
    wiring: list[tuple[list[int], list[int]]] = []
    values = ops = 0
    for _ in range(take()):
        count = take()
        for _ in range(count):
            take()
        arguments = list(range(values, values + count))
        values += count
        own = []
        for _ in range(take()):
            kind = take()
            operands = [take() for _ in range(take())]
            results = take()
            for _ in range(results):
                take()
            values += results
            successors = [take() for _ in range(take())]
            if kind == flat.CONST:
                take(), take()
            own.append(ops)
            ops += 1
            wiring.append((operands, successors))
        blocks.append((arguments, own))
    answer = [1, int(rested), 0, 0, 0, len(blocks)]
    for number, (arguments, own) in enumerate(blocks):
        answer += [number, len(arguments), *arguments, len(own), *own]
    for operands, successors in wiring:
        answer += [len(operands), *operands, len(successors), *successors]
    # Who reads each value and who leads to each block are in the same order in both.
    return answer + list(read)


def chain(first: Any) -> list[tuple[int, ...]]:
    """A list of readers as it is linked, both ways."""
    found = []
    use = first
    while use is not None:
        found.append(
            (id(use), id(use._operation), use._index, id(use._prev_use), id(use._next_use))
        )
        use = use._next_use
    return found


def every_link(region: Region) -> list[Any]:
    """Every link `put` writes, by the objects linked: what an unchanged answer leaves alone."""
    found: list[Any] = [id(region._first_block), id(region._last_block)]
    for block in region.blocks:
        found.append(
            (
                *map(id, (block, block.parent, block._prev_block, block._next_block)),
                *map(id, (block._first_op, block._last_op)),
                chain(block.first_use),
                [
                    (id(a), a.index, id(a.block), id(a._type), chain(a.first_use))
                    for a in block._args
                ],
            )
        )
        for op in block.ops:
            found.append(
                (
                    *map(id, (op, op.parent, op._prev_op, op._next_op)),
                    [id(value) for value in op._operands],
                    [id(use) for use in op._operand_uses],
                    [id(successor) for successor in op._successors],
                    [id(use) for use in op._successor_uses],
                    [(id(r), id(r._type), chain(r.first_use)) for r in op.results],
                    str(op.properties),
                    str(op.attributes),
                )
            )
    return found


def well_linked(region: Region) -> None:
    """Every link of a region agrees with the link that is its other end."""
    read_by: dict[int, Any] = {}

    def walk(read: Any) -> None:
        before, use = None, read.first_use
        while use is not None:
            assert use._prev_use is before and id(use) not in read_by
            read_by[id(use)] = read
            before, use = use, use._next_use

    blocks = list(region.blocks)
    assert region._first_block is blocks[0] and region._last_block is blocks[-1]
    for at, block in enumerate(blocks):
        assert block.parent is region
        assert block._prev_block is (blocks[at - 1] if at else None)
        walk(block)
        for index, argument in enumerate(block._args):
            assert argument.block is block and argument.index == index
            walk(argument)
        ops = list(block.ops)
        assert block._first_op is (ops[0] if ops else None)
        assert block._last_op is (ops[-1] if ops else None)
        for index, op in enumerate(ops):
            assert op.parent is block and op._prev_op is (ops[index - 1] if index else None)
            for result in op.results:
                walk(result)
    slots = 0
    for block in blocks:
        for op in block.ops:
            for read, uses in (
                (op._operands, op._operand_uses),
                (op._successors, op._successor_uses),
            ):
                for index, (what, use) in enumerate(zip(read, uses, strict=True)):
                    assert use._operation is op and use._index == index
                    assert read_by[id(use)] is what
                    slots += 1
    # No list holds a reader that is not an operand or a successor of an operation here.
    assert slots == len(read_by)


def shape_of(module: ModuleOp) -> tuple[str, list[list[tuple[int, int]]]]:
    """A function as printed, and who reads each value and leads to each block, in order.

    Operations are counted, not named, so two functions built apart have one shape exactly
    when a pass that goes by either could not tell them apart.
    """
    region = body_of(module)
    well_linked(region)
    place = {op: at for at, op in enumerate(op for block in region.blocks for op in block.ops)}
    links = []
    for block in region.blocks:
        links.append([(place[use.operation], use.index) for use in block.uses])
        for value in (*block.args, *(result for op in block.ops for result in op.results)):
            links.append([(place[use.operation], use.index) for use in value.uses])
    return str(module), links


def small() -> tuple[ModuleOp, Region]:
    """Three blocks: the first adds five to its argument, doubles the sum for nobody and
    hands the sum to the third, which hands it to the second, which returns it."""
    entry = Block(arg_types=[int_type(4)])
    five = ConstOp.of(5, 4)
    total = compute(ADD, (entry.args[0], five.result), 4)
    double = compute(ADD, (total.result, total.result), 4)
    after = Block(arg_types=[int_type(4)])
    after.add_op(func.ReturnOp(after.args[0]))
    middle = Block(arg_types=[int_type(4)])
    middle.add_op(cf.BranchOp(after, middle.args[0]))
    entry.add_ops([five, total, double, cf.BranchOp(middle, total.result)])
    region = Region([entry, after, middle])
    return ModuleOp([func.FuncOp("f", ((int_type(4),), (int_type(4),)), region)]), region


def a_block(*ops: Operation) -> Region:
    return Region([Block(ops)])


@pytest.fixture
def no_class_met(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kinds are given in the order classes are met, so a test of them starts with none."""
    monkeypatch.setattr(flat, "_KIND", {})
    monkeypatch.setattr(flat, "_OTHERS", [])


@pytest.mark.usefixtures("no_class_met")
def test_a_function_is_written_as_the_layout_says() -> None:
    _, region = small()
    written = flat.write(region)
    assert written.numbers == [
        *(1,),  # the version
        *(1, 32),  # one type, 32 bits wide
        *(1, 1, 0),  # one other class: `func.return` ends a block and is not dead unread
        *(3,),  # three blocks
        *(1, 0, 4),  # the first has one argument, of type 0, and four operations
        *(flat.CONST, 0, 1, 0, 0, 5, 0),  # a constant: one result of type 0, and 5
        *(ADD, 2, 0, 1, 1, 0, 0),  # the sum of values 0 and 1: one result of type 0
        *(ADD, 2, 2, 2, 1, 0, 0),  # the sum of value 2 and itself
        *(flat.BRANCH, 1, 2, 0, 1, 2),  # a branch that hands value 2 to block 2
        *(1, 0, 1),  # the second has one argument, of type 0, and one operation
        *(flat.OTHER, 1, 4, 0, 0),  # the return, which reads value 4
        *(1, 0, 1),  # the third has one argument too
        *(flat.BRANCH, 1, 5, 0, 1, 1),  # and hands it to block 1
        *(1, 1, 0),  # the first block's argument is read by operation 1, as operand 0
        *(1, 1, 1),  # the constant by operation 1, as operand 1
        *(3, 3, 0, 2, 1, 2, 0),  # the sum by the branch, then as the doubling's second and first
        *(0,),  # the doubled sum by nobody
        *(1, 4, 0),  # the second block's argument by the return
        *(1, 5, 0),  # the third's by its branch
        *(0,),  # nothing leads to the first block
        *(1, 5, 0),  # the third block's branch leads to the second, as its successor 0
        *(1, 3, 0),  # and the first block's to the third
    ]
    assert [len(written.blocks), len(written.ops), len(written.values)] == [3, 6, 6]
    assert written.types == [int_type(4)]
    # A number is written as two signed halves, the low one first.
    wide = flat.write(a_block(ConstOp.of(WIDE, 16), func.ReturnOp())).numbers
    # After it come the return (four numbers), nobody reading it, and nothing leading here.
    assert wide[:3] == [1, 1, 128] and wide[-8:-6] == [*WIDE_HALVES]


def test_an_unchanged_answer_moves_no_link_of_a_small_function() -> None:
    module, region = small()
    well_linked(region)
    before = every_link(region)
    written = flat.write(region)
    assert flat.put(region, written, unchanged(written.numbers)) is False
    assert every_link(region) == before
    assert flat.put(region, written, unchanged(written.numbers, rested=True)) is True
    assert every_link(region) == before
    module.verify()


def test_a_changed_answer_leaves_what_the_same_change_made_through_xdsl_leaves() -> None:
    """New operations, types and an argument; other operands and another way to go;
    operations and a block gone."""
    module, region = small()
    entry, after, middle = region.blocks
    five, _, double, _ = entry.ops
    doubled = double._operand_uses
    left = middle.first_op
    assert left is not None
    written = flat.write(region)
    answer = [
        *(1, 0),
        *(2, 8, 128),  # new types 1 and 2: eight bits and 128
        # Operations 6 to 9: a 7, a narrow 9, a wide number, and a sum.
        *(4, flat.CONST, 0, 7, 0, flat.CONST, 1, 9, 0),
        *(flat.CONST, 2, *WIDE_HALVES, ADD, 0),
        *(5, 0, 6, 0, 7, 0, 8, 0, 9),  # values 6 to 9 are theirs,
        *(1, 0),  # and value 10 is a new argument of type 0
        *(2,),
        *(0, 1, 0, 6, 6, 7, 8, 1, 9, 3),  # the first block: the constants, two sums, the branch
        *(1, 2, 10, 4, 1, 4),  # the second has the new argument before its own
        *(0, 0),
        *(0, 0),
        *(0, 0),
        *(2, 0, 6, 0),  # the old sum now reads the 7
        *(2, 0, 0, 0),  # the new one reads the first block's argument twice
        *(2, 2, 0, 1, 1),  # the branch hands the old sum and the argument to the second block
        *(1, 10, 0),  # the return reads the new argument
        *(4, 3, 1, 9, 1, 9, 0, 1, 0),  # value 0: by the branch, the new sum twice, the old sum
        *(1, 1, 1),
        *(0,),
        *(0,),
        *(1, 3, 0),  # the old sum: by the branch alone, now that the doubling is gone
        *(0,),
        *(1, 4, 0),
        *(0,),
        *(0,),
        *(1, 3, 0),  # one branch leads to the second block
    ]
    assert flat.put(region, written, answer) is False
    module.verify()
    # What is gone is left as xDSL leaves it: in no block, reading nothing and unread.
    assert five.parent is None and five.results[0].first_use is None
    assert double.parent is None and not double._operand_uses
    assert all(use._prev_use is None and use._next_use is None for use in doubled)
    assert middle.parent is None and middle.first_op is None and middle.first_use is None
    assert left.parent is None and not left._successors and not left._successor_uses
    assert middle.args[0].first_use is None

    other, other_region = small()
    entry, after, middle = other_region.blocks
    five, total, double, jump = entry.ops
    first = entry.args[0]
    entry.insert_ops_before([ConstOp.of(7, 4), ConstOp.of(9, 1), ConstOp.of(WIDE, 16)], five)
    seven = entry.first_op
    assert seven is not None
    total.operands[1] = seven.results[0]
    entry.erase_op(double)
    entry.erase_op(five)
    entry.insert_op_after(compute(ADD, (first, first), 4), total)
    extra = after.insert_arg(int_type(4), 0)
    jump.set_operands([total.results[0], first])
    jump.successors[0] = after
    returned = after.last_op
    assert returned is not None
    returned.operands[0] = extra
    other_region.erase_block(middle)
    other.verify()
    assert shape_of(module) == shape_of(other)


def refusal(region: Region) -> str:
    with pytest.raises(flat.NotWritten) as caught:
        flat.write(region)
    return str(caught.value)


def test_what_the_twin_cannot_hold_is_not_written(monkeypatch: pytest.MonkeyPatch) -> None:
    inner = func.FuncOp("g", ((), ()), a_block(func.ReturnOp()))
    assert "a region of its own" in refusal(a_block(inner, func.ReturnOp()))
    assert "256 bits wide" in refusal(a_block(ConstOp.of(1, 32), func.ReturnOp()))

    named = ConstOp.of(5, 4)
    named.result.name_hint = "five"
    assert "a name of its own" in refusal(a_block(named, func.ReturnOp()))

    outside = "something outside the region"
    assert outside in refusal(a_block(func.ReturnOp(ConstOp.of(5, 4).result)))
    inside = ConstOp.of(5, 4)
    func.ReturnOp(inside.result)
    assert outside in refusal(a_block(inside, func.ReturnOp()))

    # A place in a source is copied to what is made from a thing, which the twin does not do.
    here = FileLineColLoc(StringAttr("f.c"), IntAttr(1), IntAttr(1))
    placed = ConstOp.of(5, 4)
    placed.location = here
    assert "a place in a source" in refusal(a_block(placed, func.ReturnOp()))
    taking = Block([func.ReturnOp()], arg_types=[int_type(4)])
    taking.args[0].location = here
    assert "a place in a source" in refusal(Region([taking]))

    # A branch that hands a block other than the block takes: one way, and two ways.
    hands_on = "hands on other than its blocks take"
    target = Block([func.ReturnOp()], arg_types=[int_type(4)])
    assert hands_on in refusal(Region([Block([cf.BranchOp(target)]), target]))
    flag = BoolOp.create(operands=(ConstOp.of(1, 1).result,), result_types=(i1,))
    one = flag.operands[0]
    target = Block([func.ReturnOp()], arg_types=[int_type(4)])
    split = cf.ConditionalBranchOp(flag.result, target, [one, one], target, [])
    assert isinstance(one.owner, Operation)
    assert hands_on in refusal(Region([Block([one.owner, flag, split]), target]))

    # What a class settles is learned from its traits. A class whose traits settle too
    # little, or other than the twin takes for granted, is refused when it is first met.
    plain = a_block(ConstOp.of(5, 4), func.ReturnOp())
    for kind, facts, why in (
        (func.ReturnOp, (0, True, None), "settles too little"),
        (func.ReturnOp, (1, True, False), "settles too little"),
        (ConstOp, (0, False, False), "not what the twin takes it for"),
    ):
        with monkeypatch.context() as patched:
            patched.setattr(flat, "_KIND", {})
            patched.setattr(flat, "_OTHERS", [])
            patched.setitem(simplify_regions._FACTS, kind, facts)
            assert why in refusal(plain), (kind, facts)
    flat.write(plain)


def describe(written: flat.Written, region: Region, rested: bool) -> list[int]:
    """The answer that says how `region` stands now, in the numbers it was written with.

    This is what the twin gives back, made here from the function itself after the
    Python has worked on it.
    """
    op_id = {op: at for at, op in enumerate(written.ops)}
    value_id = {value: at for at, value in enumerate(written.values)}
    block_id = {block: at for at, block in enumerate(written.blocks)}
    type_id = {kind: at for at, kind in enumerate(written.types)}
    new_types: list[int] = []
    new_ops: list[int] = []
    new_values: list[int] = []

    def type_of(kind: Any) -> int:
        if kind not in type_id:
            type_id[kind] = len(type_id)
            new_types.append(kind.width.data)
        return type_id[kind]

    blocks = list(region.blocks)
    for block in blocks:
        for argument in block.args:
            if argument not in value_id:
                value_id[argument] = len(value_id)
                new_values += [1, type_of(argument.type)]
        for op in block.ops:
            if op in op_id:
                continue
            op_id[op] = len(op_id)
            (result,) = op.results
            new_ops += [flat._NAMED[type(op)], type_of(result.type)]
            if isinstance(op, ConstOp):
                new_ops += [flat._signed(op.number & flat._HALF), flat._signed(op.number >> 64)]
            value_id[result] = len(value_id)
            new_values += [0, op_id[op]]

    def readers(read: Any) -> list[int]:
        found = [number for use in read.uses for number in (op_id[use.operation], use.index)]
        return [len(found) // 2, *found]

    answer = [1, int(rested), len(new_types), *new_types]
    answer += [len(new_values) // 2 - len(blocks_new_arguments(new_values)), *new_ops]
    answer += [len(new_values) // 2, *new_values, len(blocks)]
    for block in blocks:
        ops = list(block.ops)
        answer += [block_id[block], len(block.args), *(value_id[a] for a in block.args)]
        answer += [len(ops), *(op_id[op] for op in ops)]
    for block in blocks:
        for op in block.ops:
            answer += [len(op.operands), *(value_id[value] for value in op.operands)]
            answer += [len(op.successors), *(block_id[led] for led in op.successors)]
    for block in blocks:
        for value in (*block.args, *(result for op in block.ops for result in op.results)):
            answer += readers(value)
    for block in blocks:
        answer += readers(block)
    return answer


def blocks_new_arguments(new_values: Sequence[int]) -> list[int]:
    """The types of the new values that are arguments of a block."""
    return [new_values[at + 1] for at in range(0, len(new_values), 2) if new_values[at] == 1]


Around = Callable[[ModuleOp, Region, Callable[[], bool]], bool]
WANTED = (
    ("elf-x86_64/wide.O2", ("main", "mul128", "add128", "muldiv")),
    ("elf-x86_64/basic.O0", ("gcd", "classify", "main")),
    ("obf-x86_64/mba.O1", ("mba_long", "opaque_even", "opaque_square")),
    ("obf-x86_64/flatten.O1", ("flat_gcd", "flat_steps")),
)


def through_the_pipeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, around: Around) -> None:
    """Decompile functions of four programs, with `around` in place of every `simplify`.

    `around` is given the function, the region and a call that runs the `simplify` that
    was asked for, whichever pass asked.
    """
    for name in DEFAULT_PASSES:
        registry.get("passes", name)
    whole = simplify_module.simplify
    now: list[ModuleOp] = []

    def watched(region: Region, *rest: Any) -> bool:
        return around(now[-1], region, lambda: whole(region, *rest))

    for name, held in list(sys.modules.items()):
        if name.startswith("ouroboros.") and getattr(held, "simplify", None) is whole:
            monkeypatch.setattr(held, "simplify", watched)
    for binary, names in WANTED:
        scratch = tmp_path / binary.replace("/", "-")
        scratch.mkdir()
        with analysed(scratch, CORPUS / binary) as analysis:
            for name in names:
                function = analysis.program.function_named(name)
                assert function is not None, (binary, name)
                frontend = registry.get("frontends", analysis.frontend)
                now.append(frontend.lift(analysis, function.entry))
                context = FunctionContext(analysis, function.entry)
                PassPipeline(debug=True).run_passes(now[-1], context)


def test_an_unchanged_answer_moves_no_link_of_real_functions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    met = {"put back": 0, "not written": 0}

    def round_trip(_: ModuleOp, region: Region, run: Callable[[], bool]) -> bool:
        well_linked(region)
        before = every_link(region)
        try:
            written = flat.write(region)
        except flat.NotWritten:
            met["not written"] += 1
            return run()
        flat.put(region, written, unchanged(written.numbers))
        assert every_link(region) == before
        met["put back"] += 1
        return run()

    through_the_pipeline(tmp_path, monkeypatch, round_trip)
    assert met["put back"] >= 60 and not met["not written"], met


def test_what_simplify_made_of_a_function_is_put_onto_its_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy then has the function's shape: `put` can say all that `simplify` does."""
    met = {"changed": 0, "as it was": 0}

    def onto_a_copy(module: ModuleOp, region: Region, run: Callable[[], bool]) -> bool:
        copy = module.clone()
        written = flat.write(region)
        twin = flat.write(body_of(copy))
        assert len(twin.numbers) == len(written.numbers)
        before = str(module)
        rested = run()
        assert flat.put(body_of(copy), twin, describe(written, region, rested)) is rested
        copy.verify()
        assert shape_of(copy) == shape_of(module)
        met["as it was" if str(module) == before else "changed"] += 1
        return rested

    through_the_pipeline(tmp_path, monkeypatch, onto_a_copy)
    assert met["changed"] >= 20 and met["as it was"] >= 20, met
