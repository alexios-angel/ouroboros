"""The processor of an emulated machine: p-code interpreted over mapped memory.

It is the small machine of `vm` with three differences. Memory is the
machine's own (`memory`), so permissions hold and code is fetched from what
memory holds now, not from the file. A register nobody set is zero, as on a
real processor. And every user-defined operation (a system call, an
interrupt, a processor query) is handed to the engine.

It is also faster at the same work: registers are one buffer (`Registers`),
and an instruction is run by a function written for it once (`translate`).
"""

from __future__ import annotations

import sys
from array import array
from collections.abc import Callable, Iterator, Mapping
from typing import TYPE_CHECKING, Literal, NamedTuple

from ouroboros.emulation.memory import EXECUTE, PAGE, READ, Memory
from ouroboros.emulation.translate import Step, translate
from ouroboros.emulation.vm import BAD, ENDS, STOPPED, VM, Value
from ouroboros.sleigh.decoder import DecodeError
from ouroboros.sleigh.types import CALLOTHER, RawPcodeOp, Varnode

# The bytes that come before an x86 operation code: segments, sizes, lock, repeats.
PREFIXES = frozenset(b"\x26\x2e\x36\x3e\x64\x65\x66\x67\xf0\xf2\xf3")


def _plain_nop(data: bytes) -> bytes:
    """A long no-operation with a 64-bit operand size, as the same one without it.

    The vendored x86 language has no reading of `REX.W 0f 1f /0`; the size of a
    no-operation changes nothing, so the bit is cleared before decoding.
    """
    if data[:1] and data[0] & 0xF8 == 0x48 and data[1:3] == b"\x0f\x1f":
        return bytes([data[0] & 0xF7]) + data[1:]
    return data


def _ignored(data: bytes) -> int:
    """How many leading REX bytes of a 64-bit instruction the processor passes over.

    Only a REX byte directly before the operation code counts; one with a prefix or
    another REX byte after it does nothing, and junk code is padded with them.
    """
    count = 0
    while count + 1 < len(data) and data[count] & 0xF0 == 0x40:
        following = data[count + 1]
        if following not in PREFIXES and following & 0xF0 != 0x40:
            break
        count += 1
    return count


if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis
    from ouroboros.sleigh.language import Language

# ponytail: decoded instructions are dropped all at once when this many are
# held. An order of use would keep the hot ones.
CACHED = 8192


class Writers:
    """Which instruction last stored each byte, as a table of 4096 addresses a page.

    A dict with an entry a byte took hundreds of megabytes for a program that unpacks
    itself, and every checkpoint copied it. Here a page is 32 KiB, and `held` gives
    what a snapshot keeps: plain bytes a page, the same object as last time for a
    page nothing stored to since. A cell holds the instruction's address plus one,
    so that 0 stands for "not stored by this run".
    """

    def __init__(self, held: Mapping[int, int | bytes] | None = None) -> None:
        self.pages: dict[int, array[int]] = {}
        self._held: dict[int, bytes] = {}
        self._changed: set[int] = set()
        for key, value in (held or {}).items():
            if isinstance(value, bytes):
                self.pages[key] = array("Q", value)
                self._held[key] = value
            else:
                self.note(key, 1, value)  # a machine kept when this was a dict, byte by byte

    def note(self, address: int, size: int, pc: int) -> None:
        number, low = address >> 12, address & 0xFFF
        if not 0 < size <= PAGE - low:
            for at in range(address, address + size):  # over the end of a page
                self.note(at, 1, pc)
            return
        page = self.pages.get(number)
        if page is None:
            page = array("Q", bytes(8 * PAGE))
            self.pages[number] = page
        cell = pc + 1
        for at in range(low, low + size):
            page[at] = cell
        self._changed.add(number)

    def get(self, address: int) -> int | None:
        page = self.pages.get(address >> 12)
        cell = page[address & 0xFFF] if page is not None else 0
        return cell - 1 if cell else None

    def __getitem__(self, address: int) -> int:
        found = self.get(address)
        if found is None:
            raise KeyError(address)
        return found

    def __contains__(self, address: int) -> bool:
        return self.get(address) is not None

    def __iter__(self) -> Iterator[int]:
        """Every address stored to, lowest first."""
        for number in sorted(self.pages):
            base = number << 12
            yield from (base + at for at, pc in enumerate(self.pages[number]) if pc)

    def held(self) -> dict[int, bytes]:
        for number in self._changed:
            self._held[number] = self.pages[number].tobytes()
        self._changed.clear()
        return dict(self._held)


