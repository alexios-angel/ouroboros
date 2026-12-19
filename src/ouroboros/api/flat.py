"""A flat scripting interface over a project, with the names Ghidra scripts use.

A script written against these helpers keeps working when the tables or the
passes behind them change. Every call is a query on the project file, and every
change is committed as it is made; nothing is held in memory between calls.

Addresses are numbers. What a call gives back is `ouro`'s own record, read by
its fields (`Function`, `Symbol`, `Xref`, `InstructionRow`, `Segment`,
`Bookmark`, `FoundString`, `Data`, `Equate`, and an operand's `Scalar`), and a
number read from memory is unsigned, as Python reads bytes. A data type is its
name. What `ouro`'s model does not hold (namespaces, fragments) has no method
here.

    with FlatProgramAPI("program.ouro") as api:
        main = api.getFunction("main")
        print(api.decompileFunction(main))
"""

from __future__ import annotations

import hashlib
import heapq
import re
import struct
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import BinaryIO, Literal, Self

from ouroboros.analysis import string_search
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import WINDOW, Analysis
from ouroboros.analysis.string_search import FoundString, Where
from ouroboros.db.program import (
    Bookmark,
    Function,
    InstructionRow,
    ProgramDB,
    Segment,
    Symbol,
    Xref,
)
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.sleigh.decoder import Scalar, decode, operand_objects
from ouroboros.symbolic.call import call

# How much memory a search reads at a time, and how far each piece reaches into the
# next so that a match across the seam is found.
SEARCH_PIECE = 1 << 20
SEARCH_REACH = 4096


class JavaException(Exception):
    """An error as Ghidra's Java has it: a script asks it for its message."""

    # What it says when it is made with nothing to say; Java's say nothing.
    unsaid: str | None = None

    def getMessage(self) -> str | None:
        return str(self.args[0]) if self.args else self.unsaid


class MemoryAccessException(JavaException):
    """No memory holds what was asked for, as Ghidra says it."""


class CodeUnitInsertionException(JavaException):
    """What was to be defined would overlap what is defined already, as Ghidra says it."""


class DuplicateNameException(JavaException):
    """A name is taken already, as Ghidra says it."""


class InvalidInputException(JavaException):
    """What was given cannot be used, as Ghidra says it."""


class IllegalArgumentException(JavaException):
    """What was given is not allowed, as Ghidra says it."""


class IllegalStateException(JavaException):
    """The program cannot take more, as Ghidra says it."""


class MemoryConflictException(JavaException):
    """A block would lie over memory there is, as Ghidra says it."""


class AddressOverflowException(JavaException):
    """An address would go past the end of its space, as Ghidra says it."""

    unsaid = "Displacement would result in an illegal address value."


MASK64 = (1 << 64) - 1
# The most one block, and all of a program's blocks together, may hold, as in Ghidra.
MAX_BLOCK_SIZE = MAX_PROGRAM_SIZE = 16 << 30
# What Java's `String.trim` takes off the ends of a name.
JAVA_BLANKS = "".join(map(chr, range(0x21)))


# The kinds of character Ghidra refuses in a name, by their Unicode categories: blanks,
# marks, controls, and what is no character.
UNNAMEABLE = frozenset({"Zs", "Mc", "Cc", "Me", "Cf", "Zl", "Mn", "Zp", "Co", "Cs", "Cn"})
LONGEST_NAME = 2000
# The references along which control passes on from an instruction. A tail call is a jump
# too, and the analysis notes one from the start of a chain of trampolines to its end.
PASSING = frozenset({"jump", "call"})


def validate_name(name: str | None) -> None:
    """Refuses a name as Ghidra's `SymbolUtilities.validateName` does, in its words. Java
    measures a name in UTF-16 units."""
    if name is None:
        raise InvalidInputException("Symbol name can't be null")
    if not name:
        raise InvalidInputException("Symbol name can't be empty string")
    length = len(name.encode("utf-16-le", "surrogatepass")) // 2
    if length > LONGEST_NAME:
        raise InvalidInputException(
            f"Symbol name exceeds maximum length of {LONGEST_NAME}, length={length}"
        )
    if any(unicodedata.category(one) in UNNAMEABLE for one in name):
        raise InvalidInputException(f"Symbol name contains invalid characters: {name}")


def _long(value: int) -> int:
    """`value` in 64 bits, as a Java `long` holds it, and so as SQLite stores it."""
    return (value + (1 << 63)) % (1 << 64) - (1 << 63)


# The types data is defined as, by Ghidra's names, with the bytes each takes on the
# languages `ouro` reads, whose compilers make a `float` four bytes and a `char` one.
TYPES = {"byte": 1, "word": 2, "dword": 4, "qword": 8, "float": 4, "double": 8, "char": 1}
# Ghidra's string types, with the bytes a character takes. The two `Terminated` types end
# with the first zero character; the other two have the length they are given, or else end
# the same way.
STRING_TYPES = {"string": 1, "TerminatedCString": 1, "unicode": 2, "TerminatedUnicode": 2}
# How far a string is looked through for the zero character that ends it, as Ghidra looks.
LONGEST_STRING = 16 * 1024
# A byte-order mark that begins a string of two-byte characters, and the order it says.
MARKS: dict[bytes, Literal["little", "big"]] = {b"\xfe\xff": "big", b"\xff\xfe": "little"}
# The tables of what the listing defines, with what each gives of its type and of its text:
# instructions, and data, of which strings are a table of their own.
COLUMNS = {"instructions": "NULL, NULL", "data": "type, NULL", "strings": "type, value"}
UNITS = tuple(COLUMNS)
DEFINED = ("data", "strings")


@dataclass(slots=True, frozen=True)
class Data:
    """Data the project holds, or a byte it holds nothing at (`defined` false, of the type
    `undefined`): where it starts, the bytes it takes, its value as Ghidra gives it, and
    its type. The value is a number (unsigned, but for a byte nothing holds), a float, a
    character or a string's text, and None where memory has no bytes from the file."""

    address: int
    length: int
    value: str | int | float | None
    datatype: str = "string"
    defined: bool = True


@dataclass(slots=True, frozen=True)
class Equate:
    """A name the program gives a number, where an operand or data shows it (Ghidra's
    `Equate`): the name, the number (unsigned, in 64 bits), and where it is shown, each an
    address and an operand, in the order it was put there."""

    name: str
    value: int
    references: tuple[tuple[int, int], ...] = ()


class Monitor:
    """What Ghidra hands a script to report progress and to be cancelled through.

    Nothing in `ouro` waits on it: Ctrl+C stops a script, as it stops everything else.
    """

    def __init__(self) -> None:
        self.message = ""
        self.maximum = 0
        self.progress = 0

    def isCancelled(self) -> bool:
        return False

    def checkCancelled(self) -> None:
        """Raises when the work was cancelled, which it never is here."""

    def setMessage(self, message: str) -> None:
        self.message = message

    def initialize(self, maximum: int) -> None:
        self.maximum, self.progress = maximum, 0

    def setMaximum(self, maximum: int) -> None:
        self.maximum = maximum

    def setProgress(self, progress: int) -> None:
        self.progress = progress

    def incrementProgress(self, amount: int = 1) -> None:
        self.progress += amount


