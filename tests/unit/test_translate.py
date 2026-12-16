"""The processor's faster ways give what its interpreter gives.

Registers kept in one buffer, and instructions run by functions written for
them, are held to the small machine's own loop: on operations made at random,
and on whole fixture programs.
"""

from __future__ import annotations

import random
from functools import partial
from itertools import product
from pathlib import Path
from typing import Any

import pytest
from tests.support import CORPUS

from ouroboros.analysis.session import Analysis
from ouroboros.emulation.cpu import Processor
from ouroboros.emulation.engine import Engine
from ouroboros.emulation.memory import READ, WRITE, Fault
from ouroboros.emulation.os import SYSTEMS
from ouroboros.emulation.translate import translate
from ouroboros.emulation.vm import VM
from ouroboros.loaders.common import load_binary
from ouroboros.sleigh.types import CONST_SPACE, OPCODE_NUMBERS, RawPcodeOp, Varnode

SCRATCH, SCRATCH_SIZE = 0x10000, 0x2000
# Where the instructions made at random go on to, branch to, jump to and call.
NEXT, BRANCHED, JUMPED_TO, CALLED = 0x40_0010, 0x40_1000, 0x40_2000, 0x40_3000


def engine_of(tmp_path: Path, binary: str, name: str = "p") -> Engine:
    program = load_binary(CORPUS / binary, tmp_path / f"{name}.ouro")
    return Engine(Analysis(program), observers=[])


def test_registers_are_one_buffer_and_take_a_machine_kept_byte_by_byte(tmp_path: Path) -> None:
    engine = engine_of(tmp_path, "emu-elf-x86_64/decode.O1")
    cpu, held = engine.cpu, engine.cpu.registers
    space, offset, _ = cpu.register("RAX")
    engine.reg_write("RAX", 0x1122_3344_5566_7788)
    # A part of a register is the same bytes: its low half, its second byte, a write to one.
    assert engine.reg_read("EAX") == 0x5566_7788
    assert engine.reg_read("AH") == 0x77
    engine.reg_write("AX", 0xBEEF)
    assert engine.reg_read("RAX") == 0x1122_3344_5566_BEEF
    # A register the buffer has no word for, and a value wider than its register.
    engine.reg_write("XMM0", (1 << 127) | 5)
    assert engine.reg_read("XMM0") == (1 << 127) | 5
    engine.reg_write("EAX", -1)
    assert engine.reg_read("RAX") == 0x1122_3344_FFFF_FFFF
    # A byte nobody knows makes what holds it unknown, and no more than that.
    engine.reg_write("AL", None)
    assert engine.reg_read("RAX") is None
    assert engine.reg_read("AH") == 0xFF
    engine.reg_write("EAX", 7)
    assert engine.reg_read("RAX") == 0x1122_3344_0000_0007
    # Put aside and taken back.
    kept = held.hold()
    engine.reg_write("RAX", None)
    held.take(kept)
    assert engine.reg_read("RAX") == 0x1122_3344_0000_0007
    # What an older build kept: an entry a byte, None for a byte nobody knows.
    unique = engine.analysis.language.unique_space.index
    old: dict[tuple[int, int], int | None] = {
        (space, offset + at): byte for at, byte in enumerate((0xAABB).to_bytes(8, "little"))
    }
    old[(space, offset + 2)] = None
    old[(unique, 0x40)] = 9
    held.take(old)
    assert engine.reg_read("AX") == 0xAABB
    assert engine.reg_read("EAX") is None
    assert held.cells == {(unique, 0x40): 9}
    # A register that is not wholly in the buffer is read and written byte by byte.
    end = len(held.bytes)
    held.put(end - 2, 4, 0x0A0B_0C0D)
    assert held.get(end - 2, 4) == 0x0A0B_0C0D
    assert held.get(end - 2, 2) == 0x0C0D
    held.put(end - 2, 4, None)
    assert held.get(end - 1, 1) is None
    assert held.get(end, 1) is None


