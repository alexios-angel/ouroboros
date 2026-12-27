"""The compiled structuring against the Python: one function after each of its steps.

The twin does what `Structuring.apply` does: the clean-ups of `simplify_regions`, `lift`
of `passes/graph/cfg_to_scf.py`, `recover_loop_guards` of `passes/graph/loop_guards.py` and `tidy`
of `passes/pcode/tidy_scf.py`. Its answer is put onto the function, and must leave what the
Python leaves, to the order of every value's readers. Where the Python refuses a
function or leaves a branch in it, the twin must stop and say so.

These tests need `tools/build_native.py` to have been run; without a build they are
skipped, and the Python is what every other test uses.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any, cast

import pytest
from tests.support import ADD, copy_of, corpus_functions, leave, noted, regions_of, shape_of
from xdsl.dialects import cf, func
from xdsl.dialects.builtin import (
    UNKNOWN_LOC,
    ArrayAttr,
    FileLineColLoc,
    IntAttr,
    ModuleOp,
    StringAttr,
    i1,
)
from xdsl.ir import Block, Operation, Region

from ouroboros.core import native
from ouroboros.core.registry import registry
from ouroboros.dialects.pcode import BoolOp, BranchIndOp, ConstOp, StoreOp, compute, int_type
from ouroboros.emulation.vm import evaluate
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.graph import loop_guards
from ouroboros.passes.graph.cfg_to_scf import NotStructurable, _switch, lift
from ouroboros.passes.graph.dominance import Dominance
from ouroboros.passes.graph.loop_guards import recover_loop_guards
from ouroboros.passes.graph.simplify_regions import simplify_regions
from ouroboros.passes.pcode import flat, rebuild, structuring, tidy_scf
from ouroboros.passes.pcode.tidy_scf import tidy
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.roads import DEFAULT_PASSES

pytestmark = pytest.mark.skipif(
    native.twin("structure") is None, reason="the compiled structuring is not built"
)

I4 = int_type(4)

# Why the twin leaves a function to the Python, where the Python does not lift it whole.
LEFT = "left to the Python: "
COMPUTED_JUMP = LEFT + "a computed jump is not resolved"
BRANCH_LEFT = LEFT + "a branch is left among structured control flow"
REFUSED = LEFT + "not structurable: "
# A switch that was written is of a class the twin knows no more of, as any operation
# is that leads to blocks and is no branch of its own. The Python lifts a switch.
WRITTEN_SWITCH = REFUSED + "non-branch-terminator"
RAISED = LEFT + "the Python raised when it was asked"


def twin() -> Any:
    module = native.twin("structure")
    assert module is not None
    return module


def function_of(module: ModuleOp) -> func.FuncOp:
    return next(op for op in module.ops if isinstance(op, func.FuncOp))


def asked(module: ModuleOp, until: int) -> tuple[flat.Written, list[int] | str]:
    """What the twin answers for a function taken as far as `until`, and the function written."""
    written = flat.write(body_of(module))
    answer = twin().structure(
        written.numbers, until, evaluate, flat.extras_of(written), flat.exits_of(written)
    )
    return written, answer


def by_the_python(module: ModuleOp, until: int = structuring.LIFTED) -> str | None:
    """Take a function as far as a stop from the lifting on, as the pass does by the Python.

    Gives the twin's reason for leaving the function, where it must: the function holds
    a computed jump or a switch, the lifting refuses it, or a branch is left in it.
    """
    region = function_of(module).body
    simplify_regions([region])
    structuring.drop_origins(region.walk())
    if any(isinstance(op, BranchIndOp) for op in region.walk()):
        return COMPUTED_JUMP
    switch = any(isinstance(op, cf.SwitchOp) for op in region.walk())
    try:
        lift(region, Dominance(), UNKNOWN_LOC)
    except NotStructurable as refused:
        # The lifting adds the name of the operation it refused to its reason.
        return REFUSED + str(refused).split(" ")[0]
    if switch:
        return WRITTEN_SWITCH
    if any(op.successors for op in region.walk()):
        return BRANCH_LEFT
    if until >= structuring.GUARDED:
        recover_loop_guards(region)
    if until >= structuring.TIDIED:
        tidy(region)
    return None


def places_in_a_source(module: ModuleOp) -> list[object]:
    """Every place in a source that an operation or an argument of a function names."""
    found: list[object] = []
    for region in regions_of(body_of(module)):
        for block in region.blocks:
            found += [held.location for held in (*block.args, *block.ops)]
    return [place for place in found if place is not UNKNOWN_LOC]


def both_ways(module: ModuleOp, numbers: list[int]) -> str | None:
    """Take copies of a function as far as each stop, by the Python and by the twin.

    The two must leave one function, with every list of readers in one order. Gives why
    the twin left the function to the Python, or None where it did all of the pass.
    `numbers` is the function, written.
    """
    ours, theirs = copy_of(module, numbers), copy_of(module, numbers)
    simplify_regions([body_of(theirs)])
    written, answer = asked(ours, structuring.CLEANED)
    assert not isinstance(answer, str), answer
    rebuild.put(body_of(ours), written, answer)
    ours.verify()
    assert shape_of(ours) == shape_of(theirs)

    for until in (structuring.LIFTED, structuring.GUARDED, structuring.TIDIED):
        ours, theirs = copy_of(module, numbers), copy_of(module, numbers)
        expected = by_the_python(theirs, until)
        _, answer = asked(ours, until)
        if isinstance(answer, str):
            # Where the Python does not lift a function whole the twin says the same
            # of it. Past the lifting it may leave what the Python goes on with.
            assert answer == expected or (expected is None and until > structuring.LIFTED)
            # The pass does not use the twin then, and nothing was done to the function.
            assert not structuring.structure_by_twin(function_of(ours), until)
            assert shape_of(ours) == shape_of(copy_of(module, numbers))
            return answer
        assert expected is None, expected
        assert structuring.structure_by_twin(function_of(ours), until)
        theirs.verify()
        ours.verify()
        assert shape_of(ours) == shape_of(theirs), until
        assert not places_in_a_source(theirs) and not places_in_a_source(ours)
    return None


def counting(patch: pytest.MonkeyPatch) -> Counter[str]:
    """Count how often each step the Python takes after the lifting does something."""
    did: Counter[str] = Counter()

    def counted(step: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(step)
        def run(*given: Any) -> Any:
            result = step(*given)
            # A step says whether it did something, or gives the loop it made anew.
            said = isinstance(result, bool)
            did[step.__name__] += result if said else result is not given[0]
            return result

        return run

    for name in ("_recover", "_forward_header_captures"):
        patch.setattr(loop_guards, name, counted(getattr(loop_guards, name)))
    patch.setattr(loop_guards, "_PATTERNS", tuple(map(counted, loop_guards._PATTERNS)))
    for name in ("tidy_branch", "_flags", "tidy_while", "forward_loop_values"):
        patch.setattr(tidy_scf, name, counted(getattr(tidy_scf, name)))
    return did


Run = Callable[[ModuleOp, FunctionContext], None]


def the_pass_both_ways(
    run: Run, module: ModuleOp, context: FunctionContext, theirs: ModuleOp | None = None
) -> None:
    """Run the pass on a copy by the Python alone, and on the function as it is.

    The two must come out as one function, with one note. `theirs` is the copy, for a
    function that cannot be written and so cannot be copied here.
    """
    if theirs is None:
        theirs = copy_of(module, flat.write(body_of(module)).numbers)
    alone = FunctionContext(context.analysis, context.entry)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(structuring, "structure_by_twin", lambda _: False)
        patch.setattr(structuring, "cleaned_by_twin", lambda _: False)
        run(theirs, alone)
    run(module, context)
    assert context.notes["structured"] == alone.notes["structured"], hex(context.entry)
    assert shape_of(module) == shape_of(theirs), hex(context.entry)
    assert places_in_a_source(module) == places_in_a_source(theirs), hex(context.entry)


def test_the_twin_knows_each_class_it_makes_by_the_kind_the_python_gives_it() -> None:
    assert dict(twin().MADE) == {made.name: kind for kind, made in flat.MADE.items()}


def test_the_pass_by_the_twin_is_the_pass_by_the_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the structuring of every function of the corpus.

    Copies of the function are taken as far as each stop both ways. Then a copy goes
    through the whole pass by the Python alone, and the function itself through the
    pass as it is, which has all of an answer from the twin, or its clean-ups.
    """
    for name in DEFAULT_PASSES:
        registry.get("passes", name)
    apply = structuring.Structuring.apply
    met: Counter[str] = Counter()
    did = counting(monkeypatch)

    def both(self: Any, module: ModuleOp, context: FunctionContext) -> None:
        numbers = flat.write(body_of(module)).numbers
        left = both_ways(module, numbers)
        met[left or "done by the twin"] += 1
        described = twin().structure_counts()[0]
        the_pass_both_ways(lambda *given: apply(self, *given), module, context)
        # The twin does the whole pass, or the clean-ups it begins with where it leaves
        # the rest to the Python.
        assert twin().structure_counts()[0] - described == 1

    monkeypatch.setattr(structuring.Structuring, "apply", both)
    pipeline = PassPipeline()
    faults = twin().structure_counts()[2]
    for analysis, entry in corpus_functions(tmp_path, whole_corpus=True):
        module = registry.get("frontends", analysis.frontend).lift(analysis, entry)
        pipeline.run_passes(module, FunctionContext(analysis, entry))
    assert twin().structure_counts()[2] == faults, "the twin failed and left it to the Python"
    # The twin does all but the few that hold a switch.
    assert set(met) == {"done by the twin", WRITTEN_SWITCH}, met
    done = met["done by the twin"]
    assert done >= 600 and done > 100 * met[WRITTEN_SWITCH], met
    # The corpus has what no shape below has: a loop made anew for a value of its test
    # that its work reads, one that hands on what it takes in another order, and one
    # that hands one value over twice.
    for step in CORPUS_ALONE:
        assert did[step], (step, did)


