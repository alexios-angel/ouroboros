"""Ghidra's instructions, for scripts, with the registers, the numbers and the p-code they are
made of.
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING, Any

from ouroboros.api import java, references
from ouroboros.api.ghidra.addresses import Address
from ouroboros.api.ghidra.beans import Bean, Wrapper
from ouroboros.api.ghidra.errors import AddressOutOfBoundsException, AddressOverflowException
from ouroboros.api.ghidra.symbols import Reference
from ouroboros.api.java import ByteArray, IllegalArgumentException, UnsupportedOperationException
from ouroboros.api.java_collections import HashSet
from ouroboros.api.references import OperandType, RefType
from ouroboros.db.program import InstructionRow
from ouroboros.sleigh import operands
from ouroboros.sleigh.types import (
    BRANCH,
    CALL,
    CBRANCH,
    CONST_SPACE,
    LOAD,
    OPCODES,
    STORE,
    RawPcodeOp,
)
from ouroboros.sleigh.types import Varnode as Place

if TYPE_CHECKING:
    from ouroboros.api.ghidra.program import Program


class Register(Bean, java="ghidra.program.model.lang.Register"):
    """A register of the language, as Ghidra's `Register` answers: its name, and the bytes
    of the register space it takes."""

    def __init__(self, name: str, address: Address, size: int) -> None:
        self._name = name
        self._address = address
        self._size = size

    def getName(self) -> str:
        return self._name

    toString = getName
    __str__ = getName

    def getAddress(self) -> Address:
        return self._address

    def getOffset(self) -> int:
        return java.cast(self._address, 32)

    def getBitLength(self) -> int:
        return 8 * self._size

    def getMinimumByteSize(self) -> int:
        return self._size

    def _key(self) -> tuple[str, int, int]:
        return (self._name, self._size, int(self._address))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Register) and other._key() == self._key()

    def hashCode(self) -> int:
        return self.getOffset()

    __hash__ = hashCode


class Language(
    Bean,
    java="ghidra.program.model.lang.Language",
    interface=True,
    impl="ghidra.app.plugin.processors.sleigh.SleighLanguage",
):
    """The program's language, as Ghidra's `Language` finds its registers."""

    def __init__(self, program: Program) -> None:
        self._program = program

    def getRegister(self, where: str | Address, size: int | None = None) -> Register | None:
        """The register of a name, in Ghidra's case; or the smallest that holds `size`
        bytes at an address."""
        if isinstance(where, str):
            return self._program._register(where)
        if size is None:
            raise UnsupportedOperationException(
                "ouro finds a register at an address only with the size asked for"
            )
        return self._program._register_at(where.space.space.index, int(where), size)


class SequenceNumber(Bean, java="ghidra.program.model.pcode.SequenceNumber"):
    """Where an operation of p-code is, as Ghidra's `SequenceNumber` says: its instruction's
    address, and its place among the instruction's operations."""

    def __init__(self, target: Address, time: int) -> None:
        self._target = target
        self._time = time

    def getTarget(self) -> Address:
        return self._target

    def getTime(self) -> int:
        return self._time

    def getOrder(self) -> int:
        return 0

    def toString(self) -> str:
        space = self._target.space.getName()
        return f"({space}, 0x{int(self._target):x}, {self._time}, 0)"

    __str__ = toString


class Varnode(Bean, java="ghidra.program.model.pcode.Varnode"):
    """A place p-code reads or writes, as Ghidra's `Varnode` answers: an address in one of
    the language's spaces, and a size."""

    def __init__(self, address: Address, size: int) -> None:
        self._address = address
        self._size = size

    def getAddress(self) -> Address:
        return self._address

    def getOffset(self) -> int:
        return self._address.getOffset()

    def getSize(self) -> int:
        return self._size

    def getSpace(self) -> int:
        return self._address.space.getSpaceID()

    def isAddress(self) -> bool:
        return self._address.space.getType() == 1

    def isRegister(self) -> bool:
        return self._address.space.isRegisterSpace()

    def isConstant(self) -> bool:
        return self._address.space.isConstantSpace()

    def isUnique(self) -> bool:
        return self._address.space.isUniqueSpace()

    def toString(self, language: Language | None = None) -> str:
        """As Ghidra writes it: `(space, 0xoffset, size)`; or for a language, the name of
        the register that holds it, `u_<offset>:<size>` for a temporary, and the number for
        a constant."""
        offset = int(self._address)
        if language is None:
            return f"({self._address.space.getName()}, 0x{offset:x}, {self._size})"
        if self.isAddress() or self.isRegister():
            register = language.getRegister(self._address, self._size)
            if register is not None:
                return register.getName()
        if self.isUnique():
            return f"u_{offset:x}:{self._size}"
        if self.isConstant():
            return f"0x{offset:x}"
        return f"A_{self._address}:{self._size}"

    __str__ = toString

    def _key(self) -> tuple[int, int, int]:
        return (int(self._address), self._size, self.getSpace())

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Varnode) and other._key() == self._key()

    def hashCode(self) -> int:
        offset = int(self._address)
        hashed = 31 * (31 * (31 + java.cast(offset ^ offset >> 32, 32)) + self._size)
        return java.cast(hashed + self.getSpace(), 32)

    __hash__ = hashCode


