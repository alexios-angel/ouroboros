"""A program's libraries, found, loaded and linked as Ghidra's headless analyzer does it.

A program names the libraries it needs: an ELF file in its dynamic table, a PE file by its
DLLs, a Mach-O file by its dylibs (`ProgramDB.libraries`). When Ghidra imports a program
it looks for each of them among the programs of the project and links the name to the one
it finds. With `-loader-loadLibraries` it imports those it finds on disk as well, as
programs of their own, and theirs in turn, to a depth. Then it ties each import of an ELF
program to the library that exports it. This does the same, written anew from how Ghidra
12.2's `AbstractLibrarySupportLoader`, `LibrarySearchPathManager` and
`ExternalSymbolResolver` behave, and says what it does in their words.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import unicodedata
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from ouroboros.api.project import SUFFIX, mirrored, safe
from ouroboros.db.program import ProgramDB

# The loaders whose programs name libraries, as Ghidra's ELF, PE and Mach-O loaders do.
READERS = frozenset({"elf", "pe", "macho"})
RULE = "-" * 48


def file_name(path: str) -> str:
    """The last part of a path, after either kind of slash, as Ghidra's `getName` has it."""
    return re.split(r"[/\\]", path)[-1]


def _folder_parts(path: str) -> tuple[str, ...]:
    """The folders of a project for the folders of a path before its last part. A program
    names its libraries as it likes, so what leads out of a project (`..`, a drive) is left
    out."""
    return tuple(part for part in re.split(r"[/\\]+", path)[:-1] if safe(part))


# How a loader compares library names: Ghidra compares the last parts of the paths, a PE
# file's without case, and a Mach-O file's whole paths, leaving out a framework's version.
KEYS: dict[str, Callable[[str], str]] = {
    "elf": file_name,
    "pe": lambda name: file_name(name).lower(),
    "macho": lambda name: re.sub("Versions/.+/", "", name),
}


def default_paths() -> list[str]:
    """Where a library is looked for when `-librarySearchPaths` does not say: the program's
    own folder, the folders Ghidra lists for this system, and those of the system's library
    path, which is what Java's library path, the rest of Ghidra's list, is made of here."""
    paths = ["."]
    if sys.platform.startswith(("linux", "freebsd")):
        paths += ["/bin", "/lib", "/lib64", "/lib/x86_64-linux-gnu", "/lib/aarch64-linux-gnu"]
        paths += ["/usr/bin", "/usr/lib", "/usr/X11R6/bin", "/usr/X11R6/lib"]
        variable, after = "LD_LIBRARY_PATH", ["/usr/lib64"]
    elif sys.platform == "darwin":
        for root in ("", "/System/Cryptexes/OS"):
            for arch in ("arm64e", "x86_64", "x86_64h"):
                paths.append(f"{root}/System/Library/dyld/dyld_shared_cache_{arch}")
        variable, after = "DYLD_LIBRARY_PATH", []
    elif sys.platform.startswith("openbsd"):
        paths += ["/usr/lib", "/usr/X11R6/lib", "/usr/local/lib"]
        variable, after = "LD_LIBRARY_PATH", []
    else:
        windows = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
        if (windows / "SysWOW64").is_dir():
            paths.append(str(windows / "SysWOW64"))
        variable, after = "PATH", []
        paths += [str(windows / "system32"), str(windows)]
    paths += [part for part in os.environ.get(variable, "").split(os.pathsep) if part]
    return list(dict.fromkeys(paths + after))


def _absolute(name: str) -> bool:
    """Whether a name is a path from a root, as Ghidra's `getPrefixLength` has it."""
    return re.match(r"[/\\~]|[A-Za-z]:", name) is not None


def _is_program(path: Path) -> bool:
    """Whether a project file is a program of the project: its bytes are beside it."""
    return path.is_file() and path.with_suffix("").is_file()


def _language(path: Path) -> str:
    with ProgramDB(path) as program:
        return str(program.meta("language", ""))


def _same_processor(one: str, other: str) -> bool:
    """Whether two languages are of one processor, byte order and size, which is all Ghidra
    asks a program it finds in the project to share with the one that names it."""
    return one.split(":")[:3] == other.split(":")[:3]