def laid_out(
    ways: dict[str, str],
    takes: str = "",
    reads: dict[str, str] | None = None,
    ends: dict[str, Callable[[], Operation]] | None = None,
    gives: tuple[Any, ...] = (),
    numbers: dict[str, str] | None = None,
    tests: dict[str, str] | None = None,
) -> ModuleOp:
    """A function of blocks named by a letter each, the first of them where it begins.

    `ways` names for each block the blocks it leads to. With none it leaves the
    function, by a return unless `ends` says how. With one it goes there. With two it
    goes to the first when the function's own number is set. With more it goes by a
    switch on that number.

    Every block stores a number of its own, so that no two do the same, and makes a
    sum of its own. A block in `takes` takes a value, stores it, and is handed the sum
    of whichever block leads to it. `reads` names for a block the blocks whose sums it
    stores besides, and `numbers` those whose own numbers it stores. `tests` names for
    a block with two ways the earlier block whose flag it goes by, in place of one of
    its own. `gives` is what the function gives back.
    """
    blocks = {name: Block(arg_types=[I4] if name in takes else []) for name in ways}
    entry = next(iter(blocks.values()))
    given = entry.insert_arg(I4, 0)
    sums, owns, flags = {}, {}, {}
    for number, (name, block) in enumerate(blocks.items(), 1):
        own = ConstOp.of(number, 4)
        owns[name] = own
        sums[name] = compute(ADD, (given, own.result), 4)
        block.add_ops([own, sums[name], StoreOp.of(given, own.result)])
    for name, block in blocks.items():
        for taken in block.args if block is not entry else ():
            block.add_op(StoreOp.of(given, taken))
        for other in (reads or {}).get(name, ""):
            block.add_op(StoreOp.of(given, sums[other].result))
        for other in (numbers or {}).get(name, ""):
            block.add_op(StoreOp.of(given, owns[other].result))
        handed = {to: [sums[name].result] if to in takes else [] for to in ways[name]}
        match [*ways[name]]:
            case []:
                block.add_op((ends or {}).get(name, leave)())
            case [to]:
                block.add_op(cf.BranchOp(blocks[to], *handed[to]))
            case [then, other]:
                if name in (tests or {}):
                    flag = flags[(tests or {})[name]]
                else:
                    flag = BoolOp.create(operands=(given,), result_types=(i1,))
                    flags[name] = flag
                    block.add_op(flag)
                block.add_op(
                    cf.ConditionalBranchOp(
                        flag.result, blocks[then], handed[then], blocks[other], handed[other]
                    )
                )
            case [first, *rest]:
                cases = [blocks[to] for to in rest]
                handed_on = [handed[to] for to in rest]
                told_apart_by = range(len(rest))
                block.add_op(
                    _switch(
                        UNKNOWN_LOC,
                        given,
                        told_apart_by,
                        cases,
                        handed_on,
                        blocks[first],
                        handed[first],
                    )
                )
    return ModuleOp([func.FuncOp("f", ((I4,), gives), Region(list(blocks.values())))])


