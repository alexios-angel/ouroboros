"""Ghidra's projects, as `ouro` keeps them, for programs written for PyGhidra 3.

A project of Ghidra's is named by a location and a name. `ouro`'s is the folder
`<location>/<name>`, marked by the file `MARK` in it, as `ouro headless` makes it. A program
in it is `<folder>/<name>.ouro`, with the bytes it was read from beside it as
`<folder>/<name>`, and the project's folders are folders. This module gives these as
Ghidra's `Project`, `ProjectData`, `DomainFolder` and `DomainFile`.

A program opened from a project is worked on in a copy, in a folder of its own, as Ghidra
keeps what is not saved apart from the file: saving it writes the copy back, and the last of
its users to release it drops the copy (`Opened`). A program opened twice is one object, as
in Ghidra (`OPEN`).
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ouroboros.api.flat import FlatProgramAPI
from ouroboros.api.ghidra.beans import Bean
from ouroboros.api.ghidra.program import Program
from ouroboros.api.java_collections import HashMap
from ouroboros.sleigh.specs import all_languages

# The file that marks a folder as a project, the project's folder for work, and the end of
# a program's file.
MARK = ".ouro-project"
WORK = ".work"
SUFFIX = ".ouro"
# What no program may be called: the project keeps files of such names itself (`x.ouro`, its
# mark, SQLite's `x.ouro-wal`), and Windows leaves out what ends a name (`x.ouro.`).
OWN = re.compile(r"\.ouro(?![a-z])", re.IGNORECASE)


def safe(name: str) -> tuple[str, ...] | None:
    """The folders and name in a path that stays where it is put, or None if it would
    reach out (from the top, by `..`, by a drive or a backslash)."""
    parts = PurePosixPath(name).parts
    if not parts or parts[0] == "/":
        return None
    if any(part in (".", "..") or {"\\", ":", "\0"} & set(part) for part in parts):
        return None
    return parts


def mirrored(path: Path) -> tuple[str, ...]:
    """The folders that a file on disk is in, from the top, for a project that is laid out as
    the disk is."""
    return Path(os.path.normpath(path.absolute())).parent.parts[1:]


def unfit(root: Path, file: Path, *, overwrite: bool) -> str | None:
    """Why no program may be saved as the project file `file`, or None if one may. Its
    folders and its name can come from a stranger's file, so this has the last word."""
    if ".." in file.relative_to(root).parts:
        return "it would lie outside the project"
    if OWN.search(file.stem):
        return "the project keeps files of such a name itself"
    if not overwrite and (file.exists() or file.with_suffix("").exists()):
        return "the project has it; -overwrite replaces it"
    return None


def make_project(root: Path) -> bool:
    """Make the project `root`, in a folder that is not there or holds nothing; whether the
    folder was made for it."""
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise FileExistsError(f"{root} is not an ouro project, nor an empty folder")
    made = not root.exists()
    root.mkdir(parents=True, exist_ok=True)
    (root / MARK).write_text("")
    return made


def remove(project: Path) -> None:
    """A program of a project: its `.ouro` file and the bytes beside it."""
    for suffix in ("", "-wal", "-shm"):
        Path(f"{project}{suffix}").unlink(missing_ok=True)
    project.with_suffix("").unlink(missing_ok=True)


def copy_program(path: Path, copy: Path) -> str:
    """Copy the program `path` to `copy`, which reads the program's bytes where they are;
    the name of those bytes beside `path`. They are nowhere else, whatever the file says."""
    beside = path.with_suffix("").absolute()
    if beside.is_symlink():
        raise ValueError(f"{beside} is a link, and the programs of a project are files of its own")
    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(copy)) as target:
        source.backup(target)
    name_bytes(copy, str(beside))
    return beside.name


def name_bytes(path: Path, kept: str) -> None:
    """Have the program `path` read its bytes from the file `kept` beside it."""
    with closing(sqlite3.connect(path)) as program:
        program.execute("UPDATE meta SET value = ? WHERE key = 'binary'", (kept,))
        program.commit()


def _java_sorted(names: Iterable[str]) -> list[str]:
    """Names in the order Java sorts its strings: by their UTF-16 code units."""
    return sorted(names, key=lambda name: name.encode("utf-16-be", "surrogatepass"))


def _entries(folder: Path) -> list[Path]:
    """What a folder of a project holds that is the project's: not its mark, nor its work."""
    if not folder.is_dir():
        return []
    return [entry for entry in folder.iterdir() if not entry.name.startswith(".")]


def parts_of(path: str) -> tuple[str, ...] | None:
    """The folders and name of a path in a project (`/bin/ls`), or None for one that is not."""
    inside = str(path).strip("/")
    parts = safe(inside) if inside else ()
    if parts is None or any(part.startswith(".") for part in parts):
        return None
    return parts


