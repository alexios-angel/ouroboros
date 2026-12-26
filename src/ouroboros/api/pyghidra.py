"""PyGhidra's `pyghidra`, so that a program or script written for PyGhidra runs unchanged.

A program written for PyGhidra imports `pyghidra`, starts it, and opens a program with it;
a script that PyGhidra runs may import it too. Both find here what PyGhidra 3.2 gives:

- `start` and the launchers. They have no Java to start: they keep what they are given for
  Java and use none of it, and Ghidra's names are there for a script all the same.
- `open_program` and `run_script`, on `ouro headless`'s projects: Ghidra's project of a
  location and a name is the folder `<location>/<name>`, and a program in its top folder is
  imported by `ouro headless` when it is not there.
- PyGhidra's command line, `ouro pyghidra [binary] [script.py [args...]]`, and Ghidra's
  `pyghidraRun -H`, which is `analyzeHeadless` with scripts in Python (`ouro headless`).

`modules()` is what a script imports as `pyghidra`. What PyGhidra has and this does not is
refused by name, with the reason (`NOT_HERE`).
"""

from __future__ import annotations

import argparse
import code
import io
import itertools
import logging
import os
import shutil
import sys
import tempfile
import time
import warnings
from collections.abc import Callable, Generator, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, redirect_stderr, redirect_stdout
from functools import cache
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Any

from ouroboros.analysis.scheduler import Scheduler
from ouroboros.api import headless, java
from ouroboros.api.beans import Bean
from ouroboros.api.errors import InvalidInputException
from ouroboros.api.flat import FlatProgramAPI as Flat
from ouroboros.api.flat import Monitor
from ouroboros.api.headless_options import LOADERS
from ouroboros.api.headless_options import parser as parser_of_headless
from ouroboros.api.java import (
    FileNotFoundException,
    IOException,
    JavaException,
    UnsupportedOperationException,
)
from ouroboros.api.objects import FlatProgramAPI, importable
from ouroboros.api.program import Options, Program
from ouroboros.api.project import (
    MARK,
    SUFFIX,
    DomainFile,
    DomainFileProxy,
    Opened,
    Project,
    descendant_files,
    make_project,
    parts_of,
)
from ouroboros.api.script import FIRST_SCRIPT, SHIPPED, Current, Headless, Script, run
from ouroboros.sleigh.specs import all_languages

# The PyGhidra whose behaviour this follows.
__version__ = "3.2.0"

INTERRUPTED = 130
NO_JAVA = "ouro has no Java machine"
# What PyGhidra has that is not here, and why.
NOT_HERE = {
    "open_filesystem": "ouro has no file systems for scripts; it reads zip and tar archives "
    "only to import from them (ouro headless -recursive)",
    "ApplicationInfo": "it describes a Ghidra install, and ouro has none",
    "ExtensionDetails": "it describes a Java extension to Ghidra; " + NO_JAVA,
}
# What PyGhidra's launchers have for Java that these have not.
NOT_ON_LAUNCHERS = {
    "install_plugin": "it installs a Java extension into Ghidra; " + NO_JAVA,
    "uninstall_plugin": "it takes a Java extension out of Ghidra; " + NO_JAVA,
    "get_install_path": "it finds a Java extension of Ghidra's; " + NO_JAVA,
    "extension_path": "it is where Ghidra keeps Java extensions; " + NO_JAVA,
    "java_home": "it is the Java that Ghidra runs on; " + NO_JAVA,
    "check_ghidra_version": "it checks the Ghidra that PyGhidra starts; ouro starts none",
}
GUI = "Ghidra's window: ouro has no graphical interface; ouro tui is its terminal viewer"


class ProgramTypeError(TypeError):
    """What PyGhidra raises for a file of a project that is not a program."""


class PyGhidraLauncher:
    """PyGhidra's launcher, which starts Java with Ghidra in it. `ouro` has neither, so a
    launcher keeps what it is given for Java and starts nothing."""

    def __init__(self, verbose: bool = False, *, install_dir: Path | None = None) -> None:
        self.verbose = verbose
        self.install_dir = install_dir
        self.class_path: list[str] = []
        self.class_files: list[str] = []
        self.vm_args: list[str] = []
        self.args: list[str] = []

    def add_classpaths(self, *args: str) -> None:
        self.class_path += args

    def add_vmargs(self, *args: str) -> None:
        self.vm_args += args

    def add_class_files(self, *args: str) -> None:
        self.class_files += args

    def start(self, **jpype_kwargs: Any) -> None:
        """Nothing: Ghidra's names are there for a script with no Java started."""

    @staticmethod
    def has_launched() -> bool:
        return True

    def __getattr__(self, name: str) -> Any:
        if name in NOT_ON_LAUNCHERS:
            raise AttributeError(f"{type(self).__name__}.{name}: {NOT_ON_LAUNCHERS[name]}")
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")


