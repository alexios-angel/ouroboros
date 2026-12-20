# The p-code of instructions, and what it says of their operands, as a Python script for
# Ghidra sees it.
# @runtime PyGhidra
#
# Run unchanged by Ghidra's PyGhidra (tools/golden/dump_objects.py) and by `ouro headless`
# (tests/unit/test_objects.py), on tests.support.equate_sample loaded raw at 0x10000, for each
# language of tests.support.OBJECT_LANGUAGES; what it prints is its golden under
# tests/corpus/golden/objects/. Ghidra gives it the names ruff does not know.
# ruff: noqa: F821
from ghidra.program.model.address import Address
from ghidra.program.model.lang import Register
from ghidra.program.model.pcode import PcodeOp, Varnode
from ghidra.program.model.scalar import Scalar


def show(*parts):
    print(" | ".join(str(part) for part in parts))


def kind(thing):
    """An object p-code reads or writes, in words: what it is and its text."""
    for name, cls in (("register", Register), ("scalar", Scalar), ("address", Address)):
        if isinstance(thing, cls):
            return name + " " + str(thing)
    return "other " + str(thing)


# The code of InstructionsAndListing.py, and instructions after it: it reads the same on x86-64
# and x86-32, but for the size of a register.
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
    "660fc2c100"  # 4e: cmpeqpd xmm0, xmm1, whose predicate operand exports nothing
    "0f1f00"  # 53: nop dword ptr [eax], which has no p-code
    "c3"  # 56: ret
    "ffd0"  # 57: call eax, which goes through a register
    "c4c171fcc9"  # 59: vpaddb xmm1, xmm1, xmm9, whose p-code has a constant of 16 bytes
    "c3"  # 5e: ret
)
CODE += b"\xcc" * (0x80 - len(CODE)) + bytes(16) + bytes.fromhex("4000030000000000") + bytes(8)
start = toAddr(0x30000)
createMemoryBlock("code", start, CODE, False)
disassemble(start)
disassemble(start.add(0x4E))
disassemble(start.add(0x57))
listing = currentProgram.getListing()

for instruction in listing.getInstructions(start, True):
    show(instruction.getAddress(), instruction)
    for op in instruction.getPcode():
        show("  op", op)
    show("  in", [kind(thing) for thing in instruction.getInputObjects()])
    show("  out", [kind(thing) for thing in instruction.getResultObjects()])
    count = instruction.getNumOperands()
    show("  refs", [str(instruction.getOperandRefType(n)) for n in range(-1, count + 1)])
    show("  from", instruction.getFallFrom())

# One operation, its varnodes and a register, asked what a script asks of them.
add = listing.getInstructionAt(start.add(0x45))
op = next(one for one in add.getPcode() if one.getOpcode() == PcodeOp.INT_ADD)
seqnum = op.getSeqnum()
show(
    "op",
    op.getMnemonic(),
    PcodeOp.getMnemonic(PcodeOp.LOAD),
    PcodeOp.getMnemonic(200),
    op.getNumInputs(),
    op.isAssignment(),
    len(add.getPcode(True)),
    PcodeOp.FLOAT_INT2FLOAT,
    PcodeOp.FLOAT_ROUND,
    [one.isAssignment() for one in listing.getInstructionAt(start).getPcode()],
)
show("seqnum", seqnum, seqnum.getTarget(), seqnum.getTime(), seqnum.getOrder())
show(
    "inputs",
    op.getInput(-1),
    op.getInput(2),
    [str(one) for one in op.getInputs()],
    op.getOutput() == op.getInput(0),
    op.getOutput() == op.getInput(1),
    op.getOutput().hashCode(),
)
language = currentProgram.getLanguage()
load = next(
    one
    for one in listing.getInstructionAt(start.add(0x2A)).getPcode()
    if one.getOpcode() == PcodeOp.LOAD
)
call = listing.getInstructionAt(start).getPcode()[2]
for varnode in [op.getOutput(), op.getInput(1), *load.getInputs(), call.getInput(0)]:
    address = varnode.getAddress()
    show(
        "varnode",
        varnode,
        varnode.toString(language),
        address,
        address.toString(""),
        address.toString("0x"),
        address.hashCode(),
        address.isMemoryAddress(),
        address.isLoadedMemoryAddress(),
        address.isNonLoadedMemoryAddress(),
        address.isRegisterAddress(),
        address.isConstantAddress(),
        address.isUniqueAddress(),
        address.getAddressSpace().hasSignedOffset(),
        varnode.getOffset(),
        varnode.getSize(),
        varnode.getSpace(),
        varnode.isRegister(),
        varnode.isConstant(),
        varnode.isUnique(),
        varnode.isAddress(),
    )
# Two varnodes are one where their space, offset and size are.
eax = op.getOutput()
show(
    "equal",
    eax == Varnode(eax.getAddress(), 4),
    eax == Varnode(eax.getAddress(), 2),
    eax == Varnode(toAddr(0), 4),
    Varnode(toAddr(0), 4).hashCode(),
)
register = add.getRegister(0)
show(
    "register",
    register,
    register.getOffset(),
    register.getBitLength(),
    register.getMinimumByteSize(),
    register.getAddress(),
    register.hashCode(),
    register == language.getRegister("EAX"),
    register == language.getRegister("AX"),
)
# A register is found by its name as written, lower-cased or upper-cased, and by no other.
show(
    "register named",
    language.getRegister("eax"),
    language.getRegister("Eax"),
    language.getRegister("xmmtmp1_qa"),
    language.getRegister("XMMTMP1_QA"),
    language.getRegister("XmmTmp1_Qa"),
)
# The register Ghidra gives for a place and a size is the smallest that holds it.
show(
    "register at",
    language.getRegister(register.getAddress(), 3),
    language.getRegister(register.getAddress(), 3).getBitLength(),
    language.getRegister(register.getAddress(), 16),
    language.getRegister(toAddr(0), 4),
)

# An operand whose constructor exports nothing has no handle.
cmp = listing.getInstructionAt(start.add(0x4E))
show(
    "no handle",
    cmp.getNumOperands(),
    cmp.getOperandType(2),
    cmp.getScalar(2),
    cmp.getRegister(2),
    cmp.getAddress(2),
    [str(one) for one in cmp.getOpObjects(2)],
    "<" + str(cmp.getDefaultOperandRepresentation(2)) + ">",
)

# Nothing is before the first address, so nothing falls to an instruction there.
zero = toAddr(0)
createMemoryBlock("zero", zero, bytes.fromhex("90c3"), False)
disassemble(zero)
show(
    "fall from at 0",
    getInstructionAt(zero).getFallFrom(),
    getInstructionAt(zero.add(1)).getFallFrom(),
)
