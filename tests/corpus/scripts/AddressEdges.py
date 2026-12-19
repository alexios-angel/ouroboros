# Addresses, ranges, sets, blocks and memory at their edges, as a Python script for Ghidra
# sees them.
# @runtime PyGhidra
#
# Run unchanged by Ghidra's PyGhidra (tools/golden/dump_objects.py) and by `ouro headless`
# (tests/unit/test_objects.py), on tests.support.equate_sample loaded raw at 0x10000, for each
# language of tests.support.OBJECT_LANGUAGES; what it prints is its golden under
# tests/corpus/golden/objects/. Ghidra gives it the names ruff does not know.
# ruff: noqa: F821
import ghidra.program.model.address
from ghidra.program.model.address import (
    AddressFormatException,
    AddressOutOfBoundsException,
    AddressOverflowException,
    AddressRangeImpl,
    AddressSet,
)
from ghidra.program.model.mem import MemoryAccessException
from java.lang import IllegalArgumentException


def show(*parts):
    print(" | ".join(str(part) for part in parts))


def refused(what, step):
    try:
        show(what, step())
    except AddressOutOfBoundsException as error:
        show(what, "out of bounds", error.getMessage())
    except AddressOverflowException as error:
        show(what, "overflow", error.getMessage())
    except AddressFormatException as error:
        show(what, "format", error.getMessage())
    except MemoryAccessException as error:
        show(what, "memory", error.getMessage())
    except IllegalArgumentException as error:
        show(what, "argument", error.getMessage())


def walked(iterator):
    seen = []
    while iterator.hasNext():
        seen.append(str(iterator.next()))
    return seen


factory = currentProgram.getAddressFactory()
space = factory.getDefaultAddressSpace()
low, high = space.getMinAddress(), space.getMaxAddress()
start = toAddr(0x10000)
show("package", ghidra.program.model.address.AddressSet is AddressSet)
said = IllegalArgumentException("said").getMessage()
show("no message", AddressOutOfBoundsException().getMessage(), said)
unsaid = (AddressFormatException(), AddressOverflowException(), MemoryAccessException())
show("unsaid", *[one.getMessage() for one in unsaid])
show("space", space.getSize(), high, high.getOffset(), space.truncateOffset(-1))
show("signs", factory.getAddress("-1"), factory.getAddress("+10"))
show("other space", space.getAddress("register:10"), factory.getAddress("10000000000000000"))
refused("parse a sign", lambda: space.getAddress("ram:-"))
refused("parse too long", lambda: space.getAddress("1" * 17))
refused("parse past the top", lambda: space.getAddress("100000000"))
refused("parse no digits", lambda: space.getAddress("zz"))
refused("parse 64 bits", lambda: space.getAddress("ffffffffffffffff"))
refused("parse the least", lambda: space.getAddress("-10000000000000000"))
refused("parse past the least", lambda: space.getAddress("-10000000000000001"))
refused("offset past the top", lambda: space.getAddress(0x100000000))
refused("least sign extended", lambda: space.getAddress(-0x100000000))
refused("below sign extension", lambda: space.getAddress(-0x100000001))
show("space units", space.getAddressableUnitSize(), space.getSpaceID())
kinds = (space.isStackSpace(), space.isRegisterSpace(), space.isConstantSpace())
show("space kinds", *kinds, space.isUniqueSpace(), space.isOverlaySpace())
loaded = (space.isLoadedMemorySpace(), space.isNonLoadedMemorySpace())
show("space loaded", *loaded, space.isExternalSpace())
show("space signs", space.hasSignedOffset())

refused("back one", lambda: start.add(-1))
refused("to the top", lambda: high.subtract(1).add(1))
refused("down to zero", lambda: start.subtract(0x10000))
refused("ahead by a minus", lambda: start.subtract(-4))
show("long apart", high.subtract(low), low.subtract(high))
refused("past the top", lambda: high.add(1))
refused("past the top, no wrap", lambda: high.addNoWrap(1))
refused("below, no wrap", lambda: low.subtractNoWrap(1))
refused("far", lambda: start.add(0x100000000))
refused("far back", lambda: start.subtract(0x100000000))
refused("farthest", lambda: start.subtractNoWrap(-0x8000000000000000))
show("new address", start.getNewAddress(-1), start.getNewAddress(0x20))
refused("new address past the top", lambda: start.getNewAddress(0x100000000))
refused("below by a minus", lambda: low.add(-1))
refused("below by a minus, no wrap", lambda: low.addNoWrap(-1))
refused("farther", lambda: start.add(0x100000001))
refused("farther, no wrap", lambda: start.addNoWrap(0x100000001))
show("wrap far", start.addWrap(0x100000000), start.subtractWrap(0x100000000))
show("successor", start.isSuccessor(start.add(1)), start.isSuccessor(start), high.isSuccessor(low))
show("equal", start.equals(start.getOffset()), start.equals(toAddr(0x10000)))
show("unsigned", high.getUnsignedOffset(), high.getAddressableWordOffset())
show("text forms", start.toString(True, False), start.toString("at "))
show("text padded", start.toString(False, True), high.toString(True, True))
show("small", toAddr(-0x80000000), toAddr(0x7FFFFFFF))