class PcodeOp(Bean, java="ghidra.program.model.pcode.PcodeOp"):
    """An operation of an instruction's p-code, as Ghidra's `PcodeOp` answers. The class
    holds Ghidra's number for each operation, by Ghidra's name for it (`PcodeOp.INT_ADD`)."""

    def __init__(
        self, code: int, output: Varnode | None, inputs: list[Varnode], seqnum: SequenceNumber
    ) -> None:
        self._code = code
        self._output = output
        self._inputs = inputs
        self._seqnum = seqnum

    def getMnemonic(self: PcodeOp | int) -> str:
        """The operation's name; asked of the class with a number, that number's."""
        code = self if isinstance(self, int) else self._code
        return OPCODES.get(code, "INVALID_OP")

    def getOpcode(self) -> int:
        return self._code

    def getOutput(self) -> Varnode | None:
        return self._output

    def getInputs(self) -> list[Varnode]:
        return list(self._inputs)

    def getInput(self, index: int) -> Varnode | None:
        return self._inputs[index] if 0 <= index < len(self._inputs) else None

    def getNumInputs(self) -> int:
        return len(self._inputs)

    def getSeqnum(self) -> SequenceNumber:
        return self._seqnum

    def isAssignment(self) -> bool:
        return self._output is not None

    def toString(self) -> str:
        output = " --- " if self._output is None else str(self._output)
        return f"{output} {self.getMnemonic()} " + " , ".join(map(str, self._inputs))

    __str__ = toString


# Ghidra's names for the operations, where they are not the names it prints.
_FLOATS = {"INT2FLOAT", "FLOAT2FLOAT", "TRUNC", "CEIL", "FLOOR", "ROUND"}


for _code, _name in OPCODES.items():
    setattr(PcodeOp, "FLOAT_" + _name if _name in _FLOATS else _name, _code)


class Scalar(Bean, java="ghidra.program.model.scalar.Scalar"):
    """A number `bitLength` bits wide, read signed or not, as Ghidra's `Scalar` holds one:
    an operand's, or one a script makes."""

    def __init__(self, bits: int, value: int, signed: bool = True) -> None:
        if not 1 <= bits <= 64:
            raise IllegalArgumentException("Bit length must be >= 1 and <= 64")
        self._bits = bits
        self._value = value & ((1 << bits) - 1)
        self._signed = signed

    def bitLength(self) -> int:
        return self._bits

    def isSigned(self) -> bool:
        return self._signed

    def getSignedValue(self) -> int:
        return java.cast(self._value, self._bits)

    def getUnsignedValue(self) -> int:
        return java.cast(self._value, 64)

    def getValue(self) -> int:
        return self.getSignedValue() if self._signed else self.getUnsignedValue()

    def toString(self) -> str:
        value = self.getSignedValue() if self._signed else self._value
        return f"-0x{-value:x}" if value < 0 else f"0x{value:x}"

    __str__ = toString

    def __eq__(self, other: object) -> bool:
        """Ghidra's rule: the same value, and for a negative one the same signedness. Only a
        value 64 bits wide reads negative unsigned, which is where Ghidra asks it."""
        if not isinstance(other, Scalar) or other.getValue() != self.getValue():
            return False
        return self.getValue() >= 0 or other.isSigned() == self.isSigned()

    def hashCode(self) -> int:
        return java.java_hash(self.getUnsignedValue())

    __hash__ = hashCode