class Trial:
    """One machine for operations made at random, with a record of what its memory was asked."""

    def __init__(
        self, engine: Engine, registers: bytes, memory: bytes, unknown: set[int], meddles: str
    ) -> None:
        self.cpu, self.asked, self.meddles = engine.cpu, [], meddles
        engine.memory.write(SCRATCH, memory)
        self.cpu.registers.bytes[:] = registers
        self.cpu.registers.cells.clear()
        self.cpu.registers.unknown.clear()
        self.cpu.unknown = set(unknown)
        self.cpu.steps, self.cpu.target = 0, None
        self.cpu.on_access = None if meddles == "unwatched" else self.told
        self.memory = engine.memory
        if meddles == "starts":
            self.cpu.set_register("EAX", None)

    def told(self, *access: Any) -> None:
        """Whoever watches memory may change a register; here the first time it is told."""
        if not self.asked and self.meddles == "forgets":
            self.cpu.set_register("RBX", None)
        elif not self.asked and self.meddles == "sets":
            held = self.cpu.registers.bytes
            held[:] = bytes(byte ^ 0xFF for byte in held)
        self.asked.append(access)

    def after(self, ops: list[RawPcodeOp], written: bool) -> tuple[Any, ...]:
        """What running `ops` gave or raised, by the function written for them or by the
        interpreter, and everything it left that a later instruction sees."""
        cpu = self.cpu
        try:
            gave = translate(cpu, ops, NEXT)() if written else cpu.operations(ops, 0, NEXT)
        except (Fault, ValueError, OverflowError) as error:
            gave = type(error).__name__
        return (
            gave,
            cpu.steps,
            cpu.target,
            bytes(cpu.registers.bytes),
            sorted(cpu.registers.unknown),
            self.memory.read(SCRATCH, SCRATCH_SIZE),
            sorted(cpu.unknown),
            self.asked,
        )


