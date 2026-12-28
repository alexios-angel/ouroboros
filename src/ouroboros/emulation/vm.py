"""A small p-code emulator for answering questions about short stretches of code.

It is not a full machine. Values it cannot know (a register nobody set, the
result of a call, a floating point operation) are `None`, and anything computed
from one is unknown too. A run is capped by a step budget, so it always ends.

State is copy on write: `fork` gives a machine that reads through to its
parent and keeps its own writes, which makes trying many inputs cheap.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from ouroboros._ouro import evaluate
from ouroboros.core import floating
from ouroboros.core.bits import as_signed
from ouroboros.sleigh.decoder import DecodeError
from ouroboros.sleigh.types import (
    BRANCH,
    BRANCHIND,
    CALL,
    CALLIND,
    CALLOTHER,
    CBRANCH,
    CONST_SPACE,
    LOAD,
    OPCODE_NUMBERS,
    RETURN,
    STORE,
    RawPcodeOp,
    Varnode,
)

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis

Value = int | None
DEFAULT_BUDGET = 5000

# Why a run ended.
STOPPED = "stopped"  # reached an address it was told to stop at, or a hook said so
BUDGET = "budget"  # ran out of steps
UNKNOWN = "unknown"  # a branch depends on a value that is not known
INDIRECT = "indirect"  # a computed jump; `target` holds where to, if known
RETURNED = "return"
CALLED = "call"  # a call nobody handled; `target` holds the callee, if known
BAD = "bad"  # bytes that are not an instruction, or outside the program

# What an instruction's operations give when they do not end with an address to go on at.
OUT_OF_BUDGET, DEPENDS, JUMPED, LEFT, CALLS = -1, -2, -3, -4, -5
ENDS = {OUT_OF_BUDGET: BUDGET, DEPENDS: UNKNOWN, JUMPED: INDIRECT, LEFT: RETURNED, CALLS: CALLED}

_OP = OPCODE_NUMBERS


_NAMES = {number: name for name, number in _OP.items()}
_FLOAT_CODES = frozenset(_OP[name] for name in floating.NAMES)
_SAME_IS_ZERO = frozenset({_OP["INT_XOR"], _OP["INT_SUB"]})
_AND, _MULT, _OR = _OP["INT_AND"], _OP["INT_MULT"], _OP["INT_OR"]
_BOOL_NOT = _OP["BOOL_NEGATE"]

Hook = Callable[["VM", int], bool | None]


class VM:
    """One emulated machine state over an analysed program."""

    __slots__ = (
        "_cells", "_memory", "_named", "analysis", "ask", "budget", "due", "on_call",
        "on_callother", "on_store", "parent", "pc",
        "post", "pre", "steps", "target", "trust_writable", "unknown_reads", "watch",
    )  # fmt: skip

    def __init__(self, analysis: Analysis, parent: VM | None = None) -> None:
        self.analysis = analysis
        self.parent = parent
        # One entry per byte: registers and temporaries by (space, offset), memory by address.
        self._cells: dict[tuple[int, int], Value] = {}
        # Where each register asked for by name lives, so a model's lookups are not queries.
        self._named: dict[str, Varnode] = {}
        self._memory: dict[int, Value] = {}
        self.budget = parent.budget if parent else DEFAULT_BUDGET
        self.steps = 0
        self.pc = 0
        self.target: Value = None
        self.trust_writable: bool = parent.trust_writable if parent else False
        # Called before and after each instruction with the machine and the
        # address. A hook that returns False ends the run.
        self.pre: list[Hook] = list(parent.pre) if parent else []
        self.post: list[Hook] = list(parent.post) if parent else []
        # A question asked before an instruction ahead of the hooks of `pre`, but only where
        # it may have something to say: at an address `watch` names, and from step `due` on.
        # It is asked everywhere until whoever set it says from which step; they then keep
        # `due` so that not asking elsewhere changes nothing.
        self.ask: Hook | None = parent.ask if parent else None
        self.watch: Callable[[int], bool] | None = parent.watch if parent else None
        self.due = 0
        # Called at a call with the machine and the callee, which may be
        # unknown. Returning True means the call was dealt with and the run
        # goes on after it.
        self.on_call: Callable[[VM, Value], bool] | None = parent.on_call if parent else None
        self.on_callother: Callable[[VM, RawPcodeOp], Value] | None = (
            parent.on_callother if parent else None
        )
        self.on_store: Callable[[VM, int, int], None] | None = parent.on_store if parent else None
        # When a list, every register or memory read that came back unknown is noted here.
        self.unknown_reads: list[Varnode] | None = None

    def fork(self) -> VM:
        """A machine that starts in this one's state and leaves this one untouched."""
        return VM(self.analysis, self)

    def thread(self) -> VM:
        """Another thread of the same process: registers of its own over this machine's memory."""
        made = VM(self.analysis, self.parent)
        made._memory = self._memory
        made.budget, made.trust_writable = self.budget, self.trust_writable
        made.on_call, made.on_callother = self.on_call, self.on_callother
        made.on_store = self.on_store
        return made

    # Reading and writing

    def _byte(self, key: tuple[int, int]) -> Value:
        vm: VM | None = self
        while vm is not None:
            if key in vm._cells:
                return vm._cells[key]
            vm = vm.parent
        return None

    def _memory_byte(self, address: int) -> tuple[bool, Value]:
        vm: VM | None = self
        while vm is not None:
            if address in vm._memory:
                return True, vm._memory[address]
            vm = vm.parent
        return False, None

    def read_memory(self, address: int, size: int) -> Value:
        """The integer at `address`, read in the program's byte order."""
        program = self.analysis.program
        data = bytearray(size)
        initial: bytes | None = None
        for index in range(size):
            stored, value = self._memory_byte(address + index)
            if not stored:
                if initial is None:
                    segment = program.segment_at(address)
                    if segment is not None and (self.trust_writable or not segment.writable):
                        initial = program.read(address, size)
                    else:
                        initial = b""
                if index >= len(initial):
                    return None
                value = initial[index]
            if value is None:
                return None
            data[index] = value
        return int.from_bytes(data, "big" if self.analysis.language.bigendian else "little")

    def write_memory(self, address: int, size: int, value: Value) -> None:
        if value is None:
            for index in range(size):
                self._memory[address + index] = None
            if self.on_store is not None:
                self.on_store(self, address, size)
            return
        order = "big" if self.analysis.language.bigendian else "little"
        for index, byte in enumerate(value.to_bytes(size, order)):
            self._memory[address + index] = byte
        if self.on_store is not None:
            self.on_store(self, address, size)

    def value(self, varnode: Varnode) -> Value:
        space, offset, size = varnode
        if space == CONST_SPACE:
            return offset
        language = self.analysis.language
        if space == language.default_space.index:
            value = self.read_memory(offset, size)
        else:
            data = bytearray(size)
            value = 0
            for index in range(size):
                byte = self._byte((space, offset + index))
                if byte is None:
                    value = None
                    break
                data[index] = byte
            if value is not None:
                value = int.from_bytes(
                    data, "big" if language.spaces[space].bigendian else "little"
                )
        if value is None and self.unknown_reads is not None and varnode not in self.unknown_reads:
            self.unknown_reads.append(varnode)
        return value

    def assign(self, varnode: Varnode, value: Value) -> None:
        space, offset, size = varnode
        language = self.analysis.language
        if value is not None:
            value &= (1 << (8 * size)) - 1
        if space == language.default_space.index:
            self.write_memory(offset, size, value)
            return
        if value is None:
            for index in range(size):
                self._cells[(space, offset + index)] = None
            return
        order = "big" if language.spaces[space].bigendian else "little"
        for index, byte in enumerate(value.to_bytes(size, order)):
            self._cells[(space, offset + index)] = byte

    def register(self, name: str) -> Varnode:
        known = self._named.get(name)
        if known is None:
            found = self.analysis.language.register(name)
            if found is None:
                raise KeyError(name)
            known = Varnode(*found)
            self._named[name] = known
        return known

    def get_register(self, name: str) -> Value:
        return self.value(self.register(name))

    def set_register(self, name: str, value: Value) -> None:
        self.assign(self.register(name), value)

    # Running

    def execute(self, op: RawPcodeOp) -> None:
        """Run one operation that is not a branch, call or return."""
        code = op.opcode
        out = op.output
        inputs = op.inputs
        if code == STORE:
            address = self.value(inputs[1])
            if address is not None:
                self.write_memory(address, inputs[2].size, self.value(inputs[2]))
            return
        if out is None:
            return
        if code == LOAD:
            address = self.value(inputs[1])
            value = None if address is None else self.read_memory(address, out.size)
            if value is None and address is not None and self.unknown_reads is not None:
                cell = Varnode(self.analysis.language.default_space.index, address, out.size)
                if cell not in self.unknown_reads:
                    self.unknown_reads.append(cell)
            self.assign(out, value)
            return
        if code == CALLOTHER:
            self.assign(out, self.on_callother(self, op) if self.on_callother else None)
            return
        if code in _FLOAT_CODES:
            values = [self.value(varnode) for varnode in inputs]
            known = [value for value in values if value is not None]
            sizes = [varnode.size for varnode in inputs]
            done = len(known) == len(values)
            self.assign(
                out, floating.operate(_NAMES[code], known, sizes, out.size) if done else None
            )
            return
        if code in _SAME_IS_ZERO and inputs[0] == inputs[1]:
            # `xor eax, eax` clears a register whatever it held.
            self.assign(out, 0)
            return
        values = [self.value(varnode) for varnode in inputs]
        known = [value for value in values if value is not None]
        if code == _BOOL_NOT and known:
            # The lowest bit is turned, and the others are left as they are.
            self.assign(out, known[0] ^ 1)
            return
        if len(known) == len(values):
            sizes = [varnode.size for varnode in inputs]
            self.assign(out, evaluate(code, known, sizes, out.size))
            return
        zero, ones = 0, (1 << (8 * out.size)) - 1
        absorbs = (code in (_AND, _MULT) and zero in known) or (code == _OR and ones in known)
        self.assign(out, known[0] if absorbs else None)

    def fetch(self, address: int) -> tuple[int, list[RawPcodeOp]]:
        """The length and p-code of the instruction at `address`, from the file's bytes."""
        return self.analysis.pcode(address)

    def operations(self, ops: Sequence[RawPcodeOp], at: int, following: int) -> int:
        """Run an instruction's operations from number `at`.

        Gives the address to go on at (`following`, unless a branch says otherwise), or a
        number below zero when the run ends here: `ENDS` says why.
        """
        count = len(ops)
        while at < count:
            self.steps += 1
            if self.steps > self.budget:
                return OUT_OF_BUDGET
            op = ops[at]
            code = op.opcode
            if code in (BRANCH, CBRANCH):
                if code == CBRANCH:
                    condition = self.value(op.inputs[1])
                    if condition is None:
                        return DEPENDS
                    if not condition & 1:
                        at += 1
                        continue
                target = op.inputs[0]
                if target.space == CONST_SPACE:
                    at += as_signed(target.offset, 8 * target.size)
                    continue
                return target.offset
            if code in (BRANCHIND, RETURN):
                self.target = self.value(op.inputs[0])
                return JUMPED if code == BRANCHIND else LEFT
            if code in (CALL, CALLIND):
                callee = op.inputs[0].offset if code == CALL else self.value(op.inputs[0])
                ram = self.analysis.language.default_space.index
                if op.inputs[0].space != ram and code == CALL:
                    callee = None
                if self.on_call is None or not self.on_call(self, callee):
                    self.target = callee
                    return CALLS
                at += 1
                continue
            self.execute(op)
            at += 1
        return following

    def run(self, start: int, stop: frozenset[int] | set[int] = frozenset()) -> str:
        """Run from `start` and say why the run ended. `pc` is the last address reached."""
        pc = start
        self.target = None
        first = True
        while True:
            self.pc = pc
            if pc in stop and not first:
                return STOPPED
            first = False
            ask = self.ask
            if (
                ask is not None
                and (self.steps >= self.due or (self.watch is not None and self.watch(pc)))
                and ask(self, pc) is False
            ):
                return STOPPED
            if any(hook(self, pc) is False for hook in self.pre):
                return STOPPED
            try:
                length, ops = self.fetch(pc)
            except DecodeError:
                return BAD
            if not ops and length == 0:
                return BAD
            went = self.operations(ops, 0, pc + length)
            if went < 0:
                return ENDS[went]
            if any(hook(self, pc) is False for hook in self.post):
                return STOPPED
            pc = went
