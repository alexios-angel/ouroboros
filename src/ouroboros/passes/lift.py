"""Turns one function of an analysed program into an xDSL module of p-code.

The module holds one `func.func`. Its blocks are the function's basic blocks,
cut again wherever an instruction branches inside its own p-code. Nothing is
simplified here: every input is a `pcode.read` and every output a `pcode.write`.
"""

from __future__ import annotations

from xdsl.dialects import func
from xdsl.dialects.builtin import ArrayAttr, IntAttr, ModuleOp, StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.abi.profiles import Profile
from ouroboros.analysis.flow import NORETURN_NAMES
from ouroboros.analysis.session import Analysis
from ouroboros.dialects.pcode import (
    AT,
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
    VarnodeAttr,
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


class _Lifter:
    def __init__(self, analysis: Analysis, entry: int) -> None:
        self.analysis = analysis
        self.program = analysis.program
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
        kind = int_type(varnode.size)
        if varnode.space == self.ram:
            address = self.add(ConstOp.of(varnode.offset, self.analysis.pointer_size))
            return self.add(
                LoadOp.build(operands=[address.results[0]], result_types=[kind])
            ).results[0]
        where = VarnodeAttr.of(self.names[varnode.space], varnode.offset, varnode.size)
        return self.add(ReadOp.build(properties={"varnode": where}, result_types=[kind])).results[0]

    def system_call(self, abi: Profile) -> None:
        """A raw system call, as a call of the service by name with its arguments."""
        language = self.analysis.language
        program = self.analysis.program

        def register(name: str) -> Varnode:
            found = language.register(name)
            assert found is not None, name
            return Varnode(*found)

        number = program.service_at(self.address)
        if number is None:
            # Nobody could say which service, so the number is shown as it is.
            label = "syscall"
            taken = [abi.syscall_number]
        else:
            build = program.meta("option.os_build", "")
            label = abi.syscall_name(number, build) or f"syscall_{number:#x}"
            taken = list(abi.syscall_arguments[: abi.syscall_arity(label)])
        result = register(abi.syscall_result)
        made = CallOtherOp.build(
            operands=[[self.value(register(name)) for name in taken]],
            properties={"userop": StringAttr(label)},
            result_types=[[int_type(result.size)]],
        )
        self.add(made, note=True)
        self.assign(result, made.results[0])

    def assign(self, varnode: Varnode, value: SSAValue) -> None:
        if varnode.space == self.ram:
            address = self.add(ConstOp.of(varnode.offset, self.analysis.pointer_size))
            self.add(StoreOp.build(operands=[address.results[0], value]), note=True)
            return
        where = VarnodeAttr.of(self.names[varnode.space], varnode.offset, varnode.size)
        self.add(WriteOp.build(operands=[value], properties={"varnode": where}))

    # Control

    def leave_to(self, target: int) -> Operation:
        """What ends a block that jumps to `target`: a branch, or a call and a return."""
        if (target, 0) in self.blocks:
            return branch(self.blocks[(target, 0)])
        self.add(self.call(target), note=True)
        return ReturnOp.build(operands=[[]])

    def call(self, target: int) -> Operation:
        """A call of the function at `target`, or of what it passes control on to."""
        hop = self.program.trampoline_at(target)
        if hop is None:
            return _call(target)
        if hop.final is not None:
            return _call(hop.final)
        found = self.analysis.language.register(hop.register) if hop.register else None
        if found is None:
            return _call(target)
        # The stub jumps to whatever the caller left in this register.
        where = self.value(Varnode(*found))
        return CallIndOp.build(operands=[where, []], result_types=[[]])

    def no_return(self, address: int, direct: int | None) -> bool:
        if direct is not None:
            callee = self.program.function_at(self.program.call_target(direct))
            return callee is not None and (callee.noreturn or callee.thunk in NORETURN_NAMES)
        slots = [x.target for x in self.program.xrefs_from(address) if x.kind == "slot"]
        return any(self.program.import_at(slot) in NORETURN_NAMES for slot in slots)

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
                    x.target
                    for x in self.program.xrefs_from(address)
                    if x.kind == "jump" and (x.target, 0) in self.blocks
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
                if self.no_return(address, direct):
                    self.end(ReturnOp.build(operands=[[]]))
            elif code == RETURN:
                self.end(ReturnOp.build(operands=[[]]))
            elif code == CALLOTHER:
                name = self.analysis.language.userop_name(inputs[0].offset)
                abi = self.analysis.abi
                known = self.program.service_at(address) is not None
                if abi is not None and name in abi.syscall_userops and (op.output is None or known):
                    self.system_call(abi)
                    entered_kernel = op.output is not None
                    continue
                made = CallOtherOp.build(
                    operands=[[self.value(v) for v in inputs[1:]]],
                    properties={"userop": StringAttr(name)},
                    result_types=[[int_type(op.output.size)] if op.output else []],
                )
                self.add(made, note=True)
                if op.output is not None:
                    self.assign(op.output, made.results[0])
            elif code == UNIMPLEMENTED:
                self.add(
                    CallOtherOp.build(
                        operands=[[]],
                        properties={"userop": StringAttr("unimplemented")},
                        result_types=[[]],
                    ),
                    note=True,
                )
            elif code == LOAD:
                assert op.output is not None
                loaded = LoadOp.build(
                    operands=[self.value(inputs[1])], result_types=[int_type(op.output.size)]
                )
                self.assign(op.output, self.add(loaded).results[0])
            elif code == STORE:
                if calls and inputs[2].space == CONST_SPACE and inputs[2].offset == following:
                    # The return address a call pushes is the machine's business.
                    continue
                self.add(
                    StoreOp.build(operands=[self.value(inputs[1]), self.value(inputs[2])]),
                    note=True,
                )
            else:
                assert op.output is not None
                made = compute(code, [self.value(v) for v in inputs], op.output.size)
                self.assign(op.output, self.add(made).results[0])
        if leaders and count in leaders:
            self.enter((following, 0))

    def run(self) -> ModuleOp:
        program = self.program
        spans = [
            (row[0], row[1])
            for row in program.execute(
                "SELECT start, stop FROM blocks WHERE function = ? ORDER BY start", (self.entry,)
            )
        ]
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
        function = program.function_at(self.entry)
        name = function.name if function is not None else f"FUN_{self.entry:08x}"
        body = func.FuncOp(name, ((), ()), Region([first, *ordered]))
        body.attributes[AT] = IntAttr(self.entry)
        return ModuleOp([body])


def lift_function(analysis: Analysis, entry: int) -> ModuleOp:
    """The p-code of the function at `entry`, as decoded."""
    return _Lifter(analysis, entry).run()
