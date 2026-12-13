"""Constants and stack offsets, carried through a function.

A value is a number, or the stack pointer the function was entered with
plus a number. State is kept a byte at a time, so writing part of a
register spoils exactly the part written. Memory is followed where its
address is such a value: the function's own frame, and fixed addresses.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ouroboros.analysis.dataflow.engine import solve
from ouroboros.analysis.dataflow.graph import Graph, Node, Point
from ouroboros.emulation.vm import evaluate
from ouroboros.sleigh.types import (
    CALL,
    CALLIND,
    CALLOTHER,
    CONST_SPACE,
    LOAD,
    OPCODE_NUMBERS,
    STORE,
    RawPcodeOp,
    Varnode,
)

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis

# A value: (0, number) or (1, offset from the entry stack pointer).
Value = tuple[int, int]
# A byte of state: which byte of which value, and how many bytes that value has.
Byte = tuple[int, int, int, int]
# Where a byte lives: (space, offset) for registers, ("stack", offset), ("ram", address).
Key = tuple[int | str, int]
State = dict[Key, Byte]

STACK, RAM = "stack", "ram"
_ADD, _SUB, _COPY = OPCODE_NUMBERS["INT_ADD"], OPCODE_NUMBERS["INT_SUB"], OPCODE_NUMBERS["COPY"]


class Values:
    """Solves a function once; then answers what is known before any operation."""

    def __init__(self, analysis: Analysis, graph: Graph) -> None:
        self.analysis = analysis
        self.graph = graph
        language = analysis.language
        self.ram = language.default_space.index
        self.bigendian = language.bigendian
        conventions = analysis.conventions
        found = language.register(conventions.stack_pointer)
        assert found is not None, conventions.stack_pointer
        self.sp = Varnode(*found)
        default = conventions.default
        names = [*default.killed_by_call, *default.integer_arguments]
        if default.integer_result:
            names.append(default.integer_result)
        self.killed = [Varnode(*place) for name in names if (place := language.register(name))]
        self.extra_pop = default.extra_pop or 0
        start: State = {}
        self._write(start, self._keys(self.sp), (1, 0))
        self.before = solve(graph, start, self._node, self._join)

    # State

    def _keys(self, varnode: Varnode) -> list[Key]:
        """The cells of a register or of a fixed memory place, lowest byte of the value first."""
        space: int | str = RAM if varnode.space == self.ram else varnode.space
        keys: list[Key] = [(space, varnode.offset + index) for index in range(varnode.size)]
        bigendian = self.analysis.language.spaces[varnode.space].bigendian
        return keys[::-1] if bigendian else keys

    def _cells(self, address: Value, size: int) -> list[Key]:
        space = STACK if address[0] else RAM
        keys: list[Key] = [(space, address[1] + index) for index in range(size)]
        return keys[::-1] if self.bigendian else keys

    @staticmethod
    def _write(state: State, keys: list[Key], value: Value | None) -> None:
        for index, key in enumerate(keys):
            if value is None:
                state.pop(key, None)
            else:
                state[key] = (value[0], value[1], index, len(keys))

    def _read(self, state: State, keys: list[Key]) -> Value | None:
        parts = [state.get(key) for key in keys]
        if any(part is None for part in parts):
            if keys[0][0] == RAM:
                return self._initial(keys)
            return None
        size = len(keys)
        first = parts[0]
        assert first is not None
        if all(part == (first[0], first[1], index, size) for index, part in enumerate(parts)):
            return first[0], first[1]
        if any(part is None or part[0] for part in parts):
            return None
        total = 0
        for index, part in enumerate(parts):
            assert part is not None
            total |= (part[1] >> (8 * part[2]) & 0xFF) << (8 * index)
        return 0, total

    def _initial(self, keys: list[Key]) -> Value | None:
        """Fixed memory the function did not write: the file's bytes, if they cannot change."""
        low = min(key[1] for key in keys)
        program = self.analysis.program
        segment = program.segment_at(low)
        if segment is None or segment.writable:
            return None
        data = program.read(low, len(keys))
        if len(data) != len(keys):
            return None
        return 0, int.from_bytes(data, "big" if self.bigendian else "little")

    def value(self, state: State, varnode: Varnode) -> Value | None:
        if varnode.space == CONST_SPACE:
            return 0, varnode.offset
        return self._read(state, self._keys(varnode))

    @staticmethod
    def _join(a: State, b: State) -> State:
        return {key: byte for key, byte in a.items() if b.get(key) == byte}

    # Operations

    def step(self, state: State, op: RawPcodeOp) -> None:
        """Change `state` as one operation changes it."""
        code, out, inputs = op.opcode, op.output, op.inputs
        if code in (CALL, CALLIND):
            for varnode in self.killed:
                self._write(state, self._keys(varnode), None)
            for key in [key for key in state if key[0] == RAM]:
                del state[key]
            if self.extra_pop:
                now = self._read(state, self._keys(self.sp))
                after = None if now is None else (now[0], now[1] + self.extra_pop)
                self._write(state, self._keys(self.sp), after)
            return
        if code == STORE:
            address = self.value(state, inputs[1])
            if address is None:
                # Written who knows where. It is taken not to be this function's frame.
                for key in [key for key in state if key[0] == RAM]:
                    del state[key]
                return
            self._write(state, self._cells(address, inputs[2].size), self.value(state, inputs[2]))
            return
        if out is None:
            return
        found: Value | None = None
        if code == LOAD:
            address = self.value(state, inputs[1])
            if address is not None:
                found = self._read(state, self._cells(address, out.size))
        elif code != CALLOTHER:
            got = [self.value(state, varnode) for varnode in inputs]
            if all(one is not None and not one[0] for one in got):
                number = evaluate(
                    code,
                    [one[1] for one in got if one is not None],
                    [varnode.size for varnode in inputs],
                    out.size,
                )
                found = None if number is None else (0, number & ((1 << 8 * out.size) - 1))
            elif code == _COPY:
                found = got[0]
            elif code in (_ADD, _SUB) and got[0] and got[1] and got[0][0] and not got[1][0]:
                # The stack pointer moved by a number is still a stack address.
                signed = (
                    got[1][1] - (1 << 8 * out.size)
                    if got[1][1] >> (8 * out.size - 1)
                    else got[1][1]
                )
                found = (1, got[0][1] + (signed if code == _ADD else -signed))
            elif code == _ADD and got[0] and got[1] and got[1][0] and not got[0][0]:
                signed = (
                    got[0][1] - (1 << 8 * out.size)
                    if got[0][1] >> (8 * out.size - 1)
                    else got[0][1]
                )
                found = (1, got[1][1] + signed)
        self._write(state, self._keys(out), found)

    def _node(self, node: Node, state: State) -> State:
        state = dict(state)
        for op in node.ops:
            self.step(state, op)
        return state

    # Answers

    def state_at(self, point: Point) -> State | None:
        """What is known just before the operation at `point`; None if it is never reached."""
        label = max(
            (one for one in self.graph.nodes if one[0] == point[0] and one[1] <= point[1]),
            default=None,
        )
        if label is None or label not in self.before:
            return None
        state = dict(self.before[label])
        for op in self.graph.nodes[label].ops[: point[1] - label[1]]:
            self.step(state, op)
        return state

    def stack_offset(self, address: int) -> int | None:
        """The stack pointer less its value at entry, before the instruction at `address`."""
        state = self.state_at((address, 0))
        found = None if state is None else self.value(state, self.sp)
        return found[1] if found is not None and found[0] else None

    def constant(self, address: int, register: str) -> int | None:
        """The number `register` holds before the instruction at `address`, when it is known."""
        state = self.state_at((address, 0))
        place = self.analysis.language.register(register)
        if state is None or place is None:
            return None
        found = self.value(state, Varnode(*place))
        return found[1] if found is not None and not found[0] else None