Cells = dict[tuple[int, int], Value]


class Held(NamedTuple):
    """A thread's registers and temporaries, put aside. One is never changed once made."""

    bytes: bytes
    cells: Cells
    unknown: frozenset[int]


class Registers:
    """The registers and temporaries of the thread that is running.

    The register space is one buffer, `bytes`, seen also as words of 2, 4 and 8 bytes,
    so a register costs one index where the small machine keeps an entry a byte.
    `unknown` holds the offsets of bytes in it whose value nobody knows. `cells` is the
    entry-a-byte form, for what is not in the buffer: temporaries, and a register past
    the last named one. The three are the same objects for the processor's whole life,
    so code made for one instruction may hold on to them.
    """

    __slots__ = ("bytes", "cells", "space", "unknown", "w2", "w4", "w8")

    def __init__(self, language: Language) -> None:
        space = language.register_space
        # The words are read in the host's byte order, so there is a buffer only where
        # the host and the space are both low byte first; without one, no space is this.
        flat = sys.byteorder == "little" and not space.bigendian
        self.space = space.index if flat else -1
        self.bytes = bytearray(-(-language.registers_end() // 8) * 8 if flat else 0)
        whole = memoryview(self.bytes)
        self.w2, self.w4, self.w8 = whole.cast("H"), whole.cast("I"), whole.cast("Q")
        self.cells: Cells = {}
        self.unknown: set[int] = set()

    def get(self, offset: int, size: int) -> Value:
        """The register of `size` bytes at `offset`, or None when a byte of it is unknown."""
        end = offset + size
        if end > len(self.bytes):
            return self._loose(offset, size)
        if self.unknown and not self.unknown.isdisjoint(range(offset, end)):
            return None
        if size == 8 and not offset & 7:
            return self.w8[offset >> 3]
        if size == 4 and not offset & 3:
            return self.w4[offset >> 2]
        if size == 1:
            return self.bytes[offset]
        return int.from_bytes(self.bytes[offset:end], "little")

    def put(self, offset: int, size: int, value: Value) -> None:
        """Set the register of `size` bytes at `offset` to the low bytes of `value`."""
        end = offset + size
        if end > len(self.bytes):
            self._loose_put(offset, size, value)
        elif value is None:
            self.unknown.update(range(offset, end))
        else:
            if self.unknown:
                self.unknown.difference_update(range(offset, end))
            if size == 8 and not offset & 7:
                self.w8[offset >> 3] = value & 0xFFFF_FFFF_FFFF_FFFF
            elif size == 4 and not offset & 3:
                self.w4[offset >> 2] = value & 0xFFFF_FFFF
            elif size == 1:
                self.bytes[offset] = value & 0xFF
            else:
                cut = value & ((1 << (8 * size)) - 1)
                self.bytes[offset:end] = cut.to_bytes(size, "little")

    def _loose(self, offset: int, size: int) -> Value:
        """A register that is not wholly in the buffer: each byte from where it is kept."""
        value = 0
        for index in range(size):
            at = offset + index
            if at < len(self.bytes):
                byte = None if at in self.unknown else self.bytes[at]
            else:
                byte = self.cells.get((self.space, at), 0)
            if byte is None:
                return None
            value |= byte << (8 * index)
        return value

    def _loose_put(self, offset: int, size: int, value: Value) -> None:
        for at in range(offset, offset + size):
            byte = None if value is None else value & 0xFF
            if at >= len(self.bytes):
                self.cells[(self.space, at)] = byte
            elif byte is None:
                self.unknown.add(at)
            else:
                self.unknown.discard(at)
                self.bytes[at] = byte
            if value is not None:
                value >>= 8

    def hold(self) -> Held:
        """What is held now, to `take` back later."""
        return Held(bytes(self.bytes), dict(self.cells), frozenset(self.unknown))

    def take(self, held: Held | Cells) -> None:
        """Hold what `held` holds. A machine kept by an older build gives the cells alone."""
        if isinstance(held, dict):
            held = self._of_cells(held)
        self.bytes[:] = held.bytes
        self.cells.clear()
        self.cells.update(held.cells)
        self.unknown.clear()
        self.unknown.update(held.unknown)

    def _of_cells(self, cells: Cells) -> Held:
        data, rest, unknown = bytearray(len(self.bytes)), {}, set()
        for (space, offset), byte in cells.items():
            if space != self.space or offset >= len(data):
                rest[(space, offset)] = byte
            elif byte is None:
                unknown.add(offset)
            else:
                data[offset] = byte
        return Held(bytes(data), rest, frozenset(unknown))


class Processor(VM):
    __slots__ = (
        "_decoded",
        "_decoded_on",
        "_little",
        "_made",
        "_order",
        "memory",
        "on_access",
        "on_userop",
        "registers",
        "unknown",
        "written",
    )

    def __init__(self, analysis: Analysis, memory: Memory) -> None:
        super().__init__(analysis)
        self.memory = memory
        # Addresses holding a value nobody knows (the answer of a call with no model).
        self.unknown: set[int] = set()
        # Addresses this run stored to.
        # Each byte this run stored, and the address of the instruction that stored it last.
        self.written = Writers()
        self._decoded: dict[int, tuple[int, list[RawPcodeOp]]] = {}
        self._decoded_on: dict[int, set[int]] = {}
        # The function that runs each decoded instruction, made when it first runs, and
        # what `watch` said of its address then. One is held only while the instruction
        # it was made from is, and while what `watch` says does not change.
        self._made: dict[int, tuple[Step, bool]] = {}
        language = analysis.language
        self._order: Literal["big", "little"] = "big" if language.bigendian else "little"
        self.registers = Registers(language)
        # What is not in the registers' buffer is an entry a byte, as in the small machine.
        self._cells = self.registers.cells
        # The other spaces kept low byte first, which `value` and `assign` read and write
        # without the general path's byte buffer.
        self._little = frozenset(
            space.index
            for space in language.spaces
            if space.index and space is not language.default_space and not space.bigendian
        )
        # Told of each data access: (address, size, wrote).
        self.on_access: Callable[[int, int, bool], None] | None = None
        # Handles a user-defined operation and gives its result.
        self.on_userop: Callable[[RawPcodeOp], Value] | None = None

    def _byte(self, key: tuple[int, int]) -> Value:
        return self._cells.get(key, 0)

    def value(self, varnode: Varnode) -> Value:
        space, offset, size = varnode
        if space == self.registers.space:
            found = self.registers.get(offset, size)
            noted = self.unknown_reads
            if found is None and noted is not None and varnode not in noted:
                noted.append(varnode)
            return found
        if space not in self._little:
            return super().value(varnode)
        get = self._cells.get
        value = 0
        shift = 0
        for at in range(offset, offset + size):
            byte = get((space, at), 0)
            if byte is None:
                if self.unknown_reads is not None and varnode not in self.unknown_reads:
                    self.unknown_reads.append(varnode)
                return None
            value |= byte << shift
            shift += 8
        return value

    def get_register(self, name: str) -> Value:
        # A register asked for by name is read from the buffer without the general path,
        # as `value` would read it when no one notes what was unknown.
        space, offset, size = self._named.get(name) or self.register(name)
        if space == self.registers.space and self.unknown_reads is None:
            return self.registers.get(offset, size)
        return super().get_register(name)

    def set_register(self, name: str, value: Value) -> None:
        space, offset, size = self._named.get(name) or self.register(name)
        if space == self.registers.space:
            self.registers.put(offset, size, value)
        else:
            super().set_register(name, value)

    def assign(self, varnode: Varnode, value: Value) -> None:
        space, offset, size = varnode
        if space == self.registers.space:
            self.registers.put(offset, size, value)
            return
        if space not in self._little:
            super().assign(varnode, value)
            return
        cells = self._cells
        if value is None:
            for at in range(offset, offset + size):
                cells[(space, at)] = None
            return
        for at in range(offset, offset + size):
            cells[(space, at)] = value & 0xFF
            value >>= 8

    def read_memory(self, address: int, size: int) -> Value:
        if self.on_access is not None:
            self.on_access(address, size, False)
        data = self.memory.read(address, size, READ)
        if self.unknown and not self.unknown.isdisjoint(range(address, address + size)):
            return None
        return int.from_bytes(data, self._order)

    def write_memory(self, address: int, size: int, value: Value) -> None:
        if self.on_access is not None:
            self.on_access(address, size, True)
        self.memory.write(address, (value or 0).to_bytes(size, self._order))
        if value is None:
            self.unknown.update(range(address, address + size))
        elif self.unknown:
            self.unknown.difference_update(range(address, address + size))
        self.written.note(address, size, self.pc)
        # An instruction decoded from these bytes is no longer what is there.
        first, last = address // PAGE, (address + size - 1) // PAGE
        self._undecode(first)
        if last != first:
            self._undecode(last)

    def _undecode(self, page: int) -> None:
        """Forget the instructions decoded from page number `page`."""
        for at in self._decoded_on.pop(page, ()):
            self._decoded.pop(at, None)
            self._made.pop(at, None)

    def fetch(self, address: int) -> tuple[int, list[RawPcodeOp]]:
        """The instruction memory holds at `address` now."""
        found = self._decoded.get(address)
        if found is None:
            analysis = self.analysis
            data = self.memory.read(address, 16, EXECUTE, short=True)
            # A REX byte with another prefix after it is passed over by the processor.
            skipped = 0
            if analysis.program.meta("language").startswith("x86:LE:64"):
                skipped = _ignored(data)
                data = _plain_nop(data[skipped:])
            decoded = analysis.decoder.decode(
                data, address + skipped, analysis.contexts.get(address)
            )
            for target, mask, value in decoded.commits:
                analysis.contexts.set(target, mask, value)
            if len(self._decoded) >= CACHED:
                self.forget()
            found = (skipped + decoded.length, decoded.pcode())
            self._decoded[address] = found
            for page in {address // PAGE, (address + found[0] - 1) // PAGE}:
                self._decoded_on.setdefault(page, set()).add(address)
        return found

    def forget(self) -> None:
        """Drop every instruction decoded so far, and the function made for each."""
        self._decoded.clear()
        self._decoded_on.clear()
        self._made.clear()

    def watched_anew(self) -> None:
        """What `watch` says may have changed: the functions that carry it go.

        What it says of an address may also change when the program stores to the address,
        which drops the function made for it anyway.
        """
        self._made.clear()

    def run(self, start: int, stop: frozenset[int] | set[int] = frozenset()) -> str:
        """As the small machine's, with each instruction run by the function made for it."""
        if self.on_call is not None or self.unknown_reads is not None:
            return super().run(start, stop)  # the functions are not written for these
        made, pre, post, ask, watch = self._made, self.pre, self.post, self.ask, self.watch
        pc = start
        self.target = None
        first = True
        while True:
            self.pc = pc
            if pc in stop and not first:
                return STOPPED
            first = False
            known = made.get(pc)
            if ask is not None and (
                self.steps >= self.due
                or (known[1] if known is not None else watch is not None and watch(pc))
            ):
                if ask(self, pc) is False:
                    return STOPPED
                known = made.get(pc)  # what was asked may have changed what is there
            if pre:
                for hook in pre:
                    if hook(self, pc) is False:
                        return STOPPED
                known = made.get(pc)  # and so may these
            if known is None:
                try:
                    length, ops = self.fetch(pc)
                except DecodeError:
                    return BAD
                if not ops and length == 0:
                    return BAD
                step = translate(self, ops, pc + length)
                made[pc] = (step, watch is not None and watch(pc))
            else:
                step = known[0]
            went = step()
            if went < 0:
                return ENDS[went]
            for hook in post:
                if hook(self, pc) is False:
                    return STOPPED
            pc = went

    def execute(self, op: RawPcodeOp) -> None:
        if op.opcode == CALLOTHER:
            result = self.on_userop(op) if self.on_userop is not None else None
            if op.output is not None:
                self.assign(op.output, result)
            return
        super().execute(op)
