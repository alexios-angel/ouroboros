"""Ghidra's functions, for scripts: `Function` and the manager a program answers for them with."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING, Any

from ouroboros.api import flat, symbol_table
from ouroboros.api.ghidra.addresses import Address, AddressSet
from ouroboros.api.ghidra.beans import JavaSet, Wrapper
from ouroboros.api.ghidra.errors import DuplicateNameException
from ouroboros.api.ghidra.symbols import SourceType, Symbol
from ouroboros.api.java_collections import JavaIterator
from ouroboros.db.program import Function as FunctionRecord

if TYPE_CHECKING:
    from ouroboros.api.ghidra.program import Program


class Function(
    Wrapper,
    java="ghidra.program.model.listing.Function",
    interface=True,
    impl="ghidra.program.database.function.FunctionDB",
):
    """A function as Ghidra's `Function` answers. What may change of it (its name, its
    comment) is read when it is asked for, so a function renamed after it was found says
    so, as in Ghidra."""

    _inner: FunctionRecord

    def __init__(self, function: FunctionRecord, program: Program) -> None:
        super().__init__(function)
        self._program = program

    def _now(self) -> FunctionRecord:
        found = self._program._inner.database.function_at(self._inner.entry)
        return self._inner if found is None else found

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Function)
            and other._program._inner.database is self._program._inner.database
            and other._inner.entry == self._inner.entry
        )

    def __hash__(self) -> int:
        return hash(self._inner.entry)

    def _thunked(self) -> Function | None:
        """The function this one passes control straight on to (`SymbolTable.thunked` of
        `api/symbol_table.py`)."""
        found = self._program._inner.api.symbols.thunked(self._inner.entry)
        return None if found is None else Function(found, self._program)

    def getName(self) -> str:
        """The function's name as Ghidra gives it (`SymbolTable.function_name` of
        `api/symbol_table.py`): a thunk with no name of its own goes by the name of the
        function at the end of its chain."""
        return self._program._inner.api.symbols.function_name(self._now())

    def toString(self) -> str:
        return self.getName()

    __str__ = toString

    def isGlobal(self) -> bool:
        """A function is a namespace in Ghidra, of its parameters, locals and labels, and is
        not the global one (`Namespace.isGlobal`: its ID is not 0)."""
        return False

    def setName(self, name: str | None, source: SourceType) -> None:
        """Gives the function `name` as Ghidra renames a function's symbol
        (`SymbolTable.settled` of `api/symbol_table.py`): no name, or the name Ghidra makes,
        is that name from `DEFAULT`, and `DEFAULT` gives any other name the analysis's; a name
        Ghidra refuses, or one a symbol there already has, is refused in its words."""
        table, entry = self._program._inner.api.symbols, self._inner.entry
        name, kept = table.settled(entry, name, source.name)
        if kept != "DEFAULT":
            symbol_table.validate_name(name)
            if name == self.getName():
                return
            if table.symbol(name, entry) is not None:
                raise DuplicateNameException(
                    f"A symbol named {name} already exists at this address!"
                )
        table.rename_function(entry, name, kept)
        self._program._inner.database.commit()

    def getSymbol(self) -> Symbol | None:
        """The function's own symbol."""
        found = self._program._inner.api.symbols.own(self._inner.entry)
        return None if found is None else Symbol(found, self._program)

    def getEntryPoint(self) -> Address:
        return Address(self._inner.entry, self._program._space)

    def getBody(self) -> AddressSet:
        """The addresses of the function's code: those of its blocks, or its entry alone
        where it has none, as in Ghidra."""
        entry = self._inner.entry
        rows = self._program._inner.database.spans(entry)
        space = self._program._space
        body = AddressSet()
        for start, stop in rows or [(entry, entry + 1)]:
            body.add(Address(start, space), Address(stop - 1, space))
        return body

    def getProgram(self) -> Program:
        return self._program

    def isThunk(self) -> bool:
        return self._now().thunk is not None or self._thunked() is not None

    def getThunkedFunction(self, recursive: bool) -> Function | None:
        """The function this one passes control straight on to, if it is a thunk; with
        `recursive`, the last of a chain of thunks."""
        found, seen = self._thunked(), {self._inner.entry}
        while recursive and found is not None:
            seen.add(found._inner.entry)
            after = found._thunked()
            if after is None or after._inner.entry in seen:
                break
            found = after
        return found

    def hasNoReturn(self) -> bool:
        return bool(self._now().noreturn)

    def getCallingConventionName(self) -> str:
        return self._now().convention or "unknown"

    def getComment(self) -> str | None:
        """The function's comment, which is the plate comment at its entry, as in Ghidra."""
        return self._program._inner.api.getPlateComment(self._inner.entry)

    def setComment(self, comment: str | None) -> None:
        self._program._inner.api.setPlateComment(self._inner.entry, comment)

    def getRepeatableComment(self) -> str | None:
        return self._program._inner.api.getRepeatableComment(self._inner.entry)

    def setRepeatableComment(self, comment: str | None) -> None:
        self._program._inner.api.setRepeatableComment(self._inner.entry, comment)

    def getCalledFunctions(self, monitor: object = None) -> JavaSet:
        """The functions a call in this one's body goes to."""
        database = self._program._inner.database
        body = self.getBody()
        spans = zip(body._lows, body._highs, strict=True)
        found = (database.xrefs_within(low, high + 1) for low, high in spans)
        called = JavaSet()
        for xref in itertools.chain.from_iterable(found):
            callee = database.function_at(xref.target)
            if xref.kind == "call" and callee is not None:
                called.add(Function(callee, self._program))
        return called

    def getCallingFunctions(self, monitor: object = None) -> JavaSet:
        """The functions whose bodies hold a call of this one."""
        api = self._program._inner.api
        calling = JavaSet()
        for xref in api.program.xrefs_to(self._inner.entry):
            caller = api.getFunctionContaining(xref.source)
            if xref.kind == "call" and caller is not None:
                calling.add(Function(caller, self._program))
        return calling


