"""PyGhidra's `pyghidra`, so that a program or script written for PyGhidra runs unchanged.

A program written for PyGhidra imports `pyghidra`, starts it, and opens a program with it;
a script that PyGhidra runs may import it too. Both find here what PyGhidra 3.2 gives:

- `start` and the launchers. They have no Java to start: they keep what they are given for
  Java and use none of it, and Ghidra's names are there for a script all the same.
- `open_program` and `run_script`, on `ouro headless`'s projects: Ghidra's project of a
  location and a name is the folder `<location>/<name>`, and a program in its top folder is
  imported by `ouro headless` when it is not there.
- `program_loader`, which loads a program into a project (`api/program_loader.py`).

`modules()` is what a script imports as `pyghidra`. What PyGhidra has and this does not is
refused by name, with the reason (`NOT_HERE`).
"""

from __future__ import annotations

import io
import sys
import time
import warnings
from collections.abc import Callable, Generator, Sequence
from contextlib import AbstractContextManager, contextmanager, redirect_stderr, redirect_stdout
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

from ouroboros.analysis.scheduler import Scheduler
from ouroboros.api import headless, java
from ouroboros.api.flat import FlatProgramAPI as Flat
from ouroboros.api.flat import Monitor
from ouroboros.api.ghidra.objects import FlatProgramAPI
from ouroboros.api.ghidra.program import Options, Program
from ouroboros.api.headless_options import LOADERS
from ouroboros.api.headless_options import parser as parser_of_headless
from ouroboros.api.java import (
    JavaException,
)
from ouroboros.api.program_loader import language_of, program_loader
from ouroboros.api.project import (
    MARK,
    SUFFIX,
    DomainFile,
    Project,
    descendant_files,
    make_project,
)
from ouroboros.api.script import FIRST_SCRIPT, SHIPPED, Current, Headless, Script, run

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
        # opened_program has given up already when there is neither a binary nor a location.
        assert binary is not None
        location = binary.parent
    if not project_name:
        if binary is None:
            raise ValueError("a project's name is needed when no binary is given")
        project_name = f"{binary.name}_ghidra"
    if nested:
        location /= project_name
    return location, project_name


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
    words += language_of(language, compiler)
    made, spelled = parser_of_headless("pyghidra")
    imported = headless.Run(made.parse_args(spelled.words(words)), named=program_name)
    if imported.go() != 0:
        problem = imported.problems[-1] if imported.problems else "it was not imported"
        # PyGhidra's classes: a value error when it was given a language, else a run-time one.
        failed = ValueError if language is not None else RuntimeError
        raise failed(f"ouro failed to import '{binary}': {problem}")


@contextmanager
def opened_program(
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
    with opened_program(*args) as (_root, api):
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


def run_on(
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
    with opened_program(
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
    run_on(
        binary_path, script_path, project_location, project_name, script_args, analyze, lang,
        compiler, loader, program_name, nested_project_location,
    )  # fmt: skip


# PyGhidra 3's functions for projects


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


# What a script imports as `pyghidra`

__all__ = [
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
        {name: globals()[name] for name in __all__},
        __version__=__version__,
        __all__=list(__all__),
        __path__=[],
        __getattr__=_missing,
        launcher=launcher,
    )
    launcher.__dict__.update({name: globals()[name] for name in LAUNCHERS})
    return {"pyghidra": package, "pyghidra.launcher": launcher}
