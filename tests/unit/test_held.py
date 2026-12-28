"""A function that is held as numbers from one pass to the next, against one laid out.

The pass that lifts a function may leave it as the numbers it is written in, and each pass
after it that says `takes_held` goes on from there. Whatever such a pass does to a
function that is held, it must leave what it leaves of one made of xDSL objects: one
function once it is laid out, the same notes, and the same word of what is at rest.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from tests.support import corpus_functions, shape_of
from tests.unit.test_lift_twin import BASE, by_hand
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Region

from ouroboros import _ouro
from ouroboros.analysis.session import Analysis
from ouroboros.core.interfaces import HeldPass, StartingPass
from ouroboros.core.registry import registry
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode import double_prec, heritage, known_bits, mba, rebuild
from ouroboros.passes.pcode import simplify as simplify_module
from ouroboros.passes.pcode.lift import module_of
from ouroboros.passes.pcode.rebuild import lay_out
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.roads import DEFAULT_PASSES

# The passes that go on from a function that is held, in the order the pipeline runs them.
HOLDING = ("heritage", "double_prec", "mba", "known_bits")
SIMPLIFY = simplify_module.GROUP
# The stops of the twin of `heritage` after which its next step is a `simplify`: the
# function is promoted, its calls are cut down, its stack guard's check is taken out,
# and its frame is recovered. `heritage_steps` of `tests/support.py` lists the steps.
BEFORE_A_SIMPLIFY = (5, 7, 10, 12)
# What is asked of a function that is held: the rule groups, and whether `simplify`
# also looks at what is left for the folds. Those of `heritage`, of `double_prec` and of
# `mba` are among them.
ASKED = (
    ((SIMPLIFY,), False),
    ((SIMPLIFY, double_prec.GROUP), False),
    ((SIMPLIFY, known_bits.GROUP, mba.GROUP), True),
)


def spaces_of(analysis: Analysis) -> list[str]:
    return [space.name for space in analysis.language.spaces]


def laid_out(analysis: Analysis, entry: int, held: Any) -> ModuleOp:
    """The function that is held as `held`, made of xDSL objects."""
    module = module_of(analysis.program, entry, Region())
    rebuild.build(body_of(module), held.numbers(), spaces_of(analysis))
    return module


class Looks:
    """A pass that changes nothing, and notes whether the function it gets is held."""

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

    `takes` goes on from a function that is held and `plain` does not say that it does.
    The list has, for each time either ran, whether the function was held then.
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
    """`corpus_functions`, and a function by hand for the rules of `double_prec`."""
    yield from corpus_functions(scratch, whole_corpus)
    with by_hand(scratch / "third", THIRD) as analysis:
        yield analysis, BASE


Left = tuple[Any, dict[str, Any], frozenset[str]]


def left_by(analysis: Analysis, entry: int, passes: tuple[str, ...], hold: bool) -> Left:
    """What `passes` leave of the function at `entry`: its shape, what was noted of it,
    and what the last pass left at rest.

    With `hold` the function is held for as long as the passes let it be. Without, it is
    laid out before the first pass runs, as every function was before any was held.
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
    fits: Counter[bool] = Counter()
    # How often `settle` had the function simplified and looked at, by the door it asked.
    looks: Counter[str] = Counter()
    asked, simplified = _ouro.Held.fits, _ouro.Held.simplified
    written_out = known_bits.simplify_and_look

    def counted(held: _ouro.Held, groups: tuple[str, ...]) -> bool:
        answer = asked(held, groups)
        fits[answer] += 1
        return answer

    def looked(region: Region, groups: tuple[str, ...], variables: int = 0) -> int:
        looks["written out"] += 1
        return written_out(region, groups, variables)

    def looked_at_held(
        held: _ouro.Held, groups: tuple[str, ...], look: bool = False, variables: int = 0
    ) -> tuple[int, _ouro.Held]:
        looks["held"] += look
        return simplified(held, groups, look, variables)

    monkeypatch.setattr(_ouro.Held, "fits", counted)
    monkeypatch.setattr(_ouro.Held, "simplified", looked_at_held)
    monkeypatch.setattr(known_bits, "simplify_and_look", looked)
    met = 0
    still_held: Counter[str] = Counter()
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
            # What was seen of the function while it was held is not looked for again
            # once it is laid out.
            assert looks["written out"] + looks["held"] == by_the_other_door, hex(entry)
            still_held[last] += seen[-1]
    # Every function is held once it is lifted; few have a rule of `double_prec` that
    # fits, and `simplify` is then asked of what is held; and `mba` lays a function
    # out where a fold has something to look at, and leaves it held where none has.
    assert still_held["heritage"] == still_held["double_prec"] == met > 580, still_held
    assert fits[True] and fits[False] > 580, fits
    assert 0 < still_held["mba"] < met, still_held
    assert still_held["known_bits"] == still_held["mba"], still_held


def held_with_much_to_do(scratch: Path) -> Iterator[tuple[Analysis, int, _ouro.Held]]:
    """Each function of the corpus as the compiled `heritage` has it before each `simplify`."""
    for analysis, entry in functions(scratch, whole_corpus=True):
        for stop in BEFORE_A_SIMPLIFY:
            made = heritage.lift_by_twin(analysis, entry, upto=stop, hold=True)
            assert made is not None, hex(entry)
            yield analysis, entry, made["function"]