class HeadlessPyGhidraLauncher(PyGhidraLauncher):
    """PyGhidra's launcher with no window."""


class DeferredPyGhidraLauncher(PyGhidraLauncher):
    """PyGhidra's launcher that starts Ghidra later, in `initialize_ghidra`."""

    def initialize_ghidra(self, headless: bool = True) -> None:
        """Nothing, as `start`."""


class GuiPyGhidraLauncher(PyGhidraLauncher):
    """PyGhidra's launcher of Ghidra's window, which is refused."""

    def start(self, **jpype_kwargs: Any) -> None:
        raise NotImplementedError(GUI)


def start(verbose: bool = False, *, install_dir: Path | None = None) -> PyGhidraLauncher:
    """Start PyGhidra, as its launcher starts it: here, nothing."""
    launcher = HeadlessPyGhidraLauncher(verbose=verbose, install_dir=install_dir)
    launcher.start()
    return launcher


def started() -> bool:
    return PyGhidraLauncher.has_launched()


def debug_callback(fun: Callable[..., Any] | None = None, **kwargs: Any) -> Any:
    """PyGhidra's decorator that lets a debugger follow a function Java calls from a thread
    of its own. `ouro` calls everything from Python's threads, which a debugger follows
    already, so the function is given back as it is."""
    if fun is None:
        return lambda later: later
    return fun


def get_current_interpreter() -> Any:
    """The script PyGhidra gives with no window: the first whose names were made in this
    process, as its `this` names it, which need not be the one running; when there is none
    yet, one made here with no program."""
    if not FIRST_SCRIPT:
        scripts = Headless(script_paths=[Path.home() / "ouro_scripts", SHIPPED])
        Script(scripts, None, Path("pyghidra"), ()).namespace()
    return FIRST_SCRIPT[0]


# The programs PyGhidra's legacy functions open


def _loader(loader: Any) -> str | None:
    """The loader PyGhidra is given, by its class's whole name, as `ouro headless` names it."""
    if loader is None:
        return None
    if not isinstance(loader, str):
        raise TypeError(f"{loader} does not implement ghidra.app.util.opinion.Loader")
    package, _, name = loader.rpartition(".")
    if package != "ghidra.app.util.opinion" or name not in LOADERS:
        known = ", ".join(f"ghidra.app.util.opinion.{one}" for one in LOADERS)
        raise ValueError(f"no loader {loader} in ouro; it has {known}")
    return name


def _project(
    binary: Path | None,
    project_location: str | Path | None,
    project_name: str | None,
    nested: bool,
) -> tuple[Path, str]:
    """The location and name of the project PyGhidra opens, as `ouro headless` takes them."""
    if project_location:
        location = Path(project_location)
    else:
        # _opened has given up already when there is neither a binary nor a location.
        assert binary is not None
        location = binary.parent
    if not project_name:
        if binary is None:
            raise ValueError("a project's name is needed when no binary is given")
        project_name = f"{binary.name}_ghidra"
    if nested:
        location /= project_name
    return location, project_name


def _language(language: str | None, compiler: str | None) -> list[str]:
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


def _import(
    location: Path,
    name: str,
    binary: Path,
    program_name: str,
    loader: str | None,
    language: str | None,
    compiler: str | None,
) -> None:
    """Import `binary` into the project's top folder as `program_name`, with no analysis."""
    words = [str(location.absolute()), name, "-import", str(binary.absolute()), "-noanalysis"]
    if loader is not None:
        words += ["-loader", loader]
    words += _language(language, compiler)
    made, spelled = parser_of_headless("pyghidra")
    imported = headless.Run(made.parse_args(spelled.words(words)), named=program_name)
    if imported.go() != 0:
        problem = imported.problems[-1] if imported.problems else "it was not imported"
        # PyGhidra's classes: a value error when it was given a language, else a run-time one.
        failed = ValueError if language is not None else RuntimeError
        raise failed(f"ouro failed to import '{binary}': {problem}")