class Maker:
    """Makes instructions at random from every kind of operation and of place."""

    WRITTEN = (
        "INT_ADD", "INT_SUB", "INT_MULT", "INT_XOR", "INT_AND", "INT_OR", "INT_EQUAL",
        "INT_NOTEQUAL", "INT_LESS", "INT_LESSEQUAL", "INT_SLESS", "INT_SLESSEQUAL", "INT_CARRY",
        "INT_SCARRY", "INT_SBORROW", "INT_LEFT", "INT_RIGHT", "INT_SRIGHT", "BOOL_XOR",
        "BOOL_AND", "BOOL_OR", "PIECE", "SUBPIECE", "COPY", "INT_ZEXT", "INT_SEXT", "INT_2COMP",
        "INT_NEGATE", "BOOL_NEGATE", "POPCOUNT", "LZCOUNT",
    )  # fmt: skip
    # Left to the interpreter, in the middle of an instruction.
    LEFT = ("INT_DIV", "INT_SREM", "FLOAT_ADD", "CAST")
    ONE_INPUT = ("COPY", "INT_ZEXT", "INT_SEXT", "INT_2COMP", "INT_NEGATE", "BOOL_NEGATE",
                 "POPCOUNT", "LZCOUNT", "CAST")  # fmt: skip
    NAMES = ("RAX", "RBX", "RCX", "EAX", "EBX", "EDX", "AX", "BX", "AL", "AH", "BL", "CF", "ZF",
             "SF", "OF", "R8", "R9D", "XMM0", "XMM1", "YMM2")  # fmt: skip

    def __init__(self, rng: random.Random, cpu: Processor) -> None:
        language = cpu.analysis.language
        self.rng = rng
        self.registers = [cpu.register(name) for name in self.NAMES]
        self.unique, self.ram = language.unique_space.index, language.default_space.index
        self.temps: list[Varnode] = []

    def constant(self, size: int) -> Varnode:
        top = (1 << (8 * size)) - 1
        # The last three are just past what one, two and four bytes hold, where a signed
        # reading at a smaller size goes wrong.
        edges = (0, 1, 2, 7, 8, 8 * size - 1, 8 * size, 0x7F, 0x80, top >> 1, (top >> 1) + 1, top,
                 0x105, 0x1_0005, 0x1_0000_0005)  # fmt: skip
        value = self.rng.choice(edges) if self.rng.random() < 0.6 else self.rng.randrange(top + 1)
        # Now and then one too wide for its size, which the interpreter takes as it is.
        wide = top + 1 if self.rng.random() < 0.02 else 0
        return Varnode(CONST_SPACE, (value & top) + wide, size)

    def cell(self) -> Varnode:
        """Memory at a fixed address; now and then where nothing is mapped."""
        roll = self.rng.random()
        where = 0x9000_0000 if roll < 0.04 else SCRATCH + self.rng.randrange(SCRATCH_SIZE - 16)
        return Varnode(self.ram, where, self.rng.choice((1, 2, 4, 8)))

    def source(self) -> Varnode:
        roll = self.rng.random()
        if roll < 0.35:
            return self.constant(self.rng.choice((1, 2, 4, 8)))
        if roll < 0.45:
            return self.cell()
        if roll < 0.75 or not self.temps:
            return self.rng.choice(self.registers)
        temp = self.rng.choice(self.temps)
        # Now and then a temporary is read at another size than it was written.
        return temp if roll < 0.97 else temp._replace(size=self.rng.choice((1, 2, 4, 8)))

    def target(self) -> Varnode:
        roll = self.rng.random()
        if roll < 0.45:
            return self.rng.choice(self.registers)
        if roll < 0.55:
            return self.cell()
        size = self.rng.choice((1, 1, 2, 4, 8, 8, 16))
        # Now and then one that overlaps a temporary made before.
        spread = 0x10 if self.rng.random() < 0.95 else 0x4
        temp = Varnode(self.unique, 0x1000 + spread * self.rng.randrange(8), size)
        self.temps.append(temp)
        return temp

    def address(self) -> Varnode:
        roll = self.rng.random()
        if roll < 0.04:
            return Varnode(CONST_SPACE, 0x9000_0000, 8)  # nothing is mapped there
        return Varnode(CONST_SPACE, SCRATCH + self.rng.randrange(SCRATCH_SIZE - 16), 8)

    def op(self, name: str, out: Varnode | None, *inputs: Varnode) -> RawPcodeOp:
        return RawPcodeOp(OPCODE_NUMBERS[name], out, inputs)

    def instruction(self) -> list[RawPcodeOp]:
        self.temps = []
        ops: list[RawPcodeOp] = []
        space = Varnode(CONST_SPACE, self.ram, 8)
        for _ in range(self.rng.randrange(1, 12)):
            roll = self.rng.random()
            if roll < 0.12:
                out = self.target()
                ops.append(self.op("LOAD", out, space, self.address()))
            elif roll < 0.22:
                ops.append(self.op("STORE", None, space, self.address(), self.source()))
            elif roll < 0.30:
                # A branch to another instruction or, now and then, on inside this one.
                inside = self.rng.random() < 0.2
                to = Varnode(CONST_SPACE, 1, 4) if inside else Varnode(self.ram, BRANCHED, 8)
                ops.append(self.op("CBRANCH", None, to, self.source()))
            else:
                name = self.rng.choice(self.WRITTEN + self.LEFT)
                inputs = (
                    [self.source()] if name in self.ONE_INPUT else [self.source(), self.source()]
                )
                if name == "SUBPIECE":
                    inputs[1] = Varnode(CONST_SPACE, self.rng.randrange(9), 4)
                elif self.rng.random() < 0.1:
                    inputs[-1] = inputs[0]  # `xor eax, eax`
                ops.append(self.op(name, self.target(), *inputs))
        roll = self.rng.random()
        if roll < 0.1:
            ops.append(self.op("BRANCH", None, Varnode(self.ram, JUMPED_TO, 8)))
        elif roll < 0.2:
            ops.append(
                self.op(self.rng.choice(("BRANCHIND", "RETURN", "CALLIND")), None, self.source())
            )
        elif roll < 0.3:
            where = self.ram if self.rng.random() < 0.8 else self.unique
            ops.append(self.op("CALL", None, Varnode(where, CALLED, 8)))
        return ops


def two_machines(tmp_path: Path) -> list[Engine]:
    engines = [engine_of(tmp_path, "emu-elf-x86_64/decode.O1", name) for name in ("one", "two")]
    for engine in engines:
        engine.memory.map(SCRATCH, SCRATCH_SIZE, READ | WRITE, "scratch")
    return engines


def either_way(
    engines: list[Engine],
    ops: list[RawPcodeOp],
    registers: bytes,
    memory: bytes,
    unknown: set[int],
    meddles: str,
    budget: int = 1000,
) -> tuple[Any, ...]:
    """What `ops` leave, by the interpreter first and then by the function written for
    them, on two machines alike: it has to be one thing."""
    plain, written = (Trial(engine, registers, memory, unknown, meddles) for engine in engines)
    plain.cpu.budget = written.cpu.budget = budget
    expected = plain.after(ops, written=False)
    assert written.after(ops, written=True) == expected, ops
    return expected


