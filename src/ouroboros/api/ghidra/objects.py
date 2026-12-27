"""Ghidra's objects, made of `ouro`'s model, for scripts.

Ghidra's flat interface hands a script Java objects, and the script asks them for what
they hold: `getFunctionAt(address).getEntryPoint().getOffset()`, or, with the beans of
PyGhidra, `function.entryPoint.offset`. `api/flat.py` keeps `ouro`'s model in records and
plain numbers; the modules beside this one give a script those as Ghidra's objects:

- an address is a number (`addresses.py`: a subclass of `int`) that also answers as
  Ghidra's `Address` does, in the program's address space;
- `program.py` has the program, and `memory.py`, `functions.py`, `symbols.py`,
  `listing.py`, `instructions.py` and `data.py` what it holds, over `api/flat.py`'s
  `Program` and the records it gives;
- each object answers `x.foo` with `x.getFoo()` or `x.isFoo()`, as PyGhidra's beans do
  (`beans.py`), and an iterator answers `hasNext` and `next` as well as Python's `for`.

Here, `Objects` gives a script the flat interface's methods with these in and out, and
numbers read from memory signed, as Java reads them; `importable` lets the script import the
classes from Ghidra's packages.

What Ghidra's objects do that `ouro`'s model has nothing for is not here: a script that
asks for it gets an `AttributeError` or an `ImportError` that names it.
"""

from __future__ import annotations

import functools
import itertools
import sys
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from types import ModuleType
from typing import Any, ClassVar

from ouroboros.api import flat, flat_data, flat_equates, java, jpype, symbol_table
from ouroboros.api.ghidra.addresses import (
    Address,
    AddressFactory,
    AddressRange,
    AddressSet,
    AddressSpace,
)
from ouroboros.api.ghidra.beans import Bean
from ouroboros.api.ghidra.data import BigFloat, Data, DataType
from ouroboros.api.ghidra.errors import (
    AddressFormatException,
    AddressOutOfBoundsException,
    AddressOverflowException,
    DuplicateNameException,
    InvalidInputException,
    MemoryAccessException,
    MemoryConflictException,
)
from ouroboros.api.ghidra.evaluator import evaluate
from ouroboros.api.ghidra.functions import Function, FunctionManager
from ouroboros.api.ghidra.instructions import (
    Instruction,
    Language,
    PcodeOp,
    Register,
    Scalar,
    SequenceNumber,
    Varnode,
)
from ouroboros.api.ghidra.listing import Bookmark, Equate, EquateReference, Listing, unwrapped
from ouroboros.api.ghidra.memory import Memory, MemoryBlock
from ouroboros.api.ghidra.program import Program
from ouroboros.api.ghidra.symbols import (
    Reference,
    ReferenceManager,
    SourceType,
    Symbol,
    SymbolTable,
    SymbolType,
)
from ouroboros.api.java import (
    ArithmeticException,
    ByteArray,
    ConcurrentModificationException,
    IllegalArgumentException,
    IllegalStateException,
    IndexOutOfBoundsException,
    JInt,
    UnsupportedOperationException,
)
from ouroboros.api.java_collections import (
    ArrayList,
    Arrays,
    HashMap,
    HashSet,
    JavaIterator,
    LinkedHashMap,
    LinkedHashSet,
    LinkedList,
    TreeMap,
    TreeSet,
)
from ouroboros.api.references import OperandType, RefType
from ouroboros.core.bits import as_signed
from ouroboros.db.program import Bookmark as BookmarkRecord
from ouroboros.db.program import Function as FunctionRecord
from ouroboros.db.program import InstructionRow, Segment

# The methods whose numbers are addresses, and those whose numbers are read from memory,
# with the bits each reads, which Java reads signed.
ADDRESSES = frozenset({"find", "findBytes"})
# The methods of Ghidra's flat interface that `Objects` has itself, for references.
REFERENCE_METHODS = (
    "createMemoryReference",
    "getReference",
    "getReferencesFrom",
    "getReferencesTo",
    "removeReference",
    "setReferencePrimary",
)
SIGNED = {"getByte": 8, "getShort": 16, "getInt": 32, "getLong": 64}


