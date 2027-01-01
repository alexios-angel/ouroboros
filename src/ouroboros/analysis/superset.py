"""Facts about every byte offset of a code section, before deciding where instructions are.

The idea is that of Nguyen, Priyadarshan, Jiang and Sekar, "Analyzing Bytes:
Pre-Disassembly Static Binary Analysis" (PLDI 2026): decode an instruction at
every offset, link each to its successors, and run analyses backward over that
graph. The successors of an intended instruction are intended, so what flows
backward into one comes only from real code, though nobody yet knows which
offsets those are.

Nothing here keeps an instruction as an object. An offset is a handful of
packed integers in arrays, decoded a window at a time and stored a window a
row in the `superset` table.
"""

from __future__ import annotations

import hashlib
import time
import zlib
from array import array
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, field

from ouroboros.abi.profiles import Conventions
from ouroboros.analysis.disassembler import flow_of
from ouroboros.analysis.session import WINDOW, Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.sleigh.decoder import DecodeError, Decoder
from ouroboros.sleigh.language import Language
from ouroboros.sleigh.types import (
    BRANCH,
    CBRANCH,
    CONST_SPACE,
    COPY,
    INT_ADD,
    LOAD,
    STORE,
    UNIMPLEMENTED,
    RawPcodeOp,
    Varnode,
)

INT_SUB = 20

# What an instruction does with control, one bit each.
FALL, JUMP, COND, IJUMP, CALLS, ICALL, RET = 1, 2, 4, 8, 16, 32, 64
_KINDS = {"j": JUMP, "b": COND, "J": IJUMP, "c": CALLS, "C": ICALL, "r": RET}

# The stack pointer change of an instruction that does not add a constant to it.
NO_DELTA = -(1 << 31)
# In a store, the value stored is not one register's value on entry.
NO_REGISTER = 127

# The three things an instruction can do with a register that the analyses
# follow. A store puts a register at an address, a load fills a register from
# one, and a set makes a register another register plus a constant. Addresses
# and sources are in terms of register values before the instruction.
M_STORE, M_LOAD, M_SET = 1, 2, 3
_OFFSET_BIAS = 1 << 31

# Bytes decoded as one unit of work and stored as one row.
WINDOW_SIZE = 4096
# ponytail: the analyses hold about 160 bytes an offset, so a section is
# analysed in spans of this many offsets and a jump out of a span is taken as
# leaving the section. Analyse spans with their neighbours' border facts if
# sections larger than this need exact results at the seams.
SPAN = 1 << 20
# Bump when the packed record changes, so that stored windows are decoded again.
FORMAT = 1

# How many stack depths an offset keeps before the rest are folded into
# "many". The paper's own default is not known here, as its text was not to hand.
K = 3
# How often the offsets of a loop are gone over.
ROUNDS = 3

# Kinds of value inside one instruction: a constant, a register's value on
# entry plus an offset (None when the offset is not a constant), and what was
# loaded from such an address.
_CONST, _REG, _MEM = 0, 1, 2
type _Value = tuple[int, int, int | None] | None

# Stack depth bases that are not registers.
UNKNOWN, MANY = 125, 126
_DEPTH_BIAS = 1 << 19

# Where a callee-saved register's value at the return came from.
S_REG, S_SLOT, S_LOST = 1, 2, 3
_SLOT_BIAS = 1 << 21

_FIELDS = (
    ("length", "B"),
    ("kind", "B"),
    ("target", "q"),
    ("delta", "i"),
    ("reads", "Q"),
    ("writes", "Q"),
    ("needs", "Q"),
    ("move1", "q"),
    ("move2", "q"),
)


