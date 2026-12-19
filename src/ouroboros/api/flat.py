"""A flat scripting interface over a project, with the names Ghidra scripts use.

A script written against these helpers keeps working when the tables or the
passes behind them change. Every call is a query on the project file, and every
change is committed as it is made; nothing is held in memory between calls.

Addresses are numbers. What a call gives back is `ouro`'s own record, read by
its fields (`Function`, `Symbol`, `Xref`, `InstructionRow`, `Segment`,
`Bookmark`, `FoundString`, `Data`), and a number read from memory is unsigned,
as Python reads bytes. What `ouro`'s model does not hold (data of other types
than strings, equates, namespaces, fragments) has no method here.

    with FlatProgramAPI("program.ouro") as api:
        main = api.getFunction("main")
        print(api.decompileFunction(main))
"""

from __future__ import annotations

import hashlib
import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Literal, Self

from ouroboros.analysis import string_search
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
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
from ouroboros.symbolic.call import call

# How much memory a search reads at a time, and how far each piece reaches into the
# next so that a match across the seam is found.
SEARCH_PIECE = 1 << 20
SEARCH_REACH = 4096


class MemoryAccessException(Exception):
    """No memory holds what was asked for, as Ghidra says it."""


class CodeUnitInsertionException(Exception):
    """What was to be defined would overlap what is defined already, as Ghidra says it."""


