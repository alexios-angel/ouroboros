"""Ghidra's symbols and references, for scripts, over `SymbolTable` and `References` of
`api/symbol_table.py` and `api/references.py`.
"""

from __future__ import annotations

import enum
import itertools
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Any

from ouroboros.api import java, references, symbol_table
from ouroboros.api.ghidra.addresses import Address, AddressSet
from ouroboros.api.ghidra.beans import Bean, Wrapper
from ouroboros.api.ghidra.memory import Memory
from ouroboros.api.java import ConcurrentModificationException
from ouroboros.api.java_collections import JavaIterator
from ouroboros.api.references import RefType

if TYPE_CHECKING:
    from ouroboros.api.ghidra.program import Program


class SourceType(enum.Enum):
    """Where a name came from, as Ghidra's `SourceType` has it: its words, how much it
    counts for against another, and the number Ghidra stores it as."""

    DEFAULT = ("Default", 1, 2)
    ANALYSIS = ("Analysis", 2, 0)
    AI = ("AI", 2, 4)
    IMPORTED = ("Imported", 3, 3)
    USER_DEFINED = ("User Defined", 4, 1)

    def __str__(self) -> str:
        return self.name

    __repr__ = __str__

    def getDisplayString(self) -> str:
        return self.value[0]


class SymbolType(enum.Enum):
    """What a symbol is, as Ghidra's `SymbolType` has it, in its words. `ouro` keeps
    labels and functions; the others are there to be compared with."""

    LABEL = "Label"
    LIBRARY = "Library"
    NAMESPACE = "Namespace"
    CLASS = "Class"
    FUNCTION = "Function"
    PARAMETER = "Parameter"
    LOCAL_VAR = "Local Var"
    GLOBAL_VAR = "Global Register Var"
    GLOBAL = "Global"

    def __str__(self) -> str:
        return self.value

    __repr__ = __str__


class Namespace(
    Bean,
    java="ghidra.program.model.symbol.Namespace",
    interface=True,
    impl="ghidra.program.model.address.GlobalNamespace",
):
    """Ghidra's global namespace, the one namespace `ouro` has."""

    __slots__ = ()

    def getName(self, qualified: bool = False) -> str:
        return "Global"

    def getID(self) -> int:
        return 0

    def isGlobal(self) -> bool:
        return True

    def getParentNamespace(self) -> None:
        return None

    def toString(self) -> str:
        return "Global"

    __str__ = toString


GLOBAL = Namespace()