@contextmanager
def _opened(
    binary_path: str | Path | None,
    project_location: str | Path | None,
    project_name: str | None,
    analyze: bool,
    language: str | None,
    compiler: str | None,
    loader: Any,
    program_name: str | None,
    nested: bool,
) -> Generator[tuple[Project | None, Flat | None]]:
    """The project and program PyGhidra's `open_program` and `run_script` open: the project
    made when it is not there, the program imported into its top folder when it is not in
    it, and analysed unless `analyze` is false. What is done to the program is kept when
    this ends, however it ends, as PyGhidra saves it."""
    if not binary_path and not project_location:
        yield None, None
        return
    chosen = _loader(loader)
    binary = None if binary_path is None else Path(binary_path)
    location, name = _project(binary, project_location, project_name, nested)
    root = location / name
    if program_name is None and binary is not None:
        program_name = binary.name
    saved = None if program_name is None else root / f"{program_name}{SUFFIX}"
    if saved is not None and not saved.is_file() and binary is not None:
        _import(location, name, binary, program_name or binary.name, chosen, language, compiler)
    elif not (root / MARK).is_file():
        make_project(root)
    project = Project(root)
    api = None
    if saved is not None and saved.is_file():
        api = Flat(saved)
        api.currentProgram.file = DomainFile(project, (saved.stem,))
    try:
        if api is not None and analyze:
            Scheduler(api.analysis).run()
        yield project, api
    finally:
        if api is not None:
            api.close()


@contextmanager
def _open_program(*args: Any) -> Generator[FlatProgramAPI]:
    with _opened(*args) as (_root, api):
        if api is None:
            raise ValueError("open_program has no program: name a binary, or a program_name")
        yield FlatProgramAPI(Program(api.currentProgram))


def open_program(
    binary_path: str | Path,
    project_location: str | Path | None = None,
    project_name: str | None = None,
    analyze: bool = True,
    language: str | None = None,
    compiler: str | None = None,
    loader: Any = None,
    program_name: str | None = None,
    nested_project_location: bool = True,
) -> AbstractContextManager[FlatProgramAPI]:
    """Open the binary's program in its project, as a context giving Ghidra's flat
    interface for it, as PyGhidra's legacy `open_program` does."""
    warnings.warn(
        "open_program() is deprecated, use open_project() and program_context() or "
        "program_loader() instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    return _open_program(
        binary_path, project_location, project_name, analyze, language, compiler, loader,
        program_name, nested_project_location,
    )  # fmt: skip


def _run_script(
    binary_path: str | Path | None,
    script_path: str | Path,
    project_location: str | Path | None,
    project_name: str | None,
    script_args: Sequence[str] | None,
    analyze: bool,
    lang: str | None,
    compiler: str | None,
    loader: Any,
    program_name: str | None,
    nested: bool,
) -> None:
    with _opened(
        binary_path, project_location, project_name, analyze, lang, compiler, loader,
        program_name, nested,
    ) as (project, api):  # fmt: skip
        state = Headless(
            script_paths=[Path.home() / "ouro_scripts", SHIPPED],
            analysis_enabled=analyze,
            modules=modules(),
            project=project,
        )
        current = None if api is None else Current(api)
        run(state, current, str(Path(script_path).absolute()), list(script_args or ()))


def run_script(
    binary_path: str | Path | None,
    script_path: str | Path,
    project_location: str | Path | None = None,
    project_name: str | None = None,
    script_args: Sequence[str] | None = None,
    verbose: bool = False,
    analyze: bool = True,
    lang: str | None = None,
    compiler: str | None = None,
    loader: Any = None,
    program_name: str | None = None,
    nested_project_location: bool = True,
    *,
    install_dir: Path | None = None,
) -> None:
    """Run a script in Python on the binary's program, or on none, as PyGhidra's legacy
    `run_script` does."""
    warnings.warn(
        "run_script() is deprecated, use open_project() and ghidra_script() instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    _run_script(
        binary_path, script_path, project_location, project_name, script_args, analyze, lang,
        compiler, loader, program_name, nested_project_location,
    )  # fmt: skip


# PyGhidra 3's functions for projects


class LoadException(IOException, java="ghidra.app.util.opinion.LoadException"):
    """A program that could not be loaded, as Ghidra says it."""


class ClosedException(IOException, java="ghidra.util.exception.ClosedException"):
    """A program that is closed already, as Ghidra says it."""


class CancelledException(JavaException, java="ghidra.util.exception.CancelledException"):
    """Work that was cancelled, as Ghidra says it."""

    unsaid = "Operation cancelled"


