"""A flat scripting interface over a project, with the names Ghidra scripts use.

A script written against these helpers keeps working when the tables or the
passes behind them change. Every call is a query on the project file; nothing
is held in memory between calls.

    with FlatProgramAPI("program.ouro") as api:
        main = api.getFunction("main")
        print(api.decompileFunction(main))
"""

from __future__ import annotations

from pathlib import Path
from types import TracebackType
from typing import Literal, Self

from ouroboros.analysis.session import Analysis
from ouroboros.db.program import Function, ProgramDB, Symbol, Xref
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.symbolic.call import call


class FlatProgramAPI:
    def __init__(self, project: Path | str, pipeline: PassPipeline | None = None) -> None:
        self.program = ProgramDB(project)
        self.analysis = Analysis(self.program)
        self.pipeline = pipeline or PassPipeline()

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
        self.analysis.close()
        self.program.close()

    # Memory

    def getBytes(self, address: int, length: int) -> bytes:
        return self.program.read(address, length)

    def getByte(self, address: int) -> int:
        return self.getBytes(address, 1)[0]

    def getInt(self, address: int) -> int:
        return int.from_bytes(self.getBytes(address, 4), self._order())

    def getLong(self, address: int) -> int:
        return int.from_bytes(self.getBytes(address, 8), self._order())

    def _order(self) -> Literal["little", "big"]:
        return "big" if self.analysis.language.bigendian else "little"

    # Functions

    def getFunctionAt(self, address: int) -> Function | None:
        return self.program.function_at(address)

    def getFunction(self, name: str) -> Function | None:
        return self.program.function_named(name)

    def getFunctionContaining(self, address: int) -> Function | None:
        row = self.program.execute(
            "SELECT function FROM blocks WHERE start <= ? AND stop > ?", (address, address)
        ).fetchone()
        return None if row is None else self.program.function_at(row[0])

    def getFirstFunction(self) -> Function | None:
        return next(iter(self.program.functions()), None)

    def getFunctionAfter(self, function: Function) -> Function | None:
        row = self.program.execute(
            "SELECT entry FROM functions WHERE entry > ? ORDER BY entry LIMIT 1", (function.entry,)
        ).fetchone()
        return None if row is None else self.program.function_at(row[0])

    def createFunction(self, address: int, name: str | None = None) -> Function | None:
        self.program.add_function(address, name)
        self.program.commit()
        return self.program.function_at(address)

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

    def callFunction(self, function: Function | int, *arguments: int) -> int | None:
        """What a function gives back for these arguments, worked out without running it.

        None when the answer hangs on something unknown or on which path is taken.
        """
        entry = function if isinstance(function, int) else function.entry
        results = call(self.analysis, entry, arguments)
        if len(results) != 1 or not results[0][1].is_const:
            return None
        return results[0][1].const

    # Symbols and references

    def getSymbolAt(self, address: int) -> Symbol | None:
        return next(iter(self.program.symbols_at(address)), None)

    def getSymbols(self, name: str) -> list[Symbol]:
        found = self.program.symbol_named(name)
        return [] if found is None else [found]

    def createLabel(self, address: int, name: str) -> Symbol | None:
        """Name an address. A function there takes the name too."""
        self.program.add_symbol(address, name, "label", source="user")
        if self.program.function_at(address) is not None:
            self.program.rename_function(address, name)
        self.program.commit()
        return self.getSymbolAt(address)

    def getReferencesTo(self, address: int) -> list[Xref]:
        return list(self.program.xrefs_to(address))

    def getReferencesFrom(self, address: int) -> list[Xref]:
        return list(self.program.xrefs_from(address))

    # Comments

    def setEOLComment(self, address: int, text: str) -> None:
        self.program.set_comment(address, text)
        self.program.commit()

    def getEOLComment(self, address: int) -> str | None:
        return self.program.comment_at(address)
