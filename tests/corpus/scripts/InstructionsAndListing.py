# Instructions and the listing, as a Python script for Ghidra sees them.
# @runtime PyGhidra
#
# Run unchanged by Ghidra's PyGhidra (tools/golden/dump_objects.py) and by `ouro headless`
# (tests/unit/test_objects.py), on tests.support.equate_sample loaded raw at 0x10000, for each
# language of tests.support.OBJECT_LANGUAGES; what it prints is its golden under
# tests/corpus/golden/objects/. Ghidra gives it the names ruff does not know.
# ruff: noqa: F821
from ghidra.program.model.address import Address, AddressSet
from ghidra.program.model.lang import OperandType, Register
from ghidra.program.model.scalar import Scalar
from ghidra.program.model.symbol import RefType
from java.lang import IllegalArgumentException


def show(*parts):
    print(" | ".join(str(part) for part in parts))


def kind(thing):
    """An object an operand shows, in words: what it is and its text."""
    for name, cls in (("register", Register), ("scalar", Scalar), ("address", Address)):
        if isinstance(thing, cls):
            return name + " " + str(thing)
    return "other " + str(thing)


def where(instruction):
    return None if instruction is None else str(instruction.getAddress())


def places(instructions):
    return [where(instruction) for instruction in instructions]


def flags(kind_of):
    """An operand type in the words of OperandType's tests."""
    tests = (
        ("register", OperandType.isRegister),
        ("scalar", OperandType.isScalar),
        ("address", OperandType.isAddress),
        ("code", OperandType.isCodeReference),
        ("data", OperandType.isDataReference),
        ("dynamic", OperandType.isDynamic),
        ("indirect", OperandType.isIndirect),
    )
    return [name for name, test in tests if test(kind_of)]


def operand(instruction, index):
    kind_of = instruction.getOperandType(index)
    return (
        instruction.getDefaultOperandRepresentation(index),
        hex(kind_of),
        flags(kind_of),
        [kind(thing) for thing in instruction.getOpObjects(index)],
        instruction.getRegister(index),
        instruction.getScalar(index),
        instruction.getAddress(index),
    )


def beyond(instruction):
    """What an instruction answers for an operand before its first and after its last."""
    show("out of range", where(instruction))
    for index in (-1, instruction.getNumOperands()):
        show(
            "  beyond",
            index,
            len(instruction.getOpObjects(index)),
            instruction.getDefaultOperandRepresentation(index),
            hex(instruction.getOperandType(index)),
            instruction.getRegister(index),
            instruction.getScalar(index),
            instruction.getAddress(index),
        )


def told(instruction):
    count = instruction.getNumOperands()
    code = " ".join(f"{one & 0xFF:02x}" for one in instruction.getBytes())
    show(where(instruction), instruction, instruction.getMnemonicString(), count, code)
    show(
        "  extent",
        instruction.getLength(),
        instruction.getMinAddress(),
        instruction.getMaxAddress(),
    )
    for index in range(count):
        show("  operand", index, *operand(instruction, index))
    show(
        "  flow",
        instruction.getFlowType(),
        sorted(str(one) for one in instruction.getFlows()),
        instruction.getFallThrough(),
    )
    show("  around", where(instruction.getNext()), where(instruction.getPrevious()))
    show("  references", [str(ref.getToAddress()) for ref in instruction.getReferencesFrom()])


# Code that reads the same on x86-64 and x86-32, but for the size of a register: no REX byte,
# and memory named by absolute 32-bit addresses (a SIB byte with no base and no index).
CODE = bytes.fromhex(
    "e83b000000"  # 00: call 0x40
    "7409"  # 05: jz 0x10
    "eb17"  # 07: jmp 0x20
    "cccccccccccccc"  # 09
    "8b042580000300"  # 10: mov eax, [0x30080]
    "89042584000300"  # 17: mov [0x30084], eax
    "eb00"  # 1e: jmp 0x20, the next instruction
    "8d042588000300"  # 20: lea eax, [0x30088]
    "6bc105"  # 27: imul eax, ecx, 5
    "8b4110"  # 2a: mov eax, [ecx + 0x10]
    "f3a4"  # 2d: rep movsb
    "50"  # 2f: push eax
    "58"  # 30: pop eax
    "ff142590000300"  # 31: call [0x30090]
    "6878563412"  # 38: push 0x12345678
    "ffe0"  # 3d: jmp eax
    "cc"  # 3f
    "b801000000"  # 40: mov eax, 1
    "83c0ff"  # 45: add eax, -1
    "8d4110"  # 48: lea eax, [ecx + 0x10]
    "c20800"  # 4b: ret 8
)
CODE += b"\xcc" * (0x80 - len(CODE)) + bytes(16) + bytes.fromhex("4000030000000000") + bytes(8)
start = toAddr(0x30000)
createMemoryBlock("code", start, CODE, False)
disassemble(start)
listing = currentProgram.getListing()