class FlatProgramAPI:
    def __init__(
        self, project: Path | str | Analysis, pipeline: PassPipeline | None = None
    ) -> None:
        """Open a project file, or work on an analysis session that is already open,
        which is then left open."""
        if isinstance(project, Analysis):
            self.analysis, self.program, self._owned = project, project.program, False
        else:
            self.program = ProgramDB(project)
            self.analysis, self._owned = Analysis(self.program), True
        self.pipeline = pipeline or PassPipeline()
        self.monitor = Monitor()
        # One for the life of the interface, so that what a script sets on it holds.
        self.currentProgram = Program(self)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._owned:
            self.analysis.close()
            self.program.close()

    # The program

    def getCurrentProgram(self) -> Program:
        return self.currentProgram

    def getProgramFile(self) -> Path:
        """The file whose bytes the program is read from."""
        return self.program.binary_path

    def getMonitor(self) -> Monitor:
        return self.monitor

    def toAddr(self, value: int | str) -> int:
        """An address from a number, or from text in hexadecimal (`0x1000` or `1000`)."""
        return value if isinstance(value, int) else int(value, 16)

    def saveProgram(self, program: Program | None = None) -> None:
        self.program.commit()

    # Memory

    def getBytes(self, address: int, length: int) -> bytes:
        """`length` bytes from `address`, as Ghidra reads them: from blocks with bytes that
        follow one another, and 0 for each byte after them."""
        return self._run(address, length).ljust(length, b"\0")

    def _place(self, address: int) -> str:
        """An address as Ghidra writes it with its space, in what it refuses."""
        return f"{self.analysis.language.default_space.name}:{self._text(address)}"

    def _initialized(self, address: int, length: int, attempt: str) -> None:
        """Refuse, in Ghidra's words, where no block holds `address`, or where the bytes from
        there go past what their block was loaded with."""
        block = self.program.segment_at(address)
        if block is None:
            raise MemoryAccessException(f"Address {self._place(address)} does not exist in memory")
        if block.start + block.file_size < min(address + length, block.stop):
            raise MemoryAccessException(f"Attempted to {attempt} uninitialized block")

    def _run(self, address: int, length: int) -> bytes:
        """What Ghidra's `Memory.getBytes` reads at `address`: up to `length` bytes, from blocks
        with bytes that follow one another. A read of none is refused in its words."""
        held = self._file_bytes(address, length)
        if length > 0 and not held:
            raise MemoryAccessException(f"Unable to read bytes at {self._place(address)}")
        return held

    def _order(self) -> Literal["little", "big"]:
        return "big" if self.analysis.language.bigendian else "little"

    def _number(
        self, address: int, length: int, order: Literal["little", "big"] | None = None
    ) -> int:
        """The number of `length` bytes at `address`, unsigned, in the program's byte order or
        in `order`; refused in Ghidra's words where memory has fewer bytes there."""
        data = self._run(address, length)
        if len(data) < length:
            word = {2: "short", 4: "int", 8: "long"}[length]
            raise MemoryAccessException(f"Could not get {word} at {self._place(address)}")
        return int.from_bytes(data, order or self._order())

    def getByte(self, address: int) -> int:
        self._initialized(address, 1, "read from")
        return self.program.read(address, 1)[0]

    def getShort(self, address: int) -> int:
        return self._number(address, 2)

    def getInt(self, address: int) -> int:
        return self._number(address, 4)

    def getLong(self, address: int) -> int:
        return self._number(address, 8)

    def _real(self, address: int, letter: str, length: int) -> float:
        # Ghidra reads the bits as a number first, and refuses as it does for one.
        bits = self._number(address, length)
        return struct.unpack(f">{letter}", bits.to_bytes(length, "big"))[0]

    def getFloat(self, address: int) -> float:
        return self._real(address, "f", 4)

    def getDouble(self, address: int) -> float:
        return self._real(address, "d", 8)

    def setBytes(self, address: int, data: bytes) -> None:
        """Change memory as the program's model sees it. The file is never changed."""
        self._initialized(address, len(data), "write to an")
        try:
            self.program.write(address, bytes(data))
        except ValueError as problem:
            raise MemoryAccessException(str(problem)) from None
        self.program.commit()

    def _set_number(self, address: int, value: int, length: int) -> None:
        self.setBytes(address, (value % (1 << (8 * length))).to_bytes(length, self._order()))

    def setByte(self, address: int, value: int) -> None:
        self._set_number(address, value, 1)

    def setShort(self, address: int, value: int) -> None:
        self._set_number(address, value, 2)

    def setInt(self, address: int, value: int) -> None:
        self._set_number(address, value, 4)

    def setLong(self, address: int, value: int) -> None:
        self._set_number(address, value, 8)

    def setFloat(self, address: int, value: float) -> None:
        self.setBytes(address, struct.pack(">f" if self._order() == "big" else "<f", value))

    def setDouble(self, address: int, value: float) -> None:
        self.setBytes(address, struct.pack(">d" if self._order() == "big" else "<d", value))

    def getMemoryBlocks(self) -> list[Segment]:
        return self.program.segments()

    def getMemoryBlock(self, place: int | str) -> Segment | None:
        """The block that holds an address, or the block of that name."""
        if isinstance(place, int):
            return self.program.segment_at(place)
        return next((block for block in self.program.segments() if block.name == place), None)

    def createMemoryBlock(
        self,
        name: str,
        start: int,
        source: bytes | bytearray | BinaryIO | None,
        length: int | bool = False,
        overlay: bool = False,
    ) -> Segment:
        """A new block of memory, readable only, made and refused as Ghidra's are.

        As in Ghidra, it is given its bytes (`createMemoryBlock(name, start, data, overlay)`),
        or `length` bytes of a stream, the rest zeros if the stream ends first, or none at
        all (`source` None), which leaves it uninitialized. An overlay block, which Ghidra puts
        in an address space of its own, is refused: `ouro`'s addresses are plain numbers.
        """
        if isinstance(source, bytes | bytearray):
            data: bytes | None = bytes(source)
            size, overlay, stream = len(source), bool(length), None
        else:
            data, size, stream = None, int(length), source
        if not name or min(name) < " ":
            raise IllegalArgumentException(f"Invalid block name: {name}")
        if size > MAX_BLOCK_SIZE:
            raise IllegalStateException(
                "New memory block NOT added: exceeds the maximum memory block byte size of"
                f" {MAX_BLOCK_SIZE >> 30} GByte(s)"
            )
        total = size + sum(block.size for block in self.program.segments())
        if not 0 <= total <= MAX_PROGRAM_SIZE:
            raise IllegalStateException(
                "New memory block NOT added: would cause total number of initialized program"
                f" bytes to exceed the maximum program size of {MAX_PROGRAM_SIZE >> 30} GBytes"
            )
        if overlay:
            raise IllegalArgumentException(
                "no overlay block can be made: ouro's addresses are numbers, with no space"
                " of their own"
            )
        if size == 0:
            raise IllegalArgumentException("Block must have a non-zero length")
        if size < 0:
            raise IllegalArgumentException(f"Length must be > 0, got {size}")
        end = start + size - 1
        if end > self.analysis.language.default_space.mask:
            raise AddressOverflowException(
                f"Address Overflow in add: {self._text(start)} {size - 1:#x}"
            )
        if end >> 63:
            raise IllegalArgumentException(
                "no block can reach past 7fffffffffffffff: the project file keeps addresses"
                " as signed 64-bit numbers"
            )
        base = self.currentProgram.getImageBase()
        if start < base <= end:
            raise MemoryConflictException(
                f"Block may not span image base address ({self._text(base)})"
            )
        if any(block.start <= end and start < block.stop for block in self.program.segments()):
            raise MemoryConflictException(
                f"Part of range ({self._text(start)}, {self._text(end)}) already exists in memory."
            )
        if stream is not None:
            # ponytail: a stream is read whole into memory; a block of gigabytes would want
            # it read a piece at a time into the project file.
            data = stream.read(size).ljust(size, b"\0")
        self.program.add_segment(name, start, size, 0, 0, data=data)
        self.program.commit()
        return next(block for block in self.program.segments() if block.start == start)

    def removeMemoryBlock(self, block: Segment) -> None:
        """Take a block away with everything in it, as Ghidra does: what is listed there, the
        references from it, its labels, comments and bookmarks, and each function that reaches
        into it. A name given to such a function stays as a label at its entry, where that is
        outside the block. References into the block from elsewhere stay, and so do entry
        points."""
        first, last = block.start, block.stop - 1
        reaching = self.program.execute(
            "SELECT entry FROM functions WHERE entry BETWEEN ? AND ?"
            " UNION SELECT function FROM blocks WHERE start <= ? AND stop > ?",
            (first, last, last, first),
        ).fetchall()
        for (entry,) in reaching:
            self._remove_function(entry)
        self.clearListing(first, last)
        for table, column in (
            ("symbols", "address"),
            ("comments", "address"),
            ("bookmarks", "address"),
            ("imports", "slot"),
            ("worklist", "address"),
        ):
            self.program.execute(
                f"DELETE FROM {table} WHERE {column} BETWEEN ? AND ?", (first, last)
            )
        self.program.remove_segment(block)
        self.program.commit()

    def _pieces(self, start: int | None) -> Iterator[tuple[int, bytes]]:
        """Memory from `start` on, a piece at a time, each reaching a little into the next."""
        for block in self.program.segments():
            at = block.start if start is None else max(start, block.start)
            while at < block.stop:
                yield at, self.program.read(at, SEARCH_PIECE + SEARCH_REACH)
                at += SEARCH_PIECE

    def find(self, start: int | None, values: bytes) -> int | None:
        """The first address from `start` on that holds `values`."""
        for at, data in self._pieces(start):
            found = data.find(values)
            if found != -1 and found < SEARCH_PIECE:
                return at + found
        return None

    def findBytes(
        self, start: int | None, pattern: str, matchLimit: int | None = None, alignment: int = 1
    ) -> int | list[int] | None:
        """Where memory matches `pattern`, a regular expression over bytes (`\\x55\\x48`).

        Without `matchLimit`, the first such address or None, as Ghidra's two-argument
        form gives; with it, a list of at most that many, each a multiple of `alignment`.
        """
        # ponytail: a match longer than SEARCH_REACH that crosses a piece's end is missed.
        expression = re.compile(pattern.encode("latin-1"), re.DOTALL)
        found: list[int] = []
        limit = 1 if matchLimit is None else matchLimit
        for at, data in self._pieces(start):
            for match in expression.finditer(data):
                place = at + match.start()
                # A match that starts in the reach is the next piece's to find.
                if match.start() >= SEARCH_PIECE or place % alignment:
                    continue
                found.append(place)
                if len(found) == limit:
                    return found[0] if matchLimit is None else found
        if matchLimit is None:
            return found[0] if found else None
        return found

    # Instructions

    def getInstructionAt(self, address: int) -> InstructionRow | None:
        return self.program.instruction_at(address)

    def getInstructionContaining(self, address: int) -> InstructionRow | None:
        return self.program.instruction_containing(address)

    def getInstructionAfter(self, place: int | InstructionRow) -> InstructionRow | None:
        address = place if isinstance(place, int) else place.address
        return next(self.program.instructions(address + 1), None)

    def getInstructionBefore(self, place: int | InstructionRow) -> InstructionRow | None:
        address = place if isinstance(place, int) else place.address
        row = self.program.execute(
            "SELECT address FROM instructions WHERE address < ? ORDER BY address DESC LIMIT 1",
            (address,),
        ).fetchone()
        return None if row is None else self.program.instruction_at(row[0])

    def getFirstInstruction(self) -> InstructionRow | None:
        return next(self.program.instructions(), None)

    def getLastInstruction(self) -> InstructionRow | None:
        row = self.program.execute("SELECT max(address) FROM instructions").fetchone()
        return None if row[0] is None else self.program.instruction_at(row[0])

    def disassemble(self, address: int) -> bool:
        """Decode the code from `address` on, and the code it jumps and calls to, as Ghidra's
        `disassemble` does: in memory that may not run too, but not where there are no bytes.
        What else that gives the analysis to do, a function where a call goes among it,
        waits for `analyzeChanges`. True when an instruction is there afterwards."""
        self.analysis.schedule("disassemble", address)
        self.analysis.scripted = True
        try:
            Scheduler(self.analysis).run(only="disassemble")
        finally:
            self.analysis.scripted = False
        return self.program.instruction_at(address) is not None

    def removeInstruction(self, instruction: InstructionRow) -> None:
        self.clearListing(instruction.address, instruction.address + instruction.length - 1)

    def removeInstructionAt(self, address: int) -> None:
        """Take away the instruction that covers `address`, if there is one."""
        held = self.program.instruction_containing(address)
        if held is not None:
            self.removeInstruction(held)

    # Functions

    def getFunctionAt(self, address: int) -> Function | None:
        return self.program.function_at(address)

    def getFunction(self, name: str) -> Function | None:
        return self.program.function_named(name)

    def getGlobalFunctions(self, name: str) -> list[Function]:
        rows = self.program.execute(
            "SELECT entry FROM functions WHERE name = ? ORDER BY entry", (name,)
        )
        return [found for (entry,) in rows.fetchall() if (found := self.program.function_at(entry))]

    def getFunctionContaining(self, address: int) -> Function | None:
        """The function that starts at `address`, else the one whose body holds it."""
        at = self.program.function_at(address)
        if at is not None:
            return at
        row = self.program.execute(
            "SELECT function FROM blocks WHERE start <= ? AND stop > ?", (address, address)
        ).fetchone()
        return None if row is None else self.program.function_at(row[0])

    def getFirstFunction(self) -> Function | None:
        return next(iter(self.program.functions()), None)

    def getLastFunction(self) -> Function | None:
        row = self.program.execute("SELECT max(entry) FROM functions").fetchone()
        return None if row[0] is None else self.program.function_at(row[0])

    def _next_function(self, place: Function | int, after: bool) -> Function | None:
        entry = place if isinstance(place, int) else place.entry
        sql = (
            "SELECT entry FROM functions WHERE entry > ? ORDER BY entry LIMIT 1"
            if after
            else "SELECT entry FROM functions WHERE entry < ? ORDER BY entry DESC LIMIT 1"
        )
        row = self.program.execute(sql, (entry,)).fetchone()
        return None if row is None else self.program.function_at(row[0])

    def getFunctionAfter(self, place: Function | int) -> Function | None:
        return self._next_function(place, after=True)

    def getFunctionBefore(self, place: Function | int) -> Function | None:
        return self._next_function(place, after=False)

    def createFunction(self, address: int, name: str | None = None) -> Function | None:
        """A function at `address`, its body the code already decoded from there, or only its
        entry where there is none, as Ghidra's is; nothing is decoded, and nothing else is
        analysed until `analyzeChanges`. Where its code passes straight on to an instruction
        no function holds, a function is made there too, and so on along the chain, as
        Ghidra makes the function a thunk goes to."""
        self.program.add_function(address, name)
        self.analysis.schedule("function", address)
        target = self.passes_to(address)
        while (
            target is not None
            and self.getFunctionContaining(target) is None
            and self.program.instruction_at(target) is not None
        ):
            self.program.add_function(target)
            self.analysis.schedule("function", target)
            target = self.passes_to(target)
        Scheduler(self.analysis).run(only="function")
        return self.program.function_at(address)

    def passes_to(self, entry: int) -> int | None:
        """Where code at `entry` passes control straight on to, as Ghidra finds where a thunk
        goes: its first instruction, or the next where that one has no p-code, is a jump
        that is not conditional, or a call that does not come back, with one target."""
        if self.analysis.frontend != "machine":
            return None
        row = self.program.instruction_at(entry)
        if row is not None and not self.analysis.pcode(entry)[1]:
            row = self.getInstructionAfter(entry)
        if row is None or "b" in row.flow:
            return None
        flow = set(row.flow)
        if not (flow & {"j", "J"} or (flow & {"c", "C"} and not row.fallthrough)):
            return None
        targets = {x.target for x in self.program.xrefs_from(row.address) if x.kind in PASSING}
        return targets.pop() if len(targets) == 1 else None

    def removeFunction(self, function: Function) -> bool:
        return self.removeFunctionAt(function.entry)

    def removeFunctionAt(self, address: int) -> bool:
        removed = self._remove_function(address)
        self.program.commit()
        return removed

    def _remove_function(self, entry: int) -> bool:
        """Forget a function, and each function that passes control straight on to one that
        goes, as Ghidra forgets a function's thunks with it. As in Ghidra, a name a function
        was given stays, as a label."""
        if self.program.function_at(entry) is None:
            return False
        work = [entry]
        while work:
            gone = work.pop()
            function = self.program.function_at(gone)
            if function is None:
                continue
            named = {symbol.name for symbol in self.program.symbols_at(gone)}
            if function.name != f"FUN_{gone:08x}" and function.name not in named:
                self.program.add_symbol(gone, function.name, "label", source="user")
            self.program.remove_function(gone)
            for xref in self.program.xrefs_to(gone):
                holder = self.getFunctionContaining(xref.source)
                if holder is not None and self.passes_to(holder.entry) == gone:
                    work.append(holder.entry)
        return True

    def decompileFunction(self, function: Function | int) -> str:
        """The C text of a function, decompiled now if its stored text is out of date."""
        entry = function if isinstance(function, int) else function.entry
        state = self.program.execute(
            "SELECT fingerprint FROM decompile_state WHERE function = ? AND error IS NULL",
            (entry,),
        ).fetchone()
        stored = self.program.output(entry, self.pipeline.emitter)
        if stored is not None and state == (self.pipeline.fingerprint(self.analysis, entry),):
            return stored
        self.program.execute(
            "INSERT OR IGNORE INTO decompile_queue (function) VALUES (?)", (entry,)
        )
        for done, result in self.pipeline.work(self.analysis):
            if done == entry and isinstance(result, Exception):
                raise result
        return self.program.output(entry, self.pipeline.emitter) or ""

    def decompile(self, function: Function | int) -> str:
        """The name `FlatDecompilerAPI` gives `decompileFunction`."""
        return self.decompileFunction(function)

    def callFunction(self, function: Function | int, *arguments: int) -> int | None:
        """What a function gives back for these arguments, worked out without running it.

        None when the answer hangs on something unknown or on which path is taken.
        """
        entry = function if isinstance(function, int) else function.entry
        results = call(self.analysis, entry, arguments)
        if len(results) != 1 or not results[0][1].is_const:
            return None
        return results[0][1].const

    # Analysis

    def analyzeChanges(self, program: Program | None = None) -> int:
        """Do what the analysis still has to do, and say how many items that was."""
        return Scheduler(self.analysis).run()

    def analyzeAll(self, program: Program | None = None) -> int:
        return self.analyzeChanges(program)

    # Symbols, entry points and references

    def getSymbolAt(self, address: int) -> Symbol | None:
        return next(iter(self.program.symbols_at(address)), None)

    def getSymbols(self, name: str, namespace: object = None) -> list[Symbol]:
        rows = self.program.execute(
            "SELECT address, name, kind, size, source FROM symbols WHERE name = ? ORDER BY id",
            (name,),
        )
        return [Symbol(*row) for row in rows.fetchall()]

    def getSymbol(self, name: str, namespace: object = None) -> Symbol | None:
        return next(iter(self.getSymbols(name)), None)

    def _symbol_near(self, address: int, after: bool) -> Symbol | None:
        sql = (
            "SELECT address, name, kind, size, source FROM symbols WHERE address > ?"
            " ORDER BY address, id LIMIT 1"
            if after
            else "SELECT address, name, kind, size, source FROM symbols WHERE address < ?"
            " ORDER BY address DESC, id LIMIT 1"
        )
        row = self.program.execute(sql, (address,)).fetchone()
        return None if row is None else Symbol(*row)

    def getSymbolAfter(self, address: int) -> Symbol | None:
        return self._symbol_near(address, after=True)

    def getSymbolBefore(self, address: int) -> Symbol | None:
        return self._symbol_near(address, after=False)

    def createLabel(self, address: int, name: str, makePrimary: bool = True) -> Symbol | None:
        """Name an address. A function there takes the name too, when it is made primary.
        A name Ghidra refuses is refused, in its words."""
        validate_name(name)
        self.program.add_symbol(address, name, "label", source="user")
        if makePrimary and self.program.function_at(address) is not None:
            self.program.rename_function(address, name)
        self.program.commit()
        return next(
            (symbol for symbol in self.program.symbols_at(address) if symbol.name == name), None
        )

    def removeSymbol(self, address: int, name: str) -> bool:
        cursor = self.program.execute(
            "DELETE FROM symbols WHERE address = ? AND name = ?", (address, name)
        )
        self.program.commit()
        return cursor.rowcount > 0

    def addEntryPoint(self, address: int) -> None:
        self.program.add_entry(address, self.program.name_at(address) or f"entry_{address:x}")
        self.program.commit()

    def removeEntryPoint(self, address: int) -> None:
        self.program.execute("DELETE FROM entries WHERE address = ?", (address,))
        self.program.commit()

    def getReferencesTo(self, address: int) -> list[Xref]:
        return list(self.program.xrefs_to(address))

    def getReferencesFrom(self, address: int) -> list[Xref]:
        return list(self.program.xrefs_from(address))

    def getReference(self, source: int, target: int) -> Xref | None:
        return next(
            (xref for xref in self.program.xrefs_from(source) if xref.target == target), None
        )

    def createMemoryReference(self, source: int, target: int, kind: str = "data") -> Xref:
        self.program.add_xref(source, target, kind)
        self.program.commit()
        return Xref(source, target, kind)

    def removeReference(self, reference: Xref) -> None:
        self.program.execute(
            "DELETE FROM xrefs WHERE source = ? AND target = ? AND kind = ?",
            (reference.source, reference.target, reference.kind),
        )
        self.program.commit()

    # Comments: the five kinds Ghidra has, by the names it gives them.

    def _set_comment(self, address: int, text: str | None, kind: str) -> bool:
        """Set a comment of one kind; None takes it away, as in Ghidra."""
        if text is None:
            self.program.execute(
                "DELETE FROM comments WHERE address = ? AND kind = ?", (address, kind)
            )
        else:
            self.program.set_comment(address, text, kind)
        self.program.commit()
        return True

    def setEOLComment(self, address: int, text: str | None) -> bool:
        return self._set_comment(address, text, "eol")

    def getEOLComment(self, address: int) -> str | None:
        return self.program.comment_at(address)

    def setPreComment(self, address: int, text: str | None) -> bool:
        return self._set_comment(address, text, "pre")

    def getPreComment(self, address: int) -> str | None:
        return self.program.comment_at(address, "pre")

    def setPostComment(self, address: int, text: str | None) -> bool:
        return self._set_comment(address, text, "post")

    def getPostComment(self, address: int) -> str | None:
        return self.program.comment_at(address, "post")

    def setPlateComment(self, address: int, text: str | None) -> bool:
        return self._set_comment(address, text, "plate")

    def getPlateComment(self, address: int) -> str | None:
        return self.program.comment_at(address, "plate")

    def setRepeatableComment(self, address: int, text: str | None) -> bool:
        return self._set_comment(address, text, "repeatable")

    def getRepeatableComment(self, address: int) -> str | None:
        return self.program.comment_at(address, "repeatable")

    # Bookmarks

    def createBookmark(self, address: int, category: str, note: str) -> Bookmark:
        """A bookmark of the kind Ghidra's flat interface makes, a note."""
        made = self.program.add_bookmark(address, "Note", category, note)
        self.program.commit()
        return made

    def getBookmarks(self, address: int) -> list[Bookmark]:
        return self.program.bookmarks(address)

    def removeBookmark(self, bookmark: Bookmark) -> None:
        self.program.remove_bookmark(bookmark.id)
        self.program.commit()

    # Strings found in memory

    def findStrings(
        self,
        addressSet: Where,
        minimumStringLength: int,
        alignment: int,
        requireNullTermination: bool,
        includeAllCharWidths: bool,
    ) -> list[FoundString]:
        """Runs of text in memory with bytes from the file, as Ghidra's search finds them
        (`analysis/string_search.py`), in `addressSet` or, when it is None, everywhere.

        Characters of one byte are looked for always, and of two or four bytes when
        `includeAllCharWidths` is set or the compiler's `wchar_t` is that wide. A string
        begins at a multiple of `alignment` (1, 2 or 4) and has at least
        `minimumStringLength` characters, a zero that ends it not counted.
        """
        wide = self.analysis.conventions.wide_char_size
        widths = [width for width in (1, 2, 4) if width in (1, wide) or includeAllCharWidths]
        order = self._order()
        runs = string_search.search(
            self.program, addressSet, minimumStringLength, alignment, widths, order
        )
        return [
            string_search.text(self.program, run, order)
            for run in runs
            if run.ended or not requireNullTermination
        ]

    def findPascalStrings(
        self,
        addressSet: Where,
        minimumStringLength: int,
        alignment: int,
        includePascalUnicode: bool,
    ) -> list[FoundString]:
        """Runs of text with their length written before them, as Ghidra's search finds them.

        As in Ghidra, characters of two bytes are looked at when the compiler's `wchar_t` is
        two bytes wide, whatever `includePascalUnicode` says.
        """
        widths = [1, 2] if self.analysis.conventions.wide_char_size == 2 else [1]
        order = self._order()
        runs = string_search.search(
            self.program, addressSet, minimumStringLength, alignment, widths, order
        )
        return [
            found
            for run in runs
            if (found := string_search.pascal(self.program, run, alignment, order)) is not None
        ]

    # Data: what the project defines, of Ghidra's types, and the bytes it defines nothing at

    def getDataTypes(self, name: str) -> list[str]:
        """The data types of a name: the name itself, where `ouro` has a type of that name."""
        return [name] if name in TYPES or name in STRING_TYPES else []

    def createData(self, address: int, datatype: str) -> Data:
        """Define data of a type, given by its name, at `address`, as Ghidra's `createData`
        does: data of that type there already is given back, and other data that begins
        there is refused, as is what `_create` refuses."""
        if datatype not in TYPES and datatype not in STRING_TYPES:
            known = ", ".join([*TYPES, *STRING_TYPES])
            raise ValueError(f"ouro has no data type {datatype!r}; it has {known}")
        held = self.getDataAt(address)
        if held is None:
            return self._create(address, datatype)
        if held.datatype != datatype:
            raise CodeUnitInsertionException(f"Data conflict at address {self._text(address)}")
        return held

    def createByte(self, address: int) -> Data:
        return self.createData(address, "byte")

    def createWord(self, address: int) -> Data:
        return self.createData(address, "word")

    def createDWord(self, address: int) -> Data:
        return self.createData(address, "dword")

    def createQWord(self, address: int) -> Data:
        return self.createData(address, "qword")

    def createFloat(self, address: int) -> Data:
        return self.createData(address, "float")

    def createDouble(self, address: int) -> Data:
        return self.createData(address, "double")

    def createChar(self, address: int) -> Data:
        return self.createData(address, "char")

    def createDwords(self, start: int, count: int) -> None:
        """Define `count` dwords one after another from `start`. One that is refused stops it,
        and those before it stay."""
        for address in range(start, start + TYPES["dword"] * count, TYPES["dword"]):
            self.createDWord(address)

    def createAsciiString(self, address: int, length: int | None = None) -> Data:
        """Define the string of one-byte characters at `address`: up to and with the zero that
        ends it, or of `length` bytes.

        Given a length, data held at `address` is checked as Ghidra checks it: refused where it
        has the type asked for (`string`, or `TerminatedCString` for a length of 0 or less) or
        a length other than the one given, and otherwise given back.
        """
        if length is None:
            return self.createData(address, "TerminatedCString")
        datatype = "string" if length > 0 else "TerminatedCString"
        held = self.getDataAt(address)
        if held is None:
            return self._create(address, datatype, length if length > 0 else None)
        if held.datatype == datatype or (length > 0 and length != held.length):
            raise CodeUnitInsertionException(f"Data conflict at address {self._text(address)}")
        return held

    def createUnicodeString(self, address: int) -> Data:
        """Define the string of two-byte characters at `address`, up to and with the zero
        character that ends it."""
        return self.createData(address, "TerminatedUnicode")

    def _create(self, address: int, datatype: str, length: int | None = None) -> Data:
        """Define data at `address`, where no data begins, refused as Ghidra's listing refuses
        it and in its order: a string whose end is not found, memory that does not hold all of
        it, then an instruction over it, then data over it."""
        length = self._length(address, datatype, length)
        last = address + length - 1
        if not self._in_memory(address, last):
            raise CodeUnitInsertionException(
                f"Insufficent memory at address {self._text(address)} (length: {length} bytes)"
            )
        for kind, tables in (("instruction", ("instructions",)), ("data", DEFINED)):
            # What begins in it, then what begins before it and reaches into it.
            for unit in (
                self._nearest(tables, "address >= ?", (address,)),
                self._nearest(tables, "address < ?", (address,), descending=True),
            ):
                if unit is not None and unit[0] <= last and unit[1] >= address:
                    raise CodeUnitInsertionException(
                        f"Conflicting {kind} exists at address {self._text(unit[0])}"
                        f" to {self._text(unit[1])}"
                    )
        text = None
        if datatype in STRING_TYPES:
            data = self._file_bytes(address, length)
            # ponytail: Ghidra gives no text where memory has no bytes from the file.
            text = self._string(data, STRING_TYPES[datatype]) if len(data) == length else ""
            self.program.add_string(address, length, text, datatype)
        else:
            self.program.execute("INSERT INTO data VALUES (?, ?, ?)", (address, length, datatype))
        self.program.commit()
        return self._datum(address, last, datatype, text)

    def _length(self, address: int, datatype: str, length: int | None) -> int:
        """The bytes data of a type takes at `address`: for a string, the length it is given,
        or else through the zero character that ends it, looked for in the first
        `LONGEST_STRING` bytes from the file, as Ghidra measures it."""
        if datatype in TYPES:
            return TYPES[datatype]
        if length is not None:
            return length
        width = STRING_TYPES[datatype]
        data, zero = self._file_bytes(address, LONGEST_STRING), bytes(width)
        end = data.find(zero)
        while end != -1 and end % width:
            end = data.find(zero, end + 1)
        if end == -1:
            raise CodeUnitInsertionException(f"Failed to resolve data length for {datatype}")
        return end + width

    def _in_memory(self, first: int, last: int) -> bool:
        """Whether memory has every address from `first` through `last`."""
        while (block := self.program.segment_at(first)) is not None and block.stop <= last:
            first = block.stop
        return block is not None

    def _file_bytes(self, address: int, length: int) -> bytes:
        """Up to `length` bytes from `address` on, for as far as memory has bytes from the file,
        through blocks that follow one another."""
        data = b""
        while len(data) < length:
            at = address + len(data)
            block = self.program.segment_at(at)
            if block is None or at >= block.start + block.file_size:
                break
            data += self.program.read(
                at, min(length - len(data), block.start + block.file_size - at)
            )
        return data

    def _text(self, address: int) -> str:
        """An address as Ghidra writes it: in hexadecimal, with at least as many digits as an
        address of the program has, up to eight."""
        return f"{address:0{min(8, 2 * self.analysis.pointer_size)}x}"

    def _string(self, data: bytes, width: int) -> str:
        """The text of a string's bytes as Ghidra reads it: ASCII, or two-byte characters in the
        program's byte order unless a byte-order mark first says the other (the mark is not
        text), with the zero characters at its end left off."""
        marked = MARKS.get(data[:2]) if width == 2 else None
        codec = string_search.codec(width, marked or self._order())
        return data[2 if marked else 0 :].decode(codec, "replace").rstrip("\0")

    def _value(self, address: int, length: int, datatype: str) -> int | float | str | None:
        """The value of data that is not a string, read from memory as Ghidra reads it: a number
        unsigned, but signed for a byte nothing defines, and a character as a string of one;
        None where memory has no bytes from the file."""
        data = self._file_bytes(address, length)
        if len(data) < length:
            return None
        if datatype in ("float", "double"):
            order = "<" if self._order() == "little" else ">"
            return struct.unpack(order + ("f" if length == 4 else "d"), data)[0]
        if datatype == "char":
            return chr(data[0])
        return int.from_bytes(data, self._order(), signed=datatype == "undefined")

    def _datum(self, address: int, last: int, datatype: str, text: str | None) -> Data:
        length = last - address + 1
        if datatype in STRING_TYPES:
            return Data(address, length, text, datatype)
        return Data(address, length, self._value(address, length, datatype), datatype)

    def _undefined(self, address: int) -> Data:
        return Data(address, 1, self._value(address, 1, "undefined"), "undefined", False)

    def _nearest(
        self,
        tables: tuple[str, ...],
        condition: str,
        values: tuple[int, ...],
        descending: bool = False,
    ) -> tuple[int, int, str | None, str | None] | None:
        """The unit of the tables named that is first in address order (or in the reverse) of
        those that meet `condition`: its first and last address, its type (none for an
        instruction) and a string's text."""
        order = " DESC" if descending else ""
        rows = [
            row
            for table in tables
            if (
                row := self.program.execute(
                    f"SELECT address, address + length - 1, {COLUMNS[table]} FROM {table}"
                    f" WHERE {condition} ORDER BY address{order} LIMIT 1",
                    values,
                ).fetchone()
            )
            is not None
        ]
        return (max if descending else min)(rows, key=lambda row: row[0], default=None)

    def _data(self, condition: str, *values: int, descending: bool = False) -> Data | None:
        unit = self._nearest(DEFINED, condition, values, descending)
        if unit is None:
            return None
        address, last, datatype, text = unit
        # Data always has a type; only an instruction has none.
        return None if datatype is None else self._datum(address, last, datatype, text)

    def getDataAt(self, address: int) -> Data | None:
        return self._data("address = ?", address)

    def getDataContaining(self, address: int) -> Data | None:
        return self._data(
            "address <= ? AND address + length > ?", address, address, descending=True
        )

    def getDataAfter(self, place: Data | int) -> Data | None:
        """The first data that begins after an address, or after data's last byte."""
        after = place if isinstance(place, int) else place.address + place.length - 1
        return self._data("address > ?", after)

    def getDataBefore(self, place: Data | int) -> Data | None:
        before = place if isinstance(place, int) else place.address
        return self._data("address < ?", before, descending=True)

    def getFirstData(self) -> Data | None:
        """The first data in memory, defined or not: instructions are passed over."""
        blocks = self.program.segments()
        return self._walk(blocks[0].start, True, True) if blocks else None

    def getLastData(self) -> Data | None:
        """The last data in memory, defined or not: what covers the last address, unless it is
        an instruction."""
        blocks = self.program.segments()
        return self._walk(max(block.stop for block in blocks) - 1, False, True) if blocks else None

    def getUndefinedDataAt(self, address: int) -> Data | None:
        """The byte at `address` as data of no type, where memory has it and nothing covers it."""
        if self.program.segment_at(address) is None or self._around(address) is not None:
            return None
        return self._undefined(address)

    def getUndefinedDataAfter(self, address: int) -> Data | None:
        """The first byte after `address` that memory has and nothing covers."""
        return self._walk(address + 1, True, False)

    def getUndefinedDataBefore(self, address: int) -> Data | None:
        """The last byte before `address` that memory has and nothing covers."""
        return self._walk(address - 1, False, False)

    def _walk(self, start: int, forward: bool, data: bool) -> Data | None:
        """The first byte from `start` on, going up or down, that memory has and nothing covers;
        or, with `data`, data met before it, as Ghidra's listing walks its code units.

        ponytail: as in Ghidra, no two units overlap; where the analysis let two overlap, a walk
        down can stop inside the longer one.
        """
        at = self._to_memory(start, forward)
        if at is None:
            return None
        for first, last, datatype, text in self._units(at, forward):
            if first > at if forward else last < at:
                break
            if first <= at <= last:
                if data and datatype is not None:
                    return self._datum(first, last, datatype, text)
                at = self._to_memory(last + 1 if forward else first - 1, forward)
                if at is None:
                    return None
        return self._undefined(at)

    def _units(self, at: int, forward: bool) -> Iterator[tuple[int, int, str | None, str | None]]:
        """Instructions, data and strings in address order from those that may cover `at`, or
        in the reverse order from `at` down, each as `_nearest` gives it."""
        around = self._around(at) if forward else None
        at = at if around is None else around
        where, order = ("address >= ?", "") if forward else ("address <= ?", " DESC")
        return heapq.merge(
            *(
                self.program.execute(
                    f"SELECT address, address + length - 1, {COLUMNS[table]} FROM {table}"
                    f" WHERE {where} ORDER BY address{order}",
                    (at,),
                )
                for table in UNITS
            ),
            key=lambda unit: unit[0],
            reverse=not forward,
        )

    def _to_memory(self, at: int, forward: bool) -> int | None:
        """`at` where memory has it, or else the nearest address beyond it that memory has."""
        blocks = self.program.segments()
        if forward:
            return next((max(at, block.start) for block in blocks if at < block.stop), None)
        return next(
            (min(at, block.stop - 1) for block in reversed(blocks) if at >= block.start), None
        )

    def _around(self, address: int) -> int | None:
        """Where the instruction, data or string that covers `address` begins."""
        starts = [
            unit[0]
            for table in UNITS
            if (unit := self._nearest((table,), "address <= ?", (address,), True)) is not None
            and unit[1] >= address
        ]
        return min(starts, default=None)

    def clearListing(self, start: int | Where, end: int | None = None) -> None:
        """Take away the instructions, data and strings that begin from `start` through `end`,
        or at `start` alone, or in each range of a block or of a list of ranges (each from its
        start up to its stop), and the references from there, as Ghidra's `clearListing`
        does: from where what covers the first address begins. Comments, labels and functions
        stay."""
        if isinstance(start, int):
            ranges = [(start, start if end is None else end)]
        elif isinstance(start, Segment):
            ranges = [(start.start, start.stop - 1)]
        else:
            ranges = [(first, stop - 1) for first, stop in start or ()]
        for first, last in ranges:
            around = self._around(first)
            first = first if around is None else around
            shown = self.program.execute(
                "SELECT DISTINCT name FROM equate_references WHERE address BETWEEN ? AND ?",
                (first, last),
            )
            names = [name for (name,) in shown]
            tables = (("xrefs", "source"), ("equate_references", "address"))
            for table, column in (*tables, *((table, "address") for table in UNITS)):
                self.program.execute(
                    f"DELETE FROM {table} WHERE {column} BETWEEN ? AND ?", (first, last)
                )
            self._forget(names)
        self.program.commit()

    def removeData(self, data: Data) -> None:
        self.clearListing(data.address, data.address + data.length - 1)

    def removeDataAt(self, address: int) -> None:
        """Take away the data that covers `address`, if there is any."""
        held = self.getDataContaining(address)
        if held is not None:
            self.removeData(held)

    # Operands and equates

    def _operands(self, instruction: InstructionRow) -> list[list[Scalar | int | str]]:
        analysis = self.analysis
        address = instruction.address
        data = self.program.read(address, WINDOW)
        return operand_objects(
            decode(analysis.language, data, address, analysis.contexts.get(address))
        )

    def getNumOperands(self, instruction: InstructionRow) -> int:
        return len(self._operands(instruction))

    def getOpObjects(self, instruction: InstructionRow, index: int) -> list[Scalar | int | str]:
        """What operand `index` of `instruction` shows, as Ghidra's `Instruction.getOpObjects`
        gives it: registers by name, addresses as numbers, and numbers as `Scalar`s; nothing for
        an operand the instruction does not have."""
        operands = self._operands(instruction)
        return operands[index] if 0 <= index < len(operands) else []

    def _equate(self, name: str) -> Equate | None:
        row = self.program.execute("SELECT value FROM equates WHERE name = ?", (name,)).fetchone()
        if row is None:
            return None
        shown = self.program.execute(
            "SELECT address, operand FROM equate_references WHERE name = ? ORDER BY rowid",
            (name,),
        )
        return Equate(
            name, row[0] & MASK64, tuple((address, operand) for address, operand in shown)
        )

    def _shown(self, address: int, operand: int) -> list[str]:
        """The names of the equates at an operand, in the order they were put there."""
        rows = self.program.execute(
            "SELECT name FROM equate_references WHERE address = ? AND operand = ? ORDER BY rowid",
            (address, operand),
        )
        return [name for (name,) in rows]

    def createEquate(
        self, place: InstructionRow | Data, operand: int | str, name: str | None = None
    ) -> Equate:
        """Name the number that operand `operand` of an instruction shows, or, as
        `createEquate(data, name)`, the number data holds, as Ghidra's `createEquate` does: the
        number unsigned in the bits it is shown in, and the equate in place of any other at that
        operand, which keeps its name though it is then shown nowhere."""
        if isinstance(place, Data):
            name, operand = str(operand), 0
            if not isinstance(place.value, int):
                raise InvalidInputException(
                    f"Unable to create equate on non-scalar value at {self._text(place.address)}"
                )
            value = place.value & ((1 << (8 * place.length)) - 1)
        else:
            assert isinstance(operand, int) and name is not None
            scalars = (thing for thing in self.getOpObjects(place, operand))
            scalar = next((thing for thing in scalars if isinstance(thing, Scalar)), None)
            if scalar is None:
                raise InvalidInputException(
                    "Unable to create equate on non-scalar instruction operand at "
                    + self._text(place.address)
                )
            value = scalar.unsigned
        if self._equate(name) is not None:
            raise DuplicateNameException(f"{name} already exists for an equate.")
        if not name.strip(JAVA_BLANKS):
            raise InvalidInputException("Name is empty string.")
        execute = self.program.execute
        execute("INSERT INTO equates (name, value) VALUES (?, ?)", (name, _long(value)))
        at = (place.address, operand)
        execute("DELETE FROM equate_references WHERE address = ? AND operand = ?", at)
        execute(
            "INSERT INTO equate_references (address, operand, name) VALUES (?, ?, ?)", (*at, name)
        )
        self.program.commit()
        made = self._equate(name)
        assert made is not None
        return made

    def getEquate(
        self, place: InstructionRow | Data, operand: int = 0, value: int | None = None
    ) -> Equate | None:
        """The equate at operand `operand` of an instruction whose number is `value`, or, as
        `getEquate(data)`, the one at data whose number is the data's value as Ghidra reads it,
        which is signed for a byte nothing defines."""
        if isinstance(place, Data):
            if not isinstance(place.value, int):
                return None
            operand, value = 0, place.value
        assert value is not None
        for name in self._shown(place.address, operand):
            equate = self._equate(name)
            if equate is not None and equate.value == value & MASK64:
                return equate
        return None

    def getEquates(self, instruction: InstructionRow, operand: int) -> list[Equate]:
        found = (self._equate(name) for name in self._shown(instruction.address, operand))
        return [equate for equate in found if equate is not None]

    def removeEquate(
        self, place: InstructionRow | Data, operand: int = 0, value: int | None = None
    ) -> None:
        """Take the equate whose number is `value` off operand `operand` of an instruction, or,
        as `removeEquate(data)`, every equate off data. An equate then shown nowhere is removed.
        Where there is no such equate Ghidra fails, and this does nothing."""
        if isinstance(place, Data):
            self._unshow(self._shown(place.address, 0), place.address, 0)
            return
        equate = self.getEquate(place, operand, value)
        if equate is not None:
            self._unshow([equate.name], place.address, operand)

    def removeEquates(self, instruction: InstructionRow, operand: int) -> None:
        address = instruction.address
        self._unshow(self._shown(address, operand), address, operand)

    def _unshow(self, names: list[str], address: int, operand: int) -> None:
        execute = self.program.execute
        for name in names:
            execute(
                "DELETE FROM equate_references WHERE rowid = (SELECT min(rowid) FROM"
                " equate_references WHERE name = ? AND address = ? AND operand = ?)",
                (name, address, operand),
            )
        self._forget(names)
        self.program.commit()

    def _forget(self, names: list[str]) -> None:
        """Remove each of these equates that is shown nowhere now."""
        for name in names:
            self.program.execute(
                "DELETE FROM equates WHERE name = ? AND NOT EXISTS"
                " (SELECT 1 FROM equate_references WHERE name = ?)",
                (name, name),
            )