def from_place(address: int, way_out: Callable[[], Operation]) -> Callable[[], Operation]:
    """A way out that says which instruction it came from."""
    return lambda: noted(address, way_out())[0]


# What the lifting makes for a branch whose arms meet, for a loop, for blocks that are
# told apart by a number, and for a loop nothing leaves.
IF = ("arith.constant", "scf.if", "scf.yield")
WHILE = (*IF, "arith.trunci", "scf.condition", "scf.while")
SWITCHED = (*WHILE, "arith.index_castui", "scf.index_switch", "ub.poison")
ENDLESS = ("arith.constant", "arith.trunci", "func.return", "scf.condition", "scf.while")

DIAMOND = dict(a="bc", b="d", c="d", d="")
LOOP = dict(a="h", h="bx", b="h", x="")
TWO_OUT = dict(a="h", h="bx", b="hy", x="z", y="z", z="")
TWO_IN = dict(a="bc", b="c", c="bx", x="")

# Each shape with what its lifting makes besides p-code, or why the twin leaves it.
SHAPES: dict[str, tuple[dict[str, Any], tuple[str, ...] | str]] = {
    "one block": (dict(ways=dict(a="")), ()),
    "blocks in a row": (dict(ways=dict(a="b", b="c", c="")), ("arith.constant",)),
    "arms that meet": (dict(ways=DIAMOND), IF),
    "arms that meet and hand a value on": (dict(ways=DIAMOND, takes="d"), IF),
    "one arm": (dict(ways=dict(a="bc", b="c", c="")), IF),
    "one arm that hands a value on": (dict(ways=dict(a="bc", b="c", c=""), takes="c"), IF),
    "an arm that goes on two ways": (dict(ways=dict(a="bd", b="cd", c="d", d="")), IF),
    "an arm that goes on two ways with values": (
        dict(ways=dict(a="bd", b="cd", c="d", d=""), takes="d"),
        IF,
    ),
    "arms that each leave": (dict(ways=dict(a="bc", b="", c="")), IF),
    "an arm that leaves": (dict(ways=dict(a="bc", b="", c="d", d="")), IF),
    "arms that leave from two places": (
        dict(
            ways=dict(a="bc", b="", c=""),
            ends=dict(b=from_place(0x10, leave), c=from_place(0x20, leave)),
        ),
        IF,
    ),
    "arms that leave by another kind of way out": (
        dict(ways=dict(a="bc", b="", c=""), ends=dict(b=func.ReturnOp, c=func.ReturnOp)),
        (*IF, "func.return"),
    ),
    "a loop": (dict(ways=LOOP), WHILE),
    "a loop that carries a value": (dict(ways=LOOP, takes="h"), (*WHILE, "ub.poison")),
    "a loop of one block": (dict(ways=dict(a="h", h="hx", x="")), WHILE),
    "a sum read after its loop": (dict(ways=LOOP, reads=dict(x="h")), (*WHILE, "ub.poison")),
    "two ways back": (dict(ways=dict(a="h", h="bx", b="hc", c="h", x="")), WHILE),
    "two ways back with values": (
        dict(ways=dict(a="h", h="bx", b="hc", c="h", x=""), takes="h"),
        (*WHILE, "ub.poison"),
    ),
    "two ways out to one block": (dict(ways=dict(a="h", h="bx", b="hx", x="")), WHILE),
    "two ways out": (dict(ways=TWO_OUT), SWITCHED),
    "two ways out with values": (dict(ways=TWO_OUT, takes="xy"), SWITCHED),
    "a sum not made on every way out": (dict(ways=TWO_OUT, reads=dict(y="b")), SWITCHED),
    "three ways out": (
        dict(ways=dict(a="h", h="bx", b="cy", c="hz", x="e", y="e", z="e", e="")),
        SWITCHED,
    ),
    "a sum made in a loop before it branches": (
        dict(ways=dict(a="h", h="bc", b="d", c="d", d="hx", x=""), reads=dict(x="h")),
        (*WHILE, "ub.poison"),
    ),
    "two ways in": (dict(ways=TWO_IN), SWITCHED),
    "two ways in with values": (dict(ways=TWO_IN, takes="bc"), SWITCHED),
    "two ways in, one with a value": (dict(ways=TWO_IN, takes="b"), SWITCHED),
    "a loop in a loop": (dict(ways=dict(a="h", h="ix", i="ij", j="h", x="")), WHILE),
    "a way out of two loops at once": (
        dict(ways=dict(a="h", h="ix", i="jy", j="ih", x="e", y="e", e="")),
        SWITCHED,
    ),
    "a loop after a loop": (dict(ways=dict(a="h", h="hi", i="ix", x="")), WHILE),
    "a loop in an arm": (dict(ways=dict(a="hc", h="hd", c="d", d="")), WHILE),
    "a branch in a loop": (dict(ways=dict(a="h", h="bc", b="d", c="d", d="hx", x="")), WHILE),
    "a branch in a loop on the loop's own flag": (
        dict(ways=dict(a="h", h="bx", b="cd", c="e", d="e", e="h", x=""), tests=dict(b="h")),
        WHILE,
    ),
    "a number of a loop read after it": (
        dict(ways=LOOP, numbers=dict(x="h")),
        (*WHILE, "ub.poison"),
    ),
    "a number of a loop's work read after it": (
        dict(ways=LOOP, numbers=dict(x="b")),
        (*WHILE, "ub.poison"),
    ),
    "a number of a loop left two ways read after it": (
        dict(ways=TWO_OUT, numbers=dict(x="h")),
        SWITCHED,
    ),
    "no way out": (dict(ways=dict(a="h", h="h")), (*ENDLESS, "scf.yield")),
    "no way out of two blocks": (dict(ways=dict(a="h", h="b", b="h")), (*ENDLESS, "scf.yield")),
    "no way out beside a way out": (dict(ways=dict(a="hx", h="h", x="")), BRANCH_LEFT),
    "two kinds of way out": (
        dict(ways=dict(a="bc", b="", c=""), ends=dict(c=func.ReturnOp)),
        BRANCH_LEFT,
    ),
    "another kind of way out from two places": (
        dict(
            ways=dict(a="bc", b="", c=""),
            ends=dict(b=from_place(0x10, func.ReturnOp), c=from_place(0x20, func.ReturnOp)),
        ),
        BRANCH_LEFT,
    ),
    "two kinds of way out after a loop": (
        dict(ways=dict(a="h", h="bx", b="hy", x="", y=""), ends=dict(y=func.ReturnOp)),
        BRANCH_LEFT,
    ),
    "a switch": (dict(ways=dict(a="bcd", b="e", c="e", d="e", e="")), WRITTEN_SWITCH),
}