backwards = AddressRangeImpl(start.add(3), start)
show("range", backwards, backwards.getLength(), backwards.getBigLength())
holds = [backwards.contains(start.add(n)) for n in (3, 4, -1)]
show("range holds", *holds)
meets = (
    backwards.intersects(start.add(3), start.add(9)),
    backwards.intersects(start.add(4), start.add(9)),
)
show("range meets", *meets, backwards.intersects(AddressRangeImpl(start.subtract(2), start)))
longer, same = AddressRangeImpl(start, start.add(4)), AddressRangeImpl(start, start.add(3))
show("range order", backwards.compareTo(longer), backwards.compareTo(same))
show("range against", *[backwards.compareTo(start.add(n)) for n in (9, 2, -1)])
show("range walk", [str(one) for one in backwards])
show("range equal", backwards.equals(same), backwards.equals(longer))
whole = AddressRangeImpl(low, high)
show("whole", whole, whole.getLength(), whole.getBigLength())

refused("set backwards", lambda: AddressSet(start.add(4), start))
joined = AddressSet(start.add(4), start.add(7))
joined.add(start, start.add(3))
show("joined below", joined, joined.getNumAddresses())
refused("add backwards", lambda: joined.add(start.add(9), start.add(8)))
refused("delete backwards", lambda: joined.delete(start.add(9), start.add(8)))
refused("holds backwards", lambda: joined.contains(start.add(9), start.add(8)))
show("meets backwards", joined.intersects(start.add(5), start.add(2)))
show("meets apart", joined.intersects(start.add(20), start.add(2)))
apart = AddressSet(start, start.add(3))
apart.add(start.add(8), start.add(9))
apart.add(start.add(12))
show("back from inside", [str(one) for one in apart.getAddressRanges(start.add(9), False)])
show("back from a gap", [str(one) for one in apart.getAddressRanges(start.add(5), False)])
show("forward from a gap", [str(one) for one in apart.getAddressRanges(start.add(5), True)])
show("addresses back", walked(apart.getAddresses(start.add(9), False)))
show("addresses back from a gap", walked(apart.getAddresses(start.add(6), False)))
show("addresses from a gap", walked(apart.getAddresses(start.add(10), True)))
show("same", apart.hasSameAddresses(AddressSet(apart)), apart.hasSameAddresses(joined))
show("equal sets", apart.equals(AddressSet(apart)), apart.equals(joined))
show("whole set", AddressSet(low, high).getNumAddresses())
show("one address set", AddressSet(start, start), AddressSet(start).getNumAddresses())
show("set of a range", AddressSet(backwards))
show("back from a low", [str(one) for one in apart.getAddressRanges(start.add(8), False)])
show("iterator back", walked(apart.iterator(False)))
show("iterator back from", walked(apart.iterator(start.add(8), False)))
show("addresses all back", walked(apart.getAddresses(False)))
shorter = AddressSet(start, start.add(2))
show("same lows", AddressSet(start, start.add(3)).hasSameAddresses(shorter))
show("factory", factory.getAddressSpace("ram") == space, factory.getAddressSpace("none"))
show("valid", factory.isValidAddress(start))
asked = askAddress("Where", "Address", "10010")
show("asked", asked, askAddress("Where", "Space", "ram:10020"), parseAddress("0x10030"))
refused("parse no address", lambda: parseAddress("zz"))

memory = currentProgram.getMemory()
made = createMemoryBlock("made", toAddr(0x20000), b"\x01\x80\xff\x7f", False)
blank = createMemoryBlock("blank", toAddr(0x30000), None, 0x10, False)
for block in (made, blank):
    show("made", block, block.isInitialized(), block.isRead(), block.isWrite(), block.isExecute())
show("blocks", [str(block) for block in getMemoryBlocks()])
show("found", getMemoryBlock("made") == made, getMemoryBlock(toAddr(0x30004)).getName())
show("memory now", memory, memory.getSize())
show("memory sets", memory.getExecuteSet(), memory.getLoadedAndInitializedAddressSet())
show("block edge", made.contains(toAddr(0x20003)), made.contains(toAddr(0x20004)))
show("made bytes", memory.getByte(toAddr(0x20001)), memory.getShort(toAddr(0x20002)))
show("made bytes big", memory.getShort(toAddr(0x20002), True), getByte(toAddr(0x20002)))
refused("no bytes", lambda: memory.getByte(toAddr(0x30000)))
refused("no flat bytes", lambda: getInt(toAddr(0x30000)))
show("array slice", list(getBytes(toAddr(0x20000), 4)[1:3]))
show("bytes past the end", list(getBytes(toAddr(0x20002), 4)))
show("no bytes asked", list(getBytes(toAddr(0x30000), 0)), list(getBytes(toAddr(0x50000), 0)))
refused("int past the end", lambda: getInt(toAddr(0x20002)))
refused("float past the end", lambda: getFloat(toAddr(0x20002)))
show("this program", getCurrentProgram() == currentProgram, memory.getBlock("made") == made)
show("is beans", made.initialized, blank.initialized, made.read, start.memoryAddress)
show("block beans", made.start, made.end, made.name, blank.size, blank.getSize())
show("blocks apart", made == blank)
show("no bean", hasattr(start, "Offset"), hasattr(made, "Name"))
show("memory ranges", [str(one) for one in memory])
for at in (0x20000, 0x20002, 0x20003):
    createByte(toAddr(at))
clearListing(AddressSet(toAddr(0x20000), toAddr(0x20002)))
show("cleared", *[getDataAt(toAddr(at)) is None for at in (0x20000, 0x20002, 0x20003)])
for block in (made, blank, getMemoryBlock("ram")):
    removeMemoryBlock(block)
show("emptied", memory.isEmpty(), len(memory.getBlocks()), memory)