class Objects:
    """The methods a script calls by name, as Ghidra's flat interface has them: they take
    and give Ghidra's objects where `api/flat.py`'s take and give records and numbers."""

    def __init__(self, program: flat.Program | Program | None) -> None:
        if isinstance(program, flat.Program):
            program = Program(program)
        self.program = program

    def wrap(self, value: Any) -> Any:
        """A record or object of `ouro`'s as Ghidra's object; anything else as it is."""
        if isinstance(value, list):
            return [self.wrap(one) for one in value]
        if isinstance(value, flat.Program):
            if self.program is not None and value is self.program._inner:
                return self.program
            return Program(value)
        if isinstance(value, FunctionRecord) and self.program is not None:
            return Function(value, self.program)
        if isinstance(value, symbol_table.Symbol) and self.program is not None:
            return Symbol(value, self.program)
        if isinstance(value, Segment) and self.program is not None:
            return MemoryBlock(value, self.program._space, self.program._inner.api)
        if isinstance(value, InstructionRow) and self.program is not None:
            return Instruction(value, self.program)
        if isinstance(value, flat_data.Data) and self.program is not None:
            return Data(value, self.program)
        if isinstance(value, flat_equates.Equate) and self.program is not None:
            return Equate(value, self.program)
        if isinstance(value, BookmarkRecord) and self.program is not None:
            return Bookmark(value, self.program)
        if isinstance(value, bytes):
            return ByteArray(value)
        return value

    def _address(self, value: Any) -> Any:
        if isinstance(value, list):
            return [self._address(one) for one in value]
        if isinstance(value, int) and self.program is not None:
            return Address(value, self.program._space)
        return value

    def method(
        self, name: str, method: Callable[..., Any], unwrap: bool = True
    ) -> Callable[..., Any]:
        """`method` as a script calls it: what it gives as Ghidra's objects, and what it is
        given as `ouro`'s records, unless `unwrap` is false (`println` prints what it is
        given)."""
        bits = SIGNED.get(name)

        @functools.wraps(method)
        def call(*args: Any, **kwargs: Any) -> Any:
            if unwrap:
                args = tuple(map(unwrapped, args))
                kwargs = {key: unwrapped(one) for key, one in kwargs.items()}
            value = method(*args, **kwargs)
            if bits is not None:
                return as_signed(value, bits)
            if name in ADDRESSES:
                return self._address(value)
            return self.wrap(value)

        return call

    def toAddr(self, value: int | str) -> Address | None:
        """An address from a number, or from text as Ghidra's `AddressEvaluator` reads it
        (`evaluate`): None for text that is no address. PyGhidra gives every number to
        `toAddr(int)`, which reads it unsigned, and refuses one wider than an `int`;
        `ouro` reads that as `toAddr(long)` does."""
        # A script is given `toAddr` only with a program.
        assert self.program is not None
        space = self.program._space
        if isinstance(value, str):
            return evaluate(self.program, value)
        if -(1 << 31) <= value < 0:
            value += 1 << 32
        return space.getAddress(value)

    def _references(self) -> ReferenceManager:
        # A script is given these only with a program.
        assert self.program is not None
        return self.program.getReferenceManager()

    def getReferencesFrom(self, address: int) -> list[Reference]:
        return self._references().getReferencesFrom(address)

    def getReferencesTo(self, address: int) -> list[Reference]:
        """The references to `address`, at most as many as Ghidra's flat interface gives."""
        found = self._references().getReferencesTo(address)
        return list(itertools.islice(found, FlatProgramAPI.MAX_REFERENCES_TO))

    def getReference(self, unit: Any, target: int) -> Reference | None:
        """The first reference from an instruction or data to `target`."""
        found = self.getReferencesFrom(unit.address)
        return next((ref for ref in found if ref._inner.target == target), None)

    def createMemoryReference(self, unit: Any, *rest: Any) -> Reference:
        """A reference made by the user from an instruction's operand
        (`instruction, operand, to, type`) or from data (`data, to, type`, on its operand
        0), as Ghidra's flat interface makes one."""
        operand, target, kind = rest if len(rest) == 3 else (0, *rest)
        manager = self._references()
        return manager.addMemoryReference(
            unit.address, target, kind, SourceType.USER_DEFINED, operand
        )

    def removeReference(self, reference: Reference) -> None:
        self._references().delete(reference)

    def setReferencePrimary(self, reference: Reference, primary: bool = True) -> None:
        self._references().setPrimary(reference, primary)


