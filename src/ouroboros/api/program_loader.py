"""Ghidra's `ProgramLoader`, for programs written for PyGhidra 3: a builder is told what to load
and how, and gives what it loaded, to be saved in a project or not.
"""

from __future__ import annotations

import itertools
import os
import shutil
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from ouroboros.api import headless, java
from ouroboros.api.flat import FlatProgramAPI as Flat
from ouroboros.api.ghidra.beans import Bean
from ouroboros.api.ghidra.errors import InvalidInputException
from ouroboros.api.ghidra.program import Program
from ouroboros.api.headless_options import LOADERS
from ouroboros.api.headless_options import parser as parser_of_headless
from ouroboros.api.java import FileNotFoundException, IOException, UnsupportedOperationException
from ouroboros.api.project import SUFFIX, DomainFile, DomainFileProxy, Opened, Project, parts_of
from ouroboros.sleigh.specs import all_languages


def language_of(language: str | None, compiler: str | None) -> list[str]:
    """`ouro headless`'s words for the language and compiler PyGhidra is given, each checked
    against the languages there are. As in PyGhidra, a compiler is read only with a language."""
    if language is None:
        return []
    known = {entry["id"]: entry for entry in all_languages()}
    if language not in known:
        raise ValueError(f"Invalid Language ID: {language}")
    if compiler is None:
        return ["-processor", language]
    if compiler not in {one["id"] for one in known[language]["compilers"]}:
        raise ValueError(f"Invalid CompilerSpecID: {compiler} for Language: {language}")
    return ["-processor", language, "-cspec", compiler]


class LoadException(IOException, java="ghidra.app.util.opinion.LoadException"):
    """A program that could not be loaded, as Ghidra says it."""


class ClosedException(IOException, java="ghidra.util.exception.ClosedException"):
    """A program that is closed already, as Ghidra says it."""


class Loaded(Bean, java="ghidra.app.util.opinion.Loaded"):
    """One program a load made, as Ghidra's `Loaded` answers: by the name it was loaded under
    and the folder of the project it is to be saved in (`save`), and open until it is closed
    and every other user of it has released it."""

    def __init__(self, program: Program, name: str, folder: str, project: Project | None) -> None:
        self._program = program
        self._name = name
        self._folder = folder
        self._project = project
        self._saved: DomainFile | None = None
        self._consumer = java.Object()
        self.opened_program().consumers.append(self._consumer)

    def opened_program(self) -> Opened:
        opened = self._program._inner.opened
        assert opened is not None, "a program a load made is opened by the load"
        return opened

    def getName(self) -> str:
        return self._name

    def getProjectFolderPath(self) -> str:
        return self._folder

    def getProject(self) -> Project | None:
        return self._project

    def getDomainObject(self, consumer: object = None) -> Program:
        """The program, for `consumer` to release when done; with none, for as long as this
        is not closed."""
        if consumer is not None:
            self.opened_program().consumers.append(consumer)
        return self._program

    def getSavedDomainFile(self) -> DomainFile | None:
        if self._saved is not None and not self._saved.exists():
            raise FileNotFoundException(f"Saved DomainFile no longer exists: {self._saved}")
        return self._saved

    def save(self, monitor: object = None) -> DomainFile:
        """Save the program in its folder of the project, under its name, or the name with
        `.0`, `.1` and on after it where the project has that, as Ghidra's `Loaded.save`
        does; the program of the project it was saved as."""
        if self._project is None:
            raise IOException("Cannot save to null project")
        # The name it was loaded under is its program's, which a closed program cannot read.
        if self._program.isClosed():
            raise ClosedException(f"Cannot saved closed DomainObject: {self._name}")
        if self._saved is not None and self._saved.exists():
            raise IOException(f"Already saved to {self._saved}")
        file = self._free(self._project)
        self.opened_program().save_as(file, self._program)
        self._saved = file
        return file

    def _free(self, project: Project) -> DomainFile:
        folder = parts_of(self._folder)
        if folder is None:
            raise IOException(f"{self._folder} is not a folder of a project")
        name = self._name
        # Each name tried is one the project has, so the names it has bound the search.
        for index in itertools.count():
            file = DomainFile(project, (*folder, name))
            if not file.file().exists() and not file.file().with_suffix("").exists():
                return file
            name = f"{self._name}.{index}"
        raise AssertionError("unreachable")

    def close(self) -> None:
        if self._program.isUsedBy(self._consumer):
            self._program.release(self._consumer)

    def toString(self) -> str:
        return self._folder + self._name

    __str__ = toString


class LoadResults(Bean, java="ghidra.app.util.opinion.LoadResults"):
    """What a load made, as Ghidra's `LoadResults` answers: the program loaded, then the
    libraries loaded with it; closed at the end of a `with` block."""

    def __init__(self, loaded: list[Loaded]) -> None:
        self._loaded = loaded

    def __enter__(self) -> LoadResults:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __iter__(self) -> Iterator[Loaded]:
        return iter(self._loaded)

    def getPrimary(self) -> Loaded:
        return self._loaded[0]

    def getNonPrimary(self) -> list[Loaded]:
        return self._loaded[1:]

    def getPrimaryDomainObject(self, consumer: object = None) -> Program:
        return self._loaded[0].getDomainObject(consumer)

    def size(self) -> int:
        return len(self._loaded)

    def save(self, monitor: object = None) -> None:
        for loaded in self._loaded:
            loaded.save(monitor)

    def close(self) -> None:
        for loaded in self._loaded:
            loaded.close()


