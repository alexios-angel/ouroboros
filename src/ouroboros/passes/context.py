"""What a pass is told about the function it is working on."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from xdsl.dialects import func
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Region

from ouroboros.analysis.session import Analysis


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


def body_of(module: ModuleOp) -> Region:
    """The body of the one function a module holds."""
    function = next(op for op in module.ops if isinstance(op, func.FuncOp))
    return function.body
