"""What the operations of the `clike` dialect say they are, which the passes go by."""

from __future__ import annotations

import pytest
from xdsl.ir import Block, Operation, Region

from ouroboros.dialects import clike, cs
from ouroboros.passes.clike.statements import holds_statements

KINDS = (clike.Variable, clike.Statement, clike.Plain, clike.Effect)
# These are of no such kind: a function, the end of an expression, an effect only one side
# of which is worked out, and what stands only where a variable starts or has no name.
NONE = {
    clike.FuncOp,
    clike.YieldOp,
    clike.ChooseOp,
    clike.ListOp,
    clike.UndefinedOp,
    clike.CompoundOp,
}


@pytest.mark.parametrize("made", [*clike.CLike.operations, *cs.CS.operations])
def test_an_operation_says_what_kind_it_is(made: type[Operation]) -> None:
    """One added without saying so would be passed over by every pass that asks."""
    assert sum(issubclass(made, kind) for kind in KINDS) == (made not in NONE)


def test_the_regions_of_a_statement_that_hold_statements() -> None:
    held: dict[type[clike.Nest], tuple[int, list[int]]] = {
        clike.IfOp: (3, [1, 2]),
        clike.WhileOp: (2, [1]),
        clike.DoOp: (2, [0]),
        clike.ForOp: (4, [3]),
        clike.SwitchOp: (4, [1, 2, 3]),
        clike.LabelledOp: (1, [0]),
    }
    for made, (count, bodies) in held.items():
        regions = [Region(Block()) for _ in range(count)]
        parts = [*regions[:2], regions[2:]] if made is clike.SwitchOp else regions
        op = made(regions=parts)
        assert [region for region in regions if holds_statements(region.block)] == [
            regions[at] for at in bodies
        ]
        assert list(op.bodies) == [regions[at] for at in bodies]
    assert set(held) == {op for op in clike.CLike.operations if issubclass(op, clike.Nest)}
