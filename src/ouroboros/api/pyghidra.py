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
import logging
import sys
import warnings
from collections.abc import Callable, Generator, Sequence
from contextlib import AbstractContextManager, contextmanager
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

from ouroboros.analysis.scheduler import Scheduler
from ouroboros.api import headless, objects
from ouroboros.api.flat import FlatProgramAPI as Flat
from ouroboros.api.script import FIRST_SCRIPT, SHIPPED, Current, Headless, Script, run
from ouroboros.sleigh.specs import all_languages

# The PyGhidra whose behaviour this follows.
__version__ = "3.2.0"

INTERRUPTED = 130
NO_JAVA = "ouro has no Java machine"
# What PyGhidra has that is not here, and why.
NOT_HERE = {
    "open_project": "PyGhidra 3's project functions are not in ouro yet; open_program and "
    "run_script are",
    "consume_program": "PyGhidra 3's project functions are not in ouro yet",
    "program_context": "PyGhidra 3's project functions are not in ouro yet",
    "analyze": "PyGhidra 3's project functions are not in ouro yet",
    "ghidra_script": "PyGhidra 3's project functions are not in ouro yet; run_script is",
    "transaction": "PyGhidra 3's project functions are not in ouro yet",
    "analysis_properties": "PyGhidra 3's project functions are not in ouro yet",
    "program_info": "PyGhidra 3's project functions are not in ouro yet",
    "program_loader": "PyGhidra 3's project functions are not in ouro yet",
    "task_monitor": "PyGhidra 3's project functions are not in ouro yet",
    "walk_project": "PyGhidra 3's project functions are not in ouro yet",
    "walk_programs": "PyGhidra 3's project functions are not in ouro yet",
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
    if package != "ghidra.app.util.opinion" or name not in headless.LOADERS:
        known = ", ".join(f"ghidra.app.util.opinion.{one}" for one in headless.LOADERS)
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
    made, spelled = headless.parser("pyghidra")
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
) -> Generator[tuple[Path | None, Flat | None]]:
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
    saved = None if program_name is None else root / f"{program_name}{headless.SUFFIX}"
    if saved is not None and not saved.is_file() and binary is not None:
        _import(location, name, binary, program_name or binary.name, chosen, language, compiler)
    elif not (root / headless.MARK).is_file():
        headless.make_project(root)
    api = Flat(saved) if saved is not None and saved.is_file() else None
    try:
        if api is not None and analyze:
            Scheduler(api.analysis).run()
        yield root, api
    finally:
        if api is not None:
            api.close()


@contextmanager
def _open_program(*args: Any) -> Generator[objects.FlatProgramAPI]:
    with _opened(*args) as (_root, api):
        if api is None:
            raise ValueError("open_program has no program: name a binary, or a program_name")
        yield objects.FlatProgramAPI(objects.Program(api.currentProgram))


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
) -> AbstractContextManager[objects.FlatProgramAPI]:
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
    ) as (root, api):  # fmt: skip
        state = Headless(
            script_paths=[Path.home() / "ouro_scripts", SHIPPED],
            root=root,
            analysis_enabled=analyze,
            modules=modules(),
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


# What a script imports as `pyghidra`

PUBLIC = [
    "DeferredPyGhidraLauncher",
    "GuiPyGhidraLauncher",
    "HeadlessPyGhidraLauncher",
    "ProgramTypeError",
    "debug_callback",
    "get_current_interpreter",
    "open_program",
    "run_script",
    "start",
    "started",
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


def _console(api: Flat | None, root: Path | None) -> None:
    state = Headless(script_paths=[Path.home() / "ouro_scripts", SHIPPED], root=root)
    shell = Script(state, None if api is None else Current(api), Path("pyghidra"), ())
    banner = "Python Interpreter for ouro, with Ghidra's script names\n"
    banner += f"Python {sys.version} on {sys.platform}"
    try:
        with objects.importable(modules()):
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
    with opened as (root, api):
        _console(api, root)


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