class Registers:
    """The registers the calling convention names, each given a small number.

    The stack pointer is number zero. A register is told from another by which
    pointer-sized slot of the register space it starts in, so a write to `EAX`
    counts as a write to `RAX`.
    """

    # ponytail: registers the `.cspec` does not name (R10 and R11 on x86-64)
    # are not followed. Give them numbers too if their use becomes evidence.

    def __init__(self, language: Language, conventions: Conventions) -> None:
        proto = conventions.default
        pointer = language.register(conventions.stack_pointer)
        if pointer is None:
            raise ValueError(f"no register named {conventions.stack_pointer}")
        self.space, _, self.pointer = pointer
        self.unique = language.unique_space.index
        self.ram = language.default_space.index
        self.names: list[str] = []
        self.slots: dict[int, int] = {}
        results = [proto.integer_result] if proto.integer_result else []
        for name in (
            conventions.stack_pointer,
            *proto.integer_arguments,
            *results,
            *sorted(proto.unaffected),
            *sorted(proto.killed_by_call),
        ):
            place = language.register(name)
            if place is None or place[0] != self.space or len(self.names) >= 63:
                continue
            if self.slots.setdefault(place[1] // self.pointer, len(self.names)) == len(self.names):
                self.names.append(name)
        self.everything = (1 << len(self.names)) - 1
        # Registers a call leaves alone, and those a caller has set on entry.
        self.preserved = self.mask(proto.unaffected) | 1
        self.defined = self.mask(proto.integer_arguments) | 1
        self.saved = [n for n in range(1, len(self.names)) if self.preserved >> n & 1]
        self.extra_pop = proto.extra_pop

    def mask(self, names: frozenset[str] | tuple[str, ...]) -> int:
        return sum(1 << self.names.index(name) for name in names if name in self.names)

    def named(self, mask: int) -> list[str]:
        return [name for n, name in enumerate(self.names) if mask >> n & 1]

    def summarize(self, ops: list[RawPcodeOp]) -> tuple[int, int, int, int, int, int]:
        """What one instruction's p-code does that the analyses follow.

        Gives the stack pointer change, the registers read before being
        written, those written, those used as an address before being written,
        and up to two packed moves.
        """
        slots, pointer, space, unique = self.slots, self.pointer, self.space, self.unique
        registers: dict[int, _Value] = {}
        temporaries: dict[int, _Value] = {}
        reads = 0
        writes = 0
        needs = 0
        moves: list[tuple[int, int, int, int]] = []
        opaque = False

        def value(varnode: Varnode) -> _Value:
            nonlocal reads
            where, offset, size = varnode
            if where == CONST_SPACE:
                if size and offset >> (8 * size - 1):
                    offset -= 1 << (8 * size)
                return (_CONST, offset, 0)
            if where == unique:
                return temporaries.get(offset) if size == pointer else None
            if where != space:
                return None
            number = slots.get(offset // pointer, -1)
            if number < 0:
                return None
            whole = size == pointer and offset % pointer == 0
            if writes >> number & 1:
                return registers.get(number) if whole else None
            reads |= 1 << number
            return (_REG, number, 0) if whole else None

        for op in ops:
            code, inputs = op.opcode, op.inputs
            result: _Value = None
            if code == UNIMPLEMENTED:
                opaque = True
                writes = self.everything
            elif code in (BRANCH, CBRANCH) and inputs[0].space == CONST_SPACE:
                # A branch inside the instruction: what follows may not run.
                opaque = True
            elif code == COPY:
                result = value(inputs[0])
            elif code in (INT_ADD, INT_SUB):
                result = _combine(code, value(inputs[0]), value(inputs[1]))
            elif code in (LOAD, STORE):
                address = value(inputs[1])
                stored = value(inputs[2]) if code == STORE else None
                if address is not None and address[0] == _REG:
                    needs |= 1 << address[1]
                    if address[2] is None:
                        pass
                    elif code == LOAD:
                        result = (_MEM, address[1], address[2])
                    else:
                        source = (
                            stored[1]
                            if stored is not None and stored[0] == _REG and stored[2] == 0
                            else NO_REGISTER
                        )
                        moves.append((M_STORE, source, address[1], address[2]))
            else:
                for varnode in inputs:
                    value(varnode)
            out = op.output
            if out is None:
                continue
            if out.space == unique:
                temporaries[out.offset] = result if out.size == pointer else None
            elif out.space == space:
                number = slots.get(out.offset // pointer, -1)
                if number >= 0:
                    writes |= 1 << number
                    whole = out.size == pointer and out.offset % pointer == 0
                    registers[number] = result if whole else None

        if opaque:
            return (NO_DELTA if writes & 1 else 0), reads, writes, needs, 0, 0
        delta = 0
        for number, held in registers.items():
            if number == 0:
                if held is not None and held[0] == _REG and held[1] == 0 and held[2] is not None:
                    delta = held[2]
                    continue
                delta = NO_DELTA
            if held is None or held[2] is None:
                continue
            if held[0] == _REG:
                moves.append((M_SET, number, held[1], held[2]))
            elif held[0] == _MEM:
                moves.append((M_LOAD, number, held[1], held[2]))
        if not -_OFFSET_BIAS < delta < _OFFSET_BIAS:
            delta = NO_DELTA
        # ponytail: two moves an instruction. One that does more (x86 `PUSHA`)
        # loses the rest, and the registers it wrote then count as overwritten.
        packed = [
            kind | first << 2 | second << 9 | (offset + _OFFSET_BIAS) << 16
            for kind, first, second, offset in moves
            if -_OFFSET_BIAS <= offset < _OFFSET_BIAS
        ]
        packed += [0, 0]
        return delta, reads, writes, needs, packed[0], packed[1]


def _combine(code: int, a: _Value, b: _Value) -> _Value:
    """The sum or difference of two values, as far as it is still a register plus something."""
    if code == INT_ADD and b is not None and b[0] == _REG and (a is None or a[0] != _REG):
        a, b = b, a
    if a is None:
        return None
    constant = b[1] if b is not None and b[0] == _CONST else None
    if a[0] == _CONST:
        if constant is None:
            return None
        return (_CONST, a[1] + constant if code == INT_ADD else a[1] - constant, 0)
    if a[0] != _REG:
        return None
    if constant is None or a[2] is None:
        return (_REG, a[1], None)
    return (_REG, a[1], a[2] + constant if code == INT_ADD else a[2] - constant)


def _moves(*packed: int) -> list[tuple[int, int, int, int]]:
    return [
        (move & 3, move >> 2 & 127, move >> 9 & 127, (move >> 16) - _OFFSET_BIAS)
        for move in packed
        if move
    ]


class Superset:
    """What decoding at every offset from `base` on gave, an array a field."""

    __slots__ = ("base", "delta", "kind", "length", "move1", "move2", "needs", "reads", "target",
                 "writes")  # fmt: skip

    base: int
    length: array[int]
    kind: array[int]
    target: array[int]
    delta: array[int]
    reads: array[int]
    writes: array[int]
    needs: array[int]
    move1: array[int]
    move2: array[int]

    def __init__(self, base: int) -> None:
        self.base = base
        for name, code in _FIELDS:
            setattr(self, name, array(code))

    def __len__(self) -> int:
        return len(self.length)

    def add(self, *values: int) -> None:
        for (name, _), number in zip(_FIELDS, values, strict=True):
            getattr(self, name).append(number)

    def pack(self) -> bytes:
        return zlib.compress(b"".join(getattr(self, name).tobytes() for name, _ in _FIELDS))

    def extend(self, packed: bytes, count: int) -> None:
        """Add `count` offsets from what `pack` wrote."""
        data = zlib.decompress(packed)
        at = 0
        for name, _ in _FIELDS:
            column: array[int] = getattr(self, name)
            size = column.itemsize * count
            column.frombytes(data[at : at + size])
            at += size
        if at != len(data):
            raise ValueError("a stored superset window is not the size it says")


def decode_window(
    decoder: Decoder,
    registers: Registers,
    data: bytes,
    start: int,
    size: int,
    context: Callable[[int], int],
    record: Superset,
) -> None:
    """Decode at each of the `size` offsets of `data`, which sits at `start`.

    `data` holds the bytes after the window too, as far as an instruction can
    reach. An offset that is not an instruction gets a length of zero.
    """
    ram = registers.ram
    for at in range(size):
        address = start + at
        try:
            decoded = decoder.decode(data[at : at + WINDOW], address, context(address))
            ops = decoded.pcode()
        except DecodeError:
            record.add(0, 0, -1, 0, 0, 0, 0, 0, 0)
            continue
        flow = flow_of(ops, ram)
        kind = FALL if flow.fallthrough else 0
        for letter in flow.kind:
            kind |= _KINDS[letter]
        target = (flow.jumps or flow.calls or [-1])[0]
        if target >> 63:
            target = -1
        record.add(decoded.length, kind, target, *registers.summarize(ops))


def superset_of(
    language: Language, conventions: Conventions, data: bytes, base: int = 0
) -> tuple[Superset, Registers]:
    """The superset record of a run of bytes that is not part of a project."""
    registers = Registers(language, conventions)
    record = Superset(base)
    context = language.default_context()
    decode_window(Decoder(language), registers, data, base, len(data), lambda _: context, record)
    return record, registers


def scan(analysis: Analysis, registers: Registers, start: int, stop: int) -> tuple[Superset, int]:
    """The record of the addresses from `start` to `stop`, and how many offsets were decoded now.

    A window whose bytes were decoded before is read back from the project file.
    """
    program = analysis.program
    record = Superset(start)
    fresh = 0
    settings = f"{FORMAT} {analysis.language.default_context()} {' '.join(registers.names)}"
    for at in range(start, stop, WINDOW_SIZE):
        size = min(WINDOW_SIZE, stop - at)
        data = program.read(at, size + WINDOW - 1)
        digest = hashlib.blake2b(settings.encode() + data, digest_size=16).hexdigest()
        row = program.execute(
            "SELECT hash, record FROM superset WHERE start = ? AND size = ?", (at, size)
        ).fetchone()
        if row is not None and row[0] == digest:
            record.extend(row[1], size)
            continue
        window = Superset(at)
        decode_window(analysis.decoder, registers, data, at, size, analysis.contexts.get, window)
        packed = window.pack()
        program.execute(
            "INSERT OR REPLACE INTO superset VALUES (?, ?, ?, ?)", (at, size, digest, packed)
        )
        program.commit()
        record.extend(packed, size)
        fresh += size
    return record, fresh


@dataclass(slots=True)
class Verdict:
    """Whether an address stands as a function start, and what speaks against it."""

    address: int
    passes: bool = True
    reasons: list[str] = field(default_factory=list)
    # What could not be judged, which is not evidence either way.
    notes: list[str] = field(default_factory=list)


class Facts:
    """The results of the backward analyses over one superset record.

    `struck` marks the offsets that are not an instruction or lead to one.
    `noreturn` marks the calls found not to come back.
    `depths`, `sources` and `needed` read the rest by address.
    """

    def __init__(
        self, record: Superset, registers: Registers, k: int = K, rounds: int = ROUNDS
    ) -> None:
        self.record = record
        self.registers = registers
        self.k = max(1, k)
        self.rounds = rounds
        count = len(record)
        self.struck = bytearray(count)
        # Calls that nothing comes back from, found below.
        self.noreturn = bytearray(count)
        self._strike()
        self._solve()
        # A call followed by what stands as a function start on its own does
        # not come back: nothing else explains code that expects a fresh
        # frame right after it. Its way on is cut and the facts are worked
        # out again, so that the next function no longer speaks for this one.
        # ponytail: one round. Go on to a fixed point, and add the name list
        # and the spread up the call graph, for the paper's three phases.
        cut = [
            offset
            for offset in range(count)
            if record.kind[offset] & (CALLS | ICALL)
            and record.kind[offset] & FALL
            and not self.struck[offset]
            and self._stands_alone(record.base + offset + record.length[offset])
        ]
        if cut:
            for offset in cut:
                self.noreturn[offset] = 1
            self._solve()

    def _stands_alone(self, address: int) -> bool:
        if self._offset(address) is None:
            return False
        verdict = self.score(address)
        return verdict.passes and not verdict.notes

    def _solve(self) -> None:
        """Order the surviving offsets and work out the facts of each."""
        count = len(self.record)
        self.order = array("l")
        self.sizes = array("l")
        self._depth = array("q", bytes(8 * count * self.k))
        self._saved = array("q", bytes(8 * count * len(self.registers.saved)))
        self._need = array("Q", bytes(8 * count))
        self._sort()
        at = 0
        for size in self.sizes:
            members = self.order[at : at + size]
            at += size
            for _ in range(1 if size == 1 else self.rounds):
                # Every member is visited, so no generator that stops early.
                if not sum([self._visit(offset) for offset in members]):
                    break

    def _strike(self) -> None:
        """Strike out what does not decode, and whatever runs, jumps or calls into it."""
        record, struck = self.record, self.struck
        length, kind, target, base = record.length, record.kind, record.target, record.base
        count = len(record)
        direct = JUMP | COND | CALLS
        edges = array(
            "l",
            sorted(
                (
                    offset
                    for offset in range(count)
                    if kind[offset] & direct and 0 <= target[offset] - base < count
                ),
                key=target.__getitem__,
            ),
        )
        targets = array("l", (target[offset] - base for offset in edges))
        work = array("l", (offset for offset in range(count) if not length[offset]))
        for offset in work:
            struck[offset] = 1
        while work:
            bad = work.pop()
            for back in range(1, min(WINDOW, bad + 1)):
                before = bad - back
                if not struck[before] and length[before] == back and kind[before] & FALL:
                    struck[before] = 1
                    work.append(before)
            at = bisect_left(targets, bad)
            while at < len(targets) and targets[at] == bad:
                if not struck[edges[at]]:
                    struck[edges[at]] = 1
                    work.append(edges[at])
                at += 1

    def _successors(self, offset: int) -> list[int]:
        """Where control goes next inside the record. A call goes on to what follows it."""
        record = self.record
        kind = record.kind[offset]
        found: list[int] = []
        if (
            kind & FALL
            and offset + record.length[offset] < len(record)
            and not self.noreturn[offset]
        ):
            found.append(offset + record.length[offset])
        if kind & (JUMP | COND) and 0 <= record.target[offset] - record.base < len(record):
            found.append(record.target[offset] - record.base)
        return found

    def _sort(self) -> None:
        """Put the surviving offsets in an order where successors come first.

        This is Tarjan's algorithm without recursion. It gives the strongly
        connected components with every component after the ones it leads to,
        which is the order a backward analysis wants; the offsets of a loop
        come out together, and `sizes` says how many each component has.
        """
        struck, order, sizes = self.struck, self.order, self.sizes
        count = len(self.record)
        index = array("l", [-1]) * count
        low = array("l", bytes(array("l").itemsize * count))
        step = bytearray(count)
        waiting = bytearray(count)
        stack = array("l")
        counter = 0
        for root in range(count):
            if struck[root] or index[root] >= 0:
                continue
            calls = [root]
            while calls:
                node = calls[-1]
                if index[node] < 0:
                    index[node] = counter
                    low[node] = counter
                    counter += 1
                    stack.append(node)
                    waiting[node] = 1
                successors = self._successors(node)
                descended = False
                while step[node] < len(successors):
                    after = successors[step[node]]
                    step[node] += 1
                    if index[after] < 0:
                        calls.append(after)
                        descended = True
                        break
                    if waiting[after] and index[after] < low[node]:
                        low[node] = index[after]
                if descended:
                    continue
                calls.pop()
                if calls and low[node] < low[calls[-1]]:
                    low[calls[-1]] = low[node]
                if low[node] == index[node]:
                    size = 0
                    while True:
                        member = stack.pop()
                        waiting[member] = 0
                        order.append(member)
                        size += 1
                        if member == node:
                            break
                    sizes.append(size)

    def _visit(self, offset: int) -> bool:
        """Work out the facts of one offset from those of its successors. True if they changed."""
        record, registers, k = self.record, self.registers, self.k
        kind = record.kind[offset]
        writes = record.writes[offset]
        delta = record.delta[offset]
        called = bool(kind & (CALLS | ICALL))
        if called:
            # A call is judged by where the stack pointer is once it returns.
            # The return address it stored lies below everything followed here.
            moves: list[tuple[int, int, int, int]] = []
            pop = registers.extra_pop
            delta = NO_DELTA if delta == NO_DELTA or pop is None else delta + pop
        else:
            moves = _moves(record.move1[offset], record.move2[offset])
        successors = self._successors(offset)
        preserved = registers.preserved
        changed = False

        need = 0
        for after in successors:
            need |= self._need[after]
        need &= ~writes
        if called:
            need &= preserved
        need |= record.needs[offset]
        if need != self._need[offset]:
            self._need[offset] = need
            changed = True

        depths: dict[tuple[int, int], tuple[int, int]] = {}
        if kind & RET:
            depths[0, 0] = (0, 1)
        for after in successors:
            for base, depth, deepest, paths in self._depths(after):
                moved = _depth_before(base, depth, deepest, delta, writes, moves, called, preserved)
                if not -_DEPTH_BIAS < moved[1] < _DEPTH_BIAS or moved[2] <= -2 * _DEPTH_BIAS:
                    moved = (UNKNOWN, 0, 0)
                low, others = depths.get(moved[:2], (0, 0))
                depths[moved[:2]] = (min(low, moved[2]), others + paths)
        ranked = sorted(depths.items(), key=_agreement)
        if len(ranked) > k:
            # More depths than are kept: the least agreed-on become "many".
            folded = sum(entry[1][1] for entry in ranked[k - 1 :])
            ranked = sorted([*ranked[: k - 1], ((MANY, 0), (0, folded))], key=_agreement)
        for slot in range(k):
            packed = 0
            if slot < len(ranked):
                (base, depth), (deepest, paths) = ranked[slot]
                packed = (
                    base + 1
                    | (depth + _DEPTH_BIAS) << 7
                    | -deepest << 27
                    | min(paths, 0xFFFF) << 47
                )
            if packed != self._depth[offset * k + slot]:
                self._depth[offset * k + slot] = packed
                changed = True

        width = len(registers.saved)
        for column, register in enumerate(registers.saved):
            votes: dict[tuple[int, int, int], int] = {}
            total = 0
            if kind & RET:
                votes[S_REG, register, 0] = 1
                total = 1
            for after in successors:
                packed = self._saved[after * width + column]
                if not packed:
                    continue
                source = _source_before(
                    packed & 3,
                    packed >> 2 & 127,
                    (packed >> 9 & 0x3FFFFF) - _SLOT_BIAS,
                    delta,
                    writes,
                    moves,
                    called,
                    preserved,
                    register,
                )
                if not -_SLOT_BIAS <= source[2] < _SLOT_BIAS:
                    source = (S_LOST, 0, 0)
                votes[source] = votes.get(source, 0) + (packed >> 31 & 0xFFFF)
                total += packed >> 47
            packed = 0
            if votes:
                # ponytail: the most voted source wins at each join, the
                # register itself among equals, and the others are forgotten,
                # only counted. Keep the runners-up too if a minority at one
                # join can be the majority further up.
                kept = (S_REG, register, 0)
                (source_kind, where, slot_offset), agree = min(
                    votes.items(), key=lambda entry: (-entry[1], entry[0] != kept, entry[0])
                )
                while total > 0xFFFF:
                    agree, total = max(1, agree >> 1), total >> 1
                packed = (
                    source_kind
                    | where << 2
                    | (slot_offset + _SLOT_BIAS) << 9
                    | agree << 31
                    | total << 47
                )
            if packed != self._saved[offset * width + column]:
                self._saved[offset * width + column] = packed
                changed = True
        return changed

    def _depths(self, offset: int) -> list[tuple[int, int, int, int]]:
        found: list[tuple[int, int, int, int]] = []
        for slot in range(self.k):
            packed = self._depth[offset * self.k + slot]
            if not packed:
                break
            found.append(
                (
                    (packed & 127) - 1,
                    (packed >> 7 & 0xFFFFF) - _DEPTH_BIAS,
                    -(packed >> 27 & 0xFFFFF),
                    packed >> 47,
                )
            )
        return found

    def _offset(self, address: int) -> int | None:
        offset = address - self.record.base
        return offset if 0 <= offset < len(self.record) and not self.struck[offset] else None

    def depths(self, address: int) -> list[tuple[int, int, int, int]]:
        """The stack depths at `address`, most agreed-on first.

        Each is a base, the depth, the deepest the stack went, and how many
        paths agree. The depth is how far above the base's value at `address`
        the stack pointer is at the return reached; the base is register zero,
        the stack pointer, or another register the stack pointer was later
        taken from, or `UNKNOWN`, or `MANY`.
        """
        offset = self._offset(address)
        return [] if offset is None else self._depths(offset)

    def sources(self, address: int) -> dict[str, tuple[int, int, int, int, int]]:
        """Where each callee-saved register's value at the return comes from, seen from `address`.

        Each is a kind (`S_REG`, `S_SLOT`, `S_LOST`), a register number, a slot
        offset from that register, the paths that agree and the paths in all.
        """
        offset = self._offset(address)
        found: dict[str, tuple[int, int, int, int, int]] = {}
        saved = self.registers.saved
        if offset is None:
            return found
        for column, register in enumerate(saved):
            packed = self._saved[offset * len(saved) + column]
            if packed:
                found[self.registers.names[register]] = (
                    packed & 3,
                    packed >> 2 & 127,
                    (packed >> 9 & 0x3FFFFF) - _SLOT_BIAS,
                    packed >> 31 & 0xFFFF,
                    packed >> 47,
                )
        return found

    def needed(self, address: int) -> list[str]:
        """The registers used as an address on some path from `address` before being written."""
        offset = self._offset(address)
        return [] if offset is None else self.registers.named(self._need[offset])

    def score(self, address: int) -> Verdict:
        """Judge `address` as the start of a function that keeps the calling convention."""
        verdict = Verdict(address)
        names = self.registers.names
        if self._offset(address) is None:
            verdict.reasons.append("runs into bytes that are not an instruction, or is not code")
            verdict.passes = False
            return verdict
        depths = self.depths(address)
        if not depths:
            verdict.notes.append("no return is reached")
        else:
            base, depth, _, paths = depths[0]
            total = sum(entry[3] for entry in depths)
            if base == UNKNOWN:
                verdict.notes.append("the stack depth cannot be followed")
            elif base == MANY:
                verdict.notes.append("the paths agree on no stack depth")
            elif base:
                verdict.reasons.append(
                    f"the stack pointer at the return is taken from {names[base]}, "
                    f"which nothing set, on {paths} of {total} paths"
                )
            elif depth:
                verdict.reasons.append(
                    f"the stack is {depth:+d} bytes off at the return on {paths} of {total} paths"
                )
        for name, (kind, where, slot, agree, total) in self.sources(address).items():
            if kind == S_REG and names[where] == name:
                continue
            came = (
                "is overwritten"
                if kind == S_LOST
                else f"is {names[where]}"
                if kind == S_REG
                else f"is loaded from {names[where]}{slot:+#x}, where nothing stored it"
            )
            verdict.reasons.append(f"{name} at the return {came} on {agree} of {total} paths")
        undefined = self.registers.named(
            self._need[address - self.record.base] & ~self.registers.defined
        )
        if undefined:
            verdict.reasons.append(f"uses {', '.join(undefined)} as an address before setting it")
        verdict.passes = not verdict.reasons
        return verdict

    def data_regions(self, least: int = WINDOW) -> list[tuple[int, int]]:
        """Runs of struck-out offsets, as address and length.

        An instruction is shorter than `WINDOW` bytes, so a run that long has
        no instruction starting in it or covering it whole.
        """
        found: list[tuple[int, int]] = []
        struck = self.struck
        at = struck.find(1)
        while at >= 0:
            stop = struck.find(0, at)
            if stop < 0:
                stop = len(struck)
            if stop - at >= least:
                found.append((self.record.base + at, stop - at))
            at = struck.find(1, stop)
        return found


def _agreement(entry: tuple[tuple[int, int], tuple[int, int]]) -> tuple[int, int, int, int]:
    """Orders stack depths: most paths first, and among equals the one nearest zero."""
    (base, depth), (_, paths) = entry
    return -paths, base, abs(depth), depth


def _depth_before(
    base: int,
    depth: int,
    deepest: int,
    delta: int,
    writes: int,
    moves: list[tuple[int, int, int, int]],
    called: bool,
    preserved: int,
) -> tuple[int, int, int]:
    """A stack depth after an instruction, as it is before the instruction."""
    if base >= UNKNOWN:
        return base, 0, 0
    if base == 0:
        if delta != NO_DELTA:
            return 0, depth + delta, min(0, deepest + delta)
    elif called:
        if preserved >> base & 1:
            return base, depth, deepest
    elif not writes >> base & 1:
        return base, depth, deepest
    # The base register is given a new value here. If that is another
    # register plus a constant, the depth is counted from that one instead.
    # ponytail: the deepest point is then counted from the new base too, so
    # across a frame pointer it understates how far the stack went.
    for kind, set_register, source, offset in moves:
        if kind == M_SET and set_register == base:
            return source, depth + offset, min(0, deepest + offset)
    return UNKNOWN, 0, 0


def _source_before(
    kind: int,
    where: int,
    offset: int,
    delta: int,
    writes: int,
    moves: list[tuple[int, int, int, int]],
    called: bool,
    preserved: int,
    register: int,
) -> tuple[int, int, int]:
    """Where the value `register` has at the return is before an instruction, given where after."""
    lost = (S_LOST, 0, 0)
    if kind == S_LOST:
        return lost
    if kind == S_REG:
        if called:
            return (kind, where, 0) if preserved >> where & 1 else lost
        if not writes >> where & 1:
            return kind, where, 0
        for move, first, second, by in moves:
            if first == where and move == M_LOAD:
                return S_SLOT, second, by
            if first == where and move == M_SET and by == 0:
                return S_REG, second, 0
        return lost
    # A stack slot: first say its address in terms of the values before.
    if where == 0 and delta != NO_DELTA:
        offset += delta
    elif where and (preserved >> where & 1 if called else not writes >> where & 1):
        pass
    else:
        for move, first, second, by in moves:
            if move == M_SET and first == where:
                where, offset = second, offset + by
                break
        else:
            return lost
    # ponytail: only a store to exactly this address counts. One that
    # overlaps it, or goes through another register, is not seen.
    for move, first, second, by in moves:
        if move == M_STORE and second == where and by == offset:
            return lost if first == NO_REGISTER else (S_REG, first, 0)
        # A slot counted from the frame pointer cannot be compared with a
        # store counted from the stack pointer, since what ties the two comes
        # earlier in the function. A register stored to the stack and loaded
        # back from the frame is taken to be the same slot.
        if move == M_STORE and first == register and second == 0 and where:
            return S_REG, register, 0
    return S_SLOT, where, offset


@dataclass(slots=True)
class _Tally:
    """What a run found, and the seconds that it took."""

    offsets: int = 0
    fresh: int = 0
    struck: int = 0
    regions: int = 0
    judged: int = 0
    doubtful: int = 0
    decoding: float = 0.0
    thinking: float = 0.0

    def report(self, say: Callable[[str], None]) -> None:
        say(
            f"superset: {self.offsets} offsets, {self.struck} struck out,"
            f" {self.regions} data regions,"
            f" {self.doubtful} of {self.judged} function starts doubtful"
        )
        decoding = "0 s per megabyte (every window was stored)"
        if self.fresh:
            seconds = self.decoding / self.fresh * (1 << 20)
            decoding = f"{seconds:.0f} s per megabyte ({self.fresh} offsets now)"
        thinking = self.thinking / (max(self.offsets, 1) / (1 << 20))
        say(f"superset: decoding {decoding}, analysis {thinking:.0f} s per megabyte")


def _judge(program: ProgramDB, facts: Facts, span: range, tally: _Tally) -> None:
    """Record the data between the code of a span, and its functions that do not stand as
    function starts."""
    tally.struck += sum(facts.struck)
    for address, length in facts.data_regions():
        tally.regions += 1
        program.add_finding(
            address, "data among code", f"{length} bytes that no instruction path survives"
        )
    for function in program.functions():
        if function.entry not in span:
            continue
        tally.judged += 1
        verdict = facts.score(function.entry)
        if not verdict.passes:
            tally.doubtful += 1
            reasons = "; ".join(verdict.reasons)
            program.add_finding(function.entry, "doubtful function start", reasons)
    program.commit()


def run(analysis: Analysis, k: int = K, say: Callable[[str], None] = print) -> None:
    """Analyse every executable segment and record what was found.

    Regions with no instruction in them and functions that do not stand as
    function starts become findings. The functions themselves are left alone.
    """
    if analysis.frontend != "machine":
        say("superset: only machine code has bytes to decode")
        return
    registers = Registers(analysis.language, analysis.conventions)
    tally = _Tally()
    for segment in analysis.program.segments():
        if not segment.executable:
            continue
        stop = segment.start + analysis.program.filled(segment.start, segment.size)
        for start in range(segment.start, stop, SPAN):
            span = range(start, min(start + SPAN, stop))
            began = time.perf_counter()
            record, decoded = scan(analysis, registers, span.start, span.stop)
            if decoded:
                tally.decoding += time.perf_counter() - began
                tally.fresh += decoded
            began = time.perf_counter()
            facts = Facts(record, registers, k)
            tally.thinking += time.perf_counter() - began
            tally.offsets += len(record)
            _judge(analysis.program, facts, span, tally)
    tally.report(say)
