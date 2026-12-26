"""Turns one function of an analysed program into an xDSL module of p-code.

The module holds one `func.func`. Its blocks are the function's basic blocks,
cut again wherever an instruction branches inside its own p-code. Nothing is
simplified here: every input is a `pcode.read` and every output a `pcode.write`.
"""

from __future__ import annotations

from xdsl.dialects import func
from xdsl.dialects.builtin import ArrayAttr, IntAttr, ModuleOp, StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.analysis.flow import NORETURN_NAMES
from ouroboros.analysis.session import Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.dialects.pcode import (
    AT,
    NO_PCODE,
    BranchIndOp,
    CallIndOp,
    CallOp,
    CallOtherOp,
    CBranchOp,
    ConstOp,
    LoadOp,
    ReadOp,
    ReturnOp,
    StoreOp,
    WriteOp,
    branch,
    compute,
    int_type,
)
from ouroboros.sleigh.types import (
    BRANCH,
    BRANCHIND,
    CALL,
    CALLIND,
    CALLOTHER,
    CBRANCH,
    CONST_SPACE,
    LOAD,
    RETURN,
    STORE,
    UNIMPLEMENTED,
    RawPcodeOp,
    Varnode,
)

Label = tuple[int, int]


def _step(target: Varnode) -> int:
    """How many operations a branch inside an instruction moves by."""
    bits = 8 * target.size
    return target.offset - (1 << bits) if target.offset >> (bits - 1) else target.offset


def _call(target: int) -> CallOp:
    return CallOp.build(operands=[[]], properties={"target": IntAttr(target)}, result_types=[[]])


def spans_of(program: ProgramDB, entry: int) -> list[tuple[int, int]]:
    """The blocks of the function at `entry`, lowest first: where each starts and stops."""
    rows = program.execute(
        "SELECT start, stop FROM blocks WHERE function = ? ORDER BY start", (entry,)
    )
    return [(row[0], row[1]) for row in rows]


def module_of(program: ProgramDB, entry: int, region: Region) -> ModuleOp:
    """A module that holds the function at `entry`, with `region` for its body."""
    function = program.function_at(entry)
    name = function.name if function is not None else f"FUN_{entry:08x}"
    body = func.FuncOp(name, ((), ()), region)
    body.attributes[AT] = IntAttr(entry)
    return ModuleOp([body])


# What a `CALLOTHER` stands for: the name the language declares or, for a raw system
# call, the service's name, the registers its arguments are in and that of its result.
Userop = str | tuple[str, list[Varnode], Varnode]


class Facts:
    """What lifting asks of a program besides its instructions.

    The compiled lifter (`lift.rs` of `native/crates/ouro-ir`) asks the same questions,
    so each is answered here, once for both.
    """

    __slots__ = ("abi", "language", "program")

    def __init__(self, analysis: Analysis) -> None:
        self.program = analysis.program
        self.language = analysis.language
        self.abi = analysis.abi

    def callee(self, target: int) -> int | Varnode:
        """Where a call of `target` really goes: an address, or the register a stub jumps by."""
        hop = self.program.trampoline_at(target)
        if hop is None:
            return target
        if hop.final is not None:
            return hop.final
        found = self.language.register(hop.register) if hop.register else None
        # The stub jumps to whatever the caller left in this register.
        return target if found is None else Varnode(*found)

    def no_return(self, address: int, direct: int | None) -> bool:
        """Whether the call at `address` never comes back. `direct` is where it says it goes."""
        if direct is not None:
            callee = self.program.function_at(self.program.call_target(direct))
            return callee is not None and (callee.noreturn or callee.thunk in NORETURN_NAMES)
        slots = [x.target for x in self.program.xrefs_from(address) if x.kind == "slot"]
        return any(self.program.import_at(slot) in NORETURN_NAMES for slot in slots)

    def jumps(self, address: int) -> list[int]:
        """Where the computed jump at `address` is known to lead."""
        return [x.target for x in self.program.xrefs_from(address) if x.kind == "jump"]

    def userop(self, address: int, index: int, has_output: bool) -> Userop:
        """What the `CALLOTHER` at `address` stands for, which names the language's `index`.

        An interrupt that is a system call is the call of a service, not a lookup of a
        handler and a call of it.
        """
        name = self.language.userop_name(index)
        abi = self.abi
        number = self.program.service_at(address)
        if abi is None or name not in abi.syscall_userops or (has_output and number is None):
            return name
        build = self.program.meta("option.os_build", "")
        label = None if number is None else abi.syscall_name(number, build)
        if number is None or (label is None and "linux" in abi.systems):
            # Nobody could say which service, so the number is shown as it is: Linux has a
            # library function of this name that takes one.
            label, taken = "syscall", [abi.syscall_number]
        else:
            label = label or f"syscall_{number:#x}"
            taken = list(abi.syscall_arguments[: abi.syscall_arity(label)])
        result = self._register(abi.syscall_result)
        return label, [self._register(taken_in) for taken_in in taken], result

    def _register(self, name: str) -> Varnode:
        found = self.language.register(name)
        assert found is not None, name
        return Varnode(*found)