class _Timed(Monitor):
    """PyGhidra's monitor that is cancelled when it is told to be, or `timeout` seconds after
    it was made."""

    def __init__(self, timeout: int) -> None:
        super().__init__()
        self.deadline = time.monotonic() + timeout
        self.cancelled = False

    def isCancelled(self) -> bool:
        return self.cancelled or time.monotonic() >= self.deadline

    def cancel(self) -> None:
        self.cancelled = True

    def checkCancelled(self) -> None:
        if self.isCancelled():
            raise CancelledException()


# Ghidra's monitor that is never cancelled, one for every caller.
DUMMY = Monitor()


def task_monitor(timeout: int | None = None) -> Monitor:
    """A monitor of work, as PyGhidra 3's `task_monitor` gives one: never cancelled, or else
    cancelled after `timeout` seconds."""
    return DUMMY if timeout is None else _Timed(timeout)


def open_project(path: str | Path, name: str, create: bool = False) -> Project:
    """The project `name` at `path`, made there when it is not and `create` says to, as
    PyGhidra 3's `open_project` gives it."""
    root = Path(path).resolve() / name
    if not (root / MARK).is_file():
        if not create:
            raise FileNotFoundError(f'Project "{name}" not found at "{path}"!')
        make_project(root)
    return Project(root)


def consume_program(
    project: Project, path: str | Path, consumer: object = None
) -> tuple[Program, object]:
    """The program at `path` in the project, opened for `consumer` (a new object when none is
    given), who releases it when done, as PyGhidra 3's `consume_program` gives it. Every
    file of a project of `ouro`'s is a program."""
    if consumer is None:
        consumer = java.Object()
    file = project.getProjectData().getFile(str(path))
    if file is None:
        raise FileNotFoundError(f'"{path}" does not exist in the Project')
    return file.getDomainObject(consumer, True, False, task_monitor()), consumer


@contextmanager
def program_context(project: Project, path: str | Path) -> Generator[Program]:
    """The program at `path` in the project, released when the `with` block ends, as PyGhidra
    3's `program_context` gives it."""
    program, consumer = consume_program(project, path)
    try:
        yield program
    finally:
        program.release(consumer)


@contextmanager
def transaction(program: Program, description: str = "Unnamed Transaction") -> Generator[int]:
    """A transaction on the program for the `with` block, by its number: what is done in it
    is kept when the block ends, and taken back when the block raises, as PyGhidra 3 has it."""
    number = program.startTransaction(description)
    kept = False
    try:
        yield number
        kept = True
    finally:
        program.endTransaction(number, kept)


def analyze(program: Program, monitor: Monitor | None = None) -> str:
    """Analyse the program, in a transaction, until the analysis is done or the monitor is
    cancelled, as PyGhidra 3's `analyze` does; the analysis's log, which `ouro` keeps in the
    program instead (`ouro status`)."""
    if monitor is None:
        monitor = task_monitor()
    with transaction(program, "Analyze"):
        Scheduler(program._inner.analysis).run(stop=monitor.isCancelled)
        if not monitor.isCancelled():
            monitor.cancel()
    return ""


def analysis_properties(program: Program) -> Options:
    """The program's options for Ghidra's analyzers, as PyGhidra 3 gives them."""
    return program.getOptions(Program.ANALYSIS_PROPERTIES)


def program_info(program: Program) -> Options:
    """The program's options of its information, as PyGhidra 3 gives them."""
    return program.getOptions(Program.PROGRAM_INFO)


def ghidra_script(
    path: str | Path,
    project: Project,
    program: Program | None = None,
    script_args: Sequence[str] = (),
    echo_stdout: bool = True,
    echo_stderr: bool = True,
) -> tuple[str, str]:
    """Run a script on the program, or on none, in the project, as PyGhidra 3's
    `ghidra_script` does; what it wrote to each stream, and written there too unless told
    not to be. A script in Java is refused, with the reason."""
    source = Path(path).absolute()
    if not source.exists():
        raise TypeError(f'"{source}" was not found')
    if source.suffix not in (".py", ".java"):
        raise TypeError(f'"{path}" is not a supported GhidraScript')
    state = Headless(
        script_paths=[Path.home() / "ouro_scripts", SHIPPED],
        modules=modules(),
        project=project,
    )
    current = None if program is None else Current(program._inner.api)
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        run(state, current, str(source), list(script_args))
    if echo_stdout:
        sys.stdout.write(out.getvalue())
    if echo_stderr:
        sys.stderr.write(err.getvalue())
    return out.getvalue(), err.getvalue()


