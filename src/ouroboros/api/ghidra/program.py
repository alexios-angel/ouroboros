"""Ghidra's program, for scripts: what it is made for, its options, and the managers of all it
holds.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, ClassVar

from ouroboros.api import flat
from ouroboros.api.ghidra.addresses import Address, AddressFactory, AddressSpace
from ouroboros.api.ghidra.beans import Bean, Wrapper
from ouroboros.api.ghidra.functions import FunctionManager
from ouroboros.api.ghidra.instructions import Language, Register
from ouroboros.api.ghidra.listing import Listing
from ouroboros.api.ghidra.memory import Memory
from ouroboros.api.ghidra.symbols import GLOBAL, Namespace, ReferenceManager, SymbolTable
from ouroboros.api.java import IllegalArgumentException, IOException, UnsupportedOperationException


class CompilerSpec(
    Bean,
    java="ghidra.program.model.lang.CompilerSpec",
    interface=True,
    impl="ghidra.program.database.ProgramCompilerSpec",
):
    """The convention a program was compiled with, as Ghidra's `CompilerSpec` names it."""

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name

    def getCompilerSpecID(self) -> str:
        return self.name


# The names Ghidra's loaders give the formats they read, by `ouro`'s names for them.
FORMATS = {
    "raw": "Raw Binary",
    "elf": "Executable and Linking Format (ELF)",
    "pe": "Portable Executable (PE)",
    "macho": "Mac OS X Mach-O",
    "ihex": "Intel Hex",
    "srec": "Motorola Hex",
    "class": "Java Class File",
}


class Program(
    Wrapper,
    java="ghidra.program.model.listing.Program",
    interface=True,
    impl="ghidra.program.database.ProgramDB",
):
    """The program a script works on, as Ghidra's `Program` answers. Everything else is
    read through to `api/flat.py`'s `Program` (`getName`, `analysis`)."""

    _inner: flat.Program
    # The names of two of its lists of options.
    PROGRAM_INFO: ClassVar[str] = "Program Information"
    ANALYSIS_PROPERTIES: ClassVar[str] = "Analyzers"

    def __init__(self, program: flat.Program) -> None:
        super().__init__(program)
        language = program.api.analysis.language
        self._spaces = [AddressSpace(space) for space in language.spaces]
        self._space = self._spaces[language.default_space.index]

    def getLanguage(self) -> Language:
        return Language(self)

    def _register(self, name: str) -> Register | None:
        found = self._inner.api.analysis.language.register_named(name)
        if found is None:
            return None
        named, space, offset, size = found
        return Register(named, Address(offset, self._spaces[space]), size)

    def _register_at(self, space: int, offset: int, size: int) -> Register | None:
        """The register Ghidra's language gives for `size` bytes at `offset` of a space."""
        found = self._inner.api.analysis.language.register_holding(space, offset, size)
        if found is None:
            return None
        return Register(found[0], Address(found[1], self._spaces[space]), found[2])

    def getExecutableFormat(self) -> str:
        made = self._inner.getExecutableFormat()
        return FORMATS.get(made, made)

    def getCompilerSpec(self) -> CompilerSpec:
        return CompilerSpec(self._inner.getCompiler())

    def isClosed(self) -> bool:
        return self._inner.api.program.closed

    def getImageBase(self) -> Address:
        return Address(self._inner.getImageBase(), self._space)

    def getMinAddress(self) -> Address:
        return Address(self._inner.getMinAddress(), self._space)

    def getMaxAddress(self) -> Address:
        return Address(self._inner.getMaxAddress(), self._space)

    def getAddressFactory(self) -> AddressFactory:
        return AddressFactory(self._space)

    def getMemory(self) -> Memory:
        return Memory(self._inner.api, self._space)

    def getFunctionManager(self) -> FunctionManager:
        return FunctionManager(self)

    def getSymbolTable(self) -> SymbolTable:
        return SymbolTable(self)

    def getReferenceManager(self) -> ReferenceManager:
        return ReferenceManager(self)

    def getListing(self) -> Listing:
        return Listing(self)

    def getGlobalNamespace(self) -> Namespace:
        return GLOBAL

    def toString(self) -> str:
        return f"{self._inner.getName()} - .ProgramDB"

    __str__ = toString

    # What PyGhidra's functions for projects opened it with (`api/project.py`)

    def getDomainFile(self) -> Any:
        """The program of the project it is saved as, else the file Ghidra gives a program
        not saved yet."""
        opened = self._inner.opened
        if opened is not None and opened.file is not None:
            return opened.file
        if self._inner.file is None:
            raise UnsupportedOperationException(
                "ouro knows the file of a program only where a project or a load opened it"
            )
        return self._inner.file

    def isUsedBy(self, consumer: object) -> bool:
        opened = self._inner.opened
        return opened is not None and consumer in opened.consumers

    def release(self, consumer: object) -> None:
        """`consumer` is done with the program, which is closed when the last of them is."""
        opened = self._inner.opened
        if opened is None or consumer not in opened.consumers:
            raise IllegalArgumentException(
                f"Attempted to release domain object with unknown consumer: {consumer}"
            )
        opened.release(consumer)

    def canSave(self) -> bool:
        opened = self._inner.opened
        return opened is not None and opened.file is not None and not opened.file.isReadOnly()

    def save(self, comment: str, monitor: object = None) -> None:
        """Write what was done to the program over the project's file it is saved as."""
        opened = self._inner.opened
        if opened is None or not self.canSave():
            raise ReadOnlyException("File is read-only")
        if self._inner.transactions:
            raise IOException("Unable to lock due to active transaction")
        opened.save()

    def getOptions(self, name: str) -> Options:
        return Options(self, name)


