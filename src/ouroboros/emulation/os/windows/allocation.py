"""The memory a program asks Windows for: its pages, its heap, and what may be done with them."""

from __future__ import annotations

import struct

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.memory import EXECUTE, READ, WRITE
from ouroboros.emulation.os.process import HEAP, Process, library
from ouroboros.emulation.os.windows.declare import (
    INVALID_PARAMETER,
    fail,
    native,
    number,
    quiet,
    windows,
)
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value


@windows("HeapAlloc", 3)
@windows("RtlAllocateHeap", 3)
def _heap_alloc(os: Windows, args: list[Value]) -> Value:
    size = args[2]
    if size is None:
        return None
    block = os.allocate(size + 16)
    os.words(block, size)
    return block + 16


@windows("HeapFree", 3)
@windows("RtlFreeHeap", 3)
def _heap_free(os: Windows, args: list[Value]) -> Value:
    if args[2]:
        os.release(args[2] - 16)
    return 1


@windows("LocalFree", 1)
@windows("GlobalFree", 1)
def _local_free(os: Windows, args: list[Value]) -> Value:
    os.release(args[0])
    return 0  # nothing is the answer when it worked (Wine's dlls/kernelbase/memory.c)


@windows("HeapSize", 3)
@windows("RtlSizeHeap", 3)
def _heap_size(os: Windows, args: list[Value]) -> Value:
    return number(os, args[2] - 16) if args[2] else fail(os, INVALID_PARAMETER, 0xFFFFFFFF)


@windows("HeapReAlloc", 4)
@windows("RtlReAllocateHeap", 4)
def _heap_realloc(os: Windows, args: list[Value]) -> Value:
    heap, flags, block, size = args
    if not block or size is None:
        return None
    grown = _heap_alloc(os, [heap, flags, size])
    assert grown is not None
    os.engine.write(grown, os.engine.read(block, min(number(os, block - 16), size)))
    os.release(block - 16)
    return grown


windows("GetProcessHeap", 0)(lambda _os, _: HEAP)


@windows("IsBadReadPtr", 2)
@windows("IsBadWritePtr", 2)
@windows("IsBadStringPtrA", 2)
@windows("IsBadStringPtrW", 2)
def _bad_pointer(os: Windows, args: list[Value]) -> Value:
    return None if args[0] is None else int(os.engine.memory.region_at(args[0]) is None)


# What Windows calls a region's protection, by what may be done there (execute, write, read).
PROTECTION = {0: 1, 4: 2, 6: 4, 2: 4, 1: 0x10, 5: 0x20, 7: 0x40, 3: 0x40}


def _region_told(os: Windows, address: int) -> tuple[int, ...]:
    """What `VirtualQuery` says of an address: its page, where the region starts and the
    protection it had first, how far it goes from the page, its state, protection and kind."""
    memory, page = os.engine.memory, address & ~0xFFF
    region = memory.region_at(address)
    if region is None:
        above = min((r.start for r in memory.regions if r.start > address), default=1 << 47)
        return page, 0, 0, above - page, 0x10000, 1, 0
    kind = 0x1000000 if region.name.endswith((".dll", ".exe")) or region.source else 0x20000
    protection = PROTECTION[region.permissions & 7]
    return page, region.start, protection, region.stop - page, 0x1000, protection, kind


def _queried(os: Windows, args: list[Value]) -> Value:
    """Checked against Wine's `dlls/kernelbase/memory.c` and `kernel32/tests/virtual.c`:
    the record of the region an address is in, or of the free room it is in; a record too
    small is error 24, and the answer is the record's size.

    ponytail: a whole mapped region is one record, as if every page of it were alike.
    """
    address, to, room = args
    if address is None or room is None or not to:
        return None
    layout = "<2QI4xQ3I4x" if os.word == 8 else "<7I"
    if room < struct.calcsize(layout):
        return fail(os, 24)
    os.engine.write(to, struct.pack(layout, *_region_told(os, address)))
    return struct.calcsize(layout)