def walk_project(
    project: Project,
    callback: Callable[[DomainFile], object],
    start: str | Path = "/",
    file_filter: Callable[[DomainFile], bool] = lambda _file: True,
) -> None:
    """Call `callback` with each program under the folder `start` that `file_filter` takes,
    in the order Ghidra walks them, as PyGhidra 3's `walk_project` does."""
    folder = project.getProjectData().getFolder(str(start))
    if folder is None:
        raise FileNotFoundError(f'Starting folder "{start}" does not exist in the Project')
    for file in descendant_files(folder):
        if file_filter(file):
            callback(file)


def walk_programs(
    project: Project,
    callback: Callable[[DomainFile, Program], object],
    start: str | Path = "/",
    program_filter: Callable[[DomainFile, Program], bool] = lambda _file, _program: True,
) -> None:
    """Call `callback` with each program under the folder `start`, opened, that
    `program_filter` takes, as PyGhidra 3's `walk_programs` does. Every file of a project of
    `ouro`'s is a program, so none is passed over."""

    def each(file: DomainFile) -> None:
        with program_context(project, file.getPathname()) as program:
            if program_filter(file, program):
                callback(file, program)

    walk_project(project, each, start=start)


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
        self._opened().consumers.append(self._consumer)

    def _opened(self) -> Opened:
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
            self._opened().consumers.append(consumer)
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
        self._opened().save_as(file, self._program)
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
        self._language: str | None = None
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
        self._language = None if language is None else str(language)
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
        words += _language(self._language, self._compiler)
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
        os.replace(saved.with_suffix(""), work / name)
        os.replace(saved, work / saved.name)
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


# What a script imports as `pyghidra`

PUBLIC = [
    "DeferredPyGhidraLauncher",
    "GuiPyGhidraLauncher",
    "HeadlessPyGhidraLauncher",
    "ProgramTypeError",
    "analysis_properties",
    "analyze",
    "consume_program",
    "debug_callback",
    "get_current_interpreter",
    "ghidra_script",
    "open_program",
    "open_project",
    "program_context",
    "program_info",
    "program_loader",
    "run_script",
    "start",
    "started",
    "task_monitor",
    "transaction",
    "walk_programs",
    "walk_project",
]
LAUNCHERS = [
    "PyGhidraLauncher",
    "HeadlessPyGhidraLauncher",
    "DeferredPyGhidraLauncher",
    "GuiPyGhidraLauncher",
]


def _missing(name: str) -> Any:
    if name in NOT_HERE:
        raise AttributeError(f"pyghidra.{name}: {NOT_HERE[name]}")
    raise AttributeError(f"module 'pyghidra' has no attribute '{name}'")


@cache
def modules() -> dict[str, ModuleType]:
    """The modules a script or program imports as PyGhidra's: `pyghidra` and
    `pyghidra.launcher`, one of each for the life of the process, as PyGhidra's are."""
    package = ModuleType("pyghidra", __doc__)
    launcher = ModuleType("pyghidra.launcher")
    package.__dict__.update(
        {name: globals()[name] for name in PUBLIC},
        __version__=__version__,
        __all__=list(PUBLIC),
        __path__=[],
        __getattr__=_missing,
        launcher=launcher,
    )
    launcher.__dict__.update({name: globals()[name] for name in LAUNCHERS})
    return {"pyghidra": package, "pyghidra.launcher": launcher}


# PyGhidra's command line


class _Words(argparse.Namespace):
    """What the command line says, with the binary and the script found as PyGhidra finds
    them among the words that are not options."""

    def __init__(self) -> None:
        super().__init__()
        self.binary_path: Path | None = None
        self.script_path: Path | None = None
        self.script_args: list[str] = []
        self.missing: list[str] = []
        self.valid = True


class _Paths(argparse.Action):
    """The words that are not options: an optional binary, then a script ending in `.py`,
    then what is the script's. A binary must come before the script, and each of the two
    must be there."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        assert isinstance(namespace, _Words)
        words = list(values)
        while words and namespace.script_path is None:
            path = Path(words.pop(0))
            if not path.exists():
                namespace.missing.append(str(path))
                namespace.valid = False
            if path.suffix == ".py":
                namespace.script_path = path
            elif namespace.binary_path is None:
                namespace.binary_path = path
                # A second binary is not taken: the word after the binary is the script.
                namespace.valid &= not words or words[0].endswith(".py")
        namespace.script_args += words


class _Rest(argparse.Action):
    """The words argparse leaves after the two above, kept as they are for the script (when
    there is one), as PyGhidra keeps them."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        assert isinstance(namespace, _Words)
        namespace.script_args += values