# The programs open, by their project file.
OPEN: dict[Path, Program] = {}


class Project(
    Bean,
    java="ghidra.framework.model.Project",
    interface=True,
    impl="ghidra.framework.project.DefaultProject",
):
    """A project, as Ghidra's `Project` answers: the folder `root`, open until it is closed,
    and closed at the end of a `with` block, as JPype closes a Java object that can be."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._closed = False

    def __enter__(self) -> Project:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def getName(self) -> str:
        return self._root.name

    def getProjectData(self) -> ProjectData:
        return ProjectData(self)

    def isClosed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True

    def toString(self) -> str:
        return self.getName()

    __str__ = toString


class ProjectData(
    Bean,
    java="ghidra.framework.model.ProjectData",
    interface=True,
    impl="ghidra.framework.data.DefaultProjectData",
):
    """What a project holds, as Ghidra's `ProjectData` answers: its folders and programs,
    by their paths from its top (`/bin/ls`)."""

    def __init__(self, project: Project) -> None:
        self._project = project

    def getRootFolder(self) -> DomainFolder:
        return DomainFolder(self._project, ())

    def getFolder(self, path: str) -> DomainFolder | None:
        parts = parts_of(path)
        if parts is None or not self._project._root.joinpath(*parts).is_dir():
            return None
        return DomainFolder(self._project, parts)

    def getFile(self, path: str) -> DomainFile | None:
        parts = parts_of(path)
        found = DomainFile(self._project, parts) if parts else None
        return found if found is not None and found.exists() else None

    def getFileCount(self) -> int:
        return sum(1 for _ in descendant_files(self.getRootFolder()))


class _Place(Bean):
    """A folder or a program of a project, by the project and the names on the way to it."""

    def __init__(self, project: Project, parts: tuple[str, ...]) -> None:
        self._project = project
        self._parts = parts

    def getName(self) -> str:
        return self._parts[-1] if self._parts else "/"

    def getPathname(self) -> str:
        return "/" + "/".join(self._parts)

    def toString(self) -> str:
        return f"{self._project.getName()}:{self.getPathname()}"

    __str__ = toString

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, _Place)
            and type(other) is type(self)
            and (other._project._root, other._parts) == (self._project._root, self._parts)
        )

    def __hash__(self) -> int:
        return hash((self._project._root, self._parts))


class DomainFolder(
    _Place,
    java="ghidra.framework.model.DomainFolder",
    interface=True,
    impl="ghidra.framework.data.GhidraFolder",
):
    """A folder of a project, as Ghidra's `DomainFolder` answers: its folders in the order
    of their names, and its programs in the order Ghidra keeps them in, a Java `HashMap`'s."""

    def _folder(self) -> Path:
        return self._project._root.joinpath(*self._parts)

    def getParent(self) -> DomainFolder | None:
        return DomainFolder(self._project, self._parts[:-1]) if self._parts else None

    def getProjectData(self) -> ProjectData:
        return ProjectData(self._project)

    def isEmpty(self) -> bool:
        return not self.getFiles() and not self.getFolders()

    def getFolders(self) -> list[DomainFolder]:
        entries = _entries(self._folder())
        names = [one.name for one in entries if one.is_dir() and not one.is_symlink()]
        return [DomainFolder(self._project, (*self._parts, one)) for one in _java_sorted(names)]

    def getFiles(self) -> list[DomainFile]:
        # ponytail: the names go into the map in the order of their names, as Ghidra puts them
        # when it opens a project; while a run makes them, Ghidra puts them as they are made,
        # which differs only for two names that fall in one bucket of the map.
        table = HashMap()
        for name in _java_sorted(_programs(self._folder())):
            table.put(name, None)
        return [DomainFile(self._project, (*self._parts, name)) for name in table]

    def getFolder(self, name: str) -> DomainFolder | None:
        return ProjectData(self._project).getFolder(f"{self.getPathname()}/{name}")

    def getFile(self, name: str) -> DomainFile | None:
        return ProjectData(self._project).getFile(f"{self.getPathname()}/{name}")


def _programs(folder: Path) -> list[str]:
    """The names of the programs a folder holds: each a project file with its bytes beside."""
    return [
        entry.name[: -len(SUFFIX)]
        for entry in _entries(folder)
        if entry.name.endswith(SUFFIX) and entry.is_file() and entry.with_suffix("").is_file()
    ]


def descendant_files(folder: DomainFolder) -> Iterator[DomainFile]:
    """The programs under `folder`, as Ghidra's `ProjectDataUtils.descendantFiles` walks
    them: a folder's own, then those of each of its folders in turn."""
    yield from folder.getFiles()
    for inner in folder.getFolders():
        yield from descendant_files(inner)