class FlatProgramAPI(Bean, java="ghidra.program.flatapi.FlatProgramAPI"):
    """Ghidra's flat interface, as a script makes one for a program
    (`FlatProgramAPI(currentProgram)`): `api/flat.py`'s for that program, taking and giving
    Ghidra's objects as the script's own names do."""

    __slots__ = ("_made",)
    MAX_REFERENCES_TO: ClassVar[JInt] = JInt(0x1000)

    def __init__(self, program: Program, monitor: object = None) -> None:
        self._made = Objects(program)

    def getCurrentProgram(self) -> Program:
        assert self._made.program is not None
        return self._made.program

    def toAddr(self, value: int | str) -> Address | None:
        return self._made.toAddr(value)

    def __getattr__(self, name: str) -> Any:
        if name in REFERENCE_METHODS:
            return getattr(self._made, name)
        api = self.getCurrentProgram()._inner.api
        method = getattr(api, name, None) if name[:1].islower() and name != "close" else None
        if callable(method):
            return self._made.method(name, method)
        return super().__getattr__(name)


class ProgramLocation(Bean, java="ghidra.program.util.ProgramLocation"):
    """A place in a program, as Ghidra's `ProgramLocation` gives a script's
    `currentLocation`: an address, at the first row and column of what is shown there."""

    __slots__ = ("_address", "_program")

    def __init__(self, program: Program, address: Address) -> None:
        self._program, self._address = program, address

    def getProgram(self) -> Program:
        return self._program

    def getAddress(self) -> Address:
        return self._address

    getByteAddress = getAddress

    def toString(self) -> str:
        return f"ProgramLocation@{self._address}, row=0, col=0, charOffset=0"

    __str__ = toString


class GhidraState(Bean, java="ghidra.app.script.GhidraState"):
    """What a script runs on, as Ghidra's `GhidraState` gives it (`getState()`): the project
    and the program, and the place in the program, its first address. A headless run selects
    and highlights nothing."""

    __slots__ = ("_program", "_project")

    def __init__(self, program: Program | None, project: object = None) -> None:
        self._program = program
        self._project = project

    def getProject(self) -> object:
        return self._project

    def getCurrentProgram(self) -> Program | None:
        return self._program

    def getCurrentAddress(self) -> Address | None:
        return None if self._program is None else self._program.getMinAddress()

    def getCurrentLocation(self) -> ProgramLocation | None:
        address = self.getCurrentAddress()
        if self._program is None or address is None:
            return None
        return ProgramLocation(self._program, address)

    def getCurrentSelection(self) -> None:
        return None

    def getCurrentHighlight(self) -> None:
        return None