class Symbol(Wrapper, java="ghidra.program.model.symbol.Symbol", interface=True):
    """A label or a function's symbol as Ghidra's `Symbol` answers, or the symbol made for
    a place that keeps none (`isDynamic`). Every object of one symbol shares one cell
    (`symbol_table.Held`), as each holder of Ghidra's has the one object its cache gives: what may
    change of it is read when it is asked for, and one that is deleted answers as it last
    stood. How symbols are kept is said by `api/symbol_table.py`'s `SymbolTable`."""

    _inner: symbol_table.Symbol

    def __init__(self, symbol: symbol_table.Symbol, program: Program) -> None:
        super().__init__(symbol)
        self._program = program
        self._cell = self._table().hold(symbol)

    def _table(self) -> symbol_table.SymbolTable:
        return self._program._inner.api.symbols

    def _made(self) -> symbol_table.Held | None:
        """The cell of a made symbol that is not yet named."""
        return self._cell if self._cell.key is None else None

    def _now(self) -> symbol_table.Symbol | None:
        """The symbol as it is now, or None once it is deleted."""
        return self._table().look(self._cell)

    def _current(self) -> symbol_table.Symbol:
        """The symbol as it is now, or as it last stood where it is deleted. A made one is
        named as its place is now, deleted or not, as Ghidra names one."""
        if self._made() is not None:
            made = self._table().made(self._cell.address, held=True)
            assert made is not None
            return made
        return self._now() or self._cell.last or self._inner

    def _alive(self) -> symbol_table.Symbol:
        """The symbol as it is now; one that is gone is refused, as Ghidra's `checkDeleted`
        refuses it, before anything changes."""
        now = self._now()
        if now is None:
            raise ConcurrentModificationException("Object has been deleted.")
        return now

    def _key(self) -> tuple[object, int]:
        """What makes the symbol one in its program, as Ghidra's ID does: a made one's is its
        place's."""
        return self._cell.key or ("made", self._cell.address)

    def __eq__(self, other: object) -> bool:
        """As Ghidra's `SymbolDB.equals`: one symbol of one program; else, of any programs, of
        one name, address and type, and both made or both kept, as their parent symbols are
        both none or both the global namespace's."""
        if not isinstance(other, Symbol):
            return False
        if (
            other._program._inner.database is self._program._inner.database
            and other._key() == self._key()
        ):
            return True
        mine, theirs = self.getAddress(), other.getAddress()
        return (
            self.getName() == other.getName()
            and (mine.getAddressSpace(), int(mine)) == (theirs.getAddressSpace(), int(theirs))
            and self.getSymbolType() == other.getSymbolType()
            and self.isDynamic() == other.isDynamic()
        )

    def __hash__(self) -> int:
        return hash(self._inner.address)

    def getName(self, qualified: bool = False) -> str:
        """The symbol's name; a function's symbol has the function's, as Ghidra names it
        (`SymbolTable.function_name`). Every symbol is in the global namespace, so its full
        name is its name."""
        return self._current().name

    def toString(self) -> str:
        return self.getName()

    __str__ = toString

    def getAddress(self) -> Address:
        return Address(self._inner.address, self._program._space)

    def getSymbolType(self) -> SymbolType:
        return SymbolType.FUNCTION if self._inner.function else SymbolType.LABEL

    def getClass(self) -> java.Class:
        kind = "FunctionSymbol" if self._inner.function else "CodeSymbol"
        return java.Class(f"ghidra.program.database.symbol.{kind}")

    def getSource(self) -> SourceType:
        return SourceType[self._current().source]

    def getPath(self) -> list[str]:
        return [self.getName()]

    def getParentNamespace(self) -> Namespace:
        return GLOBAL

    def getProgram(self) -> Program:
        return self._program

    def isPrimary(self) -> bool:
        return self._current().primary

    def isDynamic(self) -> bool:
        return self._made() is not None

    def isDeleted(self) -> bool:
        return self._now() is None

    def isGlobal(self) -> bool:
        return True

    def isExternal(self) -> bool:
        return False

    def isExternalEntryPoint(self) -> bool:
        return self._table().is_entry(self._inner.address)

    def setPrimary(self) -> bool:
        """Make a label its place's primary symbol (`SymbolTable.set_primary`); a function's
        is not made so, as Ghidra's `SymbolDB.setPrimary` makes none."""
        if self._inner.function:
            return False
        done = self._table().set_primary(self._alive())
        self._program._inner.database.commit()
        return done

    def setName(self, name: str | None, source: SourceType) -> None:
        """Rename the symbol: a function's as the function is renamed (`Function.setName`),
        a label as Ghidra renames one (`SymbolTable.rename_label`), and one made for a place
        becomes a label kept there, for each object of it."""
        now = self._alive()
        if now.function:
            function = self._program.getFunctionManager().getFunctionAt(now.address)
            assert function is not None
            function.setName(name, source)
            return
        self._table().keep(self._cell, self._table().rename_label(now, name, source.name))
        self._program._inner.database.commit()

    def delete(self) -> bool:
        """Delete the symbol: a function's takes the function with it; one made for a place
        is not deleted, and nothing is asked of the program, as it has no record."""
        if self._made() is not None:
            return False
        now = self._now()
        if now is None:
            return False
        if now.function:
            done = self._program._inner.api._remove_function(now.address)
        else:
            done = self._table().delete(now)
        self._program._inner.database.commit()
        return done


