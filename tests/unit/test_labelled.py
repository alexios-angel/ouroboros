"""A jump forward written as a way out of a block with a name."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

import pytest
from tests.unit.test_clike_passes import Built
from tests.unit.test_clike_structure import form
from xdsl.dialects.builtin import ModuleOp

from ouroboros.core.registry import PluginError
from ouroboros.dialects import clike
from ouroboros.passes.clike.labelled import Labelled
from ouroboros.passes.clike.statements import jumps, target


def work(f: Built) -> None:
    f.statement(f.const(1))


def leap(f: Built, label: str) -> None:
    """`if (1) goto label;`."""
    with f.branch(f.const(1)):
        f.leap(label)


def labelled(f: Built) -> str:
    module = ModuleOp([f.function])
    Labelled().apply(module, cast(Any, None))
    module.verify()
    return form(f.body)


def out_of_a_loop(f: Built) -> None:
    work(f)
    with f.loop(f.const(1)):
        leap(f, "L1")
        work(f)
    work(f)
    f.label("L1")
    f.returning()


def from_two_places(f: Built) -> None:
    leap(f, "L1")
    work(f)
    leap(f, "L1")
    work(f)
    f.label("L1")
    f.returning()


def across(f: Built) -> None:
    """Each jump goes over the other or its label."""
    leap(f, "L1")
    leap(f, "L2")
    work(f)
    f.label("L1")
    work(f)
    f.label("L2")
    f.returning()


def within_a_loop(f: Built) -> None:
    with f.loop(f.const(1)):
        leap(f, "L1")
        work(f)
        f.label("L1")
        work(f)
    f.returning()


def unused(f: Built) -> None:
    work(f)
    f.label("L1")
    f.returning()


LEAP = "if t {break L1}"


@pytest.mark.parametrize(
    ("build", "wanted"),
    [
        (out_of_a_loop, f". L1: {{while {{{LEAP} .}} .}} return"),
        (from_two_places, f"L1: {{{LEAP} . {LEAP} .}} return"),
        (across, f"L2: {{L1: {{{LEAP} if t {{break L2}} .}} .}} return"),
        (within_a_loop, f"while {{L1: {{{LEAP} .}} .}} return"),
        (unused, ". return"),
    ],
)
def test_what_a_jump_passes_is_a_block_that_it_leaves(
    build: Callable[[Built], None], wanted: str
) -> None:
    f = Built()
    build(f)
    assert labelled(f) == wanted


def test_what_only_goto_can_do_is_refused() -> None:
    back, into, somewhere = Built(), Built(), Built()
    back.label("L1")
    work(back)
    back.leap("L1")
    into.leap("L1")
    with into.branch(into.const(1)):
        into.label("L1")
    somewhere.leap("", somewhere.const(8))
    for f, why in ((back, "goes back"), (into, "goes into a block"), (somewhere, "to an address")):
        with pytest.raises(PluginError, match=why):
            labelled(f)


def test_a_break_with_a_name_leaves_the_block_of_that_name() -> None:
    """The loop it stands in is left on the way, and is not what it ends."""
    f = Built()
    with f.loop(f.const(1)):
        f.jump(clike.BreakOp)
        leap(f, "L1")
        work(f)
    f.label("L1")
    labelled(f)
    block = f.body.first_op
    assert isinstance(block, clike.LabelledOp)
    loop = block.body.block.first_op
    assert isinstance(loop, clike.WhileOp)
    plain, named = (op for op in f.function.walk() if isinstance(op, clike.BreakOp))
    assert jumps(loop, clike.BreakOp) == [plain]
    assert target(named) is block


def test_a_break_may_leave_several_named_blocks_at_once() -> None:
    f = Built()
    across(f)
    labelled(f)
    for op in f.function.walk():
        if isinstance(op, clike.BreakOp):
            left = target(op)
            assert isinstance(left, clike.LabelledOp) and left.label == op.label
