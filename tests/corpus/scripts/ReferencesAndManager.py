# References and the reference manager, as a Python script for Ghidra sees them.
# @runtime PyGhidra
#
# Run unchanged by Ghidra's PyGhidra (tools/golden/dump_objects.py) and by `ouro headless`
# (tests/unit/test_objects.py), on tests.support.equate_sample loaded raw at 0x10000, for each
# language of tests.support.OBJECT_LANGUAGES; what it prints is its golden under
# tests/corpus/golden/objects/. Ghidra gives it the names ruff does not know.
# ruff: noqa: F821
from ghidra.program.flatapi import FlatProgramAPI
from ghidra.program.model.address import AddressSet
from ghidra.program.model.symbol import RefType, SourceType


def show(*parts):
    print(" | ".join(str(part) for part in parts))


def told(reference):
    """A reference in words: where from and to, what kind, on which operand, and how made."""
    if reference is None:
        return None
    parts = (
        reference.getFromAddress(),
        reference.getToAddress(),
        reference.getReferenceType(),
        reference.getOperandIndex(),
        "primary" if reference.isPrimary() else "not primary",
        reference.getSource(),
    )
    return " ".join(str(part) for part in parts)


def all_told(references):
    return [told(reference) for reference in references]


# Code that reads the same on x86-64 and x86-32: memory is named by absolute 32-bit
# addresses (a SIB byte with no base and no index), so both read the same places.
CODE = bytes.fromhex(
    "e83b000000"  # 00: call 0x40
    "7409"  # 05: jz 0x10
    "eb17"  # 07: jmp 0x20
    "cccccccccccccc"  # 09
    "8b042580000300"  # 10: mov eax, [0x30080]
    "89042584000300"  # 17: mov [0x30084], eax
    "eb00"  # 1e: jmp 0x20, the next instruction
    "8d042588000300"  # 20: lea eax, [0x30088]
    "ff04258c000300"  # 27: inc dword ptr [0x3008c]
    "ff142590000300"  # 2e: call [0x30090]
    "b894000300"  # 35: mov eax, 0x30094
    "c3"  # 3a: ret
    "cccccccccc"  # 3b
    "b801000000"  # 40: mov eax, 1
    "c3"  # 45: ret
)
CODE += b"\xcc" * (0x80 - len(CODE)) + bytes(16) + bytes.fromhex("4000030000000000") + bytes(8)
start = toAddr(0x30000)
createMemoryBlock("code", start, CODE, False)
disassemble(start)
manager = currentProgram.getReferenceManager()
for offset in (0x00, 0x05, 0x07, 0x10, 0x17, 0x1E, 0x20, 0x27, 0x2E, 0x35, 0x3A, 0x40):
    at = start.add(offset)
    show("from", at, all_told(getReferencesFrom(at)))
for offset in (0x10, 0x20, 0x40, 0x80, 0x84, 0x88, 0x8C, 0x90, 0x94):
    at = start.add(offset)
    show("to", at, all_told(getReferencesTo(at)), manager.getReferenceCountTo(at))