class _Lifter:
    def __init__(self, analysis: Analysis, entry: int) -> None:
        self.analysis = analysis
        self.program = analysis.program
        self.facts = Facts(analysis)
        self.entry = entry
        language = analysis.language
        self.ram = language.default_space.index
        self.names = [space.name for space in language.spaces]
        self.blocks: dict[Label, Block] = {}
        self.current: Block | None = None
        self.address = 0

    # Building blocks

    def block(self, label: Label) -> Block:
        if label not in self.blocks:
            self.blocks[label] = Block()
        return self.blocks[label]

    def add(self, op: Operation, note: bool = False) -> Operation:
        assert self.current is not None
        if note:
            op.attributes[AT] = IntAttr(self.address)
        self.current.add_op(op)
        return op

    def end(self, op: Operation) -> None:
        """Add a terminator. What follows in the instruction is not reached."""
        self.add(op, note=True)
        self.current = None

    def enter(self, label: Label) -> None:
        """Carry on in the block for `label`, falling into it if control gets here."""
        block = self.block(label)
        if self.current is block:
            return
        if self.current is not None:
            self.add(branch(block))
        self.current = block if block.last_op is None else None

    # Values

    def value(self, varnode: Varnode) -> SSAValue:
        if varnode.space == CONST_SPACE:
            return self.add(ConstOp.of(varnode.offset, varnode.size)).results[0]
        if varnode.space == self.ram:
            address = self.add(ConstOp.of(varnode.offset, self.analysis.pointer_size))
            return self.add(LoadOp.of(address.results[0], varnode.size)).results[0]
        read = ReadOp.of(self.names[varnode.space], varnode.offset, varnode.size)
        return self.add(read).results[0]

    def assign(self, varnode: Varnode, value: SSAValue) -> None:
        if varnode.space == self.ram:
            address = self.add(ConstOp.of(varnode.offset, self.analysis.pointer_size))
            self.add(StoreOp.of(address.results[0], value), note=True)
            return
        self.add(WriteOp.of(self.names[varnode.space], varnode.offset, varnode.size, value))

    # Control

    def leave_to(self, target: int) -> Operation:
        """What ends a block that jumps to `target`: a branch, or a call and a return."""
        if (target, 0) in self.blocks:
            return branch(self.blocks[(target, 0)])
        self.add(self.call(target), note=True)
        return ReturnOp.build(operands=[[]])

    def call(self, target: int) -> Operation:
        """A call of the function at `target`, or of what it passes control on to."""
        callee = self.facts.callee(target)
        if isinstance(callee, Varnode):
            return CallIndOp.build(operands=[self.value(callee), []], result_types=[[]])
        return _call(callee)

    def instruction(self, address: int, ops: list[RawPcodeOp], following: int) -> None:
        self.address = address
        count = len(ops)
        # Operations that an inside branch lands on, or that follow one, start blocks.
        leaders: set[int] = set()
        for index, op in enumerate(ops):
            if op.opcode in (BRANCH, CBRANCH):
                if op.inputs[0].space == CONST_SPACE:
                    leaders.add(index + _step(op.inputs[0]))
                if op.opcode == CBRANCH:
                    leaders.add(index + 1)

        def label(index: int) -> Label:
            return (address, index) if index < count else (following, 0)

        calls = any(op.opcode in (CALL, CALLIND) for op in ops)

        # An interrupt that is a system call is one operation, not a lookup of
        # a handler and a call of it.
        entered_kernel = False
        for index, op in enumerate(ops):
            if index and index in leaders:
                self.enter(label(index))
            if self.current is None:
                continue
            code = op.opcode
            inputs = op.inputs
            if code == CALLIND and entered_kernel:
                continue
            if code == BRANCH:
                if inputs[0].space == CONST_SPACE:
                    self.end(branch(self.block(label(index + _step(inputs[0])))))
                else:
                    self.end(self.leave_to(inputs[0].offset))
            elif code == CBRANCH:
                condition = self.value(inputs[1])
                if inputs[0].space == CONST_SPACE:
                    taken = self.block(label(index + _step(inputs[0])))
                elif (inputs[0].offset, 0) in self.blocks:
                    taken = self.blocks[(inputs[0].offset, 0)]
                else:
                    # A conditional jump out of the function: a call in a block of its own.
                    taken = Block()
                    self.blocks[(address, count + 1 + index)] = taken
                    here, self.current = self.current, taken
                    self.end(self.leave_to(inputs[0].offset))
                    self.current = here
                otherwise = self.block(label(index + 1))
                self.end(CBranchOp.build(operands=[condition], successors=[taken, otherwise]))
            elif code == BRANCHIND:
                targets = sorted(
                    target for target in self.facts.jumps(address) if (target, 0) in self.blocks
                )
                where = self.value(inputs[0])
                if targets:
                    self.end(
                        BranchIndOp.build(
                            operands=[where],
                            successors=[[self.blocks[(t, 0)] for t in targets]],
                            properties={"targets": ArrayAttr([IntAttr(t) for t in targets])},
                        )
                    )
                else:
                    # A jump through a pointer nobody resolved leaves the function.
                    self.add(CallIndOp.build(operands=[where, []], result_types=[[]]), note=True)
                    self.end(ReturnOp.build(operands=[[]]))
            elif code in (CALL, CALLIND):
                if code == CALL:
                    direct: int | None = inputs[0].offset
                    made: Operation = self.call(inputs[0].offset)
                else:
                    direct = None
                    made = CallIndOp.build(operands=[self.value(inputs[0]), []], result_types=[[]])
                self.add(made, note=True)
                if self.facts.no_return(address, direct):
                    self.end(ReturnOp.build(operands=[[]]))
            elif code == RETURN:
                self.end(ReturnOp.build(operands=[[]]))
            elif code == CALLOTHER:
                told = self.facts.userop(address, inputs[0].offset, op.output is not None)
                if isinstance(told, str):
                    name, taken, result = told, inputs[1:], op.output
                else:
                    # A raw system call, as a call of the service by name with its arguments.
                    name, taken, result = told
                    entered_kernel = op.output is not None
                made = CallOtherOp.build(
                    operands=[[self.value(v) for v in taken]],
                    properties={"userop": StringAttr(name)},
                    result_types=[[int_type(result.size)] if result is not None else []],
                )
                self.add(made, note=True)
                if result is not None:
                    self.assign(result, made.results[0])
            elif code == UNIMPLEMENTED:
                self.add(
                    CallOtherOp.build(
                        operands=[[]],
                        properties={"userop": StringAttr(NO_PCODE)},
                        result_types=[[]],
                    ),
                    note=True,
                )
            elif code == LOAD:
                assert op.output is not None
                loaded = LoadOp.of(self.value(inputs[1]), op.output.size)
                self.assign(op.output, self.add(loaded).results[0])
            elif code == STORE:
                if calls and inputs[2].space == CONST_SPACE and inputs[2].offset == following:
                    # The return address a call pushes is the machine's business.
                    continue
                self.add(StoreOp.of(self.value(inputs[1]), self.value(inputs[2])), note=True)
            else:
                assert op.output is not None
                made = compute(code, [self.value(v) for v in inputs], op.output.size)
                self.assign(op.output, self.add(made).results[0])
        if leaders and count in leaders:
            self.enter((following, 0))

    def run(self) -> ModuleOp:
        spans = spans_of(self.program, self.entry)
        for start, _ in spans:
            self.block((start, 0))
        for start, stop in spans:
            self.current = None
            self.enter((start, 0))
            address = start
            while address < stop:
                length, ops = self.analysis.pcode(address)
                if (address, 0) in self.blocks and address != start:
                    # An instruction further back branched here from inside itself.
                    self.enter((address, 0))
                if self.current is not None:
                    self.instruction(address, ops, address + length)
                address += length
            if self.current is not None and self.current is not self.blocks.get((stop, 0)):
                # Control runs off the end of the block into the next one.
                self.end(
                    self.leave_to(stop)
                    if (stop, 0) in self.blocks
                    else ReturnOp.build(operands=[[]])
                )
        # Blocks nothing filled were jumped to from inside an instruction that ended the function.
        for block in self.blocks.values():
            if block.last_op is None:
                block.add_op(ReturnOp.build(operands=[[]]))
        if (self.entry, 0) not in self.blocks:
            raise LookupError(f"no code was found at the function's entry, {self.entry:#x}")
        first = Block([branch(self.blocks[(self.entry, 0)])])
        ordered = [self.blocks[label] for label in sorted(self.blocks)]
        return module_of(self.program, self.entry, Region([first, *ordered]))


def lift_function(analysis: Analysis, entry: int) -> ModuleOp:
    """The p-code of the function at `entry`, as decoded."""
    return _Lifter(analysis, entry).run()