# A shape that each step after the lifting does something on. The corpus alone has
# functions for three more. The last of the loops' patterns, for a loop whose condition
# is the constant false, does nothing on any function written flat: the lifting leaves
# no such loop. The crate's own test stands for it.
DOES_SOMETHING_ON = {
    "_recover": "a loop",
    "_move_if_down": "a loop",
    "_drop_dead": "a loop that carries a value",
    "_condition_truth": "a branch in a loop on the loop's own flag",
    "_forward_only_sources": "a number of a loop's work read after it",
    "forward_loop_values": "a number of a loop read after it",
    "tidy_while": "a number of a loop left two ways read after it",
    "tidy_branch": "two ways back",
    "_flags": "two ways back",
}
CORPUS_ALONE = ("_forward_header_captures", "_align_before_arguments", "_merge_duplicates")


def test_each_step_after_the_lifting_does_something_on_a_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """So a shape that comes out alike both ways says something of the step it is there for."""
    did = counting(monkeypatch)
    assert {*DOES_SOMETHING_ON, *CORPUS_ALONE, "_inline_never_repeated"} == {
        *(pattern.__name__ for pattern in loop_guards._PATTERNS),
        *("_recover", "_forward_header_captures"),
        *("tidy_branch", "_flags", "tidy_while", "forward_loop_values"),
    }
    for step, name in DOES_SOMETHING_ON.items():
        did.clear()
        assert by_the_python(laid_out(**SHAPES[name][0]), structuring.TIDIED) is None
        assert did[step], (step, name)