class FunctionManager:
    """Functions as Ghidra's `FunctionManager` hands them out."""

    def __init__(self, api: FlatProgramAPI) -> None:
        self.api = api

    def getFunctions(self, forward: bool = True) -> Iterator[Function]:
        program = self.api.program
        if forward:
            yield from program.functions()
            return
        for (entry,) in program.execute("SELECT entry FROM functions ORDER BY entry DESC"):
            found = program.function_at(entry)
            if found is not None:
                yield found

    def getFunctionAt(self, address: int) -> Function | None:
        return self.api.getFunctionAt(address)

    def getFunctionContaining(self, address: int) -> Function | None:
        return self.api.getFunctionContaining(address)

    def getFunctionCount(self) -> int:
        return self.api.program.execute("SELECT count(*) FROM functions").fetchone()[0]


class Listing:
    """Instructions and functions as Ghidra's `Listing` hands them out."""

    def __init__(self, api: FlatProgramAPI) -> None:
        self.api = api

    def getInstructions(self, forward: bool = True) -> Iterator[InstructionRow]:
        program = self.api.program
        if forward:
            yield from program.instructions()
            return
        for (address,) in program.execute("SELECT address FROM instructions ORDER BY address DESC"):
            found = program.instruction_at(address)
            if found is not None:
                yield found

    def getInstructionAt(self, address: int) -> InstructionRow | None:
        return self.api.getInstructionAt(address)

    def getInstructionContaining(self, address: int) -> InstructionRow | None:
        return self.api.getInstructionContaining(address)

    def getFunctions(self, forward: bool = True) -> Iterator[Function]:
        return FunctionManager(self.api).getFunctions(forward)


