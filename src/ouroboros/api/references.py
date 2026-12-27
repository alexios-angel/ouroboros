"""References between places of a program, as Ghidra's reference manager keeps them.

The references an instruction has when Ghidra disassembles it are worked out from the
instruction each time they are asked for, by the rules of Ghidra's `CodeManager`
(`addReferencesForInstruction`) and `RefTypeFactory`, read for behaviour; none of Ghidra's code
is copied. Once something changes the references from an address, that address's list is kept
in the project as it was left (`refs`, with the address in `reference_sources`).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ouroboros.analysis.session import WINDOW
from ouroboros.sleigh.decoder import decode
from ouroboros.sleigh.flows import Noted
from ouroboros.sleigh.operands import constant, operand_handles, operand_marks, operand_objects
from ouroboros.sleigh.types import (
    BRANCH,
    BRANCHIND,
    CALL,
    CALLIND,
    CBRANCH,
    CONST_SPACE,
    COPY,
    INT_ZEXT,
    LOAD,
    RETURN,
    STORE,
    RawPcodeOp,
    Varnode,
)

if TYPE_CHECKING:
    from ouroboros.api.flat import FlatProgramAPI
    from ouroboros.sleigh.decoder import Decoded, State
    from ouroboros.sleigh.flows import FlowFlag
    from ouroboros.sleigh.language import Language
    from ouroboros.sleigh.operands import Scalar


class RefType(enum.Enum):
    """A kind of reference, as Ghidra's `RefType` has it: the number Ghidra keeps it as, and
    what it says of itself (`flow` for one of Ghidra's `FlowType`s, `data` for one of its
    `DataRefType`s)."""

    INVALID = (-2, "flow fall")
    FLOW = (-1, "flow fall")
    FALL_THROUGH = (0, "flow fall")
    UNCONDITIONAL_JUMP = (1, "flow jump")
    CONDITIONAL_JUMP = (2, "flow fall jump conditional")
    UNCONDITIONAL_CALL = (3, "flow fall call")
    CONDITIONAL_CALL = (4, "flow fall call conditional")
    TERMINATOR = (5, "flow terminal")
    COMPUTED_JUMP = (6, "flow jump computed")
    CONDITIONAL_TERMINATOR = (7, "flow fall terminal conditional")
    COMPUTED_CALL = (8, "flow fall call computed")
    INDIRECTION = (9, "flow")
    CALL_TERMINATOR = (10, "flow call terminal")
    JUMP_TERMINATOR = (11, "flow jump terminal")
    CONDITIONAL_COMPUTED_JUMP = (12, "flow fall jump computed conditional")
    CONDITIONAL_COMPUTED_CALL = (13, "flow fall call computed conditional")
    CONDITIONAL_CALL_TERMINATOR = (14, "flow call terminal conditional")
    COMPUTED_CALL_TERMINATOR = (15, "flow call terminal computed")
    CALL_OVERRIDE_UNCONDITIONAL = (16, "flow fall call override")
    JUMP_OVERRIDE_UNCONDITIONAL = (17, "flow jump override")
    CALLOTHER_OVERRIDE_CALL = (18, "flow fall call override")
    CALLOTHER_OVERRIDE_JUMP = (19, "flow jump override")
    DATA = (100, "data")
    READ = (101, "data read")
    WRITE = (102, "data write")
    READ_WRITE = (103, "data read write")
    READ_IND = (104, "data read indirect")
    WRITE_IND = (105, "data write indirect")
    READ_WRITE_IND = (106, "data read write indirect")
    PARAM = (107, "data")
    EXTERNAL_REF = (113, "data")
    DATA_IND = (114, "data indirect")
    THUNK = (127, "data")

    def _says(self, word: str) -> bool:
        return word in self.value[1].split()

    def getValue(self) -> int:
        return self.value[0]

    def getName(self) -> str:
        # Ghidra names this one for what it points at.
        return "EXTERNAL" if self is RefType.EXTERNAL_REF else self.name

    def __str__(self) -> str:
        return self.getName()

    toString = __str__
    __repr__ = __str__

    def isFlow(self) -> bool:
        return self._says("flow")

    def isData(self) -> bool:
        return self._says("data")

    def isRead(self) -> bool:
        return self._says("read")

    def isWrite(self) -> bool:
        return self._says("write")

    def isIndirect(self) -> bool:
        return self is RefType.INDIRECTION or self._says("indirect")

    def isCall(self) -> bool:
        return self._says("call")

    def isJump(self) -> bool:
        return self._says("jump")

    def isComputed(self) -> bool:
        return self._says("computed")

    def isConditional(self) -> bool:
        return self._says("conditional")

    def isUnConditional(self) -> bool:
        return not self.isConditional()

    def isTerminal(self) -> bool:
        return self._says("terminal")

    def isOverride(self) -> bool:
        return self._says("override")

    def hasFallthrough(self) -> bool:
        return self._says("fall")

    def isFallthrough(self) -> bool:
        return self is RefType.FALL_THROUGH

    def equals(self, other: object) -> bool:
        return other is self

    def hashCode(self) -> int:
        # Ghidra's is the number it keeps the type as.
        return self.getValue()

    __hash__ = hashCode

    def getDisplayString(self) -> str:
        """The word Ghidra shows for the type, the first of its rules that holds."""
        if self in _SHOWN:
            return _SHOWN[self]
        if self.isRead() and self.isWrite():
            return "RW"
        if self.isRead():
            return "Read"
        if self.isWrite():
            return "Write"
        if self.isData():
            return "Data"
        if self.isCall():
            return "Call"
        if self.isJump():
            return "Branch" if self.isConditional() else "Jump"
        return "Unknown"


_SHOWN = {RefType.THUNK: "Thunk", RefType.FALL_THROUGH: "FallThrough"}


class OperandType:
    """The kinds of operand Ghidra's `OperandType` names, as bits of one number, and its
    tests of them: those `ouro` gives an operand."""

    INDIRECT = 0x4
    CODE = 0x40
    DATA = 0x80
    REGISTER = 0x200
    ADDRESS = 0x2000
    SCALAR = 0x4000
    DYNAMIC = 0x400000

    @staticmethod
    def isIndirect(kind: int) -> bool:
        return bool(kind & OperandType.INDIRECT)

    @staticmethod
    def isCodeReference(kind: int) -> bool:
        return bool(kind & OperandType.CODE)

    @staticmethod
    def isDataReference(kind: int) -> bool:
        return bool(kind & OperandType.DATA)

    @staticmethod
    def isRegister(kind: int) -> bool:
        return bool(kind & OperandType.REGISTER)

    @staticmethod
    def isAddress(kind: int) -> bool:
        return bool(kind & OperandType.ADDRESS)

    @staticmethod
    def isScalar(kind: int) -> bool:
        return bool(kind & OperandType.SCALAR)

    @staticmethod
    def isDynamic(kind: int) -> bool:
        return bool(kind & OperandType.DYNAMIC)


@dataclass(frozen=True, slots=True)
class Ref:
    """One reference: from where to where, on which operand of what is at `source` (-1 for
    its mnemonic), of what type, whether it is the operand's primary one, the name of what
    made it (`SourceType`'s), and when it was made among those kept (0 for one Ghidra makes
    when it disassembles)."""

    source: int
    target: int
    operand: int
    type: RefType
    primary: bool = False
    origin: str = "DEFAULT"
    made: int = 0


def flow_type(flags: list[FlowFlag]) -> RefType:
    """How control leaves an instruction whose p-code notes `flags`, as Ghidra's prototype
    sums them up: what each operation notes adds to the ones before it, except that one
    which does not fall through counts only when nothing comes after it."""
    if not flags:
        return RefType.FALL_THROUGH
    total = 0
    for flag in flags:
        total = (total & ~(_NO_FALLTHRU | _LABEL)) | flag
    if total & _LABEL:
        total = (total & ~_LABEL) | _BRANCH_TO_END
    return _FLOW_TYPES.get(total, RefType.INVALID)


# FlowFlag's numbers, which the table below is written in.
_RETURN, _CALL_INDIRECT, _BRANCH_INDIRECT, _CALL = 0x01, 0x02, 0x04, 0x08
_JUMPOUT, _NO_FALLTHRU, _BRANCH_TO_END, _LABEL = 0x10, 0x20, 0x40, 0x100
_FLOW_TYPES = {
    0: RefType.FALL_THROUGH,
    _BRANCH_TO_END: RefType.FALL_THROUGH,
    _CALL: RefType.UNCONDITIONAL_CALL,
    _CALL | _NO_FALLTHRU | _RETURN: RefType.CALL_TERMINATOR,
    _CALL_INDIRECT | _NO_FALLTHRU | _RETURN: RefType.COMPUTED_CALL_TERMINATOR,
    _CALL | _BRANCH_TO_END: RefType.CONDITIONAL_CALL,
    _CALL | _NO_FALLTHRU | _JUMPOUT: RefType.COMPUTED_JUMP,
    _CALL | _NO_FALLTHRU | _BRANCH_TO_END | _RETURN: RefType.UNCONDITIONAL_CALL,
    _CALL_INDIRECT: RefType.COMPUTED_CALL,
    _BRANCH_INDIRECT | _NO_FALLTHRU: RefType.COMPUTED_JUMP,
    _BRANCH_INDIRECT | _BRANCH_TO_END: RefType.CONDITIONAL_COMPUTED_JUMP,
    _BRANCH_INDIRECT | _NO_FALLTHRU | _BRANCH_TO_END: RefType.CONDITIONAL_COMPUTED_JUMP,
    _BRANCH_INDIRECT | _JUMPOUT | _NO_FALLTHRU | _BRANCH_TO_END: RefType.CONDITIONAL_COMPUTED_JUMP,
    _CALL_INDIRECT | _BRANCH_TO_END: RefType.CONDITIONAL_COMPUTED_CALL,
    _CALL_INDIRECT | _NO_FALLTHRU | _BRANCH_TO_END: RefType.CONDITIONAL_COMPUTED_CALL,
    _RETURN | _NO_FALLTHRU: RefType.TERMINATOR,
    _RETURN | _BRANCH_TO_END: RefType.CONDITIONAL_TERMINATOR,
    _RETURN | _NO_FALLTHRU | _BRANCH_TO_END: RefType.CONDITIONAL_TERMINATOR,
    _JUMPOUT: RefType.CONDITIONAL_JUMP,
    _JUMPOUT | _NO_FALLTHRU: RefType.UNCONDITIONAL_JUMP,
    _JUMPOUT | _NO_FALLTHRU | _BRANCH_TO_END: RefType.CONDITIONAL_JUMP,
    _JUMPOUT | _NO_FALLTHRU | _RETURN: RefType.JUMP_TERMINATOR,
    _JUMPOUT | _NO_FALLTHRU | _BRANCH_INDIRECT: RefType.COMPUTED_JUMP,
    _BRANCH_INDIRECT | _NO_FALLTHRU | _RETURN: RefType.JUMP_TERMINATOR,
    _NO_FALLTHRU: RefType.TERMINATOR,
    _BRANCH_TO_END | _JUMPOUT: RefType.CONDITIONAL_JUMP,
    _NO_FALLTHRU | _BRANCH_TO_END: RefType.FALL_THROUGH,
}
_FLOW_OPS = (BRANCH, CBRANCH, BRANCHIND, CALL, CALLIND)
_COMPUTED = {
    BRANCHIND: RefType.CONDITIONAL_COMPUTED_JUMP,
    CALLIND: RefType.CONDITIONAL_COMPUTED_CALL,
}


def _jump_or_call(flow: RefType) -> RefType | None:
    """The type of a reference along `flow`, an instruction's flow, as Ghidra gives it: by
    whether the flow is a call or a jump, conditional, and computed; None for neither."""
    kind = "CALL" if flow.isCall() else "JUMP" if flow.isJump() else None
    if kind is None:
        return None
    conditional = "CONDITIONAL_" if flow.isConditional() else ""
    computed = "COMPUTED_" if flow.isComputed() else ""
    return RefType[(conditional + computed or "UNCONDITIONAL_") + kind]


def _at(varnode: Varnode, space: int, offset: int) -> bool:
    return varnode.space == space and varnode.offset == offset


# What an operation whose first input is an operand's place says of the operand's references.
_TAKES = {
    BRANCHIND: RefType.INDIRECTION,
    CALLIND: RefType.INDIRECTION,
    RETURN: RefType.INDIRECTION,
    BRANCH: RefType.UNCONDITIONAL_JUMP,
    CBRANCH: RefType.CONDITIONAL_JUMP,
    CALL: RefType.UNCONDITIONAL_CALL,
}


def _read_write(read: bool, written: bool) -> RefType:
    if read:
        return RefType.READ_WRITE if written else RefType.READ
    return RefType.WRITE if written else RefType.DATA


class _Instruction:
    """One decoded instruction as Ghidra's prototype answers for it when it makes the
    instruction's references."""

    def __init__(self, language: Language, decoded: Decoded) -> None:
        noted = Noted(decoded)
        self.address = decoded.address
        self.end = decoded.address + decoded.length
        self.ops = noted.ops
        # Every address the instruction's branches and calls name, None for one that is not
        # in memory, as Ghidra's `getFlows` gives them.
        self.flows = noted.flows
        self.flow = flow_type(noted.flags)
        self.handles = operand_handles(decoded)
        self.objects = operand_objects(decoded)
        self.spaces = language.spaces
        self.ram = language.default_space
        self.read, self.written = _touched(self.ops, self.ram.index)
        self.language = language
        self.decoded = decoded

    def references(self) -> list[Ref]:
        """The references Ghidra makes from the instruction when it disassembles it, in the
        order it makes them: one for each address an operand shows, else, while some branch
        or call is not yet referred to, for the address the operand stands for; then one on
        the mnemonic for each branch or call left, but a jump to the next instruction of one
        that falls through."""
        flows = list(self.flows)
        refs: list[Ref] = []
        left = len(flows)
        for operand, objects in enumerate(self.objects):
            targets = [thing for thing in objects if isinstance(thing, int)]
            if not targets and left > 0:
                targets = self.address_of(operand)
            for target in targets:
                _added(refs, self._operand_reference(operand, target, flows))
                left -= 1
        for target in flows:
            if target is None:
                continue
            kind = self._flow_to(target) or RefType.INVALID
            if not self._falls_to(kind, target):
                _added(refs, Ref(self.address, target, -1, kind))
        return refs

    def address_of(self, operand: int) -> list[int]:
        """The address an operand stands for, where it is a place in memory named outright, as
        Ghidra's prototype gives it (`getAddress`)."""
        hand = self.handles[operand]
        if hand is None:
            return []
        space = self.spaces[hand.space]
        # The language's register space is read as memory is, but Ghidra gives it a type of
        # its own (its delay is 0), and it is not memory.
        if hand.offset_space is None and space.kind == "ram" and space.name != "register":
            return [hand.value & space.mask]
        return []

    def operand_type(self, index: int) -> int:
        """The type Ghidra's prototype gives operand `index` (`getOpType`): what its handle
        is, and whether a computed branch or call goes where it points."""
        if not 0 <= index < len(self.handles):
            return OperandType.DYNAMIC
        code, indirect = operand_marks(self.decoded)[index]
        hand = self.handles[index]
        if hand is None:
            return OperandType.DYNAMIC
        flag = OperandType.INDIRECT if indirect else 0
        if hand.offset_space is not None:
            kind = OperandType.DYNAMIC
        elif hand.space == self.language.register_space.index:
            kind = OperandType.REGISTER
        elif hand.space == CONST_SPACE:
            kind = OperandType.SCALAR
        elif code:
            kind = OperandType.ADDRESS | OperandType.CODE
        elif self.spaces[hand.space].kind == "ram":
            kind = OperandType.ADDRESS | OperandType.DATA
        else:
            kind = OperandType.DYNAMIC
        return kind | flag

    def register(self, index: int) -> str | None:
        """The name of the register operand `index` stands for, as Ghidra's prototype gives
        it (`getRegister`): the one that holds its handle, which may be wider than what it
        prints."""
        if not 0 <= index < len(self.handles):
            return None
        hand = self.handles[index]
        if hand is None or hand.space != self.language.register_space.index:
            return None
        found = self.language.register_holding(hand.space, hand.value, hand.size)
        return None if found is None else found[0]

    def scalar(self, index: int) -> Scalar | None:
        """The number operand `index` stands for where its handle is a constant, as Ghidra's
        prototype gives it (`getScalar`)."""
        if not 0 <= index < len(self.handles):
            return None
        hand = self.handles[index]
        if hand is None or hand.space != CONST_SPACE:
            return None
        return constant(self.language, hand)

    def operand_ref_type(self, index: int) -> RefType | None:
        """The type of operand `index`'s references, as Ghidra's prototype gives it
        (`getOperandRefType`): by what the p-code does with the operand's place, or for
        memory at a computed address with the temporary it is loaded into or stored from;
        None past the operands, for one with no handle, and for an instruction with no
        p-code."""
        if not 0 <= index < len(self.handles) or not self.ops:
            return None
        hand = self.handles[index]
        if hand is None:
            return None
        if hand.offset_space is not None:
            return self._dynamic_ref_type(hand)
        if hand.space == CONST_SPACE:
            return RefType.DATA
        place = Varnode(hand.space, hand.value & self.spaces[hand.space].mask, hand.size)
        read = False
        written = False
        for op in self.ops:
            taken = _TAKES.get(op.opcode)
            if taken is not None and op.inputs[0] == place:
                return taken
            # Ghidra counts no use of a temporary.
            if place.space != self.language.unique_space.index:
                written = written or op.output == place
                read = read or place in op.inputs
        return _read_write(read, written)

    def _dynamic_ref_type(self, hand: State) -> RefType:
        """The type of a memory operand's references: read where the p-code loads into its
        temporary, written where it stores the temporary at its address, and INDIRECTION
        where control goes through the temporary. Ghidra names the temporary as the handle
        has it, before the p-code makes it the instruction's own."""
        assert hand.offset_space is not None
        pointer = Varnode(hand.offset_space, hand.value, hand.offset_size)
        temporary = Varnode(hand.temp_space, hand.temp_offset, hand.size)
        read = False
        written = False
        for op in self.ops:
            inputs = op.inputs
            if op.opcode == LOAD:
                read = read or op.output == temporary
            elif op.opcode == STORE:
                written = written or (inputs[1] == pointer and inputs[2] == temporary)
            elif op.opcode in (BRANCHIND, CALLIND, RETURN) and inputs[0] == temporary:
                return RefType.INDIRECTION
        return _read_write(read, written)

    def _falls_to(self, kind: RefType, target: int) -> bool:
        return kind.isJump() and target == self.end and self.flow.hasFallthrough()

    def _operand_reference(self, operand: int, target: int, flows: list[int | None]) -> Ref:
        """The reference of operand `operand` to `target`, typed as Ghidra's `CodeManager`
        types it: a flow it names is taken off `flows`, and a flow type for an address that is
        none of them becomes DATA, but for INDIRECTION."""
        kind = self._memory_reference_type(operand, target)
        if kind.isFlow() and target in flows:
            flows[flows.index(target)] = None
        elif kind.isFlow() and kind is not RefType.INDIRECTION:
            kind = RefType.DATA
        return Ref(self.address, target, operand, kind)

    def _memory_reference_type(self, operand: int, target: int) -> RefType:
        """The type of a reference from an operand to `target`, by the rules of Ghidra's
        `RefTypeFactory.getDefaultMemoryRefType` for a reference not yet made."""
        if target in self.flows:
            return self._flow_to(target) or RefType.INVALID
        found = RefType.WRITE if target in self.written else None
        if target in self.read:
            if found is RefType.WRITE:
                return RefType.READ_WRITE
            if not self._indirection(operand):
                return RefType.READ
            found = RefType.INDIRECTION
        return found or self._memory_type(target) or self._computed() or RefType.DATA

    def _simple(self) -> bool:
        return self.flow is not RefType.INVALID and len(self.flows) <= 1

    def _flow_to(self, target: int) -> RefType | None:
        """The type of a flow to `target`, as Ghidra's `getDefaultFlowType` gives it when a
        computed flow is not wanted."""
        if self._simple():
            kind = _jump_or_call(self.flow)
            return None if kind is None or kind.isComputed() else kind
        for op in self.ops:
            named = bool(op.inputs) and _at(op.inputs[0], self.ram.index, target)
            if named and op.opcode in (BRANCH, CBRANCH):
                return RefType.CONDITIONAL_JUMP
            if named and op.opcode == CALL:
                return RefType.CONDITIONAL_CALL
        return None

    def _computed(self) -> RefType | None:
        """The type of a computed flow, as Ghidra's `getDefaultComputedFlowType` gives it."""
        if self._simple():
            return _jump_or_call(self.flow)
        kinds = {_COMPUTED[op.opcode] for op in self.ops if op.opcode in _COMPUTED}
        return next(iter(kinds)) if len(kinds) == 1 else None

    def _memory_type(self, target: int) -> RefType | None:
        """How the p-code uses `target`, as Ghidra's `RefTypeFactory.getMemRefType` finds
        it: a number copied, or the address a load reads, or a place read, or where control
        goes through what a load gave. Ghidra compares a store's space with the constant
        space here, which never matches, so a store counts for nothing."""
        found: RefType | None = None
        pointer: Varnode | None = None
        loaded: Varnode | None = None
        for op in self.ops:
            inputs = op.inputs
            if op.opcode in (COPY, INT_ZEXT) and _at(inputs[0], CONST_SPACE, target):
                pointer = op.output
                found = RefType.DATA
            elif op.opcode == LOAD and self._loads(op, target, pointer):
                found = RefType.READ
                loaded = op.output
            elif op.opcode not in (LOAD, STORE):
                found = _used(inputs, self.ram.index, target, found)
            if loaded is not None and op.opcode in _FLOW_OPS and inputs[0] == loaded:
                return RefType.INDIRECTION
        return found

    def _loads(self, op: RawPcodeOp, target: int, pointer: Varnode | None) -> bool:
        space, offset = op.inputs[0], op.inputs[1]
        return space.offset == self.ram.index and (offset.offset == target or offset == pointer)

    def _indirection(self, operand: int) -> bool:
        """Whether an operand is what control goes through, as Ghidra finds it."""
        return self.operand_ref_type(operand) is RefType.INDIRECTION


