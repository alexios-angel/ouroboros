"""A function the compiled twins hold from one pass to the next, against one laid out.

The pass that lifts a function may leave it with the twins, written as numbers, and each
pass after it that says `takes_held` goes on from there. Whatever such a pass does to a
function the twins hold, it must leave what it leaves of one made of xDSL objects: one
function once it is laid out, the same notes, and the same word of what is at rest.

These tests need `tools/build_native.py` to have been run; without a build they are
skipped, and the Python is what every other test uses.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from tests.support import corpus_functions, left_to_python, shape_of
from tests.unit.test_lift_twin import BASE, by_hand
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Region

from ouroboros.analysis.session import Analysis
from ouroboros.core import native
from ouroboros.core.interfaces import HeldPass, StartingPass
from ouroboros.core.registry import registry
from ouroboros.emulation.vm import evaluate
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode import double_prec, heritage, known_bits, mba, rebuild, rules
from ouroboros.passes.pcode import simplify as simplify_module
from ouroboros.passes.pcode.lift import module_of
from ouroboros.passes.pcode.rebuild import lay_out
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.roads import DEFAULT_PASSES

pytestmark = pytest.mark.skipif(
    native.twin("lift") is None or native.twin("simplify") is None,
    reason="the compiled twins are not built",
)

# The passes that go on from a function the twins hold, in the order the pipeline runs them.
HOLDING = ("heritage", "double_prec", "mba", "known_bits")
SIMPLIFY = simplify_module.GROUP
# The stops of the twin of `heritage` after which its next step is a `simplify`: the
# function is promoted, its calls are cut down, its stack guard's check is taken out,
# and its frame is recovered. `heritage_steps` of `tests/support.py` lists the steps.
BEFORE_A_SIMPLIFY = (5, 7, 10, 12)
# What is asked of a function the twins hold: the rule groups, and whether `simplify`
# also looks at what is left for the folds. Those of `heritage`, of `double_prec` and of
# `mba` are among them.
ASKED = (
    ((SIMPLIFY,), False),
    ((SIMPLIFY, double_prec.GROUP), False),
    ((SIMPLIFY, known_bits.GROUP, mba.GROUP), True),
)


def twin() -> Any:
    compiled = native.twin("simplify")
    assert compiled is not None
    return compiled


def spaces_of(analysis: Analysis) -> list[str]:
    return [space.name for space in analysis.language.spaces]


def laid_out(analysis: Analysis, entry: int, held: Any) -> ModuleOp:
    """The function the twins hold as `held`, made of xDSL objects."""
    module = module_of(analysis.program, entry, Region())
    rebuild.build(body_of(module), held.numbers(), spaces_of(analysis))
    return module


class Looks:
    """A pass that changes nothing, and notes whether the twins hold the function it gets."""

    name = "looks"

    def __init__(self, seen: list[bool]) -> None:
        self.seen = seen

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        self.seen.append(context.held is not None)
        # What the pass before left at rest is handed on, as if this pass were not there.
        context.left_at_rest = context.found_at_rest


class TakesHeld(Looks):
    takes_held = True


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Two passes for a pipeline to run by name, and what they saw.

    `takes` goes on from a function the twins hold and `plain` does not say that it
    does. The list has, for each time either ran, whether the function was held then.
    """
    seen: list[bool] = []
    looking = {"plain": Looks(seen), "takes": TakesHeld(seen)}
    get = type(registry).get

    def found(self: Any, kind: str, name: str) -> Any:
        return looking[name] if kind == "passes" and name in looking else get(self, kind, name)

    monkeypatch.setattr(type(registry), "get", found)
    return seen


# `return (unsigned __int128)a * b / 3;` as gcc writes it, which rules of `double_prec` fit.
THIRD = (
    "49b8abaaaaaaaaaaaaaa4889f848f7e64889c14889c64801d14883d1004889c849f7e0"
    "4889d04883e2fe48d1e84801c24889f04829d14829c849f7e0c3"
)