def nowhere() -> FunctionContext:
    """What a pass is told of a function that is in no program."""
    return FunctionContext(cast("Any", None), 0)


@pytest.mark.parametrize("name", SHAPES)
def test_what_no_corpus_function_need_have_is_lifted_alike(name: str) -> None:
    shape, shows = SHAPES[name]
    module = laid_out(**shape)
    module.verify()
    numbers = flat.write(body_of(module)).numbers

    # The shape is what its name says: the Python makes of it what is expected.
    theirs = copy_of(module, numbers)
    left = by_the_python(theirs)
    if isinstance(shows, str):
        assert left == shows
    else:
        made = {op.name for op in body_of(theirs).walk() if not op.name.startswith("pcode.")}
        assert left is None and made == set(shows)

    assert both_ways(module, numbers) == left
    described = twin().structure_counts()[0]
    the_pass_both_ways(structuring.Structuring().apply, module, nowhere())
    # The twin does the whole pass, or the clean-ups it begins with.
    assert twin().structure_counts()[0] - described == 1


def test_the_python_does_the_work_where_the_twin_may_not(monkeypatch: pytest.MonkeyPatch) -> None:
    """Where the twin was written for another xDSL, and where none is built."""
    compiled = twin()
    refusals: list[tuple[Any, str, Any]] = [
        (structuring, "twin_repeats", lambda _: False),
        (native, "twin", lambda _: None),
    ]
    for owner, name, refusing in refusals:
        module = laid_out(ways=LOOP)
        counted = compiled.structure_counts()
        with monkeypatch.context() as patch:
            patch.setattr(owner, name, refusing)
            assert not structuring.structure_by_twin(function_of(module))
        assert compiled.structure_counts() == counted
        assert structuring.structure_by_twin(function_of(module))