@dataclass(slots=True, frozen=True)
class Data:
    """A string the project holds, which is the one kind of data `ouro` defines: where it
    starts, the bytes it takes, and its text."""

    address: int
    length: int
    value: str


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
        return self.program.read(address, length)

    def _exactly(self, address: int, length: int) -> bytes:
        data = self.program.read(address, length)
        if len(data) < length:
            raise MemoryAccessException(f"no memory holds {length} bytes at {address:#x}")
        return data

    def _order(self) -> Literal["little", "big"]:
        return "big" if self.analysis.language.bigendian else "little"

    def _number(self, address: int, length: int) -> int:
        return int.from_bytes(self._exactly(address, length), self._order())

    def getByte(self, address: int) -> int:
        return self._exactly(address, 1)[0]

    def getShort(self, address: int) -> int:
        return self._number(address, 2)

    def getInt(self, address: int) -> int:
        return self._number(address, 4)

    def getLong(self, address: int) -> int:
        return self._number(address, 8)

    def _real(self, address: int, letter: str, length: int) -> float:
        order = ">" if self._order() == "big" else "<"
        return struct.unpack(f"{order}{letter}", self._exactly(address, length))[0]

    def getFloat(self, address: int) -> float:
        return self._real(address, "f", 4)

    def getDouble(self, address: int) -> float:
        return self._real(address, "d", 8)

    def setBytes(self, address: int, data: bytes) -> None:
        """Change memory as the program's model sees it. The file is never changed."""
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
        """Decode the code from `address` on, and whatever that leads the analysis to.
        True when an instruction is there afterwards."""
        self.analysis.schedule("disassemble", address)
        self.analyzeChanges()
        return self.program.instruction_at(address) is not None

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
        """A function at `address`, with its code found by the analysis."""
        self.program.add_function(address, name)
        self.analysis.schedule("disassemble", address)
        self.analysis.schedule("function", address)
        self.analyzeChanges()
        return self.program.function_at(address)

    def removeFunction(self, function: Function) -> bool:
        return self.removeFunctionAt(function.entry)

    def removeFunctionAt(self, address: int) -> bool:
        removed = self.program.remove_function(address)
        self.program.commit()
        return removed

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
        """Name an address. A function there takes the name too."""
        self.program.add_symbol(address, name, "label", source="user")
        if self.program.function_at(address) is not None:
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

    def _set_comment(self, address: int, text: str, kind: str) -> bool:
        self.program.set_comment(address, text, kind)
        self.program.commit()
        return True

    def setEOLComment(self, address: int, text: str) -> bool:
        return self._set_comment(address, text, "eol")

    def getEOLComment(self, address: int) -> str | None:
        return self.program.comment_at(address)

    def setPreComment(self, address: int, text: str) -> bool:
        return self._set_comment(address, text, "pre")

    def getPreComment(self, address: int) -> str | None:
        return self.program.comment_at(address, "pre")

    def setPostComment(self, address: int, text: str) -> bool:
        return self._set_comment(address, text, "post")

    def getPostComment(self, address: int) -> str | None:
        return self.program.comment_at(address, "post")

    def setPlateComment(self, address: int, text: str) -> bool:
        return self._set_comment(address, text, "plate")

    def getPlateComment(self, address: int) -> str | None:
        return self.program.comment_at(address, "plate")

    def setRepeatableComment(self, address: int, text: str) -> bool:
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

    # Strings: found in memory, and held by the project, where they are its only data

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

    def createAsciiString(self, address: int, length: int | None = None) -> Data:
        """Hold the string at `address`: of `length` bytes, or, with none (or 0 or less),
        up to and with the zero that ends it. A byte that is not ASCII is read as U+FFFD,
        as Ghidra reads it."""
        if length is None or length <= 0:
            length = self._terminated(address, 1)
        return self._hold(address, length, "ascii")

    def createUnicodeString(self, address: int) -> Data:
        """Hold the string of two-byte characters at `address`, up to and with the zero
        character that ends it."""
        return self._hold(
            address, self._terminated(address, 2), string_search.codec(2, self._order())
        )

    def _terminated(self, address: int, width: int) -> int:
        """The bytes from `address` through the zero character that ends the string there,
        or to the end of the bytes its block has from the file."""
        block = self.program.segment_at(address)
        if block is None or address >= block.start + block.file_size:
            raise MemoryAccessException(f"no memory holds {address:#x}")
        stop = block.start + min(block.file_size, block.size)
        zero, at = bytes(width), address
        while at < stop:
            data = self.program.read(at, min(SEARCH_PIECE, stop - at))
            found = data.find(zero)
            while found != -1 and found % width:
                found = data.find(zero, found + 1)
            if found != -1:
                return at + found + width - address
            at += len(data)
        return stop - address

    def _hold(self, address: int, length: int, codec: str) -> Data:
        """The string of `length` bytes at `address`, which the project then holds: given
        back if it holds it already, refused where it would overlap other data or code."""
        held = self.getDataAt(address)
        if held is not None and held.length == length:
            return held
        overlaps = self.program.execute(
            "SELECT 1 FROM strings WHERE address < ? AND address + length > ?"
            " UNION ALL SELECT 1 FROM instructions WHERE address < ? AND address + length > ?",
            (address + length, address) * 2,
        ).fetchone()
        if overlaps:
            raise CodeUnitInsertionException(f"Data conflict at address {address:x}")
        value = self._exactly(address, length).decode(codec, "replace").split("\0", 1)[0]
        self.program.add_string(address, length, value)
        self.program.commit()
        return Data(address, length, value)

    def _data(self, condition: str, *values: int) -> Data | None:
        row = self.program.execute(
            f"SELECT address, length, value FROM strings WHERE {condition} LIMIT 1", values
        ).fetchone()
        return None if row is None else Data(*row)

    def getDataAt(self, address: int) -> Data | None:
        return self._data("address = ?", address)

    def getDataContaining(self, address: int) -> Data | None:
        return self._data(
            "address <= ? AND address + length > ? ORDER BY address DESC", address, address
        )

    def getDataAfter(self, place: Data | int) -> Data | None:
        """The first string that begins after an address, or after a string's last byte."""
        after = place if isinstance(place, int) else place.address + place.length - 1
        return self._data("address > ? ORDER BY address", after)

    def getDataBefore(self, place: Data | int) -> Data | None:
        before = place if isinstance(place, int) else place.address
        return self._data("address < ? ORDER BY address DESC", before)

    def removeData(self, data: Data) -> None:
        self.removeDataAt(data.address)

    def removeDataAt(self, address: int) -> None:
        """Let go of the string that holds `address`, if there is one."""
        held = self.getDataContaining(address)
        if held is not None:
            self.program.execute("DELETE FROM strings WHERE address = ?", (held.address,))
            self.program.commit()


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