def _used(
    inputs: tuple[Varnode, ...], ram: int, target: int, found: RefType | None
) -> RefType | None:
    """What an operation's inputs make of `target` after `found`: a number that is it, where
    nothing was found before, is DATA; a place in memory at it is READ."""
    for varnode in inputs:
        if found is None and _at(varnode, CONST_SPACE, target):
            found = RefType.DATA
        elif _at(varnode, ram, target):
            found = RefType.READ
    return found


def _touched(ops: list[RawPcodeOp], ram: int) -> tuple[set[int], set[int]]:
    """The addresses in the space `ram` that `ops` read before they write them, and those they
    write, as Ghidra's prototype lists an instruction's input and result objects."""
    read: set[int] = set()
    written: set[int] = set()
    for op in ops:
        read |= _inputs_of(op, ram) - written
        written |= _result_of(op, ram)
    return read, written


def _inputs_of(op: RawPcodeOp, ram: int) -> set[int]:
    """What one operation reads, as Ghidra lists it: not where a branch or call goes, nor
    the space of a load or store; for a load from an address written as a number, that
    address alone."""
    inputs = op.inputs
    if op.opcode in (CALL, BRANCH):
        return set()
    if op.opcode == LOAD and inputs[1].space == CONST_SPACE:
        return {inputs[1].offset} if inputs[0].offset == ram else set()
    first = 1 if op.opcode in (CBRANCH, STORE, LOAD) else 0
    return {varnode.offset for varnode in inputs[first:] if varnode.space == ram}