def kept_from_the_twin(module: ModuleOp, theirs: ModuleOp | None = None) -> None:
    """The pass leaves the function to the Python before the twin is asked of it."""
    counted = twin().structure_counts()
    before = shape_of(module)
    assert not structuring.structure_by_twin(function_of(module))
    assert twin().structure_counts() == counted and shape_of(module) == before
    the_pass_both_ways(structuring.Structuring().apply, module, nowhere(), theirs)
    assert twin().structure_counts() == counted


def test_a_computed_jump_nobody_resolved_is_left_to_the_python() -> None:
    module = laid_out(dict(a="b", b=""))
    last = body_of(module).blocks[1]
    given = body_of(module).blocks[0].args[0]
    assert last.last_op is not None
    last.erase_op(last.last_op)
    properties = {"targets": ArrayAttr([])}
    last.add_op(BranchIndOp.build(operands=[given], successors=[[]], properties=properties))
    assert both_ways(module, flat.write(body_of(module)).numbers) == COMPUTED_JUMP


def test_a_function_that_gives_a_value_back_is_left_to_the_python() -> None:
    """A loop nothing leaves ends in a return of what the function gives back, as poison."""
    module = laid_out(ways=dict(a="h", h="h"), gives=(I4,))
    kept_from_the_twin(module)
    (returned,) = (op for op in body_of(module).walk() if isinstance(op, func.ReturnOp))
    assert [value.owner.name for value in returned.operands] == ["ub.poison"]