def test_a_written_instruction_does_what_the_interpreter_does(tmp_path: Path) -> None:
    rng = random.Random(20261215)
    engines = two_machines(tmp_path)
    maker = Maker(rng, engines[0].cpu)
    size = len(engines[0].cpu.registers.bytes)
    kinds: set[str] = set()
    for _ in range(3000):
        ops = maker.instruction()
        # Registers hold anything; now and then nothing but zeros or nothing but ones.
        fill = rng.random()
        registers = (
            bytes(size) if fill < 0.05 else b"\xff" * size if fill < 0.1 else rng.randbytes(size)
        )
        memory = rng.randbytes(SCRATCH_SIZE)
        # Now and then some of memory holds values nobody knows, and the budget is short.
        at = SCRATCH + rng.randrange(SCRATCH_SIZE)
        unknown = set(range(at, at + 0x400)) if rng.random() < 0.2 else set()
        budget = rng.randrange(len(ops) + 1) if rng.random() < 0.05 else 1000
        # And now and then a register is unknown from the start, or whoever watches
        # memory forgets one or sets one. One time in four nobody watches.
        watched = ("", "", "", "", "", "", "starts", "forgets", "sets")
        meddles = rng.choice((*watched, "unwatched", "unwatched", "unwatched"))
        expected = either_way(engines, ops, registers, memory, unknown, meddles, budget)
        kinds.add(str(expected[0]))
    # Every way an instruction can end was met: on to the next, a branch, a jump, a
    # return, a call, the budget spent, and memory that is not there.
    assert {str(NEXT), str(BRANCHED), str(JUMPED_TO), "-1", "-3", "-4", "-5", "Fault"} <= kinds