def _exports(program: ProgramDB | Path) -> frozenset[str]:
    """The names a program of the project lets others link to."""
    if isinstance(program, Path):
        with ProgramDB(program) as held:
            return _exports(held)
    return frozenset(name for _, name in program.exports())


@dataclass(slots=True)
class Settings:
    """What a command line says of libraries, in Ghidra's options (`-loader-<name>` and
    `-librarySearchPaths`), with Ghidra's defaults."""

    load: bool = False
    depth: int = 1
    # Folders of the project, as Ghidra writes them (`/folder`); empty means the folder
    # the program is imported into.
    destination: str = ""
    link: bool = True
    link_folder: str = ""
    # As `-mirror`, unless said.
    mirror: bool | None = None
    paths: list[str] | None = None


@dataclass(slots=True)
class Loaded:
    """A program one import made, kept in a work folder until it is saved: the program
    imported, or a library it named."""

    program: ProgramDB
    folder: tuple[str, ...]
    name: str
    work: Path
    # The name a library was asked for by, which Ghidra matches the names programs give
    # against: as the program that needs it wrote it, or its path on disk when the layout is
    # mirrored. Empty for the program imported, which goes by its file's name.
    asked: str = ""

    @property
    def path(self) -> str:
        """Where in the project it is saved, as Ghidra writes a project path."""
        return "/" + "/".join((*self.folder, self.name))