def test_a_function_with_a_place_in_a_source_is_left_to_the_python() -> None:
    """What the lifting makes is given the function's place, and the twin gives none."""
    here = FileLineColLoc(StringAttr("f.c"), IntAttr(1), IntAttr(1))
    module = laid_out(ways=LOOP)
    function_of(module).location = here
    kept_from_the_twin(module)
    lifted = laid_out(ways=LOOP)
    lift(body_of(lifted), Dominance(), here)
    assert set(places_in_a_source(lifted)) == {here}


def test_a_function_that_cannot_be_written_is_left_to_the_python() -> None:
    def named() -> ModuleOp:
        module = laid_out(ways=LOOP)
        first = body_of(module).first_block
        assert first is not None
        first.args[0].name_hint = "number"
        return module

    with pytest.raises(flat.NotWritten):
        flat.write(body_of(named()))
    kept_from_the_twin(named(), named())


def answered_with(exits: Callable[[int], Any], until: int = structuring.LIFTED) -> Any:
    """What the twin answers for a branch whose arms each leave, asked of each as `exits` says."""
    written = flat.write(body_of(laid_out(ways=dict(a="bc", b="", c=""))))
    return twin().structure(written.numbers, until, evaluate, flat.extras_of(written), exits)


def test_the_python_says_which_ways_out_are_of_one_class() -> None:
    assert not isinstance(answered_with(lambda _: 1), str)
    assert answered_with(lambda op: op) == BRANCH_LEFT
    # Until it lifts, the twin asks of no way out.
    assert not isinstance(answered_with(lambda _: 1 // 0, structuring.CLEANED), str)


def test_an_error_of_the_python_as_it_is_asked_leaves_the_function_to_it() -> None:
    def failing(error: BaseException) -> Callable[[int], int]:
        def exits(_: int) -> int:
            raise error

        return exits

    described, left, faults = twin().structure_counts()
    assert answered_with(failing(TypeError("unhashable"))) == RAISED
    assert answered_with(lambda _: "one") == LEFT + "a way out whose class has no number"
    assert answered_with(lambda _: -1) == LEFT + "a way out whose class has no number"
    assert twin().structure_counts() == (described, left + 3, faults)
    # What is no error is the user's to see.
    with pytest.raises(KeyboardInterrupt):
        answered_with(failing(KeyboardInterrupt()))
    with pytest.raises(ValueError, match="no such stop"):
        answered_with(lambda _: 1, until=4)