class ReadOnlyException(IOException, java="ghidra.util.ReadOnlyException"):
    """A program that cannot be saved, as Ghidra says it."""


def _analysed(program: Program) -> bool:
    """Whether the analysis has worked on the program."""
    found = program._inner.database.execute(
        "SELECT 1 FROM meta WHERE key LIKE 'seeded.%' LIMIT 1"
    ).fetchone()
    return found is not None


# What Ghidra's options of a program's information hold that `ouro` knows, by their names.
INFORMATION: dict[str, Callable[[Program], object]] = {
    "Executable Format": lambda program: program.getExecutableFormat(),
    "Executable Location": lambda program: program._inner.getExecutablePath(),
    "Executable MD5": lambda program: program._inner.getExecutableMD5(),
    "Executable SHA256": lambda program: program._inner.getExecutableSHA256(),
    "Analyzed": _analysed,
}


class Options(
    Bean,
    java="ghidra.framework.options.Options",
    interface=True,
    impl="ghidra.framework.options.SubOptions",
):
    """One list of a program's options, by its name, as Ghidra's `Options` answers. What is
    set is kept in the program; the list of the program's information holds what `ouro`
    knows of it as well (`INFORMATION`). An option set for an analyzer of Ghidra's is kept,
    and changes nothing `ouro` does."""

    def __init__(self, program: Program, name: str) -> None:
        self._program = program
        self._name = name

    def _set(self) -> dict[str, Any]:
        text = self._program._inner.database.meta(f"options.{self._name}")
        return {} if text is None else json.loads(text)

    def _known(self) -> dict[str, Callable[[Program], object]]:
        return INFORMATION if self._name == Program.PROGRAM_INFO else {}

    def _get(self, name: str, default: Any) -> Any:
        values = self._set()
        if name in values:
            return values[name]
        known = self._known().get(name)
        return default if known is None else known(self._program)

    def _put(self, name: str, value: Any) -> None:
        values = self._set()
        values[name] = value
        database = self._program._inner.database
        database.set_meta(f"options.{self._name}", json.dumps(values))
        database.commit()

    def getName(self) -> str:
        return self._name

    def contains(self, name: str) -> bool:
        return name in self._set() or name in self._known()

    def getOptionNames(self) -> list[str]:
        return sorted({*self._set(), *self._known()})

    getString = _get
    getBoolean = _get
    getInt = _get
    getLong = _get
    getDouble = _get
    getFloat = _get
    getObject = _get
    setString = _put
    setBoolean = _put
    setInt = _put
    setLong = _put
    setDouble = _put
    setFloat = _put
    setObject = _put