def parser(prog: str) -> argparse.ArgumentParser:
    made = argparse.ArgumentParser(
        prog=prog,
        description="PyGhidra's command line: run a script in Python on a binary's program, "
        "or on none, or open Python's console on it.",
    )
    made.add_argument("-v", "--verbose", action="store_true", help="taken: " + NO_JAVA)
    made.add_argument("-d", "--debug", action="store_true", help="log `pyghidra` at DEBUG")
    made.add_argument("-g", "--gui", action="store_true", help="refused: " + GUI)
    made.add_argument(
        "--install-dir", type=Path, metavar="", help="taken: ouro needs no Ghidra install"
    )
    made.add_argument(
        "--skip-analysis", action="store_true", help="the program imported is not analysed"
    )
    made.add_argument("binary_path", action=_Paths, nargs="*", help="a binary, which is optional")
    made.add_argument(
        "script_path",
        action=_Paths,
        nargs="*",
        help="a script in Python, ending in .py; with none, Python's console",
    )
    made.add_argument("--project-name", metavar="name", help="the project's name")
    made.add_argument("--project-path", type=Path, metavar="path", help="the project's location")
    made.add_argument("-D", dest="java_d", action="append", default=[], metavar="", help=NO_JAVA)
    made.add_argument("-X", dest="java_x", action="append", default=[], metavar="", help=NO_JAVA)
    made.add_argument(
        "script_args", action=_Rest, nargs=argparse.REMAINDER, help="the script's arguments"
    )
    return made


def _console(api: Flat | None, project: Project | None) -> None:
    state = Headless(script_paths=[Path.home() / "ouro_scripts", SHIPPED], project=project)
    shell = Script(state, None if api is None else Current(api), Path("pyghidra"), ())
    banner = "Python Interpreter for ouro, with Ghidra's script names\n"
    banner += f"Python {sys.version} on {sys.platform}"
    try:
        with importable(modules()):
            code.interact(banner=banner, local=shell.namespace(), exitmsg="")
    finally:
        shell.release()


def _go(args: _Words) -> None:
    """What the command line asks for: its script, or else Python's console, on the
    binary's program or on none."""
    analyze = not args.skip_analysis
    location, name = args.project_path, args.project_name
    if args.script_path is not None:
        _run_script(
            args.binary_path, args.script_path, location, name, args.script_args, analyze,
            None, None, None, None, True,
        )  # fmt: skip
        return
    if args.binary_path is None:
        _console(None, None)
        return
    opened = _opened(args.binary_path, location, name, analyze, None, None, None, None, True)
    with opened as (project, api):
        _console(api, project)


def main(argv: Sequence[str], prog: str = "ouro pyghidra") -> int:
    made = parser(prog)
    args = made.parse_args(argv, namespace=_Words())
    if not args.valid:
        made.print_usage(sys.stderr)
        missing = f": there is no {', '.join(args.missing)}" if args.missing else ""
        print(f"{prog}: the binary comes before the script, one of each{missing}", file=sys.stderr)
        return 2
    if args.gui:
        print(f"{prog}: -g: {GUI}", file=sys.stderr)
        return 2
    if args.debug:
        logging.getLogger("pyghidra").setLevel(logging.DEBUG)
    if args.java_d or args.java_x:
        given = " ".join(
            [*(f"-D{one}" for one in args.java_d), *(f"-X{one}" for one in args.java_x)]
        )
        print(f"{prog}: {given} are for Java, and {NO_JAVA}", file=sys.stderr)
    try:
        _go(args)
    except KeyboardInterrupt:
        return INTERRUPTED
    return 0


def launch(argv: Sequence[str], prog: str = "pyghidraRun") -> int:
    """Ghidra's `pyghidraRun`: with `-H` (`--headless`), Ghidra's `analyzeHeadless` with
    scripts in Python, which is `ouro headless`; without it, Ghidra's window, refused."""
    flags = {"-H", "--headless", "--console", "--dev"}
    if not {"-H", "--headless"} & set(argv):
        print(f"{prog}: without -H it opens {GUI}", file=sys.stderr)
        return 2
    return headless.main([word for word in argv if word not in flags], prog, modules())