class Builder(Bean, java="ghidra.app.util.importer.ProgramLoader$Builder"):
    """What a load is to be, as Ghidra's `ProgramLoader.Builder` is told it, one thing a
    method, each giving the builder back; `load` loads it, with `ouro headless`'s import."""

    def __init__(self) -> None:
        self._path: Path | None = None
        self._bytes: bytes | None = None
        self._project: Project | None = None
        self._folder = "/"
        self._mirror = False
        self._name: str | None = None
        self._loader: str | None = None
        self._arguments: list[tuple[str, str]] = []
        self.language_of: str | None = None
        self._compiler: str | None = None

    def source(self, source: Any) -> Builder:
        """A file to load, by its path, or the bytes to load. A source of Ghidra's file
        systems is refused."""
        if isinstance(source, bytes | bytearray):
            self._bytes = bytes(source)
            self._path = None
        elif isinstance(source, str | os.PathLike):
            self._path = Path(source)
            self._bytes = None
        else:
            raise UnsupportedOperationException(
                f"{type(source).__name__}: ouro loads a file, or bytes, and has no file systems"
            )
        return self

    def project(self, project: Project | None) -> Builder:
        self._project = project
        return self

    def projectFolderPath(self, path: str | None) -> Builder:
        self._folder = path or "/"
        return self

    def mirror(self, mirror: bool) -> Builder:
        self._mirror = mirror
        return self

    def name(self, name: str | None) -> Builder:
        self._name = name
        return self

    def loaders(self, name: str | None) -> Builder:
        """The loader, by its class's simple name, as Ghidra names it; None for any."""
        if name is not None and not isinstance(name, str):
            raise UnsupportedOperationException("ouro takes a loader by its class's simple name")
        if name is not None and name not in LOADERS:
            raise InvalidInputException(f"Loader '{name}' does not exist!")
        self._loader = name
        return self

    def loaderArgs(self, pairs: Iterable[Sequence[str]] | None) -> Builder:
        self._arguments = [(str(one[0]), str(one[1])) for one in pairs or ()]
        return self

    def addLoaderArg(self, name: str, value: str) -> Builder:
        self._arguments.append((name, value))
        return self

    def language(self, language: str | None) -> Builder:
        self.language_of = None if language is None else str(language)
        return self

    def compiler(self, compiler: str | None) -> Builder:
        self._compiler = None if compiler is None else str(compiler)
        return self

    def log(self, log: object) -> Builder:
        """Taken: `ouro`'s import writes what it did to the error stream."""
        return self

    def monitor(self, monitor: object) -> Builder:
        """Taken: an import is not cancelled but by Ctrl+C."""
        return self

    def _check(self) -> None:
        if self._bytes is not None and self._name is None:
            raise LoadException("Byte source does not have a name (was name() called?)")
        if self._bytes is None and self._path is None:
            raise LoadException("No source to import!")
        # Bytes need a name, so a mirror of bytes is refused here as named, as in Ghidra.
        if self._mirror and self._name is not None:
            raise LoadException("Cannot override import name if mirroring")

    def _words(self, scratch: Path, source: Path) -> list[str]:
        """`ouro headless`'s words for the load, into the project `scratch`: into the folder
        given, and into the folders in the name given, as Ghidra saves it."""
        place = self._folder
        if self._name is not None:
            place = str(PurePosixPath(place, self._name.lstrip("/")).parent)
        folder = parts_of(place)
        if folder is None:
            raise LoadException(f"{place} is not a folder of a project")
        top = "/".join(("load", *folder))
        words = [str(scratch), top, "-import", str(source.absolute()), "-noanalysis"]
        if self._loader is not None:
            words += ["-loader", self._loader]
        if self._mirror:
            words.append("-mirror")
        words += language_of(self.language_of, self._compiler)
        for name, value in self._arguments:
            words += [f"-loader-{name}", value]
        return words

    def load(self) -> LoadResults:
        """Load the program, and the libraries the loader's options ask for, as Ghidra's
        `ProgramLoader` does: open, and in no project until they are saved."""
        self._check()
        scratch = Path(tempfile.mkdtemp(prefix="ouro-load-"))
        try:
            source = self._path
            if source is None:
                assert self._bytes is not None and self._name is not None
                source = scratch / Path(self._name).name
                source.write_bytes(self._bytes)
            made, spelled = parser_of_headless("pyghidra")
            words = spelled.words(self._words(scratch, source))
            named = None if self._name is None else PurePosixPath(self._name).name
            loading = headless.Run(made.parse_args(words), named=named)
            if loading.go() != 0 or not loading.saved:
                problem = loading.problems[-1] if loading.problems else "nothing was loaded"
                raise LoadException(f"{source}: {problem}")
            return LoadResults([self._loaded(scratch / "load", one) for one in loading.saved])
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def _loaded(self, top: Path, saved: Path) -> Loaded:
        """The program the load saved as `saved`, moved to a folder of its own and opened."""
        work = Path(tempfile.mkdtemp(prefix="ouro-"))
        name = saved.name.removesuffix(SUFFIX)
        saved.with_suffix("").replace(work / name)
        saved.replace(work / saved.name)
        api = Flat(work / saved.name)
        api.program.set_meta("name", name)
        api.program.commit()
        api.currentProgram.opened = Opened(api, work, self._project)
        api.currentProgram.file = DomainFileProxy(name)
        api.currentProgram.changed = True
        folder = saved.parent.relative_to(top).as_posix()
        where = "/" if folder == "." else f"/{folder}/"
        return Loaded(Program(api.currentProgram), name, where, self._project)


class ProgramLoader(java.Object, java="ghidra.app.util.importer.ProgramLoader"):
    """Ghidra's loader of programs, which a builder is asked for."""

    @staticmethod
    def builder() -> Builder:
        return Builder()


def program_loader() -> Builder:
    """A builder of a load, as PyGhidra 3's `program_loader` gives one."""
    return ProgramLoader.builder()