windows("VirtualQuery", 3)(_queried)
windows("VirtualQueryEx", 4)(lambda os, args: _queried(os, args[1:]))


def _placed(os: Process, address: Value, size: Value, kind: Value) -> Value:
    """Memory at an address of the program's choosing: that address, or none at all.

    Windows never answers with another address than the one asked for (Wine's
    dlls/ntdll/unix/virtual.c): a reservation is granted where it is free, at a multiple
    of 64 KiB, and committing alone succeeds only over memory already there. A loader
    that asks for its image's own base relies on this to know whether to relocate.
    """
    assert isinstance(os, Windows)
    if not address:
        return os.allocate(size, whole=True)
    if size is None or kind is None:
        return None
    memory = os.engine.memory
    start, stop = address & ~0xFFF, (address + (size or 1) + 0xFFF) & ~0xFFF
    # ponytail: "already there" is one region holding the whole range; a range laid
    # over several regions is refused, which Windows would grant.
    held = memory.region_at(start)
    if held is not None and stop <= held.stop:
        return start
    start &= ~0xFFFF
    taken = any(region.start < stop and start < region.stop for region in memory.regions)
    if taken or not kind & 0x2000:
        os.last_error = 487  # ERROR_INVALID_ADDRESS
        return 0
    memory.map(start, stop - start, READ | WRITE, "allocated")
    return start


@library("VirtualAlloc", 4)
def _virtual_alloc(os: Process, args: list[Value]) -> Value:
    return _placed(os, args[0], args[1], args[2])


@library("VirtualAllocEx", 5)
def _virtual_alloc_ex(os: Process, args: list[Value]) -> Value:
    return _placed(os, args[1], args[2], args[3])


@library("LocalAlloc", 2)
@library("GlobalAlloc", 2)
def _local_alloc(os: Process, args: list[Value]) -> Value:
    return os.allocate(args[1])


@native("NtAllocateVirtualMemory")
def _nt_allocate(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    _, base, _, size, kind, _ = args
    wanted = None if not size else int.from_bytes(os.engine.read(size, os.word), "little")
    asked = int.from_bytes(os.engine.read(base, os.word), "little") if base else 0
    got = _placed(os, asked, wanted, kind)
    if not got:
        return None if got is None else 0xC0000018  # STATUS_CONFLICTING_ADDRESSES
    os.put(base, got, os.word)
    return hide.SUCCESS


quiet({"VirtualFree": 3, "FlushInstructionCache": 3, "VirtualProtectEx": 5}, 1)


@library("VirtualProtect", 4)
def _virtual_protect(os: Process, args: list[Value]) -> Value:
    """Memory made executable is remembered, so running it later is not called odd.

    ponytail: a protection that lets code run is given to the whole region the address
    is in, the old protection is told as read-write or all three, and taking a right
    away does nothing. Keep protections by page when a sample depends on a fault.
    """
    assert isinstance(os, Windows)
    region = None if args[0] is None else os.engine.memory.region_at(args[0])
    if args[0] is None or args[2] is None:
        return None
    if region is None:
        os.last_error = 487  # ERROR_INVALID_ADDRESS
        return 0
    os.put(args[3], 0x40 if region.permissions & EXECUTE else 4)
    if args[2] & 0xF0:  # the four protections that let code run
        os.engine.memory.protect(region.start, region.permissions | EXECUTE)
    return 1


for _name in ("NtProtectVirtualMemory", "NtWriteFile", "NtReadFile", "NtDelayExecution",
              "NtSetInformationProcess", "NtSetContextThread"):  # fmt: skip
    native(_name)(lambda _os, _args: hide.SUCCESS)


# ponytail: accepted and not kept; an exception raised in code a program loaded for
# itself is dispatched without these tables, so only its vectored handlers see it.
quiet({"RtlAddFunctionTable": 3, "RtlDeleteFunctionTable": 1}, 1)
quiet({"NtFlushInstructionCache": 3, "ZwFlushInstructionCache": 3})
