"""What every bytecode language shares: units of code laid out in one address space.

A machine-code program has addresses of its own. A class file or a compiled
Python module has methods and functions, each with its own little run of
bytecode that starts at zero. So that the rest of `ouro` (the project file,
the listing, cross-references, the queue of work) needs no second way of
naming places, the units are laid one after another in a made-up address
space, and a unit's address is where its first instruction went.

A language's reader turns a file into `Unit`s; everything after that is the
same for every bytecode language.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from ouroboros.core.io import BinaryBuffer
from ouroboros.core.text import Length
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import LoaderError

# The kind of finding that says what code does with threads, processes or locks.
CONCURRENCY = "concurrency"

# Where the first unit goes, and what each unit's start is rounded up to.
BASE = 0x1000
ALIGN = 16
PATCH = 16


@dataclass(frozen=True, slots=True)
class Instruction:
    """One decoded instruction of a unit."""

    offset: int
    length: int
    text: str
    # As for machine code: "j" jumps, "b" may jump, "r" leaves the unit, "c" calls.
    flow: str = ""
    fallthrough: bool = True
    # Offsets in the same unit that control may go to.
    targets: tuple[int, ...] = ()
    # The key of the unit this calls, when the instruction names one.
    calls: str | None = None
    # A text constant this puts on the stack.
    string: str | None = None
    # What this does with threads, processes or locks, in a few plain words.
    concurrency: str | None = None


@dataclass(frozen=True, slots=True)
class Unit:
    """One method or function: its bytecode and what it decodes to."""

    # What other units call it by; unique in the file.
    key: str
    # What a person calls it.
    name: str
    code: bytes
    instructions: tuple[Instruction, ...]
    # What the unit as a whole is, where that matters to how it runs: a
    # method that holds a lock, a coroutine, a generator.
    concurrency: tuple[str, ...] = ()
    # What it takes and gives, as its own format writes that; `static ` first
    # for a Java method that has no object of its own.
    signature: str = ""


# Per front end: the function that reads a file's units, in an order that never changes.
READERS: dict[str, Callable[[BinaryBuffer], Iterator[Unit]]] = {}


def placed(units: Iterable[Unit]) -> Iterator[tuple[int, str, Unit]]:
    """Each unit with the address it is laid at and a name no other unit has."""
    address = BASE
    taken: set[str] = set()
    for unit in units:
        name, count = unit.name, 1
        while name in taken:
            count += 1
            name = f"{unit.name}_{count}"
        taken.add(name)
        yield address, name, unit
        address += max(len(unit.code), 1)
        address += -address % ALIGN


def counted(units: Iterable[Unit], length: Length) -> Iterator[Unit]:
    """The same units. Their instructions are counted: a few bytes can name a long text, each
    time anew."""
    for unit in units:
        for one in unit.instructions:
            length.of(one.text)
        yield unit


def blocks(instructions: tuple[Instruction, ...]) -> Iterator[tuple[int, int]]:
    """Where each basic block of a unit starts and stops, as offsets."""
    if not instructions:
        return
    leaders = {instructions[0].offset}
    for one in instructions:
        leaders.update(one.targets)
        if one.targets or not one.fallthrough:
            leaders.add(one.offset + one.length)
    stop = instructions[-1].offset + instructions[-1].length
    starts = sorted(leader for leader in leaders if leader < stop)
    yield from zip(starts, [*starts[1:], stop], strict=True)


def load_units(program: ProgramDB, frontend: str, kind: str, buf: BinaryBuffer) -> None:
    """Fill `program` with the units of a bytecode file read by `frontend`'s reader.

    Bytecode says where its functions and instructions are, so unlike machine
    code nothing is left for analysis to find: functions, instructions, blocks,
    references and text constants are all written here.
    """
    end = BASE
    laid = list(placed(counted(READERS[frontend](buf), Length(len(buf)))))
    where = {unit.key: address for address, _, unit in laid}
    for address, name, unit in laid:
        for at in range(0, len(unit.code), PATCH):
            program.add_patch(address + at, unit.code[at : at + PATCH])
        program.add_entry(address, name)
        program.add_symbol(address, name, "function", len(unit.code))
        program.add_function(address, name)
        if unit.signature:
            program.set_function(address, signature=unit.signature)
        for start, stop in blocks(unit.instructions):
            program.execute(
                "INSERT OR IGNORE INTO blocks VALUES (?, ?, ?)",
                (address + start, address + stop, address),
            )
        for what in unit.concurrency:
            program.add_finding(address, CONCURRENCY, what, address)
        for one in unit.instructions:
            at = address + one.offset
            program.add_instruction(at, one.length, one.text, one.flow, one.fallthrough)
            for target in one.targets:
                program.add_xref(at, address + target, "jump")
            if one.calls in where:
                program.add_xref(at, where[one.calls], "call" if one.flow == "c" else "data")
            if one.string is not None:
                program.add_string(at, one.length, one.string)
            if one.concurrency is not None:
                program.add_finding(at, CONCURRENCY, one.concurrency, address)
        end = address + max(len(unit.code), 1)
    if end == BASE:
        raise LoaderError("the file holds no code")
    program.add_segment("bytecode", BASE, end - BASE, 0, 0, executable=True)
    program.set_meta("format", kind)
    program.set_meta("frontend", frontend)
    program.set_meta("language", frontend)
    program.set_meta("os", "none")
    program.set_meta("pointer_size", 8)
    program.set_meta("base", BASE)
    program.set_meta("entry", BASE)
