# Addresses, address sets and memory, as a Python script for Ghidra sees them.
# @runtime PyGhidra
#
# Run unchanged by Ghidra's PyGhidra (tools/golden/dump_objects.py) and by `ouro headless`
# (tests/unit/test_objects.py), on tests.support.equate_sample loaded raw at 0x10000, for each
# language of tests.support.OBJECT_LANGUAGES; what it prints is its golden under
# tests/corpus/golden/objects/. Ghidra gives it the names ruff does not know.
# ruff: noqa: F821
from ghidra.program.model.address import (
    AddressOutOfBoundsException,
    AddressOverflowException,
    AddressSet,
)
from ghidra.program.model.mem import MemoryAccessException


def show(*parts):
    print(" | ".join(str(part) for part in parts))


def refused(what, step):
    try:
        show(what, step())
    except (AddressOutOfBoundsException, AddressOverflowException, MemoryAccessException) as error:
        show(what, "refused", error.getMessage())


program = currentProgram
show("program", program.getName(), program.getLanguageID(), program.getExecutableFormat())
show("compiler", program.getCompilerSpec().getCompilerSpecID())
show("bounds", program.getImageBase(), program.getMinAddress(), program.getMaxAddress())

factory = program.getAddressFactory()
space = factory.getDefaultAddressSpace()
show("space", space, space.getName(), space.getSize(), space.getPointerSize())
show("space ends", space.getMinAddress(), space.getMaxAddress(), space.isMemorySpace())
show("parsed", factory.getAddress("0x10004"), factory.getAddress("ram:10008"))
show("not parsed", factory.getAddress("nowhere:10"), factory.getAddress("zz"))

start = toAddr(0x10000)
show("address", start, start.getOffset(), start.getAddressSpace())
show("text", start.toString(True), start.toString("0x"), start.toString(False, True))
show("moved", start.add(4), start.subtract(1), start.next(), start.previous())
show("apart", start.add(0x20).subtract(start), start.subtract(start.add(0x20)))
show("order", start.compareTo(start.add(1)), start.add(1).compareTo(start), start.compareTo(start))
show("same", start.equals(toAddr(0x10000)), start.equals(start.add(1)))
top = space.getMaxAddress()
show("top", top, top.getOffset(), top.next(), space.getMinAddress().previous())
show("wrapped", top.addWrap(2), space.getMinAddress().subtractWrap(1))
refused("past the top", lambda: top.add(1))
refused("below the bottom", lambda: space.getMinAddress().subtract(1))
refused("no wrap", lambda: top.addNoWrap(0x10))
show("beans", start.offset, start.addressSpace.name, program.name)

ranges = AddressSet(start, start.add(0xF))
ranges.add(start.add(0x10), start.add(0x1F))
ranges.add(start.add(0x40))
show("set", ranges, ranges.getNumAddresses(), ranges.getNumAddressRanges())
show("set ends", ranges.getMinAddress(), ranges.getMaxAddress(), ranges.isEmpty())
show("holds", ranges.contains(start.add(5)), ranges.contains(start.add(0x30)))
show(
    "holds range", ranges.contains(start, start.add(0x1F)), ranges.contains(start, start.add(0x20))
)
show(
    "meets",
    ranges.intersects(start.add(0x30), start.add(0x40)),
    ranges.intersects(start.add(0x30), start.add(0x3F)),
)
ranges.delete(start.add(4), start.add(7))
show("cut", ranges)
for one in ranges.getAddressRanges():
    show("range", one, one.getMinAddress(), one.getMaxAddress(), one.getLength())
show("from", [str(one) for one in ranges.getAddressRanges(start.add(9), True)])
show("back", [str(one) for one in ranges.getAddressRanges(False)])
walk = ranges.getAddresses(start.add(0x1E), True)
seen = []
while walk.hasNext():
    seen.append(str(walk.next()))
show("addresses", seen)
other = AddressSet(start.add(2), start.add(9))
show("union", ranges.union(other))
show("intersect", ranges.intersect(other))
show("subtract", ranges.subtract(other))
show("xor", ranges.xor(other))
show("range at", ranges.getRangeContaining(start.add(9)), ranges.getRangeContaining(start.add(5)))
show("first last", ranges.getFirstRange(), ranges.getLastRange())
show("empty", AddressSet(), AddressSet().isEmpty(), AddressSet().getMinAddress())

memory = program.getMemory()
show("memory", memory, memory.getSize(), memory.getMinAddress(), memory.getMaxAddress())
show("memory holds", memory.contains(start), memory.contains(toAddr(0x50000)))
show("sets", memory.getExecuteSet(), memory.getLoadedAndInitializedAddressSet())
for block in memory.getBlocks():
    show("block", block, block.getName(), block.getStart(), block.getEnd(), block.getSize())
    show("block is", block.isInitialized(), block.isRead(), block.isWrite(), block.isExecute())
    show("block also", block.isVolatile(), block.isOverlay(), block.isMapped(), block.isLoaded())
    show("block holds", block.contains(start.add(4)), block.contains(toAddr(0x50000)))
show("block by name", memory.getBlock("ram"), memory.getBlock("none"))
show("block at", memory.getBlock(start.add(8)), memory.getBlock(toAddr(0x50000)))
show("bytes", memory.getByte(start), memory.getShort(start), memory.getInt(start))
show("long", memory.getLong(start.add(0x10)), memory.getInt(start, True))
show("flat bytes", getByte(start), getShort(start), getInt(start), getLong(start))
show("flat signed int", getInt(start.add(3)))
show("byte list", list(getBytes(start, 6)), bytes(getBytes(start, 6)).hex())
refused("unmapped", lambda: getByte(toAddr(0x50000)))
refused("unmapped memory", lambda: memory.getByte(toAddr(0x50000)))
show("program text", program)
show("current", currentAddress)
show("flat addresses", toAddr("ram:10008"), toAddr("zz"), toAddr(-1))
show("found", find(start, b"\x48\x8b"), find(start.add(0x20), b"\x48\x8b"))
show("found all", [str(one) for one in findBytes(start, "\\xaa\\xaa", 3)])
show("block range", memory.getBlock("ram").getAddressRange())
show("array", getBytes(start, 6)[0], getBytes(start, 6)[5], len(getBytes(start, 6)))
show("program set", AddressSet(program, start, start.add(3)))
