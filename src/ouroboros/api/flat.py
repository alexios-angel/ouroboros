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
import itertools
from collections.abc import Iterator
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Self

from ouroboros.abi.profiles import compiler_id
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.analysis.string_search import Where
from ouroboros.api.flat_data import UNITS, Data, FlatData
from ouroboros.api.flat_equates import EquateTable, FlatEquates
from ouroboros.api.ghidra.errors import (
    InvalidInputException,
)
from ouroboros.api.java import (
    IllegalStateException,
)
from ouroboros.api.symbol_table import (
    HIGHEST,
    KEPT_AS,
    Symbol,
    SymbolTable,
    ghidras,
    in_global,
    java_blank,
    reserved,
    validate_name,
)
from ouroboros.db.program import (
    Bookmark,
    Function,
    InstructionRow,
    ProgramDB,
    Segment,
    Xref,
)
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.symbolic.call import call

if TYPE_CHECKING:
    from ouroboros.api.project import Opened


# The references along which control passes on from an instruction. A tail call is a jump
# too, and the analysis notes one from the start of a chain of trampolines to its end.
PASSING = frozenset({"jump", "call"})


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

    def cancel(self) -> None:
        """Nothing, as for Ghidra's monitor that cannot be cancelled."""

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


class FlatProgramAPI(FlatData, FlatEquates):
    """Ghidra's flat interface over one project. `FlatMemory` reads and writes its memory,
    `FlatData` has its data and strings, `FlatEquates` its operands and equates, and this
    the rest: code, functions, symbols, references, comments and bookmarks."""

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
        self.symbols = SymbolTable(self)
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
        """A function at `address`, as Ghidra's `CreateFunctionCmd` makes one: its body the
        code already decoded from there, or only its entry where there is none; nothing is
        decoded, and nothing else is analysed until `analyzeChanges`. Where its code passes
        straight on to an instruction no function holds, a function is made there too, and
        so on along the chain, as Ghidra makes the function a thunk goes to.

        A function already there is the answer, whatever the name, where it holds more than
        its entry, or comes to now; else there is none. A thunk takes no name it is given, and
        a blank name, or one of the form Ghidra makes for a place (`reserved`), is no name;
        how a function is named is said by `_make_function`. A name Ghidra refuses makes
        none."""
        if self.program.function_at(address) is not None:
            if self._body_size(address) == 1:
                self.analysis.schedule("function", address)
                Scheduler(self.analysis).run(only="function")
            return self.program.function_at(address) if self._body_size(address) > 1 else None
        space = self.analysis.language.default_space
        thunk = self.passes_to(address) not in (None, address)
        if name is not None and (thunk or java_blank(name) or reserved(name, space)):
            name = None
        if name is not None:
            try:
                validate_name(name)
            except InvalidInputException:
                return None
        self._make_function(address, name)
        self.analysis.schedule("function", address)
        target = self.passes_to(address)
        while (
            target is not None
            and self.getFunctionContaining(target) is None
            and self.program.instruction_at(target) is not None
        ):
            self._make_function(target, None)
            self.analysis.schedule("function", target)
            target = self.passes_to(target)
        Scheduler(self.analysis).run(only="function")
        return self.program.function_at(address)

    def _make_function(self, address: int, name: str | None) -> None:
        """Record a function at `address`, named as Ghidra names one a script makes
        (`SymbolManager.createMemoryFunctionSymbol`): with a name, from where a label of that
        name there came, or else from the script; with none, as the primary label there and
        from where that came (any label, one whose name starts with `$` too), or else by the
        name Ghidra makes. The label it is named as is its symbol now, and is no label."""
        if name is not None:
            found = self.symbols.symbol(name, address)
            label = found if found is not None and found.row is not None else None
            source = "USER_DEFINED" if label is None else label.source
        else:
            primary = self.symbols.primary(address)
            label = primary if primary is not None and primary.row is not None else None
            name, source = (None, "DEFAULT") if label is None else (label.name, label.source)
        if label is not None:
            self.symbols.drop(label)
        self.symbols.unmake(address)
        self.program.add_function(address, name, KEPT_AS.get(source, source))

    def _body_size(self, entry: int) -> int:
        """How many addresses the function at `entry` holds: those of its blocks, or its entry
        alone where it has none."""
        (size,) = self.program.execute(
            "SELECT sum(stop - start) FROM blocks WHERE function = ?", (entry,)
        ).fetchone()
        return size or 1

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

    def removeFunction(self, function: Function) -> None:
        self.removeFunctionAt(function.entry)

    def removeFunctionAt(self, address: int) -> None:
        """Forget the function at `address` (`_remove_function`); Ghidra's gives nothing
        back."""
        self._remove_function(address)
        self.program.commit()

    def _remove_function(self, entry: int) -> bool:
        """Forget a function, and each function that passes control straight on to one that
        goes, as Ghidra forgets a function's thunks with it. As in Ghidra, a name a function
        was given stays, as the primary label of its place; where it had the name Ghidra
        makes, the last label made there is the primary one. False where there was none."""
        if self.program.function_at(entry) is None:
            return False
        work = [entry]
        while work:
            gone = work.pop()
            function = self.program.function_at(gone)
            if function is None:
                continue
            source = self.symbols.function_source(function)
            # The function's own symbol goes with it, the label the analysis made it from
            # too, and a name it was given comes back as a label made now, as Ghidra makes one.
            self.symbols.forget(gone)
            if source != "DEFAULT":
                self.program.execute(
                    "DELETE FROM symbols WHERE address = ? AND name = ?", (gone, function.name)
                )
            self.program.remove_function(gone)
            left = self.symbols.kept(gone)
            if source != "DEFAULT":
                self.symbols.mark(gone, self.symbols.add(gone, function.name, source))
            elif left:
                self.symbols.mark(gone, left[-1].row)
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

    # Symbols, as Ghidra's symbol table holds them (`SymbolTable`), entry points and
    # references

    def getSymbolAt(self, address: int, name: str | None = None) -> Symbol | None:
        """The primary symbol at `address`, or the one made for it; with `name`, the symbol of
        that name kept there."""
        if name is None:
            return self.symbols.primary(address)
        return next((one for one in self.symbols.kept(address) if one.name == name), None)

    def getSymbols(self, name: str, namespace: object = None) -> list[Symbol]:
        """The symbols with `name`, in the order of their places."""
        in_global(namespace)
        return self.symbols.named_in(name)

    def getSymbol(self, name: str, namespace: object = None) -> Symbol | None:
        """The one symbol with `name`; more than one is refused, in Ghidra's words."""
        in_global(namespace)
        found = self.symbols.named_in(name)
        if len(found) > 1:
            place = "null" if namespace is None else namespace
            raise IllegalStateException(
                f"There are multiple symbols named {name} in namespace {place}"
            )
        return next(iter(found), None)

    def getSymbolAfter(self, place: int | Symbol) -> Symbol | None:
        """The first primary symbol kept after a place, up to the program's last address, as
        Ghidra's walk of the primary symbols goes."""
        address = place if isinstance(place, int) else place.address
        high = self.currentProgram.getMaxAddress()
        walk = itertools.takewhile(lambda one: one.address <= high, self.symbols.walk(address + 1))
        return next((one for one in walk if one.primary), None)

    def getSymbolBefore(self, place: int | Symbol) -> Symbol | None:
        """The last symbol kept before a place."""
        address = place if isinstance(place, int) else place.address
        return next(self.symbols.walk(address - 1, forward=False), None)

    def createLabel(self, address: int, name: str, *rest: object) -> Symbol:
        """Name an address, as Ghidra's `createLabel` does (`SymbolTable.create_label`), given
        `(makePrimary)`, `(makePrimary, source)` or `(namespace, makePrimary, source)`, a
        source by Ghidra's name for it. Where a function's symbol is the primary one, a name
        made primary is the function's, which keeps its old one as a label. A name Ghidra
        refuses is refused, in its words."""
        match rest:
            case ():
                namespace, primary, source = None, True, "USER_DEFINED"
            case (bool() as primary,):
                namespace, source = None, "USER_DEFINED"
            case (bool() as primary, str() as source):
                namespace = None
            case (namespace, bool() as primary, str() as source):
                pass
            case _:
                raise TypeError(f"no createLabel is given {rest!r}")
        in_global(namespace)
        symbol = self.symbols.create_label(address, name, source)
        if primary and not symbol.primary:
            symbol = self.symbols.make_primary(address, name) or symbol
        self.program.commit()
        return symbol

    def removeSymbol(self, address: int, name: str) -> bool:
        """Take the symbol named `name` away from `address`, as Ghidra's `DeleteLabelCmd` does:
        not one made for a place; a function's takes another name (`SymbolTable.remove`);
        and an entry point whose only symbol goes is an entry point no more."""
        symbol = self.symbols.symbol(name, address)
        if symbol is None or symbol.dynamic:
            return False
        if symbol.primary and len(self.symbols.kept(address)) == 1:
            self.program.execute("DELETE FROM entries WHERE address = ?", (address,))
        removed = self.symbols.remove(symbol)
        self.program.commit()
        return removed

    def addEntryPoint(self, address: int) -> None:
        self.program.add_entry(address, self.program.name_at(address) or f"entry_{address:x}")
        self.program.commit()

    def removeEntryPoint(self, address: int) -> None:
        self.program.execute("DELETE FROM entries WHERE address = ?", (address,))
        self.program.commit()

    def getReferencesTo(self, address: int) -> list[Xref]:
        return ghidras(self.program, self.program.xrefs_to(address))

    def getReferencesFrom(self, address: int) -> list[Xref]:
        return ghidras(self.program, self.program.xrefs_from(address))

    def getReference(self, source: int, target: int) -> Xref | None:
        return next(
            (xref for xref in self.getReferencesFrom(source) if xref.target == target), None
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

    # Taking away what is defined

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
            # Nothing is kept past the last address SQLite holds.
            if first > HIGHEST:
                continue
            last = min(last, HIGHEST)
            around = self._around(first)
            first = first if around is None else around
            shown = self.program.execute(
                "SELECT DISTINCT name FROM equate_references WHERE address BETWEEN ? AND ?",
                (first, last),
            )
            names = [name for (name,) in shown]
            tables = (
                ("xrefs", "source"),
                ("refs", "source"),
                ("reference_sources", "source"),
                ("equate_references", "address"),
            )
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


class Program:
    """The program a script works on, with the names of Ghidra's `Program` for what
    `ouro` keeps of it. `database` is the project file, for anything else."""

    def __init__(self, api: FlatProgramAPI) -> None:
        self.api = api
        self.database = api.program
        self.analysis = api.analysis
        self.temporary = False
        # How PyGhidra's functions for projects opened it (`api/project.py`), if they did.
        self.opened: Opened | None = None
        # The file of its project Ghidra would give it, as what opened it says: the program
        # of the project it was opened from, or the file of one not saved yet.
        self.file: object = None
        # The transactions of Ghidra's open on it, by number; how many were begun; whether
        # one of those open was ended without being kept; and how many rows were written
        # when the first of them began.
        self.transactions: list[int] = []
        self.begun = 0
        self.aborted = False
        self.before = 0
        # Whether it was changed since it was last saved, as Ghidra's `isChanged` says.
        self.changed = False

    def getName(self) -> str:
        """The name the program was loaded under, which it keeps whatever its file is
        named; else its file's."""
        return str(self.database.meta("name") or self.database.path.with_suffix("").name)

    def isChanged(self) -> bool:
        return self.changed and not self.temporary

    def startTransaction(self, description: str) -> int:
        """Begin a transaction, within those open; its number. What is written until the
        last of them ends is kept or taken back as one (`endTransaction`)."""
        if not self.transactions:
            self.database.hold()
            self.aborted = False
            self.before = self.database.changes()
        self.begun += 1
        self.transactions.append(self.begun)
        return self.begun

    def endTransaction(self, transaction_id: int, commit: bool) -> bool:
        """End a transaction. When it is the last one open, what was written in them is kept,
        unless one was ended without `commit`; whether this kept it."""
        if transaction_id not in self.transactions:
            raise IllegalStateException("Transaction not found")
        self.transactions.remove(transaction_id)
        self.aborted |= not commit
        if self.transactions:
            return False
        kept = not self.aborted
        self.database.let_go(kept)
        self.changed |= kept and self.database.changes() > self.before
        return kept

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
        """The compiler the program is read as: the one it was loaded with, or, when its
        language has none of that name, the language's own (`compiler_id`)."""
        compiler = str(self.database.meta("compiler", "default"))
        if self.analysis.frontend != "machine":
            return compiler
        return compiler_id(self.analysis.language, compiler)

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

    def getEquateTable(self) -> EquateTable:
        return EquateTable(self.api)

    def getSymbolTable(self) -> SymbolTable:
        return self.api.symbols