class EquateTable:
    """Equates as Ghidra's `EquateTable` hands them out, in the order they were made."""

    def __init__(self, api: FlatProgramAPI) -> None:
        self.api = api

    def getEquate(self, name: str) -> Equate | None:
        return self.api._equate(name)

    def getEquates(self) -> Iterator[Equate]:
        names = self.api.program.execute("SELECT name FROM equates ORDER BY rowid").fetchall()
        for (name,) in names:
            equate = self.api._equate(name)
            if equate is not None:
                yield equate


class Program:
    """The program a script works on, with the names of Ghidra's `Program` for what
    `ouro` keeps of it. `database` is the project file, for anything else."""

    def __init__(self, api: FlatProgramAPI) -> None:
        self.api = api
        self.database = api.program
        self.analysis = api.analysis
        self.temporary = False

    def getName(self) -> str:
        return self.database.path.with_suffix("").name

    def getExecutablePath(self) -> str:
        """Where the program was read from: the file it was imported from, if it was."""
        return str(self.database.meta("executable") or self.database.binary_path)

    def getExecutableFormat(self) -> str:
        return str(self.database.meta("format") or self.database.meta("loader"))

    def _digest(self, name: str) -> str:
        with self.database.binary_path.open("rb") as handle:
            return hashlib.file_digest(handle, name).hexdigest()

    def getExecutableSHA256(self) -> str:
        return self._digest("sha256")

    def getExecutableMD5(self) -> str:
        return self._digest("md5")

    def getLanguageID(self) -> str:
        return str(self.database.meta("language"))

    def getCompiler(self) -> str:
        return str(self.database.meta("compiler", "default"))

    def getImageBase(self) -> int:
        # Ghidra's loader of raw files leaves the image base at 0, wherever the file is put.
        if self.database.meta("format") == "raw":
            return 0
        base = self.database.meta("base")
        return int(base) if base is not None else self.getMinAddress()

    def getMinAddress(self) -> int:
        return min((block.start for block in self.database.segments()), default=0)

    def getMaxAddress(self) -> int:
        return max((block.stop - 1 for block in self.database.segments()), default=0)

    def setTemporary(self, temporary: bool) -> None:
        """Whether the changes made to the program are to be thrown away at the end,
        as `ouro headless` reads it."""
        self.temporary = temporary

    def isTemporary(self) -> bool:
        return self.temporary

    def getFunctionManager(self) -> FunctionManager:
        return FunctionManager(self.api)

    def getListing(self) -> Listing:
        return Listing(self.api)

    def getEquateTable(self) -> EquateTable:
        return EquateTable(self.api)