show(
    "counts",
    manager.getReferenceCountFrom(start.add(0x2E)),
    manager.hasReferencesFrom(start.add(0x3A)),
)
show("sources", [str(at) for at in manager.getReferenceSourceIterator(start, True)])
show("destinations", [str(at) for at in manager.getReferenceDestinationIterator(start, True)])
show("by operand", all_told(manager.getReferencesFrom(start.add(0x10), 1)))
show("primary", told(manager.getPrimaryReferenceFrom(start.add(0x10), 1)))
show("one", told(manager.getReference(start, start.add(0x40), -1)))
first = getReferencesFrom(start)[0]
show("string", first)
kinds = (first.isMemoryReference(), first.isOperandReference(), first.isMnemonicReference())
show("kinds", kinds, first.isStackReference(), first.isExternalReference(), first.getSymbolID())
called = start.add(0x40)
show("iterated", all_told(manager.getReferencesTo(called)), manager.hasReferencesTo(called))
show("flows", all_told(manager.getFlowReferencesFrom(start.add(0x05))))
# References a script makes, takes away and makes primary.
scalar = getInstructionAt(start.add(0x35))
made = createMemoryReference(scalar, 1, start.add(0x94), RefType.DATA)
show("made", told(made), all_told(getReferencesTo(start.add(0x94))))
again = createMemoryReference(scalar, 1, start.add(0x98), RefType.READ)
show("second", told(again), all_told(getReferencesFrom(start.add(0x35))))
setReferencePrimary(again, True)
show("swapped", all_told(getReferencesFrom(start.add(0x35))))
removeReference(made)
show(
    "removed",
    all_told(getReferencesFrom(start.add(0x35))),
    all_told(getReferencesTo(start.add(0x94))),
)
manager.removeAllReferencesFrom(start.add(0x10))
show(
    "cleared",
    all_told(getReferencesFrom(start.add(0x10))),
    all_told(getReferencesTo(start.add(0x80))),
)
# What a type of reference says of itself.
show("read", RefType.READ, RefType.READ.isRead(), RefType.READ.isWrite(), RefType.READ.isData())
show(
    "call",
    RefType.UNCONDITIONAL_CALL.isCall(),
    RefType.UNCONDITIONAL_CALL.isFlow(),
    RefType.CONDITIONAL_JUMP.isConditional(),
)
show(
    "words",
    RefType.READ_WRITE.getDisplayString(),
    RefType.COMPUTED_CALL,
    made.getSource() == SourceType.USER_DEFINED,
)
# More shapes of instruction, in a block of their own, which read the same on both.
MORE = bytes.fromhex(
    "f3a4"  # 00: rep movsb
    "c704258400030094000300"  # 02: mov dword ptr [0x30084], 0x30094
    "833c258000030001"  # 0d: cmp dword ptr [0x30080], 1
    "8b048580000300"  # 15: mov eax, [eax*4 + 0x30080]
    "e800000000"  # 1c: call 0x31021, the next instruction
    "ff242590000300"  # 21: jmp [0x30090]
)
more = toAddr(0x31000)
createMemoryBlock("more", more, MORE, False)
disassemble(more)
for offset in (0x00, 0x02, 0x0D, 0x15, 0x1C, 0x21):
    at = more.add(offset)
    show("more", at, all_told(getReferencesFrom(at)))
# A type added where there is one to the same place on the same operand: a plainer one
# changes nothing, and another makes both.
compared = getInstructionAt(more.add(0x0D))
plainer = createMemoryReference(compared, 0, toAddr(0x30080), RefType.DATA)
both = createMemoryReference(compared, 0, toAddr(0x30080), RefType.WRITE)
show("combined", told(plainer), told(both), all_told(getReferencesTo(toAddr(0x30080))))
# One made comes after those Ghidra made when it disassembled, wherever it is from.
jumped = getInstructionAt(start.add(0x05))
late = createMemoryReference(jumped, 0, toAddr(0x30090), RefType.DATA)
show("late", told(late), all_told(getReferencesTo(toAddr(0x30090))))
setReferencePrimary(getReferencesFrom(start.add(0x05))[0], False)
show(
    "no primary",
    all_told(getReferencesFrom(start.add(0x05))),
    told(manager.getPrimaryReferenceFrom(start.add(0x05), 0)),
)
show("backward", [str(at) for at in manager.getReferenceSourceIterator(start.add(0x20), False)])
show("flat", all_told(FlatProgramAPI(currentProgram).getReferencesFrom(more.add(0x1C))))
# A reference found by where it goes, the flow ones among several, and one made primary
# with no word on it.
show(
    "found",
    told(manager.getReference(start.add(0x05), toAddr(0x30090), 0)),
    told(getReference(jumped, toAddr(0x30090))),
    all_told(manager.getFlowReferencesFrom(start.add(0x05))),
)
setReferencePrimary(getReferencesFrom(start.add(0x05))[0])
show("primary again", all_told(getReferencesFrom(start.add(0x05))))
# Two objects of one reference are equal and hash alike; references are in the order they
# were made, and compare by where they are from, then the operand, then where they go.
first = getReferencesFrom(start)[0]
show(
    "equal",
    first == getReferencesFrom(start)[0],
    first == getReferencesFrom(start.add(0x05))[0],
    first.hashCode(),
)
stored = getInstructionAt(more.add(0x02))
createMemoryReference(stored, 1, toAddr(0x30000), RefType.DATA)
createMemoryReference(stored, -1, toAddr(0x30098), RefType.DATA)
written = getReferencesFrom(more.add(0x02))
show("order", all_told(written), written[0].compareTo(written[1]), written[1].compareTo(written[2]))
# A reference from data is on its operand 0.
pointer = createDWord(toAddr(0x30098))
show("data", told(createMemoryReference(pointer, toAddr(0x30010), RefType.DATA)))
# Every type, as it says of itself.
TYPES = (
    "INVALID",
    "FLOW",
    "FALL_THROUGH",
    "UNCONDITIONAL_JUMP",
    "CONDITIONAL_JUMP",
    "UNCONDITIONAL_CALL",
    "CONDITIONAL_CALL",
    "TERMINATOR",
    "COMPUTED_JUMP",
    "CONDITIONAL_TERMINATOR",
    "COMPUTED_CALL",
    "CALL_TERMINATOR",
    "COMPUTED_CALL_TERMINATOR",
    "CONDITIONAL_CALL_TERMINATOR",
    "CONDITIONAL_COMPUTED_CALL",
    "CONDITIONAL_COMPUTED_JUMP",
    "JUMP_TERMINATOR",
    "INDIRECTION",
    "CALL_OVERRIDE_UNCONDITIONAL",
    "JUMP_OVERRIDE_UNCONDITIONAL",
    "CALLOTHER_OVERRIDE_CALL",
    "CALLOTHER_OVERRIDE_JUMP",
    "THUNK",
    "DATA",
    "PARAM",
    "DATA_IND",
    "READ",
    "WRITE",
    "READ_WRITE",
    "READ_IND",
    "WRITE_IND",
    "READ_WRITE_IND",
    "EXTERNAL_REF",
)
SAYS = (
    "isFlow",
    "isData",
    "isRead",
    "isWrite",
    "isIndirect",
    "isCall",
    "isJump",
    "isComputed",
    "isConditional",
    "isUnConditional",
    "isTerminal",
    "isOverride",
    "hasFallthrough",
    "isFallthrough",
)
for name in TYPES:
    kind = getattr(RefType, name)
    says = [word for word in SAYS if getattr(kind, word)()]
    show("type", name, kind, kind.getValue(), kind.hashCode(), kind.getDisplayString(), says)