def functions(scratch: Path, whole_corpus: bool = False) -> Iterator[tuple[Analysis, int]]:
    """`corpus_functions`, but for those the twins leave to the Python and so do not hold;
    and a function by hand for the rules of `double_prec`."""
    for analysis, entry in corpus_functions(scratch, whole_corpus):
        if not left_to_python(analysis, entry):
            yield analysis, entry
    with by_hand(scratch / "third", THIRD) as analysis:
        yield analysis, BASE


Left = tuple[Any, dict[str, Any], frozenset[str]]


def left_by(analysis: Analysis, entry: int, passes: tuple[str, ...], hold: bool) -> Left:
    """What `passes` leave of the function at `entry`: its shape, what was noted of it,
    and what the last pass left at rest.

    With `hold` the twins hold the function for as long as the passes let them. Without,
    it is laid out before the first pass runs, as every function was before any was held.
    """
    context = FunctionContext(analysis, entry)
    pipeline = PassPipeline(passes=passes)
    module = pipeline.begin(context, hold=hold)
    assert hold or context.held is None
    pipeline.run_passes(module, context)
    assert context.held is None
    return shape_of(module), context.notes, context.left_at_rest


def test_the_passes_that_go_on_from_a_held_function_come_first() -> None:
    """They are the ones the tests below hold to a function laid out."""
    passes = {name: registry.get("passes", name) for name in DEFAULT_PASSES}
    takes = [name for name in passes if isinstance(passes[name], HeldPass)]
    assert tuple(takes) == HOLDING == DEFAULT_PASSES[: len(HOLDING)]
    assert [name for name in passes if isinstance(passes[name], StartingPass)] == takes[:1]