class SymbolTable(
    Wrapper,
    java="ghidra.program.model.symbol.SymbolTable",
    interface=True,
    impl="ghidra.program.database.symbol.SymbolManager",
):
    """The program's symbols, as Ghidra's `SymbolTable` hands them out; how they are kept
    is said by `api/symbol_table.py`'s `SymbolTable`, which this wraps."""

    _inner: symbol_table.SymbolTable

    def __init__(self, program: Program) -> None:
        super().__init__(program._inner.api.symbols)
        self._program = program

    def _symbol(self, found: symbol_table.Symbol | None) -> Symbol | None:
        return None if found is None else Symbol(found, self._program)

    def _symbols(self, found: Iterable[symbol_table.Symbol]) -> list[Symbol]:
        return [Symbol(one, self._program) for one in found]

    def _walk(self, where: tuple[Any, ...]) -> Iterator[symbol_table.Symbol]:
        """The symbols from where a walk is asked to begin: `()`, `(forward)` or
        `(start, forward)`."""
        match where:
            case ():
                return self._inner.walk()
            case (bool() as forward,):
                return self._inner.walk(None, forward)
            case (int() as start, bool() as forward):
                return self._inner.walk(start, forward)
        raise TypeError(f"no walk of the symbol table begins at {where!r}")

    def getProgram(self) -> Program:
        return self._program

    def getSymbols(self, *where: Any) -> list[Symbol] | JavaIterator:
        """The symbols at an address, as a list; those with a name, as an iterator; those
        with a name in a namespace, as a list; or those of a namespace, or of the namespace
        with an ID, as an iterator. A number is an ID, as PyGhidra passes it to Java; only
        an `Address` is an address."""
        match where:
            case (Address() as address,):
                return self._symbols(self._inner.at(address))
            case (str() as name,):
                return JavaIterator(self._symbols(self._inner.named(name)))
            case (str() as name, namespace):
                symbol_table.in_global(namespace)
                return self._symbols(self._inner.named_in(name))
            case (int() as ident,):
                return JavaIterator(self._symbols(self._inner.in_namespace(ident)))
            case (namespace,) if namespace is not None:
                symbol_table.in_global(namespace)
                return JavaIterator(self._symbols(self._inner.in_namespace(0)))
        raise TypeError(f"no symbols are found by {where!r}")

    def getSymbolsAsIterator(self, address: int) -> JavaIterator:
        return JavaIterator(self._symbols(self._inner.at(address)))

    def getUserSymbols(self, address: int) -> list[Symbol]:
        """The symbols kept at `address`, of any source, in the order they were made; not the
        one made for a place, as Ghidra's `getUserSymbols` gives them."""
        return self._symbols(self._inner.kept(address))

    def getSymbol(self, name: str, address: int, namespace: object = None) -> Symbol | None:
        symbol_table.in_global(namespace)
        return self._symbol(self._inner.symbol(name, address))

    def getGlobalSymbol(self, name: str, address: int) -> Symbol | None:
        return self._symbol(self._inner.symbol(name, address))

    def getGlobalSymbols(self, name: str) -> list[Symbol]:
        return self._symbols(self._inner.named_in(name))

    def getLabelOrFunctionSymbols(self, name: str, namespace: object = None) -> list[Symbol]:
        symbol_table.in_global(namespace)
        return self._symbols(self._inner.named_in(name))

    def getPrimarySymbol(self, address: int) -> Symbol | None:
        return self._symbol(self._inner.primary(address))

    def getNumSymbols(self) -> int:
        return self._inner.count()

    def hasSymbol(self, address: int) -> bool:
        return self._inner.has(address)

    def getSymbolIterator(self, *where: Any) -> JavaIterator:
        return JavaIterator(map(self._symbol, self._walk(where)))

    def getPrimarySymbolIterator(self, *where: Any) -> JavaIterator:
        """The primary symbols kept, as Ghidra walks its index of them: `(forward)` over the
        memory, `(start, forward)` over the addresses from `start` to the program's last, so
        that going back begins at that last address, as in Ghidra, and `(set, forward)` over
        a set of addresses."""
        match where:
            case (bool() as forward,):
                within: AddressSet | Memory | None = self._program.getMemory()
                low, high = within.getMinAddress(), within.getMaxAddress()
            case (int() as low, bool() as forward):
                within, high = None, self._program.getMaxAddress()
            case (AddressSet() as within, bool() as forward):
                low, high = within.getMinAddress(), within.getMaxAddress()
            case _:
                raise TypeError(f"no walk of the primary symbols begins at {where!r}")
        if low is None or high is None:
            return JavaIterator([])
        walk = self._inner.walk(int(low) if forward else int(high), forward)
        inside = itertools.takewhile(
            lambda one: (one.address <= high) if forward else (one.address >= low), walk
        )
        return JavaIterator(
            self._symbol(one)
            for one in inside
            if one.primary and (within is None or within.contains(one.address))
        )

    def getAllSymbols(self, includeDynamic: bool) -> JavaIterator:
        walk = self._inner.walk_all() if includeDynamic else self._inner.walk()
        return JavaIterator(map(self._symbol, walk))

    def createLabel(self, address: int, name: str, *rest: Any) -> Symbol:
        """A label made as Ghidra's `createLabel` makes one (`SymbolTable.create_label`),
        from `(source)` or `(namespace, source)`."""
        match rest:
            case (SourceType() as source,):
                pass
            case (namespace, SourceType() as source):
                symbol_table.in_global(namespace)
            case _:
                raise TypeError(f"no label is made from {rest!r}")
        made = self._inner.create_label(address, name, source.name)
        self._program._inner.database.commit()
        return Symbol(made, self._program)

    def removeSymbolSpecial(self, symbol: Symbol) -> bool:
        now = symbol._now()
        done = now is not None and self._inner.remove(now)
        self._program._inner.database.commit()
        return done

    def isExternalEntryPoint(self, address: int) -> bool:
        return self._inner.is_entry(address)

    def addExternalEntryPoint(self, address: int) -> None:
        self._program._inner.api.addEntryPoint(address)

    def removeExternalEntryPoint(self, address: int) -> None:
        self._program._inner.api.removeEntryPoint(address)

    def getExternalEntryPointIterator(self) -> JavaIterator:
        found = self._program._inner.database.entries()
        return JavaIterator(Address(address, self._program._space) for address, _ in found)


