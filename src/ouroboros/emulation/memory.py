"""The memory of an emulated machine: mapped regions with permissions.

A region is a run of addresses that may be read, written or executed. Its
bytes come from a source (the program's file, through the project) until
something writes to them; only pages that were written are kept, so a machine
over a large program costs what it changes.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass

PAGE = 4096
EXECUTE, WRITE, READ = 1, 2, 4
# ponytail: the unwritten pages kept are dropped all at once when there are this many.
UNWRITTEN = 256
ACCESS = {READ: "read", WRITE: "write", EXECUTE: "fetch"}

# Gives up to `size` bytes at an address; fewer when the source ends first.
Source = Callable[[int, int], bytes]


class Fault(Exception):
    """An access the memory map does not allow."""

    def __init__(self, access: int, address: int, mapped: bool) -> None:
        self.access, self.address, self.mapped = access, address, mapped
        what = "protected" if mapped else "unmapped"
        # The engine's own look at memory asks for every kind of access at once: a read.
        super().__init__(f"{ACCESS.get(access, 'read')} of {what} memory at {address:#x}")


@dataclass(slots=True)
class Region:
    start: int
    size: int
    permissions: int
    name: str = ""
    source: Source | None = None

    @property
    def stop(self) -> int:
        return self.start + self.size


class Memory:
    __slots__ = ("_last", "_readable", "_starts", "_unwritten", "_writable", "pages", "regions")

    def __init__(self) -> None:
        # In order of address, with where each starts beside it for the search.
        self.regions: list[Region] = []
        self._starts: list[int] = []
        # The region the last lookup found; most lookups land in it again.
        self._last: Region | None = None
        # Only pages something wrote to, by page number.
        self.pages: dict[int, bytearray] = {}
        # Pages nothing wrote to, as their sources gave them: code reads its data from the
        # same few again and again. What they hold depends on the regions alone.
        self._unwritten: dict[int, bytes] = {}
        # What a processor's lookaside buffer is to its page tables: for a page met in a
        # region that may be read (written), by number, what holds its bytes now and the
        # offsets within it that region covers. An access between those needs no search
        # and no check. They are worked out from the regions, and go when the regions or
        # their permissions change.
        self._readable: dict[int, tuple[bytes | bytearray, int, int]] = {}
        self._writable: dict[int, tuple[bytearray, int, int]] = {}

    def map(
        self,
        start: int,
        size: int,
        permissions: int = READ | WRITE,
        name: str = "",
        source: Source | None = None,
    ) -> Region:
        if size <= 0:
            raise ValueError("a region needs a size")
        if any(r.start < start + size and start < r.stop for r in self.regions):
            raise ValueError(f"{start:#x}+{size:#x} overlaps a mapped region")
        made = Region(start, size, permissions, name, source)
        self.regions.insert(bisect_right(self._starts, start), made)
        self._changed()
        return made

    def _changed(self) -> None:
        """The regions are not what they were: what was worked out from them goes."""
        self._starts = [region.start for region in self.regions]
        self._last = None
        self._unwritten.clear()
        self._readable.clear()
        self._writable.clear()

    def _exact(self, start: int) -> Region:
        # ponytail: a whole region at a time. Splitting one to unmap or
        # protect part of it is wanted once a system call model asks for it.
        region = self.region_at(start)
        if region is None or region.start != start:
            raise ValueError(f"no region starts at {start:#x}")
        return region

    def unmap(self, start: int) -> None:
        region = self._exact(start)
        self.regions.remove(region)
        self._changed()
        for page in range(region.start // PAGE, (region.stop - 1) // PAGE + 1):
            if not any(r.start < (page + 1) * PAGE and page * PAGE < r.stop for r in self.regions):
                self.pages.pop(page, None)

    def protect(self, start: int, permissions: int) -> None:
        self._exact(start).permissions = permissions
        self._changed()

    def region_at(self, address: int) -> Region | None:
        last = self._last
        if last is not None and last.start <= address < last.start + last.size:
            return last
        at = bisect_right(self._starts, address)
        if at:
            found = self.regions[at - 1]
            if address < found.start + found.size:
                self._last = found
                return found
        return None

    def _span(self, region: Region, page: int) -> tuple[int, int]:
        """The offsets within page number `page` that `region` covers."""
        low = page * PAGE
        return max(region.start - low, 0), min(region.start + region.size - low, PAGE)

    def _made(self, page: int) -> bytearray:
        """A page that is to be written, kept from now on."""
        made = self._fresh(page)
        self.pages[page] = made
        known = self._readable.get(page)
        if known is not None:
            self._readable[page] = (made, known[1], known[2])
        return made

    def _fresh(self, page: int) -> bytearray:
        """A page as its regions' sources give it, zero where none does."""
        data = bytearray(PAGE)
        low = page * PAGE
        for region in self.regions:
            if region.source is None or region.stop <= low or low + PAGE <= region.start:
                continue
            start = max(region.start, low)
            piece = region.source(start, min(region.stop, low + PAGE) - start)
            data[start - low : start - low + len(piece)] = piece
        return data

    def _clean(self, page: int) -> bytes:
        """A page nothing wrote to, read from its sources the first time only."""
        found = self._unwritten.get(page)
        if found is None:
            if len(self._unwritten) >= UNWRITTEN:
                self._unwritten.clear()
                self._readable.clear()  # it would keep the pages just let go
            found = bytes(self._fresh(page))
            self._unwritten[page] = found
        return found

    def read(self, address: int, size: int, access: int = READ, *, short: bool = False) -> bytes:
        """`size` bytes at `address`. With `short`, stops where the access is not allowed."""
        # Nearly every read lies in one page of one region; the lines after these give
        # the same bytes for it.
        offset = address % PAGE
        if access & READ:
            known = self._readable.get(address // PAGE)
            if known is not None and known[1] <= offset and offset + size <= known[2]:
                return bytes(known[0][offset : offset + size])
        region = self.region_at(address)
        if (
            region is not None
            and region.permissions & access
            and address + size <= region.start + region.size
            and offset + size <= PAGE
        ):
            number = address // PAGE
            page = self.pages.get(number)
            held = page if page is not None else self._clean(number)
            if region.permissions & READ:
                self._readable[number] = (held, *self._span(region, number))
            return bytes(held[offset : offset + size])
        out = bytearray()
        while len(out) < size:
            at = address + len(out)
            region = self.region_at(at)
            if region is None or not region.permissions & access:
                if short and out:
                    break
                raise Fault(access, at, region is not None)
            count = min(size - len(out), region.stop - at, PAGE - at % PAGE)
            page = self.pages.get(at // PAGE)
            data = page if page is not None else self._clean(at // PAGE)
            out += data[at % PAGE : at % PAGE + count]
        return bytes(out)

    def write(self, address: int, data: bytes, *, force: bool = False) -> None:
        """Store `data`. `force` is the loader's way in: it ignores permissions."""
        # As for a read: one page of one region, which the lines after these also handle.
        offset, size = address % PAGE, len(data)
        known = self._writable.get(address // PAGE)
        if known is not None and known[1] <= offset and offset + size <= known[2]:
            known[0][offset : offset + size] = data
            return
        region = self.region_at(address)
        if (
            region is not None
            and size
            and (force or region.permissions & WRITE)
            and address + size <= region.start + region.size
            and offset + size <= PAGE
        ):
            number = address // PAGE
            page = self.pages.get(number)
            if page is None:
                page = self._made(number)
            if region.permissions & WRITE:
                self._writable[number] = (page, *self._span(region, number))
            page[offset : offset + size] = data
            return
        done = 0
        while done < len(data):
            at = address + done
            region = self.region_at(at)
            if region is None or not (force or region.permissions & WRITE):
                raise Fault(WRITE, at, region is not None)
            count = min(len(data) - done, region.stop - at, PAGE - at % PAGE)
            page = self.pages.get(at // PAGE)
            if page is None:
                page = self._made(at // PAGE)
            page[at % PAGE : at % PAGE + count] = data[done : done + count]
            done += count

    def snapshot(self) -> tuple[list[Region], dict[int, bytes]]:
        regions = [Region(r.start, r.size, r.permissions, r.name, r.source) for r in self.regions]
        return regions, {page: bytes(data) for page, data in self.pages.items()}

    def restore(self, saved: tuple[list[Region], dict[int, bytes]]) -> None:
        regions, pages = saved
        self.regions = [Region(r.start, r.size, r.permissions, r.name, r.source) for r in regions]
        self._changed()
        self.pages = {page: bytearray(data) for page, data in pages.items()}
