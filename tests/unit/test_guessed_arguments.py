"""What a call whose callee is not known is thought to pass, beside what is left behind."""

from __future__ import annotations

import pytest
from tests.unit.test_reals import LINUX, RDI, RSI, SUM, answering, back, call, function

from ouroboros.dialects.pcode import CallOp, UndefOp
from ouroboros.passes.pcode.pairs import find_pairs
from ouroboros.passes.pcode.prototype import AS_SET, EXACTLY, Called, trim_calls

NOTHING = '%nothing = "pcode.undef"() : () -> i64\n'


@pytest.mark.parametrize("way", [EXACTLY, AS_SET])
def test_what_a_call_left_in_a_register_is_no_argument_by_a_guess(way: int) -> None:
    first = call("nothing", "nothing", "nothing", "nothing").replace("%a, %b", "%c, %d, %left")
    first = first.replace("-> (i64, i64)", "-> (i64, i64, i64)")
    region = function(SUM + NOTHING + first + call("left", "n", "nothing", "nothing") + back("a"))
    targets = trim_calls(region, answering(Called(None, way, 2, 0)), [RDI, RSI], how=LINUX)
    before, after = (op for op in region.walk() if isinstance(op, CallOp))
    assert len(after.arguments) == 2 and after.arguments[1].name_hint == "n"
    # Only a callee known to take it says that the call before gives it.
    known = way == EXACTLY
    assert (after.arguments[0] is before.results[2]) == known
    assert isinstance(after.arguments[0].owner, UndefOp) != known
    assert find_pairs(region, targets) == ([4096] if known else [])


def test_a_call_passes_nothing_in_registers_where_the_convention_has_none_for_it() -> None:
    """32-bit x86 passes all on the stack, and gives back in two registers all the same."""
    text = call("nothing", "nothing", "nothing", "nothing").replace("%a, %b", "%a, %b, %c")
    text = text.replace("-> (i64, i64)", "-> (i64, i64, i64)")
    region = function(NOTHING + text + back("a"))
    trim_calls(region, answering(Called("__udivti3", EXACTLY, 2, 0)), [])
    assert [len(op.operands) for op in region.walk() if op.name == "high.call"] == [0]