class Reference(
    Wrapper,
    java="ghidra.program.model.symbol.Reference",
    interface=True,
    impl="ghidra.program.database.references.MemReferenceDB",
):
    """A reference from one place of a program to another in its memory, as Ghidra's
    `Reference` answers."""

    _inner: references.Ref

    def __init__(self, ref: references.Ref, program: Program) -> None:
        super().__init__(ref)
        self._program = program

    def getFromAddress(self) -> Address:
        return Address(self._inner.source, self._program._space)

    def getToAddress(self) -> Address:
        return Address(self._inner.target, self._program._space)

    def getReferenceType(self) -> RefType:
        return self._inner.type

    def getOperandIndex(self) -> int:
        return self._inner.operand

    def isPrimary(self) -> bool:
        return self._inner.primary

    def getSource(self) -> SourceType:
        return SourceType[self._inner.origin]

    def getSymbolID(self) -> int:
        # No symbol is tied to a reference into memory.
        return -1

    def isMemoryReference(self) -> bool:
        return True

    def isOperandReference(self) -> bool:
        return self._inner.operand >= 0

    def isMnemonicReference(self) -> bool:
        return self._inner.operand < 0

    def isStackReference(self) -> bool:
        return False

    def isRegisterReference(self) -> bool:
        return False

    def isExternalReference(self) -> bool:
        return False

    def isEntryPointReference(self) -> bool:
        return False

    def isOffsetReference(self) -> bool:
        return False

    def isShiftedReference(self) -> bool:
        return False

    def toString(self) -> str:
        ref = self._inner
        return (
            f"From: {self.getFromAddress()} To: {self.getToAddress()} Type: {ref.type}"
            f" Op: {ref.operand} {ref.origin}"
        )

    __str__ = toString

    def _key(self) -> tuple[object, ...]:
        ref = self._inner
        return (ref.source, ref.target, ref.operand, ref.type, ref.primary, ref.origin)

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Reference)
            and other._program._inner.database is self._program._inner.database
            and other._key() == self._key()
        )

    def hashCode(self) -> int:
        # Ghidra's is the hash of where the reference comes from.
        return self.getFromAddress().hashCode()

    __hash__ = hashCode

    def compareTo(self, other: Reference) -> int:
        """Ghidra's order: by where from, then the operand, then where to; for two operands
        it gives how far apart they are, as Ghidra's does."""
        return (
            self.getFromAddress().compareTo(other.getFromAddress())
            or self._inner.operand - other._inner.operand
            or self.getToAddress().compareTo(other.getToAddress())
        )


