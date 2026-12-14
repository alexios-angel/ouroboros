"""The processor of an emulated machine: p-code interpreted over mapped memory.

It is the small machine of `vm` with three differences. Memory is the
machine's own (`memory`), so permissions hold and code is fetched from what
memory holds now, not from the file. A register nobody set is zero, as on a
real processor. And every user-defined operation (a system call, an
interrupt, a processor query) is handed to the engine.
"""

from __future__ import annotations

from array import array
from collections.abc import Callable, Iterator, Mapping
from typing import TYPE_CHECKING

from ouroboros.emulation.memory import EXECUTE, PAGE, READ, Memory
from ouroboros.emulation.vm import VM, Value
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
        for at in range(address, address + size):
            page = self.pages.get(at >> 12)
            if page is None:
                page = self.pages[at >> 12] = array("Q", bytes(8 * PAGE))
            page[at & 0xFFF] = pc + 1
            self._changed.add(at >> 12)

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


class Processor(VM):
    __slots__ = (
        "_decoded",
        "_decoded_on",
        "_little",
        "memory",
        "on_access",
        "on_userop",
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
        # Register and temporary spaces kept low byte first, which `value` and `assign`
        # read and write without the general path's byte buffer.
        language = analysis.language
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
        if space not in self._little:
            return super().value(varnode)
        get = self._cells.get
        value = shift = 0
        for at in range(offset, offset + size):
            byte = get((space, at), 0)
            if byte is None:
                if self.unknown_reads is not None and varnode not in self.unknown_reads:
                    self.unknown_reads.append(varnode)
                return None
            value |= byte << shift
            shift += 8
        return value

    def assign(self, varnode: Varnode, value: Value) -> None:
        space, offset, size = varnode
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
        return int.from_bytes(data, "big" if self.analysis.language.bigendian else "little")

    def write_memory(self, address: int, size: int, value: Value) -> None:
        if self.on_access is not None:
            self.on_access(address, size, True)
        span = range(address, address + size)
        order = "big" if self.analysis.language.bigendian else "little"
        self.memory.write(address, (value or 0).to_bytes(size, order))
        if value is None:
            self.unknown.update(span)
        elif self.unknown:
            self.unknown.difference_update(span)
        self.written.note(address, size, self.pc)
        # An instruction decoded from these bytes is no longer what is there.
        for page in {address // PAGE, (address + size - 1) // PAGE}:
            for at in self._decoded_on.pop(page, ()):
                self._decoded.pop(at, None)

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
                self._decoded.clear()
                self._decoded_on.clear()
            found = self._decoded[address] = (skipped + decoded.length, decoded.pcode())
            for page in {address // PAGE, (address + found[0] - 1) // PAGE}:
                self._decoded_on.setdefault(page, set()).add(address)
        return found

    def execute(self, op: RawPcodeOp) -> None:
        if op.opcode == CALLOTHER:
            result = self.on_userop(op) if self.on_userop is not None else None
            if op.output is not None:
                self.assign(op.output, result)
            return
        super().execute(op)
