"""Value sets: what each register and frame slot can hold, without following paths.

`jump_targets` is what the analyzers ask: where the computed jumps of a function can go.
The solving is compiled (the crate `crates/ouro-analysis`). Here stands what a solve is
told of the language and its convention, and what it asks of the program.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ouroboros import _ouro
from ouroboros.symbolic.summaries import SUMMARIES

if TYPE_CHECKING:
    from ouroboros.analysis.dataflow.graph import Graph
    from ouroboros.analysis.session import Analysis

# A place: its space, its offset in that space and its size in bytes.
Key = tuple[int, int, int]


class Known:
    """What a solve is told of the language and its convention, and asks of the program."""

    def __init__(self, analysis: Analysis) -> None:
        self.analysis = analysis
        language = analysis.language
        self.ram = language.default_space.index
        self.pointer = 8 * language.default_space.size
        conventions = analysis.conventions
        found = language.register(conventions.stack_pointer)
        assert found is not None
        self.sp: Key = found
        default = conventions.default
        # In one order each time: a solve lists what it finds in the order it is told of it.
        names = [*sorted(default.killed_by_call), *default.integer_arguments]
        if default.integer_result:
            names.append(default.integer_result)
        self.killed: list[Key] = [place for name in names if (place := language.register(name))]
        self.extra_pop = default.extra_pop or 0
        # For each space, whether its numbers have their highest byte first.
        self.bigendian = [space.bigendian for space in language.spaces]

    def fixed(self, address: int, size: int) -> int | None:
        """The number the file fixes for `size` bytes at `address` the program cannot change."""
        program = self.analysis.program
        segment = program.segment_at(address)
        if segment is None or segment.writable:
            return None
        data = program.read(address, size)
        if len(data) != size:
            return None
        return int.from_bytes(data, "big" if self.analysis.language.bigendian else "little")

    def leaves_memory(self, address: int) -> bool:
        """Whether the function at `address` is a library function known not to write memory."""
        function = self.analysis.program.function_at(address)
        known = SUMMARIES.get(function.thunk or "") if function is not None else None
        return known is not None and not known.writes_memory


def jump_targets(analysis: Analysis, graph: Graph) -> dict[int, list[int]]:
    """For each computed jump of the function, every address it can go to, where known."""
    nodes = [(label, node.ops, node.successors) for label, node in graph.nodes.items()]
    jumps, _ = _ouro.value_sets(nodes, graph.entry, Known(analysis), states=False)
    program = analysis.program
    found: dict[int, list[int]] = {}
    for address, targets in jumps:
        # Only code can be jumped to; a slot the loader fills in at run time
        # holds something else in the file.
        segments = [program.segment_at(target) for target in targets]
        if all(segment is not None and segment.executable for segment in segments):
            found[address] = targets
    return found