class ReferenceManager(
    Wrapper,
    java="ghidra.program.model.symbol.ReferenceManager",
    interface=True,
    impl="ghidra.program.database.references.ReferenceDBManager",
):
    """The program's references, as Ghidra's `ReferenceManager` hands them out; how they are
    kept is said by `api/references.py`'s `References`, which this wraps."""

    _inner: references.References

    def __init__(self, program: Program) -> None:
        super().__init__(references.References(program._inner.api))
        self._program = program

    def _wrapped(self, found: Iterable[references.Ref]) -> list[Reference]:
        return [Reference(ref, self._program) for ref in found]

    def _walk(self, found: list[int], start: Any, forward: bool) -> JavaIterator:
        """The addresses of `found` from `start` on, or in the set of addresses `start`, up
        or down."""
        space = self._program._space
        if isinstance(start, int):
            kept = [one for one in found if (one >= start if forward else one <= start)]
        elif forward:
            kept = [one for one in found if start.contains(Address(one, space))]
        else:
            # Ghidra begins the walk of a set at its lowest address in either direction, so a
            # walk down finds that address and nothing below it.
            kept = [one for one in found if one == start.getMinAddress()]
        return JavaIterator(Address(one, space) for one in (kept if forward else kept[::-1]))

    def getReferencesFrom(self, address: int, operand: int | None = None) -> list[Reference]:
        """The references from `address`, or from one of its operands, -1 for its mnemonic."""
        found = self._inner.from_(address)
        return self._wrapped(ref for ref in found if operand in (None, ref.operand))

    def getReferencesTo(self, address: int) -> JavaIterator:
        return JavaIterator(self._wrapped(self._inner.to(address)))

    def getReferenceCountFrom(self, address: int) -> int:
        return len(self._inner.from_(address))

    def getReferenceCountTo(self, address: int) -> int:
        return len(self._inner.to(address))

    def getReferenceSourceCount(self) -> int:
        return len(self._inner.sources())

    def getReferenceDestinationCount(self) -> int:
        return len(self._inner.destinations())

    def getReferenceIterator(self, start: int) -> JavaIterator:
        """Every reference from `start` on, by where it is from."""
        sources = (source for source in self._inner.sources() if source >= start)
        found = (ref for source in sources for ref in self._inner.from_(source))
        return JavaIterator(self._wrapped(found))

    def hasReferencesFrom(self, address: int, operand: int | None = None) -> bool:
        return bool(self.getReferencesFrom(address, operand))

    def hasReferencesTo(self, address: int) -> bool:
        return bool(self._inner.to(address))

    def getPrimaryReferenceFrom(self, address: int, operand: int) -> Reference | None:
        found = self.getReferencesFrom(address, operand)
        return next((ref for ref in found if ref.isPrimary()), None)

    def getReference(self, source: int, target: int, operand: int) -> Reference | None:
        found = self.getReferencesFrom(source, operand)
        return next((ref for ref in found if ref._inner.target == target), None)

    def getFlowReferencesFrom(self, address: int) -> list[Reference]:
        found = self.getReferencesFrom(address)
        return [ref for ref in found if ref.getReferenceType().isFlow()]

    def hasFlowReferencesFrom(self, address: int) -> bool:
        return bool(self.getFlowReferencesFrom(address))

    def getReferenceSourceIterator(self, start: Any, forward: bool) -> JavaIterator:
        return self._walk(self._inner.sources(), start, forward)

    def getReferenceDestinationIterator(self, start: Any, forward: bool) -> JavaIterator:
        return self._walk(self._inner.destinations(), start, forward)

    def addMemoryReference(
        self, source: int, target: int, kind: RefType, origin: SourceType, operand: int
    ) -> Reference:
        made = self._inner.add(source, target, kind, origin.name, operand)
        return Reference(made, self._program)

    def delete(self, reference: Reference) -> None:
        self._inner.remove(reference._inner)

    def setPrimary(self, reference: Reference, primary: bool) -> None:
        self._inner.set_primary(reference._inner, primary)

    def updateRefType(self, reference: Reference, kind: RefType) -> Reference | None:
        updated = self._inner.update_type(reference._inner, kind)
        return None if updated is None else Reference(updated, self._program)

    def removeAllReferencesFrom(self, address: int, end: int | None = None) -> None:
        """Take away the references from `address`, or from each address from it to `end`."""
        if end is None:
            self._inner.remove_all_from(address)
            return
        for source in self._inner.sources():
            if address <= source <= end:
                self._inner.remove_all_from(source)

    def removeAllReferencesTo(self, address: int) -> None:
        for ref in self._inner.to(address):
            self._inner.remove(ref)
