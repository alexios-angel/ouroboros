"""Follows the flow of control from known code and records every instruction on the way."""

from __future__ import annotations

from dataclasses import dataclass, field

from ouroboros.analysis.session import Analysis
from ouroboros.core.bits import as_signed
from ouroboros.core.events import INSTRUCTION_DECODED
from ouroboros.core.registry import register_analyzer
from ouroboros.sleigh.decoder import DecodeError
from ouroboros.sleigh.types import (
    BRANCH,
    BRANCHIND,
    CALL,
    CALLIND,
    CBRANCH,
    CONST_SPACE,
    RETURN,
    RawPcodeOp,
)

# The kind of finding a call makes when it goes where no part of the file is.
OUTSIDE = "call outside the program"
# Past every address.
NOWHERE = 1 << 64
# The operations that send control anywhere but on to the next.
_FLOW = frozenset({BRANCH, CBRANCH, BRANCHIND, CALL, CALLIND, RETURN})
# The operations whose first operand is where control goes, not data.
_TARGETED = frozenset({BRANCH, CBRANCH, CALL})


@dataclass(slots=True)
class Flow:
    """Where control can go from one instruction.

    `kind` holds a letter per thing the instruction does: j jump, b
    conditional branch, J computed jump, c call, C computed call, r return.
    """

    fallthrough: bool = False
    jumps: list[int] = field(default_factory=list)
    calls: list[int] = field(default_factory=list)
    kind: str = ""
    # Memory operands of computed jumps and calls: the slots they go through.
    slots: list[int] = field(default_factory=list)


def flow_of(ops: list[RawPcodeOp], ram: int) -> Flow:
    """Work out the flow of an instruction from its p-code.

    A branch to the constant space moves within the instruction, so the
    operations are walked as a small graph of their own.
    """
    for op in ops:
        if op.opcode in _FLOW:
            break
    else:
        # Most instructions only run on into the next.
        return Flow(fallthrough=True)
    flow = Flow()
    kinds: set[str] = set()
    count = len(ops)
    seen = [False] * count
    work = [0]
    while work:
        at = work.pop()
        if at >= count:
            flow.fallthrough = True
            continue
        if at < 0 or seen[at]:
            continue
        seen[at] = True
        op = ops[at]
        code = op.opcode
        if code in (BRANCH, CBRANCH):
            target = op.inputs[0]
            if code == CBRANCH:
                work.append(at + 1)
            if target.space == CONST_SPACE:
                work.append(at + as_signed(target.offset, 8 * target.size))
            else:
                flow.jumps.append(target.offset)
                kinds.add("b" if code == CBRANCH else "j")
        elif code == BRANCHIND:
            kinds.add("J")
            if op.inputs[0].space == ram:
                flow.slots.append(op.inputs[0].offset)
        elif code == RETURN:
            kinds.add("r")
        elif code == CALL:
            flow.calls.append(op.inputs[0].offset)
            kinds.add("c")
            work.append(at + 1)
        elif code == CALLIND:
            kinds.add("C")
            if op.inputs[0].space == ram:
                flow.slots.append(op.inputs[0].offset)
            work.append(at + 1)
        else:
            work.append(at + 1)
    flow.kind = "".join(sorted(kinds))
    return flow


def data_references(ops: list[RawPcodeOp], analysis: Analysis) -> set[int]:
    """Addresses the instruction reads, writes or takes, other than where it jumps."""
    program = analysis.program
    ram = analysis.language.default_space.index
    pointer = analysis.pointer_size
    found: set[int] = set()
    for code, output, inputs in ops:
        if code in _TARGETED:
            continue
        for space, offset, size in (*inputs, output) if output is not None else inputs:
            if (
                (space == ram or (space == CONST_SPACE and size == pointer and offset > 0xFFF))
                and offset not in found
                and program.segment_at(offset) is not None
            ):
                found.add(offset)
    return found


@register_analyzer
class Disassembler:
    """Decodes straight ahead from an address until control cannot fall through."""

    name = "disassemble"
    priority = 10

    def seed(self, analysis: Analysis) -> None:
        entries = list(analysis.program.entries())
        # A program with no entry point, as one of no format loaded as Ghidra loads it, is
        # read from where its loader says it starts.
        if not entries and (start := analysis.program.meta("entry")) is not None:
            entries = [(int(start), "")]
        for address, name in entries:
            analysis.program.add_function(address, name or None)
            analysis.schedule(self.name, address)
            analysis.schedule("function", address)

    def _may_be_code(self, analysis: Analysis, address: int) -> bool:
        program = analysis.program
        segment = program.segment_at(address)
        # Memory into which nothing was put is zeros, and there may be terabytes of it.
        if segment is None or not program.has_bytes(address):
            return False
        # Code the program unpacked into a data segment runs though the
        # segment is not executable; disassemble it where it was stored.
        return (
            segment.executable
            or program.is_recovered(address)
            or (analysis.scripted and address < segment.start + segment.file_size)
        )

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        ram = analysis.language.default_space.index
        # Below `known` no instruction was decoded before this run but those that end
        # where the run began, so until there an address holds only what the run adds.
        known = address
        while True:
            if address >= known:
                if program.instruction_containing(address) is not None:
                    # Either already decoded, or the middle of another instruction.
                    return
                (after,) = program.execute(
                    "SELECT min(address) FROM instructions WHERE address > ?", (address,)
                ).fetchone()
                known = NOWHERE if after is None else after
            if not self._may_be_code(analysis, address):
                return
            try:
                decoded = analysis.decode(address)
                ops = decoded.pcode()
            except DecodeError:
                program.set_comment(address, "bytes that are not an instruction", "bad")
                return
            flow = flow_of(ops, ram)
            end = address + decoded.length
            # A call to the next instruction only reads the program counter.
            calls = [target for target in flow.calls if target != end]
            program.add_instruction(
                address, decoded.length, decoded.text(), flow.kind, flow.fallthrough
            )
            program.events.publish(INSTRUCTION_DECODED, address, decoded.length)
            for target in flow.jumps:
                program.add_xref(address, target, "jump")
                analysis.schedule(self.name, target)
            for target in calls:
                program.add_xref(address, target, "call")
                if program.segment_at(target) is None:
                    # A weak function nothing defined, or a trick: there is nothing to decode.
                    detail = f"calls {target:#x}, where the file maps nothing"
                    program.add_finding(address, OUTSIDE, detail)
                    continue
                if analysis.scripted:
                    analysis.schedule("called", target)
                elif program.add_function(target):
                    analysis.schedule("function", target)
                analysis.schedule(self.name, target)
            for slot in flow.slots:
                program.add_xref(address, slot, "slot")
            if "J" in flow.kind and not flow.slots:
                analysis.schedule("jumptable", address)
            for target in data_references(ops, analysis):
                program.add_xref(address, target, "data")
            if not flow.fallthrough:
                return
            address = end


@register_analyzer
class Called:
    """Makes a function where a call goes, in code a script's `disassemble` decoded: as in
    Ghidra, that makes none, and the analysis after it does."""

    name = "called"
    priority = 10
    # Only the disassembler queues its items, so it begins with none for any front end.
    frontends = ()

    def seed(self, analysis: Analysis) -> None:
        pass

    def run(self, analysis: Analysis, address: int) -> None:
        if analysis.program.add_function(address):
            analysis.schedule("function", address)
