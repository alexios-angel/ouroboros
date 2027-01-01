"""Read-only access to a binary file, memory mapped where the host allows it."""

from __future__ import annotations

import mmap
import struct
from pathlib import Path
from types import TracebackType
from typing import Any, BinaryIO, Self


class Work:
    """How much may still be read of a file with `size` bytes while it is loaded.

    What a file says can point at the same place again and again. Then a small
    file would be as much work as a very large one, or work without an end.
    """

    __slots__ = ("left",)

    def __init__(self, size: int) -> None:
        self.left = 16 * size + (1 << 20)

    def take(self, size: int) -> None:
        self.left -= size
        if self.left < 0:
            raise ValueError("it says the same again and again")


class BinaryBuffer:
    """A file opened for zero-copy reads.

    Files of at least one page are memory mapped. Smaller files, and empty
    ones that cannot be mapped at all, are read into memory. Use it as a
    context manager: Windows keeps a file locked until both the map and the
    handle are closed.
    """

    __slots__ = ("_data", "_file", "_map", "path", "work")

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._file: BinaryIO | None = None
        self._map: mmap.mmap | None = None
        self._data: bytes | mmap.mmap = b""
        # How much may still be read, where somebody counts it.
        self.work: Work | None = None

    def __enter__(self) -> Self:
        self._file = self.path.open("rb")
        try:
            if self.path.stat().st_size >= mmap.PAGESIZE:
                self._map = mmap.mmap(self._file.fileno(), 0, access=mmap.ACCESS_READ)
                self._data = self._map
            else:
                self._data = self._file.read()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._data = b""
        if self._map is not None:
            self._map.close()
            self._map = None
        if self._file is not None:
            self._file.close()
            self._file = None

    @classmethod
    def from_bytes(cls, data: bytes, name: str = "<memory>") -> Self:
        """A buffer over bytes already in memory, for tests and unpacked data."""
        buffer = cls(name)
        buffer._data = data
        return buffer

    def __len__(self) -> int:
        return len(self._data)

    def read(self, offset: int, size: int) -> bytes:
        """Up to `size` bytes from `offset`; shorter at the end of the file."""
        if offset < 0 or size < 0:
            raise ValueError(f"negative offset or size: {offset}, {size}")
        data = bytes(self._data[offset : offset + size])
        if self.work is not None:
            self.work.take(len(data))
        return data

    def held(self, offset: int, size: int) -> int:
        """How many of these bytes the file has: a damaged one may say that it has more."""
        size = max(min(size, len(self) - offset), 0)
        if self.work is not None:
            self.work.take(size)
        return size

    def unpack_from(self, fmt: str | struct.Struct, offset: int) -> tuple[Any, ...]:
        if self.work is not None:
            self.work.take(fmt.size if isinstance(fmt, struct.Struct) else struct.calcsize(fmt))
        if isinstance(fmt, struct.Struct):
            return fmt.unpack_from(self._data, offset)
        return struct.unpack_from(fmt, self._data, offset)

    def find(self, needle: bytes, start: int = 0, end: int | None = None) -> int:
        end = len(self) if end is None else min(end, len(self))
        found = self._data.find(needle, start, end)
        if self.work is not None:
            self.work.take(max((found if found >= 0 else end) - start, 0))
        return found