@pytest.fixture
def entered(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The operation the interpreter is entered at, each time it is. `either_way` runs
    the interpreter itself first, from operation 0; what follows that is the function
    handing over."""
    seen: list[int] = []
    inner = VM.operations

    def operations(self: VM, ops: Any, at: int, following: int) -> int:
        seen.append(at)
        return inner(self, ops, at, following)

    monkeypatch.setattr(VM, "operations", operations)
    return seen


def test_memory_at_a_fixed_address_is_read_and_written_by_the_function(
    tmp_path: Path, entered: list[int]
) -> None:
    engines = two_machines(tmp_path)
    cpu = engines[0].cpu
    maker = Maker(random.Random(1), cpu)
    ram, size = maker.ram, len(cpu.registers.bytes)
    here, there = Varnode(ram, SCRATCH + 0x40, 8), Varnode(ram, SCRATCH + 0x80, 8)
    one, none = Varnode(CONST_SPACE, 1, 8), Varnode(CONST_SPACE, 0, 8)
    flag, zero, rax = (cpu.register(name) for name in ("OF", "ZF", "RAX"))
    # `inc qword ptr [here]`, and then a count of another place read after it.
    ops = [
        maker.op("INT_SCARRY", flag, here, one),
        maker.op("INT_ADD", here, here, one),
        maker.op("INT_EQUAL", zero, there, none),
        maker.op("BRANCHIND", None, here),
    ]
    memory = bytearray(SCRATCH_SIZE)
    memory[0x40:0x48] = (41).to_bytes(8, "little")
    # Known and unwatched: the function does all of it.
    left = either_way(engines, ops, bytes(size), bytes(memory), set(), "unwatched")
    assert entered == [0]
    assert left[0] == -3 and left[2] == 42, left[:3]
    assert left[5][0x40:0x48] == (42).to_bytes(8, "little")
    # What the third operation reads is unknown: the interpreter does that one over,
    # and not the two before it, which would count twice.
    del entered[:]
    unknown = set(range(there.offset, there.offset + 8))
    left = either_way(engines, ops, bytes(size), bytes(memory), unknown, "unwatched")
    assert entered == [0, 2]
    assert left[5][0x40:0x48] == (42).to_bytes(8, "little")
    # Watched, it is the same, and whoever watches is told of each read once, the one
    # done over too: four reads and a write.
    del entered[:]
    left = either_way(engines, ops, bytes(size), bytes(memory), unknown, "")
    assert entered == [0, 2]
    assert len(left[7]) == 5
    # Whoever watches forgets a register as the first read is made: the interpreter
    # does that operation over, and all the rest.
    del entered[:]
    either_way(engines, ops, bytes(size), bytes(memory), set(), "forgets")
    assert entered == [0, 0]
    # An operation that reads a register before memory is not written down: done
    # over, it would read the register as the watcher left it. Here RBX is lost as
    # memory is read, and the sum is still known.
    del entered[:]
    rbx, rcx = cpu.register("RBX"), cpu.register("RCX")
    after = [maker.op("COPY", rax, one), maker.op("INT_ADD", rcx, rbx, here)]
    left = either_way(engines, after, bytes(size), bytes(memory), set(), "forgets")
    assert entered == [0, 1]
    assert left[4] == list(range(rbx.offset, rbx.offset + 8))
    # Nor is one that reads two places in memory: only one read is done over untold.
    del entered[:]
    twice = [maker.op("COPY", rax, one), maker.op("INT_ADD", rcx, here, there)]
    left = either_way(engines, twice, bytes(size), bytes(memory), unknown, "")
    assert entered == [0, 1]
    assert len(left[7]) == 2
    # A temporary made before the operation done over is where the interpreter looks
    # for it: RDX gets what RAX held.
    del entered[:]
    temp = Varnode(maker.unique, 0x1000, 8)
    kept = [
        maker.op("COPY", temp, rax),
        maker.op("COPY", cpu.register("RCX"), there),
        maker.op("COPY", cpu.register("RDX"), temp),
    ]
    left = either_way(engines, kept, b"\x07" * size, bytes(memory), unknown, "unwatched")
    assert entered == [0, 1]
    assert left[3][cpu.register("RDX").offset :][:8] == b"\x07" * 8
    # Nothing mapped there: the same fault at the same count of steps.
    del entered[:]
    lost = [maker.op("COPY", rax, here), maker.op("COPY", rax, Varnode(ram, 0x9000_0000, 8))]
    left = either_way(engines, lost, bytes(size), bytes(memory), set(), "unwatched")
    assert left[:2] == ("Fault", 2) and entered == [0]


@pytest.mark.parametrize("wrote", [True, False])
def test_memory_at_a_fixed_address_is_followed_by_a_look_at_the_registers(
    tmp_path: Path, entered: list[int], wrote: bool
) -> None:
    engines = two_machines(tmp_path)
    cpu = engines[0].cpu
    maker = Maker(random.Random(1), cpu)
    size = len(cpu.registers.bytes)
    here = Varnode(maker.ram, SCRATCH + 0x40, 8)
    rax, rbx, rcx, rdx = (cpu.register(name) for name in ("RAX", "RBX", "RCX", "RDX"))
    # RBX is read, memory is written or read, and RBX is read again.
    ops = [
        maker.op("COPY", rcx, rbx),
        maker.op("COPY", here, rax) if wrote else maker.op("COPY", rax, here),
        maker.op("COPY", rdx, rbx),
    ]
    registers, memory = bytes(at % 251 for at in range(size)), bytes(SCRATCH_SIZE)
    # Whoever watches sets every register as it is told: the function goes on by
    # itself, with RBX as it is now.
    left = either_way(engines, ops, registers, memory, set(), "sets")
    assert entered == [0]
    assert left[7] == [(here.offset, 8, wrote)]
    # Whoever watches forgets a register: the interpreter does what is left after a
    # write, and does a read over.
    del entered[:]
    either_way(engines, ops, registers, memory, set(), "forgets")
    assert entered == [0, 2 if wrote else 1]


def test_what_memory_would_not_take_is_left_to_the_interpreter(
    tmp_path: Path, entered: list[int]
) -> None:
    engines = two_machines(tmp_path)
    cpu = engines[0].cpu
    maker = Maker(random.Random(1), cpu)
    size = len(cpu.registers.bytes)
    rax = cpu.register("RAX")
    registers, memory = b"\x05" * size, bytes(SCRATCH_SIZE)
    # The interpreter hands memory a result as it is: a number below zero, or one too
    # wide for the place, is refused there, and so it is by the function.
    for name, wide in (("INT_2COMP", 8), ("INT_NEGATE", 8), ("INT_SEXT", 8), ("COPY", 4)):
        del entered[:]
        ops = [maker.op(name, Varnode(maker.ram, SCRATCH + 0x40, wide), rax)]
        if name == "INT_SEXT":
            registers = b"\xff" * size
        left = either_way(engines, ops, registers, memory, set(), "unwatched")
        assert left[0] == "OverflowError", name
        assert entered == [0, 0]
    # One that fits is written by the function.
    del entered[:]
    ops = [maker.op("INT_ADD", Varnode(maker.ram, SCRATCH + 0x40, 8), rax, rax)]
    left = either_way(engines, ops, registers, memory, set(), "unwatched")
    assert left[0] == NEXT and entered == [0]


def test_each_operation_gives_the_interpreters_answer_at_every_size(tmp_path: Path) -> None:
    """One operation at a time, over every size of its inputs and its output, on the
    values where a size matters: nothing, one, the top bit, all ones, a shift's limits."""
    cpu = engine_of(tmp_path, "emu-elf-x86_64/decode.O1").cpu
    cpu.budget = 1 << 62
    sized = {1: ("BL", "CL", "DL"), 2: ("BX", "CX", "DX"), 4: ("EBX", "ECX", "EDX")}
    sized |= {8: ("RBX", "RCX", "RDX"), 32: ("YMM2", "YMM3", "YMM4")}

    def edges(size: int) -> tuple[int, ...]:
        top = (1 << (8 * size)) - 1
        return (0, 1, 8 * size - 1, 8 * size, top >> 1, (top >> 1) + 1, top)

    def agree(name: str, sizes: tuple[int, int, int], second: Varnode | None = None) -> None:
        first, other, out = (cpu.register(sized[size][at]) for at, size in enumerate(sizes))
        inputs = (first,) if name in Maker.ONE_INPUT else (first, second or other)
        ops = [RawPcodeOp(OPCODE_NUMBERS[name], out, inputs)]
        ways = (partial(cpu.operations, ops, 0, NEXT), translate(cpu, ops, NEXT))
        for a, b in product(edges(sizes[0]), edges(sizes[1])):
            gave = []
            for way in ways:
                # With a register unknown the written function hands over to the interpreter.
                assert not cpu.registers.unknown
                cpu.assign(first, a)
                cpu.assign(other, b)
                cpu.assign(out, 0x5A5A_5A5A_5A5A_5A5A)
                cpu.steps = 0
                gave.append((way(), cpu.steps, cpu.value(out)))
            assert gave[0] == gave[1], (name, sizes, a, b)

    for name in Maker.WRITTEN:
        for sizes in product((1, 2, 4, 8), repeat=3):
            if name == "SUBPIECE":
                for cut in range(9):
                    agree(name, sizes, Varnode(CONST_SPACE, cut, 4))
            else:
                agree(name, sizes)
    # A count of bits that one byte cannot hold: all 256 of them set, or none.
    agree("POPCOUNT", (32, 1, 1))
    agree("LZCOUNT", (32, 1, 1))


def state(engine: Engine, reason: str) -> tuple[Any, ...]:
    cpu = engine.cpu
    names = [name for (name,) in engine.analysis.language._db.execute("SELECT name FROM registers")]
    return (
        reason,
        cpu.steps,
        cpu.pc,
        engine.events,
        engine.repeats,
        [(name, engine.reg_read(name)) for name in names],
        {number: bytes(page) for number, page in engine.memory.pages.items()},
        sorted(cpu.unknown),
        [(address, cpu.written[address]) for address in cpu.written],
    )


@pytest.mark.parametrize(
    "binary",
    [
        "emu-elf-x86_64/pthreads.O1",
        "emu-macho-arm64/fds.O1",
        "emu-pe-x86_64/winapi.O1.exe",
        "emu-pe-i386/walkwin.O1.exe",
        "unpack-elf-x86_64/selfdecode.O1",
    ],
)
def test_a_program_ends_the_same_run_either_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, binary: str
) -> None:
    def ran(name: str) -> tuple[Any, ...]:
        program = load_binary(CORPUS / binary, tmp_path / f"{name}.ouro")
        engine = Engine(Analysis(program))
        entry = SYSTEMS[str(program.meta("os"))](engine).load((Path(binary).name,))
        return state(engine, engine.start(entry, steps=400_000))

    written = ran("written")
    monkeypatch.setattr(Processor, "run", VM.run)
    assert ran("plain") == written
