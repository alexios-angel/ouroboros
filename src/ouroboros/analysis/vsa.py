"""Value sets: what each register and frame slot can hold, without following paths.

A value is a set of numbers, kept exactly while it is small and as a strided
interval (every `stride`-th number from `low` to `high`) once it is not, in
one of two regions: plain numbers, or offsets from the stack pointer the
function was entered with. A branch narrows what it tested on each way out,
which is what bounds the index of a jump table.

`jump_targets` is what the analyzers ask. It has a compiled twin (the crate
`native/crates/ouro-analysis`) that solves a function step for step as
`ValueSets` does. Where the twin would hold a number it has no room for, it
leaves the function to `ValueSets`, which stays the reference.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from math import gcd
from typing import TYPE_CHECKING, Final

from ouroboros.analysis.dataflow.engine import solve
from ouroboros.analysis.dataflow.graph import Graph, Node, Point
from ouroboros.core import native
from ouroboros.emulation.vm import evaluate
from ouroboros.sleigh.types import (
    BRANCHIND,
    CALL,
    CALLIND,
    CALLOTHER,
    CBRANCH,
    CONST_SPACE,
    LOAD,
    OPCODE_NUMBERS,
    STORE,
    RawPcodeOp,
    Varnode,
)
from ouroboros.symbolic.summaries import SUMMARIES

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis
    from ouroboros.db.program import ProgramDB

# Above this many members a set is kept as an interval.
EXACT: Final = 1024
_OP = OPCODE_NUMBERS
_NAMES = {number: name for name, number in _OP.items()}


@dataclass(frozen=True, slots=True)
class ValueSet:
    """Numbers of `bits` bits. `stack` says they are offsets from the entry stack pointer."""

    bits: int
    stride: int
    low: int
    high: int
    members: frozenset[int] | None = None
    stack: bool = False

    @staticmethod
    def of(numbers: frozenset[int] | set[int], bits: int, stack: bool = False) -> ValueSet:
        numbers = frozenset(numbers)
        low, high = min(numbers), max(numbers)
        stride = gcd(*[number - low for number in numbers])
        return ValueSet(bits, stride, low, high, numbers if len(numbers) <= EXACT else None, stack)

    @staticmethod
    def span(bits: int, stride: int, low: int, high: int, stack: bool = False) -> ValueSet | None:
        """An interval, or the exact set when it is small. None when it does not fit the width."""
        if low > high or low < 0 or high >> bits:
            return None
        stride = stride or 1
        count = (high - low) // stride + 1
        if count <= EXACT:
            return ValueSet.of(frozenset(range(low, high + 1, stride)), bits, stack)
        return ValueSet(bits, stride, low, low + (count - 1) * stride, None, stack)

    @property
    def count(self) -> int:
        return (
            len(self.members)
            if self.members is not None
            else (self.high - self.low) // (self.stride or 1) + 1
        )

    @property
    def single(self) -> int | None:
        return self.low if self.low == self.high else None

    def join(self, other: ValueSet) -> ValueSet | None:
        if self.bits != other.bits or self.stack != other.stack:
            return None
        mine, theirs = self.members, other.members
        if mine is not None and theirs is not None:
            # A set with members is made by `of` or here, so its stride and bounds are
            # those of its members: the side that holds the other already is the answer,
            # and the stride of both together comes from the two strides and the two lows.
            if theirs is mine or theirs <= mine:
                return self
            if mine <= theirs:
                return other
            both = mine | theirs
            return ValueSet(
                self.bits,
                gcd(self.stride, other.stride, abs(self.low - other.low)),
                min(self.low, other.low),
                max(self.high, other.high),
                both if len(both) <= EXACT else None,
                self.stack,
            )
        stride = gcd(gcd(self.stride, other.stride), abs(self.low - other.low))
        return ValueSet.span(
            self.bits, stride, min(self.low, other.low), max(self.high, other.high), self.stack
        )

    def keep(self, low: int, high: int) -> ValueSet | None:
        """The members from `low` to `high`; None when there are none."""
        if self.members is not None:
            kept = frozenset(n for n in self.members if low <= n <= high)
            return ValueSet.of(kept, self.bits, self.stack) if kept else None
        stride = self.stride or 1
        first = self.low if low <= self.low else self.low + -(-(low - self.low) // stride) * stride
        last = min(high, self.high)
        if first > last:
            return None
        last = first + (last - first) // stride * stride
        return ValueSet.span(self.bits, stride, first, last, self.stack)

    def drop(self, number: int) -> ValueSet | None:
        """Without one number. An interval only loses an end."""
        if self.members is not None:
            kept = self.members - {number}
            return ValueSet.of(kept, self.bits, self.stack) if kept else None
        if number == self.low:
            return self.keep(self.low + 1, self.high)
        if number == self.high:
            return self.keep(self.low, self.high - 1)
        return self


Key = tuple[int | str, int, int]
# What a truth value was computed from: a comparison of a place with a number, or a
# combination of such. ("cmp", name, key, version, number) | ("not", p) | ("and"|"or", p, q)
Test = tuple
STACK: Final = "stack"


@dataclass(slots=True)
class State:
    values: dict[Key, ValueSet]
    # How often each place was written, so a remembered fact can tell it is stale.
    versions: dict[Key, int]
    # Places known to hold another place's value plus a number: key -> (key, version, add).
    same: dict[Key, tuple[Key, int, int]]
    tests: dict[Key, Test]

    def copy(self) -> State:
        return State(dict(self.values), dict(self.versions), dict(self.same), dict(self.tests))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, State) and self.values == other.values


class Known:
    """What a solve is told of the language and its convention, and asks of the program.

    `ValueSets` and its compiled twin are both given one of these, so both are told
    the same and ask the same.
    """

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
        names = [*default.killed_by_call, *default.integer_arguments]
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


class ValueSets:
    """Solves the value sets of one function and answers what a place can hold."""

    def __init__(self, analysis: Analysis, graph: Graph) -> None:
        self.analysis = analysis
        self.graph = graph
        known = Known(analysis)
        self.known = known
        self.ram = known.ram
        self.pointer = known.pointer
        self.sp = known.sp
        self.killed = known.killed
        self.extra_pop = known.extra_pop
        self.bigendian = known.bigendian
        start = State({self.sp: ValueSet.of({0}, self.pointer, stack=True)}, {}, {}, {})
        self.before = solve(
            graph, start, self._node, self._join, widen=self._widen, along=self._along
        )

    # State

    @staticmethod
    def _join(a: State, b: State) -> State:
        values: dict[Key, ValueSet] = {}
        for key, one in a.values.items():
            other = b.values.get(key)
            if other is not None and (joined := one.join(other)) is not None:
                values[key] = joined
        # The larger count of each place, in the order of `a`'s places and then `b`'s own.
        versions = dict(a.versions)
        for key, count in b.versions.items():
            if count > versions.get(key, -1):
                versions[key] = count
        same = {key: fact for key, fact in a.same.items() if b.same.get(key) == fact}
        tests = {key: fact for key, fact in a.tests.items() if b.tests.get(key) == fact}
        return State(values, versions, same, tests)

    @staticmethod
    def _widen(old: State, new: State) -> State:
        """Anything still changing after many visits is given up, so the solve ends."""
        values = {key: one for key, one in new.values.items() if old.values.get(key) == one}
        return State(values, new.versions, new.same, new.tests)

    def _set(self, state: State, key: Key, value: ValueSet | None) -> None:
        space, offset, size = key
        # A write spoils whatever overlaps it.
        for other in [k for k in state.values if k[0] == space and k != key]:
            if other[1] < offset + size and offset < other[1] + other[2]:
                del state.values[other]
        state.versions[key] = state.versions.get(key, 0) + 1
        state.same.pop(key, None)
        state.tests.pop(key, None)
        if value is None:
            state.values.pop(key, None)
        else:
            state.values[key] = value

    def value(self, state: State, varnode: Varnode) -> ValueSet | None:
        space, offset, size = varnode
        if space == CONST_SPACE:
            return ValueSet.of({offset}, 8 * size)
        found = state.values.get((space, offset, size))
        if found is not None:
            return found
        if space == self.ram:
            return self._fixed(offset, size)
        # The low part of a wider place that holds small numbers.
        for (other_space, other_offset, other_size), wide in state.values.items():
            little = not self.bigendian[space]
            if (
                other_space == space
                and other_offset == offset
                and other_size > size
                and little
                and not wide.stack
                and wide.high >> (8 * size) == 0
            ):
                return (
                    ValueSet.span(8 * size, wide.stride, wide.low, wide.high)
                    if (wide.members is None)
                    else ValueSet.of(wide.members, 8 * size)
                )
        return None

    def _fixed(self, address: int, size: int) -> ValueSet | None:
        number = self.known.fixed(address, size)
        return None if number is None else ValueSet.of({number}, 8 * size)

    def _load(self, state: State, address: ValueSet, size: int) -> ValueSet | None:
        if address.stack:
            if address.single is None:
                return None
            return state.values.get((STACK, address.low, size))
        if address.members is None:
            return None
        found: set[int] = set()
        for place in sorted(address.members):
            one = state.values.get((self.ram, place, size)) or self._fixed(place, size)
            if one is None or one.members is None or one.stack:
                return None
            found |= one.members
            if len(found) > EXACT:
                return None
        return ValueSet.of(found, 8 * size)

    # Arithmetic

    def _compute(
        self, code: int, inputs: list[ValueSet], sizes: list[int], size: int
    ) -> ValueSet | None:
        bits = 8 * size
        full = (1 << bits) - 1
        name = _NAMES[code]
        a = inputs[0]
        b = inputs[1] if len(inputs) > 1 else None
        if a.stack or (b is not None and b.stack):
            # A stack address moved by plain numbers is a stack address.
            if name in ("INT_ADD", "INT_SUB") and b is not None and a.stack != b.stack:
                base, moved = (a, b) if a.stack else (b, a)
                if name == "INT_SUB" and not a.stack:
                    return None
                if moved.members is None or base.members is None:
                    return None
                wrap = 1 << moved.bits
                steps = {n - wrap if n >> (moved.bits - 1) else n for n in moved.members}
                sign = -1 if name == "INT_SUB" else 1
                made = {n + sign * step for n in base.members for step in steps}
                return ValueSet.of(made, bits, stack=True) if len(made) <= EXACT else None
            if name == "COPY":
                return a
            if name == "INT_AND" and b is not None and b.single is not None and a.stack:
                # Aligning the stack pointer: the frame is taken to be aligned already.
                return a if b.single & 0xF == 0 and b.single >> 4 == full >> 4 else None
            return None
        exact = [one.members for one in inputs]
        if all(members is not None for members in exact):
            total = 1
            for members in exact:
                total *= len(members or ())
            if total <= EXACT:
                made: set[int] = set()
                if b is None:
                    for x in exact[0] or ():
                        got = evaluate(code, [x], sizes, size)
                        if got is None:
                            return None
                        made.add(got & full)
                else:
                    for x in exact[0] or ():
                        for y in exact[1] or ():
                            got = evaluate(code, [x, y], sizes, size)
                            if got is None:
                                return None
                            made.add(got & full)
                return ValueSet.of(made, bits)
        # Too many to list: the operations an interval survives.
        if name in ("COPY", "INT_ZEXT"):
            return ValueSet.span(bits, a.stride, a.low, a.high)
        if name == "INT_SEXT" and a.high >> (a.bits - 1) == 0:
            return ValueSet.span(bits, a.stride, a.low, a.high)
        if b is None:
            return None
        if name == "INT_ADD":
            return ValueSet.span(bits, gcd(a.stride, b.stride), a.low + b.low, a.high + b.high)
        if name == "INT_SUB" and b.single is not None:
            return ValueSet.span(bits, a.stride, a.low - b.single, a.high - b.single)
        if name == "INT_MULT" and b.single is not None:
            k = b.single
            return ValueSet.span(bits, a.stride * k, a.low * k, a.high * k)
        if name == "INT_LEFT" and b.single is not None and b.single < bits:
            k = b.single
            return ValueSet.span(bits, a.stride << k, a.low << k, a.high << k)
        if name == "INT_RIGHT" and b.single is not None:
            return ValueSet.span(bits, 1, a.low >> b.single, a.high >> b.single)
        if name == "INT_AND" and b.single is not None:
            return ValueSet.span(bits, 1, 0, min(a.high, b.single))
        return None

    _COMPARISONS: Final = (
        "INT_EQUAL",
        "INT_NOTEQUAL",
        "INT_LESS",
        "INT_LESSEQUAL",
        "INT_SLESS",
        "INT_SLESSEQUAL",
    )

    def _remember(self, state: State, op: RawPcodeOp, out: Key) -> None:
        """Note what a result says about the places it came from."""
        name = _NAMES[op.opcode]
        inputs = op.inputs

        def subject(varnode: Varnode) -> tuple[Key, int, int] | None:
            """The place a varnode stands for, as (place, its version, what was added to it)."""
            if varnode.space == CONST_SPACE:
                return None
            key: Key = tuple(varnode)
            known = state.same.get(key)
            return known if known is not None else (key, state.versions.get(key, 0), 0)

        if name in ("COPY", "INT_ZEXT") and (found := subject(inputs[0])):
            state.same[out] = found
        elif name in ("INT_ADD", "INT_SUB") and inputs[1].space == CONST_SPACE:
            found = subject(inputs[0])
            if found:
                bits = 8 * inputs[1].size
                step = (
                    inputs[1].offset - (1 << bits)
                    if inputs[1].offset >> (bits - 1)
                    else inputs[1].offset
                )
                state.same[out] = (
                    found[0],
                    found[1],
                    found[2] + (step if name == "INT_ADD" else -step),
                )
        elif name in self._COMPARISONS:
            left, right = inputs
            if right.space == CONST_SPACE and (found := subject(left)):
                state.tests[out] = (
                    "cmp",
                    name,
                    found[0],
                    found[1],
                    right.offset - found[2],
                    True,
                    bool(found[2]),
                )
            elif left.space == CONST_SPACE and (found := subject(right)):
                state.tests[out] = (
                    "cmp",
                    name,
                    found[0],
                    found[1],
                    left.offset - found[2],
                    False,
                    bool(found[2]),
                )
        elif name == "BOOL_NEGATE":
            inner = state.tests.get(tuple(inputs[0]))
            if inner:
                state.tests[out] = ("not", inner)
        elif name in ("BOOL_AND", "BOOL_OR"):
            first, second = state.tests.get(tuple(inputs[0])), state.tests.get(tuple(inputs[1]))
            if first and second:
                state.tests[out] = ("and" if name == "BOOL_AND" else "or", first, second)

    def _leaves_memory(self, callee: Varnode | None) -> bool:
        """Whether the call is of a library function known not to write memory."""
        if callee is None or callee.space != self.ram:
            return False
        return self.known.leaves_memory(callee.offset)

    def step(self, state: State, op: RawPcodeOp) -> None:
        code, out, inputs = op.opcode, op.output, op.inputs
        if code in (CALL, CALLIND):
            for key in self.killed:
                self._set(state, key, None)
            if not self._leaves_memory(inputs[0] if code == CALL else None):
                for key in [k for k in state.values if k[0] == self.ram]:
                    del state.values[key]
            if self.extra_pop:
                now = state.values.get(self.sp)
                moved = None
                if now is not None and now.single is not None:
                    moved = ValueSet.of({now.low + self.extra_pop}, self.pointer, stack=True)
                self._set(state, self.sp, moved)
            return
        if code == STORE:
            address = self.value(state, inputs[1])
            stored = self.value(state, inputs[2])
            size = inputs[2].size
            if address is None or address.single is None:
                # Written somewhere unknown: taken not to be the frame.
                for key in [k for k in state.values if k[0] == self.ram]:
                    del state.values[key]
                return
            key: Key = (STACK if address.stack else self.ram, address.low, size)
            self._set(state, key, stored)
            if stored is not None and inputs[2].space != CONST_SPACE:
                source: Key = tuple(inputs[2])
                state.same[key] = state.same.get(source, (source, state.versions.get(source, 0), 0))
            return
        if out is None:
            return
        target: Key = tuple(out)
        found: ValueSet | None = None
        cell: Key | None = None
        if code == LOAD:
            address = self.value(state, inputs[1])
            if address is not None:
                found = self._load(state, address, out.size)
                if address.single is not None:
                    cell = (STACK if address.stack else self.ram, address.low, out.size)
        elif code != CALLOTHER:
            got = [self.value(state, varnode) for varnode in inputs]
            if all(one is not None for one in got):
                sizes = [varnode.size for varnode in inputs]
                found = self._compute(code, [one for one in got if one], sizes, out.size)
            elif _NAMES[code] == "INT_AND":
                # A mask bounds its result whatever the other side holds.
                masks = [one.single for one in got if one is not None and one.single is not None]
                if masks:
                    found = ValueSet.span(8 * out.size, 1, 0, masks[0])
        self._set(state, target, found)
        if cell is not None:
            state.same[target] = (cell, state.versions.get(cell, 0), 0)
        elif code not in (LOAD, CALLOTHER):
            self._remember(state, op, target)

    def _node(self, node: Node, state: State) -> State:
        state = state.copy()
        for op in node.ops:
            if op.opcode in (CBRANCH, BRANCHIND):
                continue
            self.step(state, op)
        return state

    # Branches

    def _narrow(self, state: State, test: Test, holds: bool) -> bool:
        """Apply what `test` being `holds` says. False when that cannot be."""
        kind = test[0]
        if kind == "not":
            return self._narrow(state, test[1], not holds)
        if kind in ("and", "or"):
            if (kind == "and") == holds:
                return self._narrow(state, test[1], holds) and self._narrow(state, test[2], holds)
            # One or the other: what holds is what both ways leave possible.
            first, second = state.copy(), state.copy()
            ways = [
                way
                for way, part in ((first, test[1]), (second, test[2]))
                if self._narrow(way, part, holds)
            ]
            if not ways:
                return False
            state.values = (ways[0] if len(ways) == 1 else self._join(first, second)).values
            return True
        _, name, key, version, number, subject_first, moved = test
        if state.versions.get(key, 0) != version:
            return True
        if moved and name not in ("INT_EQUAL", "INT_NOTEQUAL"):
            # An order test on a place plus a number says nothing simple once it can wrap.
            return True
        bits = 8 * key[2]
        full = (1 << bits) - 1
        number &= full
        now = state.values.get(key) or ValueSet(bits, 1, 0, full)
        if now.stack:
            return True
        if name in ("INT_SLESS", "INT_SLESSEQUAL"):
            # Signed order is unsigned order while both sides are below the sign bit.
            if number >> (bits - 1) or now.high >> (bits - 1):
                return True
            name = name.replace("INT_S", "INT_")
        if name == "INT_NOTEQUAL":
            name, holds = "INT_EQUAL", not holds
        if name == "INT_EQUAL":
            new = now.keep(number, number) if holds else now.drop(number)
        else:
            strict = name == "INT_LESS"
            if subject_first:
                # place < number, or place <= number
                top = number - 1 if strict else number
                new = now.keep(0, top) if holds else now.keep(top + 1, full)
            else:
                # number < place, or number <= place
                bottom = number + 1 if strict else number
                new = now.keep(bottom, full) if holds else now.keep(0, bottom - 1)
        if new is None:
            return False
        if new != now or key not in state.values:
            version_now = state.versions.get(key, 0)
            state.values[key] = new
            # Places that are this one plus a number narrow with it.
            for other, (base, base_version, add) in list(state.same.items()):
                whole = base == key and base_version == version_now and other[2] == key[2]
                if whole and not add and new.members is not None:
                    state.values[other] = new
        return True

    def _along(self, node: Node, after: State, successor: Point) -> State | None:
        if not node.ops or node.ops[-1].opcode != CBRANCH or len(node.successors) != 2:
            return after
        op = node.ops[-1]
        test = after.tests.get(tuple(op.inputs[1]))
        if test is None:
            return after
        target = op.inputs[0]
        if target.space == CONST_SPACE:
            bits = 8 * target.size
            step = target.offset - (1 << bits) if target.offset >> (bits - 1) else target.offset
            taken: Point = (node.label[0], node.label[1] + len(node.ops) - 1 + step)
        else:
            taken = (target.offset, 0)
        state = after.copy()
        return state if self._narrow(state, test, successor == taken) else None

    # Answers

    def at(self, point: Point, varnode: Varnode) -> ValueSet | None:
        """What `varnode` can hold just before the operation at `point`."""
        label = max(
            (one for one in self.graph.nodes if one[0] == point[0] and one[1] <= point[1]),
            default=None,
        )
        if label is None or label not in self.before:
            return None
        state = self.before[label].copy()
        for op in self.graph.nodes[label].ops[: point[1] - label[1]]:
            if op.opcode not in (CBRANCH, BRANCHIND):
                self.step(state, op)
        return self.value(state, varnode)

    def candidates(self) -> list[tuple[int, list[int]]]:
        """Each computed jump whose every target is listed: its address and the targets, rising."""
        found: list[tuple[int, list[int]]] = []
        for label, node in self.graph.nodes.items():
            for index, op in enumerate(node.ops):
                if op.opcode != BRANCHIND:
                    continue
                target = self.at(node.point(index), op.inputs[0])
                if target is None or target.members is None or target.stack:
                    continue
                found.append((label[0], sorted(target.members)))
        return found

    def jump_targets(self) -> dict[int, list[int]]:
        """For each computed jump in the function, every address it can go to, where known."""
        return jumps_to_code(self.analysis.program, self.candidates())


def jumps_to_code(
    program: ProgramDB, candidates: Iterable[tuple[int, list[int]]]
) -> dict[int, list[int]]:
    """Of the jumps whose every target is listed, by address, those that can only go to code."""
    found: dict[int, list[int]] = {}
    for address, targets in candidates:
        # Only code can be jumped to; a slot the loader fills in at run time
        # holds something else in the file.
        segments = [program.segment_at(member) for member in targets]
        if all(segment is not None and segment.executable for segment in segments):
            found[address] = targets
    return found


def jump_targets(analysis: Analysis, graph: Graph) -> dict[int, list[int]]:
    """For each computed jump of the function, every address it can go to, where known.

    The compiled twin solves the function where it can, and `ValueSets` where not.
    """
    twin = native.twin("valuesets")
    if twin is not None:
        nodes = [(label, node.ops, node.successors) for label, node in graph.nodes.items()]
        answer = twin.value_sets(nodes, graph.entry, Known(analysis), False)
        # A reason in words says the twin left the function to the Python.
        if not isinstance(answer, str):
            return jumps_to_code(analysis.program, answer[0])
    return ValueSets(analysis, graph).jump_targets()