def _result_of(op: RawPcodeOp, ram: int) -> set[int]:
    """What one operation writes, as Ghidra lists it: for a store to an address written as a
    number, that address."""
    if op.opcode == STORE:
        space, offset = op.inputs[0], op.inputs[1]
        named = offset.space == CONST_SPACE and space.offset == ram
        return {offset.offset} if named else set()
    output = op.output
    return {output.offset} if output is not None and output.space == ram else set()


def _combined(new: RefType, old: RefType) -> RefType:
    """The type a reference takes when one of type `new` is added where one of type `old` is,
    as Ghidra's reference manager combines them: a flow is kept over data, a plain type over
    what says more, and a read and a write make both."""
    if new is old or (old.isFlow() and not new.isFlow()):
        return old
    if (new is RefType.DATA and old.isData()) or (new is RefType.DATA_IND and old.isIndirect()):
        return old
    return _BOTH.get((new, old), new)


_BOTH = {
    (RefType.READ, RefType.WRITE): RefType.READ_WRITE,
    (RefType.READ, RefType.READ_WRITE): RefType.READ_WRITE,
    (RefType.WRITE, RefType.READ): RefType.READ_WRITE,
    (RefType.WRITE, RefType.READ_WRITE): RefType.READ_WRITE,
    (RefType.READ_IND, RefType.WRITE_IND): RefType.READ_WRITE_IND,
    (RefType.READ_IND, RefType.READ_WRITE_IND): RefType.READ_WRITE_IND,
    (RefType.WRITE_IND, RefType.READ_IND): RefType.READ_WRITE_IND,
    (RefType.WRITE_IND, RefType.READ_WRITE_IND): RefType.READ_WRITE_IND,
}


