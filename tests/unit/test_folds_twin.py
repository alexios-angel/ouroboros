"""What the compiled twin says of the folds of `settle`, against the folds themselves.

After `simplify`, the twin says which folds of `known_bits.settle` would find nothing in
the function as it left it, and `settle` leaves those out. It also finds what the
constant propagation of `passes/pcode/dataflow.py` finds, in place of xDSL's solver. Both are
held here against the Python: a fold the twin ruled out must find nothing, the twin's
blocks and numbers must be the solver's, and `settle` must leave the function it left
before the twin said anything.

These tests need `tools/build_native.py` to have been run; without a build they are
skipped, and the Python is what every other test uses.
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from tests.support import copy_of, corpus_functions, shape_of, unchanged
from xdsl.dialects import cf, func
from xdsl.dialects.builtin import ArrayAttr, IntAttr, IntegerAttr, ModuleOp, i1
from xdsl.ir import Block, Region

from ouroboros.core import native
from ouroboros.core.registry import registry
from ouroboros.dialects.pcode import BoolOp, BranchIndOp, ConstOp, LoadOp, compute, int_type
from ouroboros.emulation.vm import evaluate
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode import dataflow, flat, known_bits, rebuild
from ouroboros.passes.pcode import simplify as simplify_module
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.roads import DEFAULT_PASSES
from ouroboros.sleigh.types import OPCODE_NUMBERS

pytestmark = pytest.mark.skipif(
    native.twin("simplify") is None, reason="the compiled simplify is not built"
)

ADD, SEXT = OPCODE_NUMBERS["INT_ADD"], OPCODE_NUMBERS["INT_SEXT"]
I4 = int_type(4)
GROUPS = (simplify_module.GROUP,)
# The folds of `settle` by name, each with the bit that says the twin ruled it out.
BITS = {
    "fold_loads": known_bits.NO_LOADS,
    "recover_switches": known_bits.NO_SWITCHES,
    "fold_branches": known_bits.NO_BRANCHES,
    "propagate_constants": known_bits.NO_CONSTANTS,
}
# Why the twin leaves a function that holds a `cf.switch` to the solver.
LEFT_AT_A_SWITCH = (
    "left to the Python: where an operation of a class nothing more is known of leads"
)
# A number that takes more than one 64-bit word.
WIDE = (1 << 100) + 7


def twin() -> Any:
    module = native.twin("simplify")
    assert module is not None
    return module


def test_the_twin_knows_each_fold_by_the_bit_settle_gives_it() -> None:
    assert dict(twin().SETTLE_FOLDS) == BITS
    assert list(BITS.values()) == [2, 4, 8, 16] and simplify_module.RESTED == 1
    assert all(callable(getattr(known_bits, name)) for name in BITS)


def as_the_solver_finds(region: Region, written: flat.Written) -> tuple[list[bool], list[Any]]:
    """Whether each block can run, and each value's number, `None` or `UNSEEN`, by xDSL's solver."""
    function = region.parent
    assert function is not None
    state = dataflow.run(function).get_or_create_state
    runs = [state(block, dataflow.Executable).live for block in written.blocks]
    return runs, [state(value, dataflow.Constant).value for value in written.values]


def as_the_twin_finds(written: flat.Written) -> tuple[list[bool], list[Any]] | str:
    """The same of the twin, in the solver's words. Its reason, where it leaves the function."""
    answer = twin().constants(written.numbers, evaluate)
    if isinstance(answer, str):
        return answer
    runs, given, numbers = answer
    seen = [
        number if number is not None else None if was_given else dataflow.UNSEEN
        for number, was_given in zip(numbers, given, strict=True)
    ]
    return runs, seen


