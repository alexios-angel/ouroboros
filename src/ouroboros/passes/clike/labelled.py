"""Writes each jump forward as a way out of a block with a name, for a language of C's family
that has `break name;` and no `goto`: Java, JavaScript, Rust.

    while (t) {                     L1: {
        if (u) goto L1;                 while (t) {
        a;                                  if (u) break L1;
    }                                       a;
    b;                                  }
    L1:                                 b;
    c;                              }
                                    c;

Every `goto` that is left of a function goes to a label further down, in a block that the
`goto` stands in (`structure.py`), so what lies between the two can always be put in a block.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Region
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import PluginError, register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.statements import onward
from ouroboros.passes.context import FunctionContext


def enclosed(label: clike.LabelOp, jumps: list[clike.GotoOp]) -> None:
    """Put what stands before `label`, from the first statement with a jump to it, in a block
    of its name. A label nothing jumps to goes away."""
    block = label.parent_block()
    assert block is not None
    before = list(block.ops)[: list(block.ops).index(label)]
    holds = [next((at for at, op in enumerate(before) if op.is_ancestor(j)), None) for j in jumps]
    if None in holds:
        raise PluginError("a jump goes into a block, which only `goto` can do")
    if holds:
        inside = before[min(at for at in holds if at is not None) :]
        for statement in inside:
            statement.detach()
        name = {"label": label.label}
        block.insert_op_before(
            clike.LabelledOp(properties=name, regions=[Region(Block(inside))]), label
        )
    for jump in jumps:
        Rewriter.replace_op(jump, clike.BreakOp(properties={"label": label.label}))
    Rewriter.erase_op(label)


@register_pass
class Labelled:
    """Has a named block in the place of each label, and a `break` in that of each `goto`.
    It goes after the passes that look for ways out of a loop."""

    name = "labelled"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        if not onward(module):
            raise PluginError("a jump goes back, or to an address, which only `goto` can do")
        jumps: dict[str, list[clike.GotoOp]] = {}
        for op in list(module.walk()):
            if isinstance(op, clike.GotoOp):
                jumps.setdefault(op.label.data, []).append(op)
            elif isinstance(op, clike.LabelOp):
                enclosed(op, jumps.pop(op.label.data, []))
