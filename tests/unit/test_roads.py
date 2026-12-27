"""The passes each output is given: its road, as data."""

from __future__ import annotations

import pytest

from ouroboros.core.interfaces import CodeEmitter, Road
from ouroboros.core.registry import registry
from ouroboros.passes.roads import ABSTRACT_PASSES, DEFAULT_PASSES, HIGH_PASSES


def test_a_road_puts_its_passes_in_place_of_those_named_and_after_them() -> None:
    road = Road(instead={"b": ("b", "x"), "c": ("y", "c"), "d": ()}, after=("t", "u", "t"))
    assert road.steps(("a", "b", "c", "d", "e")) == ("a", "b", "x", "y", "c", "e", "t", "u", "t")
    # What it has in place of a pass that is not named is not put in.
    assert road.steps(("a",)) == ("a", "t", "u", "t")
    # One of its own that is named as well runs once, where it was named or after them all.
    assert road.steps(("x", "b", "u")) == ("x", "b", "t", "u", "t")
    # What was named twice was asked for twice.
    assert road.steps(("a", "a")) == ("a", "a", "t", "u", "t")
    assert Road().steps(("b", "a", "b")) == ("b", "a", "b")


def test_an_option_the_user_gives_comes_before_the_roads() -> None:
    road = Road(options={"types": {"structures": True, "arrays": True}})
    told = {"types": {"structures": False}, "mba": {"variables": 3}}
    assert road.given({}) == {"types": {"structures": True, "arrays": True}}
    assert road.given(told) == {
        "types": {"structures": False, "arrays": True},
        "mba": {"variables": 3},
    }
    assert told["types"] == {"structures": False}


@pytest.mark.parametrize("emitter", registry.all("emitters"), ids=lambda one: one.name)
def test_an_emitters_road_names_passes_there_are(emitter: CodeEmitter) -> None:
    road, known = emitter.road, set(registry.names("passes"))
    named = {name for put in road.instead.values() for name in put} | set(road.after)
    assert named | set(road.instead) <= known
    assert set(road.options) <= known


def test_the_lists_written_out_whole_keep_one_order() -> None:
    """The abstract output has every pass the high one has, in the same order."""
    left = iter(ABSTRACT_PASSES)
    assert all(name in left for name in HIGH_PASSES)
    assert not set(DEFAULT_PASSES) & set(ABSTRACT_PASSES)


def test_the_ir_of_every_front_end_can_be_printed() -> None:
    gives = {registry.get("frontends", name).gives for name in registry.names("frontends")}
    assert gives <= set(registry.get("emitters", "mlir").reads)