class FunctionManager(
    Wrapper,
    java="ghidra.program.model.listing.FunctionManager",
    interface=True,
    impl="ghidra.program.database.function.FunctionManagerDB",
):
    """The program's functions, as Ghidra's `FunctionManager` hands them out."""

    _inner: flat.FunctionManager

    def __init__(self, program: Program) -> None:
        super().__init__(flat.FunctionManager(program._inner.api))
        self._program = program

    def _function(self, found: FunctionRecord | None) -> Function | None:
        return None if found is None else Function(found, self._program)

    def getProgram(self) -> Program:
        return self._program

    def getFunctions(self, *where: Any) -> JavaIterator:
        """The functions in order of their entries, forward or back: all of them, those from
        an address on (back to it, going back), or those whose entries are in a set."""
        *place, forward = where
        found = self._inner.getFunctions(forward)
        if place and isinstance(place[0], AddressSet):
            found = (one for one in found if place[0].contains(self._entry(one)))
        elif place:
            start = place[0]
            found = (one for one in found if (one.entry >= start) == forward or one.entry == start)
        return JavaIterator(map(self._function, found))

    def _entry(self, function: FunctionRecord) -> Address:
        return Address(function.entry, self._program._space)

    def getFunctionsNoStubs(self, *where: Any) -> JavaIterator:
        """The functions `getFunctions` gives whose entries hold an instruction."""
        database = self._program._inner.database
        found = self.getFunctions(*where)
        return JavaIterator(one for one in found if database.instruction_at(one._inner.entry))

    def getExternalFunctions(self) -> JavaIterator:
        """None: `ouro` keeps what a program imports as imports, not as functions."""
        return JavaIterator(())

    def getFunctionAt(self, address: int) -> Function | None:
        return self._function(self._inner.getFunctionAt(address))

    def getFunctionContaining(self, address: int) -> Function | None:
        return self._function(self._inner.getFunctionContaining(address))

    def isInFunction(self, address: int) -> bool:
        return self.getFunctionContaining(address) is not None

    def removeFunction(self, address: int) -> bool:
        done = self._program._inner.api._remove_function(address)
        self._program._inner.database.commit()
        return done