def _added(refs: list[Ref], new: Ref) -> Ref:
    """Add `new` to `refs`, the references from its source, as Ghidra's reference manager
    adds one, and give the reference then kept. One already there to the same place on the
    same operand takes the two types combined, and goes to the end, keeping whether it was
    primary, if that changes its type; the first on an operand is its primary one."""
    old = _same(refs, new)
    primary = False
    if old is not None:
        kind = _combined(new.type, old.type)
        if kind is old.type:
            return old
        refs.remove(old)
        primary = old.primary
        new = replace(new, type=kind)
    primary = primary or all(one.operand != new.operand for one in refs)
    new = replace(new, primary=primary)
    refs.append(new)
    return new


def _same(refs: list[Ref], ref: Ref) -> Ref | None:
    """The reference of `refs` to where `ref` goes on its operand, if there is one."""
    place = (ref.target, ref.operand)
    return next((one for one in refs if (one.target, one.operand) == place), None)


class References:
    """The references of one program, as Ghidra's reference manager gives them to a script.

    The references from an instruction are those Ghidra makes when it disassembles it,
    worked out from the instruction each time they are asked for, until they are changed;
    from then on the list of that address is kept in the project. A reference to an address
    is looked for from where `ouro`'s own analysis found something referred to there, and
    among those kept.
    """

    def __init__(self, api: FlatProgramAPI) -> None:
        self.api = api
        self.database = api.program

    def from_(self, source: int) -> list[Ref]:
        """The references from `source`, in the order Ghidra keeps them."""
        if self._kept(source):
            rows = self.database.execute(
                "SELECT target, operand, type, is_primary, origin, made FROM refs "
                "WHERE source = ? ORDER BY position",
                (source,),
            )
            return [
                Ref(source, target, operand, RefType[kind], bool(primary), origin, made)
                for target, operand, kind, primary, origin, made in rows
            ]
        return self._defaults(source)

    def _kept(self, source: int) -> bool:
        found = self.database.execute(
            "SELECT 1 FROM reference_sources WHERE source = ?", (source,)
        ).fetchone()
        return found is not None

    def _defaults(self, source: int) -> list[Ref]:
        if self.api.getInstructionAt(source) is None:
            return []
        return self.instruction(source).references()

    def instruction(self, address: int) -> _Instruction:
        """The instruction at `address`, as its decoding answers for it."""
        analysis = self.api.analysis
        data = self.database.read(address, WINDOW)
        decoded = decode(analysis.language, data, address, analysis.contexts.get(address))
        return _Instruction(analysis.language, decoded)

    def to(self, target: int) -> list[Ref]:
        """The references to `target`: Ghidra's own first, by where they come from, then
        those made since, in the order they were made."""
        # ponytail: a reference Ghidra makes where `ouro`'s analysis found nothing referred
        # to (a place outside every block) is not found here; a table of every instruction's
        # references, kept as the listing changes, would find it.
        rows = self.database.execute(
            "SELECT source FROM xrefs WHERE target = ? "
            "UNION SELECT source FROM refs WHERE target = ?",
            (target, target),
        )
        found = [ref for (source,) in rows for ref in self.from_(source) if ref.target == target]
        return sorted(found, key=lambda ref: (ref.made, ref.source))

    def sources(self) -> list[int]:
        """Every address a reference comes from, lowest first."""
        # ponytail: each candidate is decoded again for every walk; fine for a script, slow
        # over a large program.
        rows = self.database.execute(
            "SELECT source FROM xrefs UNION SELECT source FROM reference_sources"
        )
        return sorted(source for (source,) in rows if self.from_(source))

    def destinations(self) -> list[int]:
        """Every address a reference goes to, lowest first."""
        return sorted({ref.target for source in self.sources() for ref in self.from_(source)})

    def add(self, source: int, target: int, kind: RefType, origin: str, operand: int) -> Ref:
        """Add a reference as Ghidra's `addMemoryReference` does, and give the one kept."""
        refs = self.from_(source)
        (made,) = self.database.execute("SELECT coalesce(max(made), 0) + 1 FROM refs").fetchone()
        kept = _added(refs, Ref(source, target, operand, kind, origin=origin, made=made))
        self._keep(source, refs)
        return kept

    def remove(self, ref: Ref) -> None:
        """Take away the reference from where `ref` is from to where it goes on its operand;
        no other is made primary in its place, as in Ghidra."""
        place = (ref.target, ref.operand)
        refs = [one for one in self.from_(ref.source) if (one.target, one.operand) != place]
        self._keep(ref.source, refs)

    def set_primary(self, ref: Ref, primary: bool) -> None:
        """Make `ref` its operand's primary reference, taking that from the one that was, or
        make it not primary."""
        refs = self.from_(ref.source)
        old = _same(refs, ref)
        if old is None or old.primary == primary:
            return
        self._keep(ref.source, [_primary(one, old, primary) for one in refs])

    def update_type(self, ref: Ref, kind: RefType) -> Ref | None:
        """Give the reference from where `ref` is from to where it goes on its operand the
        type `kind`, where it stands, as Ghidra's `updateRefType` does; None where there is
        no such reference."""
        if ref.type is kind:
            return ref
        refs = self.from_(ref.source)
        old = _same(refs, ref)
        if old is None:
            return None
        new = replace(old, type=kind)
        self._keep(ref.source, [new if one is old else one for one in refs])
        return new

    def remove_all_from(self, source: int) -> None:
        self._keep(source, [])

    def _keep(self, source: int, refs: list[Ref]) -> None:
        execute = self.database.execute
        execute("INSERT OR IGNORE INTO reference_sources VALUES (?)", (source,))
        execute("DELETE FROM refs WHERE source = ?", (source,))
        for position, ref in enumerate(refs):
            execute(
                "INSERT INTO refs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (source, position, ref.target, ref.operand, ref.type.name, ref.primary,
                 ref.origin, ref.made),
            )  # fmt: skip
        self.database.commit()


def _primary(one: Ref, chosen: Ref, primary: bool) -> Ref:
    """`one` after `chosen` is made primary or not: another on its operand is not primary."""
    if one is chosen:
        return replace(one, primary=primary)
    if one.operand == chosen.operand and one.primary:
        return replace(one, primary=False)
    return one


__all__ = ["OperandType", "Ref", "RefType", "References", "flow_type"]