show("type equal", RefType.READ.equals(RefType.READ), RefType.READ.equals(RefType.WRITE))
# The rest of the manager's walks and changes.
memory = currentProgram.getMemory()
show(
    "in memory",
    [str(at) for at in manager.getReferenceSourceIterator(memory, True)],
    [str(at) for at in manager.getReferenceDestinationIterator(memory, False)],
    manager.getReferenceSourceCount(),
    manager.getReferenceDestinationCount(),
)
show("every", all_told(manager.getReferenceIterator(more)))
show(
    "has flow",
    manager.hasFlowReferencesFrom(start.add(0x05)),
    manager.hasFlowReferencesFrom(start.add(0x17)),
)
retyped = manager.updateRefType(getReferencesFrom(start.add(0x17))[0], RefType.DATA)
show("retyped", told(retyped), all_told(getReferencesTo(toAddr(0x30084))))
manager.removeAllReferencesTo(toAddr(0x30020))
show(
    "none to",
    all_told(getReferencesTo(toAddr(0x30020))),
    all_told(getReferencesFrom(start.add(0x07))),
)
manager.removeAllReferencesFrom(more, more.add(0x1C))
show("none from", [str(at) for at in manager.getReferenceSourceIterator(more, True)])

# A walk of a set begins at its lowest address, up or down.
part = AddressSet(toAddr(0x30010), toAddr(0x30090))
show(
    "in part",
    [str(at) for at in manager.getReferenceSourceIterator(part, True)],
    [str(at) for at in manager.getReferenceDestinationIterator(part, True)],
    [str(at) for at in manager.getReferenceDestinationIterator(part, False)],
    [
        str(at)
        for at in manager.getReferenceSourceIterator(AddressSet(start.add(0x05), more), False)
    ],
)
show("every from", all_told(manager.getReferenceIterator(start.add(0x05)))[:3])

# A reference that is no longer there cannot be given another type.
gone = getReferencesFrom(start.add(0x05))[0]
manager.delete(gone)
show("retype gone", told(gone), manager.updateRefType(gone, RefType.READ))

space = currentProgram.getAddressFactory().getDefaultAddressSpace()
show("hashes", space.hashCode(), space.getMaxAddress().hashCode(), more.add(0x21).hashCode())

# Both ends of a range are taken.
manager.removeAllReferencesFrom(start.add(0x05), start.add(0x17))
show("cut from", [str(at) for at in manager.getReferenceSourceIterator(start, True)])

# Two references from one operand are in the order of where they go; one given another type
# keeps its place; and one no longer there is given back as it is for the type it has.
loaded = start.add(0x35)
operand = getReferencesFrom(loaded)[0].getOperandIndex()
manager.addMemoryReference(loaded, toAddr(0x30080), RefType.DATA, SourceType.USER_DEFINED, operand)
first, second = getReferencesFrom(loaded)
show("by target", first.compareTo(second), second.compareTo(first))
manager.updateRefType(first, RefType.WRITE)
show("in place", all_told(getReferencesFrom(loaded)))
show("same type gone", told(manager.updateRefType(gone, gone.getReferenceType())))