def test_each_pass_leaves_of_a_held_function_what_it_leaves_of_one_laid_out(
    tmp_path: Path, seen: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every function of the corpus, after each of the passes that go on from a held one."""
    fits: Counter[bool | None] = Counter()
    asked = double_prec.held_fits

    def counted(held: Any, groups: tuple[str, ...]) -> bool | None:
        answer = asked(held, groups)
        fits[answer] += 1
        return answer

    monkeypatch.setattr(double_prec, "held_fits", counted)
    # How often `settle` had the twin simplify and look, by the door it asked through.
    looks: Counter[str] = Counter()
    written_out, held_as_it_is = known_bits.simplify_and_look, known_bits.simplify_held

    def looked(region: Region, groups: tuple[str, ...]) -> int:
        looks["written out"] += 1
        return written_out(region, groups)

    def looked_at_held(held: Any, groups: tuple[str, ...], look: bool = False) -> Any:
        answer = held_as_it_is(held, groups, look)
        looks["held"] += answer is not None
        return answer

    monkeypatch.setattr(known_bits, "simplify_and_look", looked)
    monkeypatch.setattr(known_bits, "simplify_held", looked_at_held)
    met = 0
    still_held: Counter[str] = Counter()
    faults = twin().held_counts()[2]
    for analysis, entry in functions(tmp_path, whole_corpus=True):
        met += 1
        for upto, last in enumerate(HOLDING, 1):
            # The pass that looks comes last, and sees how the passes before it left it.
            passes = (*HOLDING[:upto], "takes")
            seen.clear()
            looks.clear()
            laid = left_by(analysis, entry, passes, hold=False)
            assert seen == [False] and not looks["held"]
            by_the_other_door = looks["written out"]
            looks.clear()
            held = left_by(analysis, entry, passes, hold=True)
            assert held == laid, (analysis.program.path.parent.name, hex(entry), last)
            # What the twin saw of the function it holds is not looked for again once
            # the function is laid out.
            assert looks["written out"] + looks["held"] == by_the_other_door, hex(entry)
            still_held[last] += seen[-1]
    assert twin().held_counts()[2] == faults, "a twin failed and left it to the Python"
    # The twins lift every function and hold it; few have a rule of `double_prec` that
    # fits, and `simplify` is then asked of what is held; and `mba` lays a function
    # out where a fold has something to look at, and leaves it held where none has.
    assert still_held["heritage"] == still_held["double_prec"] == met > 580, still_held
    assert fits[True] and fits[False] > 580 and not fits[None], fits
    assert 0 < still_held["mba"] < met, still_held
    assert still_held["known_bits"] == still_held["mba"], still_held


def test_the_twin_answers_of_a_function_it_holds_what_it_answers_of_one_written_for_it(
    tmp_path: Path,
) -> None:
    """Whether a rule fits is what the Python finds, and `simplify` is the same by either door.

    Each function of the corpus is taken as the twin of `heritage` has it before each
    `simplify`, when there is the most left to do.
    """
    compiled = twin()
    met: Counter[str] = Counter()
    for analysis, entry in functions(tmp_path, whole_corpus=True):
        for stop in BEFORE_A_SIMPLIFY:
            made = heritage.lift_by_twin(analysis, entry, upto=stop, hold=True)
            assert made is not None, hex(entry)
            held = made[1]
            for groups, look in ASKED:
                where = (analysis.program.path.parent.name, hex(entry), stop, groups)
                told = simplify_module._told(groups)
                assert told is not None
                theirs = laid_out(analysis, entry, held)
                before = shape_of(theirs)
                fits = rules.any_fits(body_of(theirs), groups)
                assert held.fits(told, evaluate) is fits, where
                met["a rule fits" if fits else "no rule fits"] += 1
                # The door a function written out is simplified through, which the
                # tests of that twin hold to the Python.
                step = simplify_module._AND_LOOK if look else simplify_module._WHOLE
                described = compiled.simplify_counts()[0]
                wanted = simplify_module._run(body_of(theirs), groups, step)
                assert compiled.simplify_counts()[0] == described + 1, where
                answered, left = held.simplified(told, look, evaluate)
                assert answered == wanted, where
                after = shape_of(theirs)
                assert shape_of(laid_out(analysis, entry, left)) == after, where
                met["changed" if after != before else "left as it was"] += 1
                met["something left to fold"] += look and wanted < known_bits.NOTHING_TO_FOLD
    # Both answers of each question are met, of functions with much to do and with little.
    assert all(met[name] > 100 for name in ("a rule fits", "no rule fits")), met
    assert all(met[name] > 100 for name in ("changed", "left as it was")), met
    assert met["something left to fold"] > 10, met


def test_the_pipeline_lays_a_held_function_out_for_whoever_needs_the_objects(
    tmp_path: Path, seen: list[bool]
) -> None:
    def held_when(*passes: str, debug: bool = False) -> list[bool]:
        """Whether each pass that looks found the function held, in the order they ran."""
        seen.clear()
        context = FunctionContext(analysis, entry)
        pipeline = PassPipeline(passes=passes, debug=debug)
        pipeline.run_passes(pipeline.begin(context, hold=True), context)
        return list(seen)

    for analysis, entry in functions(tmp_path):
        context = FunctionContext(analysis, entry)
        pipeline = PassPipeline(passes=("heritage",))
        # Asked to, `begin` leaves the function with the twins, and the module empty.
        module = pipeline.begin(context, hold=True)
        assert context.held is not None and not body_of(module).blocks
        # The passes done, whoever reads the module finds the function in it.
        pipeline.run_passes(module, context)
        assert context.held is None and body_of(module).blocks
        wanted = shape_of(module)
        # Not asked to, `begin` lays it out itself.
        context = FunctionContext(analysis, entry)
        module = pipeline.begin(context)
        assert context.held is None and shape_of(module) == wanted

        assert held_when("heritage", "takes") == [True]
        assert held_when("heritage", "plain") == [False]
        # A function laid out for one pass is held no more, whoever comes after it.
        assert held_when("heritage", "takes", "plain", "takes") == [True, False, False]
        # Where every pass's work is checked, it is checked on the objects.
        assert held_when("heritage", "takes", "takes", debug=True) == [False, False]
        # The pipeline has the twins hold what it decompiles, and asks them of it.
        answered = twin().held_counts()[0]
        PassPipeline().compute(analysis, entry)
        assert twin().held_counts()[0] > answered
    # A module nothing is held of is not looked at, whatever it holds.
    lay_out(ModuleOp([]), FunctionContext(cast("Any", None), 0))


@pytest.mark.parametrize(
    ("owner", "name"),
    [(double_prec, "held_fits"), (double_prec, "simplify_held"), (known_bits, "simplify_held")],
    ids=["whether a rule fits", "simplify for double_prec", "simplify for settle"],
)
def test_what_the_twin_leaves_of_a_held_function_the_python_does_on_the_objects(
    owner: Any, name: str, tmp_path: Path, seen: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    passes = (*HOLDING, "takes")
    left: list[str] = []
    for analysis, entry in functions(tmp_path):
        laid = left_by(analysis, entry, passes, hold=False)
        seen.clear()
        with monkeypatch.context() as patch:
            # The twin gives no answer, as when a rule was added that it knows nothing of.
            patch.setattr(owner, name, lambda *_, **__: left.append(name))
            assert left_by(analysis, entry, passes, hold=True) == laid, hex(entry)
        # A function that was laid out is held no more, so a later pass does not ask.
        assert seen == [False] or owner.simplify_held is double_prec.simplify_held, hex(entry)
    # Some function of these has a rule of `double_prec` that fits, so each is asked.
    assert left


class Answers:
    """What stands for a function the twins hold, of which `simplify` answers as it is told."""

    def __init__(self, answer: int) -> None:
        self.answer = answer
        self.asked = 0

    def simplified(self, told: Any, look: bool, evaluate: Any) -> tuple[int, Answers]:
        self.asked += 1
        return self.answer, self


@pytest.mark.parametrize("rested", [0, simplify_module.RESTED])
def test_a_held_function_is_said_to_be_at_rest_only_when_simplify_came_to_rest(
    rested: int,
) -> None:
    """No fold has anything to look at, so the function stays with the twins either way."""
    held = Answers(known_bits.NOTHING_TO_FOLD | rested)
    context = FunctionContext(cast("Any", None), 0, held=held)
    module = ModuleOp([])
    assert known_bits.settle_held(module, context, (SIMPLIFY,)) is bool(rested)
    settled = frozenset((SIMPLIFY, known_bits.GROUP, mba.GROUP, known_bits.FOLDS))
    registry.get("passes", "mba").apply(module, context)
    assert context.left_at_rest == (settled if rested else frozenset())
    assert context.held is held and held.asked == 2
    # Told that all of it is at rest, `known_bits` asks nothing more of the function.
    context.found_at_rest = settled
    registry.get("passes", "known_bits").apply(module, context)
    assert context.left_at_rest == settled and context.held is held and held.asked == 2
    # Told less, it has `simplify` look again.
    context.found_at_rest = settled - {known_bits.FOLDS}
    registry.get("passes", "known_bits").apply(module, context)
    assert context.held is held and held.asked == 3


def test_a_held_function_nobody_says_is_at_rest_is_simplified_unasked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`double_prec` asks whether a rule of its own fits only of a function at rest."""
    doubling = registry.get("passes", "double_prec")
    asked: list[Any] = []
    monkeypatch.setattr(double_prec, "held_fits", lambda *_: asked.append(1))
    for analysis, entry in functions(tmp_path):
        # The function before its first `simplify`: there is much left to do.
        made = heritage.lift_by_twin(analysis, entry, upto=BEFORE_A_SIMPLIFY[0], hold=True)
        assert made is not None
        held = made[1]
        ours = FunctionContext(analysis, entry, held=held)
        module = module_of(analysis.program, entry, Region())
        doubling.apply(module, ours)
        assert not asked and ours.held is not None and ours.held is not held
        lay_out(module, ours)
        theirs = FunctionContext(analysis, entry)
        other = laid_out(analysis, entry, held)
        before = shape_of(other)
        doubling.apply(other, theirs)
        assert shape_of(module) == shape_of(other) != before, hex(entry)