# The classes a script imports from Ghidra's packages and Java's, by package and name.
PACKAGES: dict[str, dict[str, type]] = {
    "ghidra.program.flatapi": {"FlatProgramAPI": FlatProgramAPI},
    "ghidra.program.model.address": {
        "Address": Address,
        "AddressFactory": AddressFactory,
        "AddressFormatException": AddressFormatException,
        "AddressOutOfBoundsException": AddressOutOfBoundsException,
        "AddressOverflowException": AddressOverflowException,
        "AddressRange": AddressRange,
        # The class Ghidra makes a range of; `AddressRange` is its interface.
        "AddressRangeImpl": AddressRange,
        "AddressSet": AddressSet,
        "AddressSpace": AddressSpace,
    },
    "ghidra.program.model.mem": {
        "Memory": Memory,
        "MemoryAccessException": MemoryAccessException,
        "MemoryBlock": MemoryBlock,
        "MemoryConflictException": MemoryConflictException,
    },
    "ghidra.program.model.lang": {
        "Language": Language,
        "OperandType": OperandType,
        "Register": Register,
    },
    "ghidra.program.model.pcode": {
        "PcodeOp": PcodeOp,
        "SequenceNumber": SequenceNumber,
        "Varnode": Varnode,
    },
    "ghidra.pcode.floatformat": {"BigFloat": BigFloat},
    "ghidra.program.model.data": {"DataType": DataType},
    "ghidra.program.model.listing": {
        "Bookmark": Bookmark,
        "Data": Data,
        "Function": Function,
        "FunctionManager": FunctionManager,
        "Instruction": Instruction,
        "Listing": Listing,
        "Program": Program,
    },
    "ghidra.program.model.scalar": {"Scalar": Scalar},
    "ghidra.program.model.symbol": {
        "Equate": Equate,
        "EquateReference": EquateReference,
        "RefType": RefType,
        "Reference": Reference,
        "ReferenceManager": ReferenceManager,
        "SourceType": SourceType,
        "Symbol": Symbol,
        "SymbolTable": SymbolTable,
        "SymbolType": SymbolType,
    },
    "ghidra.program.util": {"ProgramLocation": ProgramLocation},
    "ghidra.util.exception": {
        "DuplicateNameException": DuplicateNameException,
        "InvalidInputException": InvalidInputException,
    },
    "java.lang": {
        "ArithmeticException": ArithmeticException,
        "Boolean": java.Boolean,
        "Class": java.Class,
        "ClassNotFoundException": java.ClassNotFoundException,
        "Exception": java.JavaException,
        "IllegalArgumentException": IllegalArgumentException,
        "IllegalStateException": IllegalStateException,
        "IndexOutOfBoundsException": IndexOutOfBoundsException,
        "Integer": java.Integer,
        "Long": java.Long,
        "NumberFormatException": java.NumberFormatException,
        "Object": java.Object,
        "RuntimeException": java.RuntimeException,
        "String": java.String,
        "Throwable": java.Throwable,
        "UnsupportedOperationException": UnsupportedOperationException,
    },
    "java.util": {
        "ArrayList": ArrayList,
        "Arrays": Arrays,
        "ConcurrentModificationException": ConcurrentModificationException,
        "HashMap": HashMap,
        "HashSet": HashSet,
        "Iterator": JavaIterator,
        "LinkedHashMap": LinkedHashMap,
        "LinkedHashSet": LinkedHashSet,
        "LinkedList": LinkedList,
        "NoSuchElementException": java.NoSuchElementException,
        "TreeMap": TreeMap,
        "TreeSet": TreeSet,
    },
}


@contextmanager
def importable(more: Mapping[str, ModuleType] | None = None) -> Generator[None]:
    """Ghidra's packages, as `PACKAGES` has them, JPype's `jpype` (`api/jpype.py`) and the
    modules `more` names (PyGhidra's `pyghidra`, which is above this module), importable
    while this lasts. A package or class that is not there is not found, by its name."""
    made: dict[str, ModuleType] = {}
    for package, classes in PACKAGES.items():
        name = ""
        for part in package.split("."):
            parent, name = made.get(name), f"{name}.{part}" if name else part
            if name not in made:
                made[name] = ModuleType(name)
                made[name].__dict__["__path__"] = []
                if parent is not None:
                    setattr(parent, part, made[name])
        for named, one in classes.items():
            setattr(made[package], named, one)
    made.update({"jpype": jpype, "jpype.imports": jpype.imports, "jpype.types": jpype.types})
    made.update(more or {})
    kept = {name: sys.modules.get(name) for name in made}
    sys.modules.update(made)
    try:
        yield
    finally:
        for name, module in kept.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