class Instruction(
    Wrapper,
    java="ghidra.program.model.listing.Instruction",
    interface=True,
    impl="ghidra.program.database.code.InstructionDB",
):
    """An instruction of the listing, as Ghidra's `Instruction` answers: what the listing
    keeps of it, and what its decoding says of its operands."""

    _inner: InstructionRow

    def __init__(self, row: InstructionRow, program: Program) -> None:
        super().__init__(row)
        self._program = program

    @functools.cached_property
    def _decoding(self) -> references._Instruction:
        found = references.References(self._program._inner.api)
        return found.instruction(self._inner.address)

    def _at(self, offset: int) -> Address:
        return Address(offset, self._program._space)

    def getAddress(self, index: int | None = None) -> Address | None:
        """The instruction's address, or the address operand `index` stands for: where its
        primary reference goes, else the place in memory its handle names."""
        if index is None:
            return self._at(self._inner.address)
        if not 0 <= index < self.getNumOperands():
            return None
        manager = self._program.getReferenceManager()
        ref = manager.getPrimaryReferenceFrom(self._inner.address, index)
        if ref is not None:
            return ref.getToAddress()
        found = self._decoding.address_of(index)
        return self._at(found[0]) if found else None

    def getMinAddress(self) -> Address:
        return self._at(self._inner.address)

    def getMaxAddress(self) -> Address:
        return self._at(self._inner.address + self._inner.length - 1)

    def getLength(self) -> int:
        return self._inner.length

    def getBytes(self) -> ByteArray:
        api = self._program._inner.api
        return ByteArray(api.getBytes(self._inner.address, self._inner.length))

    def getMnemonicString(self) -> str:
        return self._decoding.decoded.mnemonic()

    def getNumOperands(self) -> int:
        return len(self._decoding.handles)

    def getOpObjects(self, index: int) -> list[Any]:
        found = self._decoding.objects
        return [self._object(one) for one in found[index]] if 0 <= index < len(found) else []

    def _object(self, thing: operands.Scalar | int | str) -> Any:
        if isinstance(thing, str):
            return self._program._register(thing)
        if isinstance(thing, int):
            return self._at(thing)
        return Scalar(thing.bits, thing.value, thing.signed)

    def _address_text(self, offset: int) -> str:
        """An address in an operand, as Ghidra writes it there."""
        return "0x" + self._at(offset).toString(False)

    def getDefaultOperandRepresentation(self, index: int) -> str:
        found = self._decoding
        texts = operands.operand_texts(found.language, found.decoded, self._address_text)
        return texts[index] if 0 <= index < len(texts) else "<UNSUPPORTED>"

    def toString(self) -> str:
        found = self._decoding
        return operands.instruction_text(found.language, found.decoded, self._address_text)

    __str__ = toString

    def getOperandType(self, index: int) -> int:
        """The prototype's type of operand `index`, an address too where a reference is its
        primary one."""
        kind = self._decoding.operand_type(index)
        manager = self._program.getReferenceManager()
        ref = manager.getPrimaryReferenceFrom(self._inner.address, index)
        return kind if ref is None else kind | OperandType.ADDRESS

    def getRegister(self, index: int) -> Register | None:
        name = self._decoding.register(index)
        return None if name is None else self._program._register(name)

    def getOperandRefType(self, index: int) -> RefType | None:
        return self._decoding.operand_ref_type(index)

    def getPcode(self, overrides: bool = False) -> list[PcodeOp]:
        """The instruction's p-code, as Ghidra gives it. `ouro` keeps no flow overrides, so
        with them it is the same."""
        if not isinstance(overrides, bool):
            raise UnsupportedOperationException("ouro gives no p-code of one operand")
        at = self.getMinAddress()
        ops = enumerate(self._decoding.ops)
        return [self._op(op, SequenceNumber(at, time)) for time, op in ops]

    def _varnode(self, place: Place) -> Varnode:
        return Varnode(Address(place.offset, self._program._spaces[place.space]), place.size)

    def _op(self, op: RawPcodeOp, seqnum: SequenceNumber) -> PcodeOp:
        inputs = [self._varnode(one) for one in op.inputs]
        if op.opcode in (LOAD, STORE):
            # `ouro` names the space of a load or store by its index, Ghidra by its number.
            spaces = self._program._spaces
            number = spaces[op.inputs[0].offset].getSpaceID()
            inputs[0] = Varnode(Address(number, spaces[CONST_SPACE]), op.inputs[0].size)
        output = None if op.output is None else self._varnode(op.output)
        return PcodeOp(op.opcode, output, inputs, seqnum)

    def _thing(self, place: Place) -> Any:
        """What a varnode stands for, as Ghidra's prototype gives it: a number for a
        constant, else the register that holds it or its address; None for a temporary."""
        space = self._program._spaces[place.space]
        if space.isConstantSpace():
            return Scalar(min(64, 8 * place.size), place.offset, place.offset >= 1 << 63)
        if space.getType() not in (1, 4):
            return None
        return self._program._register_at(place.space, place.offset, place.size) or Address(
            place.offset, space
        )

    def _memory(self, op: RawPcodeOp) -> Address | None:
        """The address a load or store names outright, where its address is a constant."""
        spaces = self._program._spaces
        if not spaces[op.inputs[1].space].isConstantSpace():
            return None
        return Address(op.inputs[1].offset, spaces[op.inputs[0].offset])

    def _read(self, op: RawPcodeOp) -> list[Any]:
        """What an operation reads, as Ghidra's prototype lists it: nothing of a branch or a
        call, and of a load from an address named outright that address alone."""
        code = op.opcode
        if code in (CALL, BRANCH):
            return []
        memory = self._memory(op) if code == LOAD else None
        if memory is not None:
            return [memory]
        first = 1 if code in (CBRANCH, STORE, LOAD) else 0
        return [self._thing(one) for one in op.inputs[first:]]

    def _written(self, op: RawPcodeOp) -> Any:
        if op.opcode == STORE:
            return self._memory(op)
        return None if op.output is None else self._thing(op.output)

    def _objects(self) -> tuple[HashSet, HashSet]:
        """What the instruction's p-code reads before it writes it, and what it writes, as
        Ghidra's prototype gathers them."""
        read = HashSet()
        written = HashSet()
        for op in self._decoding.ops:
            read.addAll(
                one for one in self._read(op) if one is not None and not written.contains(one)
            )
            made = self._written(op)
            if made is not None:
                written.add(made)
        return read, written

    def getInputObjects(self) -> list[Any]:
        """What the p-code reads before it writes it, in the order Java's `HashSet` walks."""
        return list(self._objects()[0])

    def getResultObjects(self) -> list[Any]:
        """What the p-code writes, in the order Java's `HashSet` walks."""
        return list(self._objects()[1])

    def getFallFrom(self) -> Address | None:
        """The instruction just before this one, where its flow goes on to this one, as
        Ghidra finds it."""
        # ponytail: Ghidra steps back over delay slots; no language `ouro` reads has one.
        align = max(self._decoding.language.align, 1)
        try:
            before = self.getMinAddress().subtractNoWrap(align)
        except AddressOverflowException:
            return None
        found = self._program.getListing().getInstructionContaining(before)
        if found is None or found.getFallThrough() != self.getMinAddress():
            return None
        return found.getMinAddress()

    def getScalar(self, index: int) -> Scalar | None:
        found = self._decoding.scalar(index)
        return None if found is None else Scalar(found.bits, found.value, found.signed)

    def getFlowType(self) -> RefType:
        return self._decoding.flow

    def getFlows(self) -> list[Address]:
        """Where the instruction's flow references go, but the indirect ones, in the order
        Java's `HashSet` walks them, as Ghidra gives them."""
        manager = self._program.getReferenceManager()
        found = HashSet()
        for ref in manager.getFlowReferencesFrom(self._inner.address):
            if not ref.getReferenceType().isIndirect():
                found.add(ref.getToAddress())
        return list(found)

    def getFallThrough(self) -> Address | None:
        """The address after the instruction, where its flow goes on to it."""
        if not self._decoding.flow.hasFallthrough():
            return None
        try:
            return self.getMinAddress().add(self._inner.length)
        except AddressOutOfBoundsException:
            return None

    def getNext(self) -> Instruction | None:
        return self._program.getListing().getInstructionAfter(self._inner.address)

    def getPrevious(self) -> Instruction | None:
        return self._program.getListing().getInstructionBefore(self._inner.address)

    def getReferencesFrom(self) -> list[Reference]:
        return self._program.getReferenceManager().getReferencesFrom(self._inner.address)

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Instruction)
            and other._program._inner.database is self._program._inner.database
            and other._inner.address == self._inner.address
        )

    def hashCode(self) -> int:
        return self.getMinAddress().hashCode()

    __hash__ = hashCode