class Libraries:
    """The libraries of one program being imported.

    `load` reads a file as the program was read (its loader, its options), or gives None
    when that loader cannot read it; `say` is where what happens is told.
    """

    def __init__(
        self,
        settings: Settings,
        root: Path,
        primary: Loaded,
        *,
        root_path: tuple[str, ...],
        mirror: bool,
        origin: Path | None,
        load: Callable[[Path], ProgramDB | None],
        say: Callable[[str], None],
    ) -> None:
        self.settings = settings
        self.root = root
        self.primary = primary
        self.load = load
        self.say = say
        self.origin = origin
        self.key = KEYS[str(primary.program.meta("loader"))]
        self.language = str(primary.program.meta("language"))
        self.mirrored = mirror if settings.mirror is None else settings.mirror
        # Where libraries are saved, and where the project is searched for them, as
        # Ghidra's `getLibraryDestinationFolderPath` and `getLinkSearchFolder` choose.
        if mirror or not settings.destination:
            self.destination = root_path
        else:
            self.destination = tuple(part for part in settings.destination.split("/") if part)
        if not settings.link:
            self.link_folder: tuple[str, ...] | None = None
        elif mirror:
            self.link_folder = root_path
        elif settings.link_folder:
            self.link_folder = tuple(part for part in settings.link_folder.split("/") if part)
        else:
            self.link_folder = primary.folder

    def run(self) -> list[Loaded]:
        """Load, link and tie as Ghidra does when it imports the program; give back the
        libraries loaded, which are saved only with the program."""
        loaded = self._load_libraries()
        programs = [self.primary, *loaded]
        if self.settings.link or self.settings.load:
            for one in programs:
                self._link(one, programs)
        if self.primary.program.meta("loader") == "elf":
            for one in programs:
                self._tie(one, programs)
        self.primary.program.commit()
        # A library is not worked on further; it waits in its work folder to be saved.
        for one in loaded:
            one.program.close()
        return loaded

    # Where to look

    def _project_folder(self, parts: tuple[str, ...] | None) -> tuple[str, ...] | None:
        """A folder of the project, if it has it."""
        return parts if parts is not None and self.root.joinpath(*parts).is_dir() else None

    def _destination_folder(self) -> tuple[str, ...] | None:
        return self._project_folder(self.destination) if self.settings.load else None

    @cached_property
    def _search_folders(self) -> list[Path]:
        """The folders on disk to look in, as Ghidra's `getLibrarySearchPaths` makes them.
        They are asked for only where Ghidra has them: when libraries are loaded, or found in
        the project by a mirrored layout."""
        paths = default_paths() if self.settings.paths is None else self.settings.paths
        folders = []
        for path in dict.fromkeys(path.strip() for path in paths):
            if path == ".":
                if self.origin is None:
                    self.say("Skipping '.' search path: the program came out of an archive")
                    continue
                folder = self.origin
            elif re.match(r"[A-Za-z][A-Za-z0-9+.-]+:", path):
                # A path as Ghidra writes it for a file system, an FSRL.
                parsed = urlparse(path)
                if parsed.scheme != "file" or "|" in path:
                    self.say(f"Skipping search path {path}: ouro looks in folders only")
                    continue
                folder = Path(url2pathname(parsed.path))
            else:
                folder = Path(path)
                if not folder.is_absolute():
                    self.say(f"Skipping search path {path}: it is not absolute")
                    continue
            if folder.is_file():
                self.say(f"Skipping search path {path}: ouro looks in folders, not in files")
            elif folder.is_dir():
                folders.append(folder)
        return folders

    def _find(self, folder: Path, path: str) -> Path | None:
        """The file at a path below a folder, each part of it compared as the loader
        compares library names."""
        here = folder
        for part in re.split(r"[/\\]+", path):
            if part in ("", "."):
                continue
            if (here / part).exists():
                here = here / part
                continue
            try:
                here = next(
                    child
                    for child in sorted(here.iterdir())
                    if self.key(child.name) == self.key(part)
                )
            except (OSError, StopIteration):
                return None
        return here if here.is_file() else None

    def _on_disk(self, library: str, folders: list[Path]) -> list[Path]:
        found = [file for folder in folders if (file := self._find(folder, library)) is not None]
        if not found and _absolute(library):
            if library.startswith("\\\\"):
                self.say(f"Skipping library '{library}' with UNC path")
            elif any(unicodedata.category(char) == "Cc" for char in library):
                self.say(f"Skipping library '{library}' that contains control characters")
            elif (file := self._find(Path(Path(library).anchor or "/"), library)) is not None:
                found.append(file)
        return found

    def _named(self, folder: Path, name: str) -> Path | None:
        """A program of the project in a folder, by the loader's comparison of names. The
        name a loader gives sorts before every other spelling that comparison takes for it
        (the PE loader writes names in capitals, and the others compare them exactly), so it
        is the one found, as Ghidra looks for it first."""
        for file in sorted(folder.glob("*" + SUFFIX)):
            if self.key(file.name.removesuffix(SUFFIX)) == self.key(name) and _is_program(file):
                return file
        return None

    def _in_project(self, library: str, folder: tuple[str, ...] | None, match: bool) -> Path | None:
        """The program of the project that a library's name finds in a folder of it; with
        `match`, only one of the program's processor."""
        if folder is None:
            return None
        base = self.root.joinpath(*folder)

        def fits(file: Path | None) -> Path | None:
            if file is None or (match and not _same_processor(_language(file), self.language)):
                return None
            return file

        if self.mirrored:
            for searched in self._search_folders:
                parent = base.joinpath(*mirrored(searched.joinpath(*re.split(r"[/\\]+", library))))
                if found := fits(self._named(parent, file_name(library))):
                    return found
            return None
        if _absolute(library):
            base = base.joinpath(*_folder_parts(library))
        return fits(self._named(base, file_name(library)))

    # Loading

    def _names(self, program: ProgramDB, *own: str) -> list[str]:
        """The libraries a program names, in the loader's order, but itself."""
        names = sorted((name for name, _ in program.libraries()), key=self.key)
        return [name for name in names if self.key(name) not in {self.key(one) for one in own}]

    def _load_libraries(self) -> list[Loaded]:
        primary = self.primary
        queue = deque(
            (name, self.settings.depth) for name in self._names(primary.program, primary.name)
        )
        done: set[str] = set()
        loaded: list[Loaded] = []
        while queue:
            library, depth = queue.popleft()
            library = library.strip()
            # A depth below zero has no end, as in Ghidra.
            if depth == 0 or self.key(library) in done:
                continue
            done.add(self.key(library))
            for folder in (self._destination_folder(), self._project_folder(self.link_folder)):
                if self._in_project(library, folder, match=True) is not None:
                    self.say(f"Found {library} in /{'/'.join(folder or ())}...")
                    self.say(RULE)
                    break
            else:
                if self.settings.load:
                    found = self._from_disk(library, depth, queue)
                    if found is not None:
                        loaded.append(found)
                        self.say(f"Saving library to: {found.path}")
                    self.say(RULE)
        return loaded

    def _from_disk(self, library: str, depth: int, queue: deque[tuple[str, int]]) -> Loaded | None:
        folders = self._search_folders
        if not folders:
            return None
        plural = "s" if len(folders) > 1 else ""
        self.say(f"Searching {len(folders)} path{plural} for library {library}...")
        candidates = self._on_disk(library, folders)
        if not candidates:
            self.say("Library not found.")
            return None
        for candidate in candidates:
            if self.mirrored:
                folder = (*self.destination, *mirrored(candidate))
                name, asked = candidate.name, "/" + "/".join(candidate.absolute().parts[1:])
            else:
                folder = (*self.destination, *_folder_parts(library))
                name, asked = file_name(library), library
            work = Path(tempfile.mkdtemp(dir=self.primary.work))
            shutil.copyfile(candidate, work / name)
            program = self.load(work / name)
            # Ghidra compares the language and the compiler. A library is read with its
            # program's loader and options, which give the compiler from the language.
            if program is None or program.meta("language") != self.language:
                if program is not None:
                    program.close()
                shutil.rmtree(work, ignore_errors=True)
                self.say(f"Skipping library which is the wrong architecture: {candidate}")
                continue
            self.say(f"Loading {candidate}...")
            program.set_meta("executable", str(candidate.absolute()))
            for named in self._names(program, candidate.name, name):
                queue.append((named, depth - 1))
            return Loaded(program, folder, name, work, asked)
        return None

    # Linking

    def _link(self, one: Loaded, programs: list[Loaded]) -> None:
        """Link each library a program names to the program it finds, as Ghidra's
        `resolveExternalLibraries` does."""
        names = one.program.libraries()
        if not names:
            return
        self.say(f"Linking the External Programs of '{one.name}' to imported libraries...")
        folders = [self._destination_folder(), self._project_folder(self.link_folder)]
        for name, _ in names:
            match = next(
                (each for each in programs if self.key(each.asked or each.name) == self.key(name)),
                None,
            )
            if match is not None:
                self._linked(one, name, match.path)
                continue
            for folder in folders:
                found = self._in_project(name, folder, match=False)
                if found is None:
                    continue
                if _same_processor(_language(found), self.language):
                    path = found.relative_to(self.root).as_posix().removesuffix(SUFFIX)
                    self._linked(one, name, "/" + path)
                else:
                    self.say(f"  [{name}] -> found wrong architecture")
                break
            else:
                self.say(f"  [{name}] -> not found in project")
        self.say(RULE)

    def _linked(self, one: Loaded, name: str, path: str) -> None:
        one.program.link_library(name, path)
        self.say(f"  [{name}] -> [{path}] (previously imported)")

    def _tie(self, one: Loaded, programs: list[Loaded]) -> None:
        """Tie each import of an ELF program to the first of its libraries that exports
        the name, as Ghidra's `ExternalSymbolResolver` does, which counts names."""
        program = one.program
        # An ELF file's imports name no library until they are tied here.
        unresolved = list(dict.fromkeys(name for _, name, _ in program.imports()))
        if not unresolved:
            return
        count = len(unresolved)
        by_path = {each.path: each.program for each in programs}
        report: list[tuple[str, str | None, int]] = []
        for name, path in program.libraries():
            exports: frozenset[str] = frozenset()
            # A library is linked only to a program loaded with it or one the project has.
            if path is not None:
                held = by_path.get(path)
                exports = _exports(held or self.root / (path.lstrip("/") + SUFFIX))
            tied = [symbol for symbol in unresolved if symbol in exports]
            for symbol in tied:
                program.import_from(symbol, name)
                unresolved.remove(symbol)
            report.append((name, path, len(tied)))
        if len(unresolved) == count and all(path is None for _, path, _ in report):
            self.say(
                f"Resolving External Symbols of [{one.path}] - {count} unresolved symbols, "
                "no external libraries configured - skipping"
            )
            return
        self.say(f"Resolving External Symbols of [{one.path}] - Summary")
        left = len(unresolved)
        self.say(f"\t{count - left} external symbols resolved, {left} remain unresolved")
        for name, path, tied_count in report:
            if path is not None:
                self.say(f"\t[{name}] -> {path}, {tied_count} new symbols resolved")
            else:
                self.say(f"\t[{name}] -> missing")
