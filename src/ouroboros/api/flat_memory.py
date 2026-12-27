"""The part of the flat interface that reads, searches and writes a program's memory, and makes
its blocks.
"""

from __future__ import annotations

import itertools
import re
import struct
from collections.abc import Iterator
from typing import TYPE_CHECKING, BinaryIO, Literal

from ouroboros.api.ghidra.errors import (
    AddressOverflowException,
    MemoryAccessException,
    MemoryConflictException,
)
from ouroboros.api.java import IllegalArgumentException, IllegalStateException
from ouroboros.db.program import ProgramDB, Segment

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis
    from ouroboros.api.flat import Program


# How much memory a search reads at a time, and how far each piece reaches into the
# next so that a match across the seam is found.
SEARCH_PIECE = 1 << 20
SEARCH_REACH = 4096
# The most one block, and all of a program's blocks together, may hold, as in Ghidra.
MAX_BLOCK_SIZE = 16 << 30
MAX_PROGRAM_SIZE = 16 << 30


class FlatMemory:
    """Reads, searches and writes memory, for `FlatProgramAPI`."""

    analysis: Analysis
    program: ProgramDB
    currentProgram: Program

    def getBytes(self, address: int, length: int) -> bytes:
        """`length` bytes from `address`, as Ghidra reads them: from blocks with bytes that
        follow one another, and 0 for each byte after them."""
        return self._run(address, length).ljust(length, b"\0")

    def _place(self, address: int) -> str:
        """An address as Ghidra writes it with its space, in what it refuses."""
        return f"{self.analysis.language.default_space.name}:{self._text(address)}"

    def _initialized(self, address: int, length: int, attempt: str) -> None:
        """Refuse, in Ghidra's words, where no block holds `address`, or where the bytes from
        there go past what their block was loaded with."""
        block = self.program.segment_at(address)
        if block is None:
            raise MemoryAccessException(f"Address {self._place(address)} does not exist in memory")
        if block.start + block.file_size < min(address + length, block.stop):
            raise MemoryAccessException(f"Attempted to {attempt} uninitialized block")

    def _run(self, address: int, length: int) -> bytes:
        """What Ghidra's `Memory.getBytes` reads at `address`: up to `length` bytes, from blocks
        with bytes that follow one another. A read of none is refused in its words."""
        held = self._file_bytes(address, length)
        if length > 0 and not held:
            raise MemoryAccessException(f"Unable to read bytes at {self._place(address)}")
        return held

    def _order(self) -> Literal["little", "big"]:
        return "big" if self.analysis.language.bigendian else "little"

    def _number(
        self, address: int, length: int, order: Literal["little", "big"] | None = None
    ) -> int:
        """The number of `length` bytes at `address`, unsigned, in the program's byte order or
        in `order`; refused in Ghidra's words where memory has fewer bytes there."""
        data = self._run(address, length)
        if len(data) < length:
            word = {2: "short", 4: "int", 8: "long"}[length]
            raise MemoryAccessException(f"Could not get {word} at {self._place(address)}")
        return int.from_bytes(data, order or self._order())

    def getByte(self, address: int) -> int:
        self._initialized(address, 1, "read from")
        return self.program.read(address, 1)[0]

    def getShort(self, address: int) -> int:
        return self._number(address, 2)

    def getInt(self, address: int) -> int:
        return self._number(address, 4)

    def getLong(self, address: int) -> int:
        return self._number(address, 8)

    def _real(self, address: int, letter: str, length: int) -> float:
        # Ghidra reads the bits as a number first, and refuses as it does for one.
        bits = self._number(address, length)
        return struct.unpack(f">{letter}", bits.to_bytes(length, "big"))[0]

    def getFloat(self, address: int) -> float:
        return self._real(address, "f", 4)

    def getDouble(self, address: int) -> float:
        return self._real(address, "d", 8)

    def setBytes(self, address: int, data: bytes) -> None:
        """Change memory as the program's model sees it, as Ghidra's `setBytes` does: not
        under an instruction decoded there, which is refused in its words. The file is never
        changed."""
        self._initialized(address, len(data), "write to an")
        if data:
            last = address + len(data) - 1
            held = self.program.instruction_containing(address)
            if held is None or held.address + held.length <= address:
                (start,) = self.program.execute(
                    "SELECT min(address) FROM instructions WHERE address > ? AND address <= ?",
                    (address, last),
                ).fetchone()
            else:
                start = held.address
            if start is not None:
                raise MemoryAccessException(
                    f"Memory change conflicts with instruction at {self._place(start)}"
                )
        try:
            self.program.write(address, bytes(data))
        except ValueError as problem:
            raise MemoryAccessException(str(problem)) from None
        self.program.commit()

    def _set_number(self, address: int, value: int, length: int) -> None:
        self.setBytes(address, (value % (1 << (8 * length))).to_bytes(length, self._order()))

    def setByte(self, address: int, value: int) -> None:
        self._set_number(address, value, 1)

    def setShort(self, address: int, value: int) -> None:
        self._set_number(address, value, 2)

    def setInt(self, address: int, value: int) -> None:
        self._set_number(address, value, 4)

    def setLong(self, address: int, value: int) -> None:
        self._set_number(address, value, 8)

    def setFloat(self, address: int, value: float) -> None:
        self.setBytes(address, struct.pack(">f" if self._order() == "big" else "<f", value))

    def setDouble(self, address: int, value: float) -> None:
        self.setBytes(address, struct.pack(">d" if self._order() == "big" else "<d", value))

    def getMemoryBlocks(self) -> list[Segment]:
        return self.program.segments()

    def getMemoryBlock(self, place: int | str) -> Segment | None:
        """The block that holds an address, or the block of that name."""
        if isinstance(place, int):
            return self.program.segment_at(place)
        return next((block for block in self.program.segments() if block.name == place), None)

    def createMemoryBlock(
        self,
        name: str,
        start: int,
        source: bytes | bytearray | BinaryIO | None,
        length: int | bool = False,
        overlay: bool = False,
    ) -> Segment:
        """A new block of memory, readable only, made and refused as Ghidra's are.

        As in Ghidra, it is given its bytes (`createMemoryBlock(name, start, data, overlay)`),
        or `length` bytes of a stream, the rest zeros if the stream ends first, or none at
        all (`source` None), which leaves it uninitialized. An overlay block, which Ghidra puts
        in an address space of its own, is refused: `ouro`'s addresses are plain numbers.
        """
        if isinstance(source, bytes | bytearray):
            data: bytes | None = bytes(source)
            size, overlay, stream = len(source), bool(length), None
        else:
            data, size, stream = None, int(length), source
        if not name or min(name) < " ":
            raise IllegalArgumentException(f"Invalid block name: {name}")
        self._refuse_size(size, overlay)
        self._refuse_place(start, start + size - 1)
        if stream is not None:
            # ponytail: a stream is read whole into memory; a block of gigabytes would want
            # it read a piece at a time into the project file.
            data = stream.read(size).ljust(size, b"\0")
        self.program.add_segment(name, start, size, 0, 0, data=data)
        self.program.commit()
        return next(block for block in self.program.segments() if block.start == start)

    def _refuse_size(self, size: int, overlay: bool) -> None:
        """Refuses a new block of `size` bytes where Ghidra does, or an overlay one."""
        if size > MAX_BLOCK_SIZE:
            raise IllegalStateException(
                "New memory block NOT added: exceeds the maximum memory block byte size of"
                f" {MAX_BLOCK_SIZE >> 30} GByte(s)"
            )
        total = size + sum(block.size for block in self.program.segments())
        if not 0 <= total <= MAX_PROGRAM_SIZE:
            raise IllegalStateException(
                "New memory block NOT added: would cause total number of initialized program"
                f" bytes to exceed the maximum program size of {MAX_PROGRAM_SIZE >> 30} GBytes"
            )
        if overlay:
            raise IllegalArgumentException(
                "no overlay block can be made: ouro's addresses are numbers, with no space"
                " of their own"
            )
        if size == 0:
            raise IllegalArgumentException("Block must have a non-zero length")
        if size < 0:
            raise IllegalArgumentException(f"Length must be > 0, got {size}")

    def _refuse_place(self, start: int, end: int) -> None:
        """Refuses a new block from `start` through `end` where Ghidra does, or where the
        project file cannot keep its addresses."""
        if end > self.analysis.language.default_space.mask:
            raise AddressOverflowException(
                f"Address Overflow in add: {self._text(start)} {end - start:#x}"
            )
        if end >> 63:
            raise IllegalArgumentException(
                "no block can reach past 7fffffffffffffff: the project file keeps addresses"
                " as signed 64-bit numbers"
            )
        base = self.currentProgram.getImageBase()
        if start < base <= end:
            raise MemoryConflictException(
                f"Block may not span image base address ({self._text(base)})"
            )
        if any(block.start <= end and start < block.stop for block in self.program.segments()):
            raise MemoryConflictException(
                f"Part of range ({self._text(start)}, {self._text(end)}) already exists in memory."
            )

    def _pieces(self, start: int | None) -> Iterator[tuple[int, bytes]]:
        """Memory from `start` on, a piece at a time, each reaching a little into the next."""
        for block in self.program.segments():
            at = block.start if start is None else max(start, block.start)
            while at < block.stop:
                yield at, self.program.read(at, SEARCH_PIECE + SEARCH_REACH)
                at += SEARCH_PIECE

    def find(self, start: int | None, values: bytes) -> int | None:
        """The first address from `start` on that holds `values`."""
        for at, data in self._pieces(start):
            found = data.find(values)
            if found != -1 and found < SEARCH_PIECE:
                return at + found
        return None

    def findBytes(
        self, start: int | None, pattern: str, matchLimit: int | None = None, alignment: int = 1
    ) -> int | list[int] | None:
        """Where memory matches `pattern`, a regular expression over bytes (`\\x55\\x48`).

        Without `matchLimit`, the first such address or None, as Ghidra's two-argument
        form gives; with it, a list of at most that many, each a multiple of `alignment`.
        """
        # ponytail: a match longer than SEARCH_REACH that crosses a piece's end is missed.
        expression = re.compile(pattern.encode("latin-1"), re.DOTALL)
        places = (
            at + match.start()
            for at, data in self._pieces(start)
            for match in expression.finditer(data)
            # A match that starts in the reach is the next piece's to find.
            if match.start() < SEARCH_PIECE
        )
        found = (place for place in places if place % alignment == 0)
        if matchLimit is None:
            return next(found, None)
        return list(itertools.islice(found, matchLimit if matchLimit > 0 else None))

    def _text(self, address: int) -> str:
        """An address as Ghidra writes it: in hexadecimal, with at least as many digits as an
        address of the program has, up to eight."""
        return f"{address:0{min(8, 2 * self.analysis.pointer_size)}x}"

    def _in_memory(self, first: int, last: int) -> bool:
        """Whether memory has every address from `first` through `last`."""
        while (block := self.program.segment_at(first)) is not None and block.stop <= last:
            first = block.stop
        return block is not None

    def _file_bytes(self, address: int, length: int) -> bytes:
        """Up to `length` bytes from `address` on, for as far as memory has bytes from the file,
        through blocks that follow one another."""
        data = b""
        while len(data) < length:
            at = address + len(data)
            block = self.program.segment_at(at)
            if block is None or at >= block.start + block.file_size:
                break
            data += self.program.read(
                at, min(length - len(data), block.start + block.file_size - at)
            )
        return data