def test_a_rule_fits_a_held_function_where_the_rules_change_it(tmp_path: Path) -> None:
    met: Counter[bool] = Counter()
    for analysis, entry, held in held_with_much_to_do(tmp_path):
        for groups, _ in ASKED:
            fits = held.fits(groups, mba.VARIABLES)
            region = body_of(laid_out(analysis, entry, held))
            changed = simplify_module.run_step(region, 1, groups, mba.VARIABLES)
            assert fits is bool(changed), (hex(entry), groups)
            met[fits] += 1
    # Both answers are met, of functions with much to do and with little.
    assert met[True] > 100 and met[False] > 100, met


# The steps that do all of `simplify`, and all of it and look for what is left to fold.
STEPS = (simplify_module._WHOLE, simplify_module._AND_LOOK)


def test_simplify_leaves_of_a_held_function_what_it_leaves_of_one_laid_out(tmp_path: Path) -> None:
    """What it leaves of one laid out is held to what is recorded, by the tests of `simplify`."""
    met: Counter[str] = Counter()
    for analysis, entry, held in held_with_much_to_do(tmp_path):
        for groups, look in ASKED:
            module = laid_out(analysis, entry, held)
            before = shape_of(module)
            answered, left = held.simplified(groups, look, mba.VARIABLES)
            assert answered == simplify_module.run_step(
                body_of(module), STEPS[look], groups, mba.VARIABLES
            ), (hex(entry), groups)
            assert shape_of(laid_out(analysis, entry, left)) == shape_of(module), hex(entry)
            met["left as it was" if shape_of(module) == before else "changed"] += 1
            met["something left to fold"] += look and answered < known_bits.NOTHING_TO_FOLD
    assert met["changed"] > 100 and met["left as it was"] > 100, met
    assert met["something left to fold"] > 10, met


def test_the_pipeline_lays_a_held_function_out_for_whoever_needs_the_objects(
    tmp_path: Path, seen: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[_ouro.Held] = []
    simplified = _ouro.Held.simplified

    def counted(held: _ouro.Held, *given: Any, **named: Any) -> tuple[int, _ouro.Held]:
        asked.append(held)
        return simplified(held, *given, **named)

    monkeypatch.setattr(_ouro.Held, "simplified", counted)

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
        # Asked to, `begin` leaves the function held, and the module empty.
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
        # The pipeline holds what it decompiles, and asks of it as it is held.
        asked.clear()
        PassPipeline().compute(analysis, entry)
        assert asked
    # A module nothing is held of is not looked at, whatever it holds.
    lay_out(ModuleOp([]), FunctionContext(cast("Any", None), 0))


@pytest.mark.parametrize(
    ("name", "asks", "at_rest"),
    [
        ("fits", "double_prec", (SIMPLIFY,)),
        ("simplified", "double_prec", ()),
        ("simplified", "mba", ()),
    ],
    ids=["whether a rule fits", "simplify for double_prec", "simplify for settle"],
)
def test_a_held_function_is_as_it_was_where_a_pass_cannot_go_on(
    name: str, asks: str, at_rest: tuple[str, ...], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reason goes up to whoever runs the passes, and the function can be laid out."""

    def refuse(*_: Any, **__: Any) -> None:
        raise _ouro.IrError("no answer")

    for analysis, entry in functions(tmp_path):
        context = FunctionContext(analysis, entry)
        module = PassPipeline(passes=HOLDING[:1]).begin(context, hold=True)
        held = context.held
        assert held is not None
        wanted = shape_of(laid_out(analysis, entry, held))
        context.found_at_rest = frozenset(at_rest)
        with monkeypatch.context() as patch, pytest.raises(_ouro.IrError, match="no answer"):
            patch.setattr(_ouro.Held, name, refuse)
            registry.get("passes", asks).apply(module, context)
        assert context.held is held and not body_of(module).blocks
        lay_out(module, context)
        assert shape_of(module) == wanted, hex(entry)


class Answers:
    """What stands for a function that is held, of which `simplify` answers as it is told."""

    def __init__(self, answer: int) -> None:
        self.answer = answer
        self.asked = 0

    def simplified(self, groups: Any, look: bool, variables: int) -> tuple[int, Answers]:
        self.asked += 1
        return self.answer, self


@pytest.mark.parametrize("rested", [0, simplify_module.RESTED])
def test_a_held_function_is_said_to_be_at_rest_only_when_simplify_came_to_rest(
    rested: int,
) -> None:
    """No fold has anything to look at, so the function stays held either way."""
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
    monkeypatch.setattr(_ouro.Held, "fits", lambda *_: asked.append(1))
    for analysis, entry in functions(tmp_path):
        # The function before its first `simplify`: there is much left to do.
        made = heritage.lift_by_twin(analysis, entry, upto=BEFORE_A_SIMPLIFY[0], hold=True)
        assert made is not None
        held = made["function"]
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