show("count", listing.getNumInstructions())
for instruction in listing.getInstructions(start, True):
    told(instruction)

first = listing.getInstructionAt(start)
for offset in (0x00, 0x17, 0x38):
    beyond(listing.getInstructionAt(start.add(offset)))
show(
    "inside",
    listing.getInstructionAt(start.add(1)),
    where(listing.getInstructionContaining(start.add(1))),
)
show(
    "gap",
    where(listing.getInstructionAfter(start.add(0x09))),
    where(listing.getInstructionBefore(start.add(0x10))),
)
show("down", places(listing.getInstructions(start.add(0x20), False)))
show("up", places(listing.getInstructions(start.add(0x40), True)))
part = AddressSet(start.add(0x10), start.add(0x2F))
show(
    "in part",
    places(listing.getInstructions(part, True)),
    places(listing.getInstructions(part, False)),
)
parts = AddressSet(start.add(0x10), start.add(0x17))
parts.add(start.add(0x40), start.add(0x4B))
show(
    "in parts",
    places(listing.getInstructions(parts, True)),
    places(listing.getInstructions(parts, False)),
)
show("every", places(listing.getInstructions(True)), places(listing.getInstructions(False))[:3])
show(
    "same",
    listing.getInstructionAt(start) == first,
    first == listing.getInstructionAt(start.add(5)),
    first.hashCode(),
)

show(
    "flat",
    where(getFirstInstruction()),
    where(getLastInstruction()),
    where(getInstructionAfter(first)),
    where(getInstructionBefore(start.add(0x40))),
    where(getInstructionAt(start.add(0x45))),
    where(getInstructionContaining(start.add(0x46))),
)

# Scalars an operand shows and scripts make, and when two scalars or registers are equal.
add = listing.getInstructionAt(start.add(0x45))
values = (
    add.getScalar(1),
    listing.getInstructionAt(start.add(0x38)).getScalar(0),
    Scalar(64, -1, True),
    Scalar(64, -1, False),
    Scalar(8, 0x80, False),
)
for value in values:
    show(
        "scalar",
        value,
        value.getValue(),
        value.getUnsignedValue(),
        value.getSignedValue(),
        value.bitLength(),
        value.isSigned(),
        value.hashCode(),
    )
show(
    "equal",
    values[0] == add.getScalar(1),
    values[0] == values[1],
    values[2] == values[3],
    values[2] == Scalar(32, -1, True),
    Scalar(32, -1, True) == Scalar(32, -1, False),
    add.getRegister(0) == add.getOpObjects(0)[0],
    add.getRegister(0) == listing.getInstructionAt(start.add(0x40)).getRegister(0),
    add.getRegister(0) == add.getScalar(1),
    len({add.getRegister(0), add.getOpObjects(0)[0]}),
    values[1] == Scalar(64, 0x12345678, True),
    listing.getInstructionAt(start.add(0x38)).getOpObjects(0)[0].isSigned(),
    values[1] == values[4],
)
try:
    Scalar(65, 1)
except IllegalArgumentException as error:
    show("no scalar", error.getMessage())

# What an operand answers once its references change: one made for it, and those taken away.
lea = listing.getInstructionAt(start.add(0x20))
made = createMemoryReference(lea, 1, toAddr(0x30088), RefType.DATA)
show("referred", hex(lea.getOperandType(1)), lea.getAddress(1), made.isPrimary())
load = listing.getInstructionAt(start.add(0x10))
removeReference(getReference(load, toAddr(0x30080)))
gone = [str(ref.getToAddress()) for ref in load.getReferencesFrom()]
show("unreferred", hex(load.getOperandType(1)), load.getAddress(1), gone)
removeReference(getReference(first, toAddr(0x30040)))
flows = [str(one) for one in first.getFlows()]
show("unflowed", flows, first.getAddress(0), hex(first.getOperandType(0)))

# Of the references a computed jump is given, one through a pointer is not one of its flows.
jump = listing.getInstructionAt(start.add(0x3D))
createMemoryReference(jump, 0, start.add(0x40), RefType.COMPUTED_JUMP)
createMemoryReference(jump, 0, start.add(0x20), RefType.INDIRECTION)
kinds = [str(ref.getReferenceType()) for ref in jump.getReferencesFrom()]
show("computed", kinds, [str(one) for one in jump.getFlows()])