def test_settle_by_what_the_twin_says_is_settle_by_the_folds_themselves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At every `settle` of every function of the corpus.

    A copy of the function is settled the plain way, as before the twin said anything:
    every fold runs in every round, and xDSL's solver finds the constants. On the way, a
    fold the twin ruled out must find nothing, and the twin's blocks and numbers must be
    the solver's. Then the function itself is settled, and must come out as its copy did.
    """
    settle, look = known_bits.settle, known_bits.simplify_and_look
    by_twin = dataflow._found_by_twin
    met: Counter[str] = Counter()
    left: Counter[str] = Counter()
    # Whether the plain way is being gone, what the twin said of the function as the
    # last `simplify` left it, and whether a fold has changed it since.
    plain, said, changed = False, 0, False

    def looked(region: Region, groups: tuple[str, ...]) -> int:
        nonlocal said, changed
        said, changed = look(region, groups), False
        return said & simplify_module.RESTED if plain else said

    def held_to_the_solver(region: Region) -> None:
        try:
            written = flat.write(region)
        except flat.NotWritten:
            met["constants: not written"] += 1
            return
        found = as_the_twin_finds(written)
        if isinstance(found, str):
            left[found] += 1
            return
        assert found == as_the_solver_finds(region, written)
        met["constants: as the solver finds them"] += 1

    def watched(name: str) -> Any:
        fold = getattr(known_bits, name)

        def run(region: Region, *more: Any) -> bool:
            nonlocal changed
            ruled_out = plain and bool(said & BITS[name]) and not changed
            if plain and name == "propagate_constants":
                held_to_the_solver(region)
            found = fold(region, *more)
            assert not (ruled_out and found), name
            if plain:
                met[f"{name}: {'ruled out' if ruled_out else 'found' if found else 'nothing'}"] += 1
            changed |= found
            return found

        return run

    def both(
        region: Region, context: FunctionContext, groups: tuple[str, ...], seen: int | None = None
    ) -> bool:
        nonlocal plain
        # A function somebody lifted is held by no twin, so nothing was seen of it yet.
        assert seen is None
        function = region.parent
        assert function is not None
        module = cast("ModuleOp", function.parent_op())
        try:
            copy = copy_of(module, flat.write(region).numbers)
        except flat.NotWritten:
            # The Python does all of it then, the plain way.
            met["settled by the Python alone"] += 1
            return settle(region, context, groups)
        plain = True
        try:
            wanted = settle(body_of(copy), context, groups)
        finally:
            plain = False
        answered = settle(region, context, groups)
        assert answered == wanted and shape_of(module) == shape_of(copy), hex(context.entry)
        met["settled both ways"] += 1
        return answered

    for name in DEFAULT_PASSES:
        registry.get("passes", name)
    monkeypatch.setattr(known_bits, "simplify_and_look", looked)
    monkeypatch.setattr(
        dataflow, "_found_by_twin", lambda region: None if plain else by_twin(region)
    )
    for name in BITS:
        monkeypatch.setattr(known_bits, name, watched(name))
    for name, held in list(sys.modules.items()):
        if name.startswith("ouroboros.") and getattr(held, "settle", None) is settle:
            monkeypatch.setattr(held, "settle", both)
    pipeline = PassPipeline()
    for analysis, entry in corpus_functions(tmp_path, whole_corpus=True):
        module = registry.get("frontends", analysis.frontend).lift(analysis, entry)
        pipeline.run_passes(module, FunctionContext(analysis, entry))
    # Every fold is ruled out for most functions, and finds something in some.
    assert met["settled both ways"] >= 600 and not met["settled by the Python alone"], met
    for name in BITS:
        assert met[f"{name}: ruled out"] >= 500 and met[f"{name}: found"] >= 3, met
    assert met["constants: as the solver finds them"] >= 600, met
    # A switch that `recover_switches` made is of a class the twin knows no more of.
    assert set(left) <= {LEFT_AT_A_SWITCH}, left


def function(*blocks: Block) -> ModuleOp:
    """A function that gives one number, made of these blocks. It takes what the first takes."""
    taken = tuple(argument.type for argument in blocks[0].args)
    return ModuleOp([func.FuncOp("f", (taken, (I4,)), Region(list(blocks)))])


def test_the_twin_finds_what_the_solver_finds_in_a_function_built_by_hand() -> None:
    """One way of two is taken, so a block never runs and what it hands on is not counted.

    A number wider than one word goes to the Python and comes back whole, and a
    computation is asked with the widths of what it reads.
    """
    wide, byte = int_type(16), int_type(1)
    entry = Block(arg_types=[I4])
    left, right, meet = Block(), Block(), Block(arg_types=[I4, wide, byte])
    five, big, top = ConstOp.of(5, 4), ConstOp.of(WIDE, 16), ConstOp.of(0x80, 1)
    flag = BoolOp.create(operands=(five.result,), result_types=(i1,))
    split = cf.ConditionalBranchOp(flag.result, left, [], right, [])
    entry.add_ops([five, big, top, flag, split])
    ten = compute(ADD, (five.result, five.result), 4)
    left.add_ops([ten, cf.BranchOp(meet, ten.result, big.result, top.result)])
    never = compute(ADD, (entry.args[0], five.result), 4)
    right.add_ops([never, cf.BranchOp(meet, never.result, big.result, top.result)])
    unknown = compute(ADD, (meet.args[0], entry.args[0]), 4)
    doubled = compute(ADD, (meet.args[1], meet.args[1]), 16)
    # The top bit of a byte is carried up only when the byte is known to be one.
    widened = compute(SEXT, (meet.args[2],), 4)
    meet.add_ops([unknown, doubled, widened, func.ReturnOp(unknown.result)])
    module = function(entry, left, right, meet)
    region = body_of(module)
    written = flat.write(region)
    found = as_the_twin_finds(written)
    assert found == as_the_solver_finds(region, written)
    assert not isinstance(found, str)
    runs, seen = found
    known = dict(zip(written.values, seen, strict=True))
    assert runs == [True, True, False, True]
    assert known[entry.args[0]] is None and known[unknown.result] is None
    assert known[never.result] is dataflow.UNSEEN
    assert (known[flag.result], known[ten.result], known[meet.args[0]]) == (1, 10, 10)
    assert (known[meet.args[1]], known[doubled.result]) == (WIDE, 2 * WIDE)
    assert known[widened.result] == 0xFFFFFF80


def met_from(known_flag: bool, one_branch: bool) -> tuple[ModuleOp, Block]:
    """Two ways hand a block a 5 and a 6, both made in the first block.

    The ways are the two of one branch, or two blocks of their own. The flag that says
    which is taken is that of a constant, and then the first way is, or of a number
    nobody knows.
    """
    entry, meet = Block(arg_types=[I4]), Block(arg_types=[I4])
    five, six = ConstOp.of(5, 4), ConstOp.of(6, 4)
    tested = five.result if known_flag else entry.args[0]
    flag = BoolOp.create(operands=(tested,), result_types=(i1,))
    meet.add_op(func.ReturnOp(meet.args[0]))
    if one_branch:
        split = cf.ConditionalBranchOp(flag.result, meet, [five.result], meet, [six.result])
        entry.add_ops([five, six, flag, split])
        return function(entry, meet), meet
    left, right = Block(), Block()
    left.add_op(cf.BranchOp(meet, five.result))
    right.add_op(cf.BranchOp(meet, six.result))
    entry.add_ops([five, six, flag, cf.ConditionalBranchOp(flag.result, left, [], right, [])])
    return function(entry, left, right, meet), meet


@pytest.mark.parametrize(
    ("known_flag", "one_branch", "handed"),
    [
        # The way that cannot be taken hands nothing, though its 6 is known.
        (True, False, 5),
        (False, False, None),
        # Both ways of one branch count, whichever of them is taken.
        (False, True, None),
        (True, True, None),
    ],
)
def test_the_twin_counts_the_ways_into_a_block_as_the_solver_does(
    known_flag: bool, one_branch: bool, handed: int | None
) -> None:
    module, meet = met_from(known_flag, one_branch)
    region = body_of(module)
    written = flat.write(region)
    found = as_the_twin_finds(written)
    assert found == as_the_solver_finds(region, written)
    assert not isinstance(found, str)
    assert dict(zip(written.values, found[1], strict=True))[meet.args[0]] == handed


def an_argument_nobody_reads() -> ModuleOp:
    """The one thing to do is to take the argument away, which does not count as a change."""
    entry, after = Block(arg_types=[I4]), Block(arg_types=[I4])
    entry.add_op(cf.BranchOp(after, entry.args[0]))
    after.add_op(func.ReturnOp(entry.args[0]))
    return function(entry, after)


def test_the_step_that_looks_says_whether_the_function_came_to_rest() -> None:
    """A function `simplify` leaves without having come to rest is not said to rest.

    The rules have not seen it as it now is, so `settle` does not say it rested either.
    """
    assert not simplify_module._rounds(body_of(an_argument_nobody_reads()), GROUPS)
    seen = known_bits.simplify_and_look(body_of(an_argument_nobody_reads()), GROUPS)
    assert seen == sum(BITS.values())
    analysis = SimpleNamespace(program=None, language=SimpleNamespace(bigendian=False))
    context = FunctionContext(cast("Any", analysis), 0)
    assert not known_bits.settle(body_of(an_argument_nobody_reads()), context, GROUPS)


def test_a_block_that_cannot_run_is_left_as_it_is() -> None:
    """Constant propagation writes only into the blocks that can run.

    Nothing leads to the second block, whose branch tests a constant the first block
    made. Were it taken to run, its branch would be settled and the function changed.
    """
    entry, never, ends = Block(arg_types=[I4]), Block(), [Block(), Block()]
    made = ConstOp.create(properties={"value": IntegerAttr(1, i1)}, result_types=(i1,))
    entry.add_ops([made, func.ReturnOp(entry.args[0])])
    never.add_op(cf.ConditionalBranchOp(made.result, ends[0], [], ends[1], []))
    for end in ends:
        end.add_op(func.ReturnOp(entry.args[0]))
    module = function(entry, never, *ends)
    before = str(module)
    assert not dataflow.propagate_constants(body_of(module))
    assert str(module) == before


def test_the_solver_is_not_asked_where_the_twin_says(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(_: Any) -> Any:
        raise AssertionError("the solver was asked")

    monkeypatch.setattr(dataflow, "_found_by_solver", never)
    module = branching_on_a_constant(False, 2)
    assert dataflow.propagate_constants(body_of(module))
    # The way that is not taken went with its block.
    assert len(body_of(module).blocks) == 2


def nothing_to_fold() -> ModuleOp:
    entry = Block(arg_types=[I4])
    entry.add_op(func.ReturnOp(entry.args[0]))
    return function(entry)


def a_load_from_a_constant() -> ModuleOp:
    entry = Block(arg_types=[I4])
    address = ConstOp.of(0x1000, 4)
    loaded = LoadOp.of(address.result, 4)
    entry.add_ops([address, loaded, func.ReturnOp(loaded.result)])
    return function(entry)


def a_computed_jump() -> ModuleOp:
    entry, after = Block(arg_types=[I4]), Block()
    jump = BranchIndOp.build(
        operands=[entry.args[0]],
        successors=[[after]],
        properties={"targets": ArrayAttr([IntAttr(0x1010)])},
    )
    entry.add_op(jump)
    after.add_op(func.ReturnOp(entry.args[0]))
    return function(entry, after)


def branching_on_a_constant(through_a_flag: bool, ways: int) -> ModuleOp:
    """A first block that tests a constant, through a flag or as it is, and goes on to
    `ways` blocks of its own."""
    entry = Block(arg_types=[I4])
    ends = [Block() for _ in range(ways)]
    for number, end in enumerate(ends):
        given = ConstOp.of(number, 4)
        end.add_ops([given, func.ReturnOp(given.result)])
    if through_a_flag:
        one = ConstOp.of(1, 4)
        flag = BoolOp.create(operands=(one.result,), result_types=(i1,))
        entry.add_ops([one, flag])
        condition = flag.result
    else:
        made = ConstOp.create(properties={"value": IntegerAttr(1, i1)}, result_types=(i1,))
        entry.add_op(made)
        condition = made.result
    entry.add_op(cf.ConditionalBranchOp(condition, ends[0], [], ends[-1], []))
    return function(entry, *ends)


@pytest.mark.parametrize(
    ("build", "asked"),
    [
        (nothing_to_fold, []),
        (a_load_from_a_constant, ["fold_loads"]),
        (a_computed_jump, ["recover_switches"]),
        # Constant propagation settles the same branch, when its two ways differ.
        (lambda: branching_on_a_constant(True, 2), ["fold_branches", "propagate_constants"]),
        (lambda: branching_on_a_constant(True, 1), ["fold_branches"]),
        # A condition that is a constant itself is no flag of one.
        (lambda: branching_on_a_constant(False, 2), ["propagate_constants"]),
        (lambda: branching_on_a_constant(False, 1), []),
    ],
)
def test_settle_asks_a_fold_only_where_the_twin_did_not_rule_it_out(
    build: Any, asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each fold is stood in for by one that finds nothing, so nothing changes in between."""
    called: list[str] = []
    for name in BITS:
        monkeypatch.setattr(known_bits, name, lambda *_, name=name: bool(called.append(name)))
    analysis = SimpleNamespace(program=None, language=SimpleNamespace(bigendian=False))
    context = FunctionContext(cast("Any", analysis), 0)
    assert known_bits.settle(body_of(build()), context, GROUPS)
    assert called == asked