class DomainFile(
    _Place,
    java="ghidra.framework.model.DomainFile",
    interface=True,
    impl="ghidra.framework.data.GhidraFile",
):
    """A program of a project, as Ghidra's `DomainFile` answers; `getDomainObject` opens
    it."""

    def file(self) -> Path:
        """The project file of the program."""
        return self._project._root.joinpath(*self._parts[:-1], self._parts[-1] + SUFFIX)

    def getParent(self) -> DomainFolder:
        return DomainFolder(self._project, self._parts[:-1])

    def exists(self) -> bool:
        return self.file().is_file() and self.file().with_suffix("").is_file()

    def getContentType(self) -> str:
        return "Program"

    def isOpen(self) -> bool:
        return self.file() in OPEN

    def isReadOnly(self) -> bool:
        return not os.access(self.file(), os.W_OK)

    def getMetadata(self) -> dict[str, str]:
        """What the program's file says of it, as Ghidra reads it from the file."""
        with FlatProgramAPI(self.file()) as api:
            return metadata(Program(api.currentProgram))

    def getDomainObject(
        self,
        consumer: object,
        ok_to_upgrade: bool = True,
        ok_to_recover: bool = False,
        monitor: object = None,
    ) -> Program:
        """The program, opened for `consumer`, who releases it when done; one that is open
        already is that one."""
        program = OPEN.get(self.file()) or self._open()
        opened = program._inner.opened
        assert opened is not None, "a program of a project is opened by it"
        opened.consumers.append(consumer)
        return program

    def _open(self) -> Program:
        work = Path(tempfile.mkdtemp(prefix="ouro-"))
        copy = work / self.file().name
        kept = copy_program(self.file(), copy)
        api = FlatProgramAPI(copy)
        api.currentProgram.opened = Opened(api, work, self._project, self, kept)
        program = Program(api.currentProgram)
        OPEN[self.file()] = program
        return program


class DomainFileProxy(
    Bean,
    java="ghidra.framework.model.DomainFile",
    interface=True,
    impl="ghidra.framework.data.DomainFileProxy",
):
    """The file of a program that is not saved in a project yet, as Ghidra's
    `DomainFileProxy` answers for a program a loader made: named as the program, in no
    folder, and read-only."""

    def __init__(self, name: str) -> None:
        self._name = name

    def getName(self) -> str:
        return self._name

    def getPathname(self) -> str:
        return "/" + self._name

    def toString(self) -> str:
        return self.getPathname()

    __str__ = toString

    def getParent(self) -> None:
        return None

    def exists(self) -> bool:
        return False

    def getContentType(self) -> str:
        return "Program"

    def isReadOnly(self) -> bool:
        return True

    def getMetadata(self) -> dict[str, str]:
        # Ghidra asks the program for it, then gives an empty map all the same.
        return {}


def metadata(program: Program) -> dict[str, str]:
    """What Ghidra's `DomainFile.getMetadata` gives of a program that `ouro` knows."""
    inner = program._inner
    language = inner.getLanguageID()
    versions = {one["id"]: one["version"] for one in all_languages()}
    return {
        "Executable Format": program.getExecutableFormat(),
        "Executable Location": inner.getExecutablePath(),
        "Executable MD5": inner.getExecutableMD5(),
        "Executable SHA256": inner.getExecutableSHA256(),
        "Compiler ID": inner.getCompiler(),
        "Language ID": f"{language} ({versions[language]})" if language in versions else language,
    }


@dataclass
class Opened:
    """A program opened from a project, or loaded for one: the copy that is worked on, in a
    folder of its own (`work`); the program of the project it is saved as and the name of
    its bytes there (`file` and `kept`, none until it is saved); and who uses it."""

    api: FlatProgramAPI
    work: Path
    project: Project | None
    file: DomainFile | None = None
    kept: str | None = None
    consumers: list[object] = field(default_factory=list)

    def save(self) -> None:
        """Write the copy over the project's file."""
        assert self.file is not None and self.kept is not None
        self.api.program.backup(self.file.file())
        name_bytes(self.file.file(), self.kept)
        self.api.currentProgram.changed = False

    def save_as(self, file: DomainFile, program: Program) -> None:
        """Save the program as `file`, a new program of the project, with its bytes."""
        target = file.file()
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.api.program.binary_path, target.with_suffix(""))
        self.file = file
        self.kept = target.with_suffix("").name
        self.save()
        OPEN[target] = program

    def release(self, consumer: object) -> None:
        self.consumers.remove(consumer)
        if not self.consumers:
            self.close()

    def close(self) -> None:
        """Close the program, and drop the copy and what was not saved of it."""
        self.api.close()
        shutil.rmtree(self.work, ignore_errors=True)
        if self.file is not None:
            OPEN.pop(self.file.file(), None)
