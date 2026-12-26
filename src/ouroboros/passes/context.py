"""What a pass is told about the function it is working on."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from xdsl.dialects import func
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Operation, Region

from ouroboros.analysis.session import Analysis
from ouroboros.passes.pcode import flat


@dataclass(slots=True)
class FunctionContext:
    analysis: Analysis
    # The address of the function.
    entry: int
    # Settings from the pipeline's configuration, by pass name.
    options: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The version of the output language asked for; empty means its default.
    version: str = ""
    # Things a pass found that a later one, or the emitter, wants to know.
    notes: dict[str, Any] = field(default_factory=dict)
    # What the pass before this one left with nothing more to do, by name: rule groups
    # none of whose rules has anything to say of the function, and steps that would
    # change nothing. A pass that would only run those again need not. It is true of
    # the function exactly as that pass left it, so only the pipeline hands it over.
    found_at_rest: frozenset[str] = frozenset()
    # The same, said by the pass that is running for the one after it.
    left_at_rest: frozenset[str] = frozenset()
    # Whether the pass that runs first made the function itself, further along than
    # lifting leaves it. It says so for its own `apply`, which goes on from there.
    begun: bool = False
    # The function, while the compiled twins hold it from one pass to the next: written
    # out as numbers, with no xDSL object made for it, and the module's body empty. A
    # pass that says `takes_held` asks for it as it is, and lays it out with `laid_out`
    # where it needs the objects. Before any other pass the pipeline lays it out.
    held: Any = None


def body_of(module: ModuleOp) -> Region:
    """The body of the one function a module holds."""
    function = next(op for op in module.ops if isinstance(op, func.FuncOp))
    return function.body


def lay_out(module: ModuleOp, context: FunctionContext) -> None:
    """Make the xDSL objects of a function the compiled twins still hold.

    It is then held no more. A module nothing is held of is not looked at: it need not
    be one function, as a front end for another kind of program makes its own.
    """
    held, context.held = context.held, None
    if held is not None:
        spaces = [space.name for space in context.analysis.language.spaces]
        flat.build(body_of(module), held.numbers(), spaces)


def laid_out(module: ModuleOp, context: FunctionContext) -> Region:
    """The body of the one function a module holds, as xDSL objects."""
    lay_out(module, context)
    return body_of(module)


def ops_of(region: Region) -> list[Operation]:
    """Every operation in `region`, in the order `Region.walk()` gives them.

    An operation comes before the ones in its own regions. xDSL's walk hands each
    operation up through a generator for every level it is nested at; a function is
    walked many times over, and a list made in one go costs a third of that.
    """
    found: list[Operation] = []

    def visit(region: Region) -> None:
        for block in region.blocks:
            op = block.first_op
            while op is not None:
                found.append(op)
                for inner in op.regions:
                    visit(inner)
                op = op.next_op

    visit(region)
    return found