@pytest.mark.parametrize(
    ("build", "first"),
    [
        (a_load_from_a_constant, "fold_loads"),
        (a_computed_jump, "recover_switches"),
        (lambda: branching_on_a_constant(True, 1), "fold_branches"),
    ],
)
def test_once_a_fold_changed_the_function_every_fold_after_it_is_asked(
    build: Any, first: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the twin said holds only while the function is as `simplify` left it.

    `first` is the one fold the twin did not rule out. It says once that it changed
    something, and is asked again in the round after.
    """
    called: list[str] = []
    for name in BITS:
        finds = lambda *_, name=name: (  # noqa: E731
            called.append(name) or (name, called.count(name)) == (first, 1)
        )
        monkeypatch.setattr(known_bits, name, finds)
    analysis = SimpleNamespace(program=None, language=SimpleNamespace(bigendian=False))
    context = FunctionContext(cast("Any", analysis), 0)
    assert known_bits.settle(body_of(build()), context, GROUPS)
    names = list(BITS)
    assert called == [*names[names.index(first) :], first]


def test_where_the_python_simplifies_every_fold_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing is ruled out then: only the twin says what is left for the folds."""
    called: list[str] = []
    for name in BITS:
        monkeypatch.setattr(known_bits, name, lambda *_, name=name: bool(called.append(name)))
    monkeypatch.setattr(simplify_module, "_by_twin", lambda *_: None)
    analysis = SimpleNamespace(program=None, language=SimpleNamespace(bigendian=False))
    context = FunctionContext(cast("Any", analysis), 0)
    assert known_bits.settle(body_of(nothing_to_fold()), context, GROUPS)
    assert called == list(BITS)


def test_putting_an_answer_back_says_only_whether_the_function_came_to_rest() -> None:
    """What the twin adds for the folds is not taken for that."""
    for said, rested in ((known_bits.NO_LOADS, False), (known_bits.NO_LOADS | 1, True)):
        region = body_of(nothing_to_fold())
        written = flat.write(region)
        answer = unchanged(written.numbers)
        answer[1] = said
        assert rebuild.put(region, written, answer) is rested
