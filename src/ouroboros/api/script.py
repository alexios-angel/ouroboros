"""Scripts that `ouro headless` runs, with the names Ghidra's scripts use.

A script is a Python file. It runs with the names of Ghidra's `GhidraScript` and
`HeadlessScript` in its namespace, beside those of the flat interface
(`api/flat.py`): `currentProgram`, `currentAddress`, `monitor`, `println`,
`printf`, `printerr`, `getScriptArgs`, `runScript`, the `askXxx` methods and the
headless methods. These take and give Ghidra's objects (`api/ghidra/objects.py`), and the
script may import Ghidra's classes from Ghidra's packages. A script that `ouro`
ships asks for the flat interface itself through `running()`, so that ruff and ty
can check it.

An `askXxx` method takes the script's next argument, when the script was given
any, and otherwise the value that its parameters, joined by one space, name in
`<Script>.properties`, as Ghidra's headless analyzer does. Nobody is asked
anything: a value that is not there is an error that says where to put it.

`println` writes to the standard output, and to the script log with the
script's name in front; Python's own `print` writes to the standard output only.

A script runs as PyGhidra runs one: as the program `__main__`, with its path and
its arguments in `sys.argv` and its folder first in `sys.path`; `this` is the
script itself, and a name it has not set is read as one of its beans
(`scriptName` for `getScriptName()`) before it is read as Python's own.
"""

from __future__ import annotations

import inspect
import sys
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import Enum
from importlib.resources import as_file, files
from importlib.resources.abc import Traversable
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple, TextIO, TypeVar

from lark import Token, Transformer, v_args

from ouroboros.api.flat import FlatProgramAPI, Monitor, Program
from ouroboros.api.ghidra.beans import bean
from ouroboros.api.ghidra.objects import REFERENCE_METHODS, GhidraState, Objects, importable
from ouroboros.api.java import IllegalArgumentException
from ouroboros.api.project import DomainFile, DomainFolder, Project, ProjectData
from ouroboros.core.grammar import Grammar
from ouroboros.sleigh.specs import all_languages

T = TypeVar("T")

# The scripts `ouro` ships, searched after the folders a run names.
# Read as the package's data, so that they are there in the zipapp too.
SHIPPED = files("ouroboros.api").joinpath("scripts")


class ScriptError(Exception):
    """A script that cannot be found, or that asked for what nobody gave it."""


class HeadlessContinuationOption(Enum):
    """What becomes of a program once a script has run: whether the work on it goes on,
    and whether it is kept."""

    ABORT = "ABORT"
    ABORT_AND_DELETE = "ABORT_AND_DELETE"
    CONTINUE_THEN_DELETE = "CONTINUE_THEN_DELETE"
    CONTINUE = "CONTINUE"

    @property
    def aborts(self) -> bool:
        return self in (
            HeadlessContinuationOption.ABORT,
            HeadlessContinuationOption.ABORT_AND_DELETE,
        )

    @property
    def deletes(self) -> bool:
        return self in (
            HeadlessContinuationOption.ABORT_AND_DELETE,
            HeadlessContinuationOption.CONTINUE_THEN_DELETE,
        )

    def then(self, later: HeadlessContinuationOption) -> HeadlessContinuationOption:
        """What this option and a later script's come to, by Ghidra's table."""
        if self.aborts:
            return self
        if self is HeadlessContinuationOption.CONTINUE_THEN_DELETE:
            return HeadlessContinuationOption.ABORT_AND_DELETE if later.aborts else self
        return later


class LanguageCompilerSpecPair(NamedTuple):
    """A processor language and one of its compiler specifications, by Ghidra's ids."""

    languageID: str
    compilerSpecID: str


@dataclass
class Headless:
    """What one run of `ouro headless` shares with every script it runs."""

    script_paths: list[Traversable]
    properties_paths: list[Path] = field(default_factory=list)
    importing: bool = False
    analysis_enabled: bool = True
    # Where imports are saved instead of the folder the command line named.
    import_directory: str | None = None
    stored: dict[str, object] = field(default_factory=dict)
    script_log: TextIO | None = None
    # Modules a script imports besides Ghidra's and JPype's, by name: PyGhidra's `pyghidra`,
    # which the commands above this module give.
    modules: dict[str, ModuleType] = field(default_factory=dict)
    # The project as Ghidra's `Project` (`api/project.py`), when the run gives scripts one.
    project: Project | None = None

    def write(self, text: str, logged: str, error: bool = False) -> None:
        (sys.stderr if error else sys.stdout).write(text)
        if self.script_log is not None:
            self.script_log.write(logged)
            self.script_log.flush()


@dataclass
class Current:
    """The program scripts are run on, and what has been decided of it."""

    api: FlatProgramAPI
    option: HeadlessContinuationOption = HeadlessContinuationOption.CONTINUE
    # When the program's analysis has to stop, from when it began.
    deadline: float | None = None
    timed_out: bool = False


@v_args(inline=True)
class _Pairs(Transformer[Token, Any]):
    def start(self, *pairs: tuple[str, str]) -> dict[str, str]:
        return dict(pairs)

    def pair(self, key: str, value: Token | None) -> tuple[str, str]:
        return key, str(value or "")

    def key(self, *words: Token) -> str:
        # The parameters of an `askXxx`, which it joins by one space.
        return " ".join(words)


# A `.properties` file as Ghidra's headless analyzer reads one: `<parameters> = <value>`
# a line, and a line whose first mark is `#` or `!` is a comment.
_PROPERTIES = Grammar(
    r"""
    start: (_line _NL | _NL)* _line?
    _line: _BLANK? (pair | _COMMENT) | _BLANK
    pair: key _EQUALS [VALUE] _BLANK?
    key: FIRST (_BLANK WORD)*
    FIRST: /[^\s=#!][^\s=]*/
    WORD: /[^\s=]+/
    VALUE: /\S(?:[^\n]*\S)?/
    _EQUALS.2: /[ \t]*=[ \t]*/
    _COMMENT: /[#!][^\n]*/
    _NL: "\n"
    %import ouro.BLANK -> _BLANK
    """,
    transformer=_Pairs(),
)


@v_args(inline=True)
class _Choices(Transformer[Token, Any]):
    def start(self, *choices: Token) -> list[str]:
        return [str(choice) for choice in choices]


# The answer to `askChoices`: the choices between `;`, in quotes or not.
_CHOICES = Grammar(
    r"""
    start: _QUOTE? CHOICE (";" CHOICE)* _QUOTE?
    CHOICE: /[^;"]+/
    _QUOTE: "\""
    """,
    transformer=_Choices(),
)


def read_properties(text: str) -> dict[str, str]:
    """The values of a `.properties` file, by the parameters that name them."""
    return _PROPERTIES.parse(text)


def _key(*parameters: str) -> str:
    # Spaces around each parameter are not part of the name, as Ghidra has it.
    return " ".join(parameter.strip() for parameter in parameters)


def _whole(text: str) -> int:
    """A whole number as Python writes one: decimal, or with `0x`, `0o` or `0b`."""
    try:
        return int(text, 0)
    except ValueError:
        return int(text)


def _true(text: str) -> bool:
    folded = text.lower()
    if folded not in ("true", "false"):
        raise ValueError("the answer is true or false")
    return folded == "true"


def find(name: str, folders: Sequence[Traversable]) -> Traversable:
    """The script `name`, which carries its extension, in the first folder that has it."""
    given = Path(name)
    if given.suffix.lower() == ".java":
        raise ScriptError(f"{name} is a Java script; ouro runs scripts written in Python")
    if given.suffix != ".py":
        raise ScriptError(f"a script is named with its extension, as {given.stem}.py")
    if len(given.parts) > 1:
        # Ghidra takes a name only; a path to the script is taken here as well.
        if given.is_file():
            return given
        raise ScriptError(f"no script {name}")
    for folder in folders:
        if folder.joinpath(name).is_file():
            return folder.joinpath(name)
    raise ScriptError(f"no script {name} in {'; '.join(str(folder) for folder in folders)}")


_RUNNING: ContextVar[Script] = ContextVar("running")


def running() -> Script:
    """The script being run, for a script that names what it uses."""
    return _RUNNING.get()


# The first script whose names were made in this process. PyGhidra keeps the first of its
# scripts as the one `get_current_interpreter` gives when there is no window, for the life of
# the process.
FIRST_SCRIPT: list[This] = []


def _methods(owner: object, leave: frozenset[str] = frozenset()) -> dict[str, Callable[..., Any]]:
    """The methods of `owner` that a script calls by name: those whose names begin with a
    small letter, as Ghidra's do."""
    kind = type(owner)
    return {
        name: getattr(owner, name)
        for name in dir(kind)
        if name[:1].islower() and name not in leave and callable(getattr(kind, name, None))
    }


def _bare(method: Callable[..., Any]) -> bool:
    """Whether `method` is called with nothing, as a bean's getter is."""
    try:
        inspect.signature(method).bind()
    except (TypeError, ValueError):
        return False
    return True


class Names(dict[str, Any]):
    """A script's globals, as PyGhidra gives them: a name the script has not set is read
    as one of the script's beans (`scriptName` for `getScriptName()`), and else as one of
    Python's own."""

    def __missing__(self, name: str) -> Any:
        for prefix in ("get", "is"):
            method = dict.get(self, prefix + bean(name))
            if callable(method) and _bare(method):
                return method()
        raise KeyError(name)


class This:
    """The script itself, as PyGhidra gives it to the script (`this`): what it reads is
    what the script's names are."""

    def __init__(self, names: Names) -> None:
        self._names = names

    def __getattr__(self, name: str) -> Any:
        try:
            return self._names[name]
        except KeyError:
            raise AttributeError(name) from None

    def __str__(self) -> str:
        return self._names["getScriptName"]()


@contextmanager
def _as_program(path: Path, args: Sequence[str]) -> Generator[None]:
    """`sys.argv`, `sys.path` and the main module as a script run as a program sees them: its
    path and its arguments, its folder first, and one that no `python -m` names, which
    `argparse` would take for the program's name."""
    folder, argv, main = str(path.parent), sys.argv, sys.modules["__main__"]
    sys.argv = [str(path), *args]
    sys.path.insert(0, folder)
    sys.modules["__main__"] = ModuleType("__main__")
    try:
        yield
    finally:
        sys.modules["__main__"] = main
        sys.argv = argv
        sys.path.remove(folder)


class Script:
    """One script being run, and the names of Ghidra's script classes for it."""

    def __init__(
        self, headless: Headless, current: Current | None, path: Path, args: Sequence[str]
    ) -> None:
        self.headless, self.current, self.path = headless, current, path
        self.args = list(args)
        self.used = 0
        # What this script has said becomes of the program; None when it said nothing.
        self.own: HeadlessContinuationOption | None = None
        self._properties: dict[str, str] | None = None
        self._opened: list[FlatProgramAPI] = []
        # The script as its `this` names it, once its names are made.
        self.this: This | None = None

    @property
    def api(self) -> FlatProgramAPI:
        if self.current is None:
            raise ScriptError(f"{self.path.name} needs a program, and this run has none")
        return self.current.api

    @property
    def currentProgram(self) -> Program | None:
        return None if self.current is None else self.current.api.currentProgram

    @property
    def monitor(self) -> Monitor:
        return Monitor() if self.current is None else self.current.api.monitor

    def namespace(self) -> Names:
        """What the script sees: the flat interface for its program and these methods,
        taking and giving Ghidra's objects, and the variables Ghidra gives a script."""
        made = Objects(self.currentProgram)
        names = Names(__name__="__main__", __file__=str(self.path), __doc__=None)
        if self.current is not None:
            for name, method in _methods(self.current.api, frozenset({"close"})).items():
                names[name] = made.method(name, method)
            names["toAddr"] = made.toAddr
            for name in REFERENCE_METHODS:
                names[name] = getattr(made, name)
        else:
            # Ghidra's script with no program has the method all the same, giving null.
            names["getCurrentProgram"] = lambda: None
        for name, method in _methods(self, frozenset({"namespace", "release"})).items():
            names[name] = made.method(name, method, unwrap=False)
        state = GhidraState(made.program, self.headless.project)
        names.update(
            currentProgram=made.program,
            currentAddress=state.getCurrentAddress(),
            currentLocation=state.getCurrentLocation(),
            currentSelection=None,
            currentHighlight=None,
            getState=lambda: state,
            monitor=self.monitor,
            HeadlessContinuationOption=HeadlessContinuationOption,
            script=self,
        )
        names["this"] = This(names)
        names["__this__"] = names["this"]
        self.this = names["this"]
        if not FIRST_SCRIPT:
            FIRST_SCRIPT.append(self.this)
        return names

    def release(self) -> None:
        """Close what the script opened and did not close."""
        for api in self._opened:
            api.close()
        self._opened.clear()

    # Output

    def println(self, message: object = "") -> None:
        self.headless.write(f"{message}\n", f"{self.path.name}> {message}\n")

    def printf(self, message: str, *args: object) -> None:
        """`message` formatted as Python's `%` does, with no line end added."""
        text = message % args if args else message
        self.headless.write(text, text)

    def printerr(self, message: object) -> None:
        self.headless.write(f"{message}\n", f"{self.path.name}> {message}\n", error=True)

    # The script itself

    def getScriptArgs(self) -> list[str]:
        return list(self.args)

    def getScriptName(self) -> str:
        return self.path.name

    def getSourceFile(self) -> Path:
        return self.path

    def isRunningHeadless(self) -> bool:
        return True

    def getProjectRootFolder(self) -> DomainFolder | None:
        project = self.headless.project
        return None if project is None else project.getProjectData().getRootFolder()

    def runScript(self, scriptName: str, scriptArguments: Sequence[str] = ()) -> None:
        """Run another script on the same program. What it says becomes of the program
        counts once this script ends."""
        run(self.headless, self.current, scriptName, scriptArguments, parent=self)

    # Asking

    def _properties_of(self) -> dict[str, str]:
        if self._properties is None:
            name = f"{self.path.stem}.properties"
            folders = [*self.headless.properties_paths, self.path.parent]
            found = next((folder / name for folder in folders if (folder / name).is_file()), None)
            self._properties = {} if found is None else read_properties(found.read_text("utf-8"))
        return self._properties

    def _ask(self, key: str, read: Callable[[str], T], default: str | None = None) -> T:
        if self.args:
            if self.used >= len(self.args):
                raise IndexError(
                    f"{self.path.name} asked for {key!r} after using all"
                    f" {len(self.args)} of its arguments"
                )
            value: str | None = self.args[self.used]
            self.used += 1
        else:
            value = self._properties_of().get(key)
            if value is None and default:
                value = default
        if value is None:
            raise ScriptError(
                f"{self.path.name} asks for {key!r}: give it as an argument of the script,"
                f" or as a line `{key} = <value>` in {self.path.stem}.properties"
            )
        try:
            return read(value)
        except (ValueError, KeyError) as problem:
            raise ScriptError(
                f"{self.path.name} asks for {key!r}; {value!r} will not do: {problem}"
            ) from None

    def askString(self, title: str, message: str, defaultValue: str | None = None) -> str:
        return self._ask(_key(title, message), str, defaultValue)

    def askInt(self, title: str, message: str) -> int:
        return self._ask(_key(title, message), _whole)

    def askLong(self, title: str, message: str) -> int:
        return self._ask(_key(title, message), _whole)

    def askDouble(self, title: str, message: str) -> float:
        return self._ask(_key(title, message), float)

    def askYesNo(self, title: str, question: str) -> bool:
        return self._ask(_key(title, question), _true)

    def askAddress(self, title: str, message: str, defaultValue: str | None = None) -> int:
        """An address, read by `parseAddress`."""
        return self._ask(_key(title, message), self.parseAddress, defaultValue)

    def parseAddress(self, val: str) -> int:
        """`val` read as the program's address factory reads an address (`10000`, `0x10000`,
        `ram:10000`), and refused as Ghidra refuses it. With no program, where Ghidra has
        no address, it is read as a number in hexadecimal."""
        program = Objects(self.currentProgram).program
        if program is None:
            return int(val, 16)
        found = program.getAddressFactory().getAddress(val)
        if found is None:
            raise IllegalArgumentException(f"Invalid address {val}")
        return found

    def askBytes(self, title: str, message: str) -> bytes:
        """Bytes in hexadecimal, as `AA BB CC` or `AABBCC`."""
        return self._ask(_key(title, message), bytes.fromhex)

    def askFile(self, title: str, approveButtonText: str) -> Path:
        return self._ask(_key(title, approveButtonText), Path)

    def askDirectory(self, title: str, approveButtonText: str) -> Path:
        def directory(text: str) -> Path:
            if not Path(text).is_dir():
                raise ValueError("it is not a folder")
            return Path(text)

        return self._ask(_key(title, approveButtonText), directory)

    def askLanguage(self, title: str, approveButtonText: str) -> LanguageCompilerSpecPair:
        """A language by its id, with a compiler specification after a further colon, or
        else the language's first."""

        def language(text: str) -> LanguageCompilerSpecPair:
            for known in all_languages():
                compilers = [compiler["id"] for compiler in known["compilers"]]
                if text == known["id"] and compilers:
                    return LanguageCompilerSpecPair(text, compilers[0])
                for compiler in compilers:
                    if text == f"{known['id']}:{compiler}":
                        return LanguageCompilerSpecPair(known["id"], compiler)
            raise ValueError("no such language and compiler")

        return self._ask(_key(title, approveButtonText), language)

    def _project_data(self) -> ProjectData:
        if self.headless.project is None:
            raise ValueError("this run has no project")
        return self.headless.project.getProjectData()

    def askProjectFolder(self, title: str) -> DomainFolder:
        """A folder of the project, named from its top as Ghidra reads it."""

        def folder(text: str) -> DomainFolder:
            path = text if text.startswith("/") else "/" + text
            found = self._project_data().getFolder(path)
            if found is None:
                raise ValueError(f"Invalid DomainFolder: {path}")
            return found

        return self._ask(_key(title), folder)

    def askDomainFile(self, title: str) -> DomainFile:
        """A program of the project, named from its top as Ghidra reads it."""

        def program(text: str) -> DomainFile:
            path = text if text.startswith("/") else "/" + text
            found = self._project_data().getFile(path)
            if found is None:
                raise ValueError(f"Invalid DomainFile: {path}")
            return found

        return self._ask(_key(title), program)

    def askProgram(self, title: str) -> Program:
        """Another program of the project, opened until the script ends."""
        file = self.askDomainFile(title)
        opened = FlatProgramAPI(file.file())
        opened.currentProgram.file = file
        self._opened.append(opened)
        return opened.currentProgram

    def askChoice(
        self, title: str, message: str, choices: Sequence[T], defaultValue: T | None = None
    ) -> T:
        def choice(text: str) -> T:
            for one in choices:
                if str(one) == text:
                    return one
            raise ValueError(f"the choices are {', '.join(map(str, choices))}")

        return self._ask(_key(title, message), choice)

    def askChoices(
        self,
        title: str,
        message: str,
        choices: Sequence[T],
        choiceLabels: Sequence[str] | None = None,
    ) -> list[T]:
        """Several of the choices, between `;`, each by its label or as it prints."""
        labels = [str(one) for one in choices] if choiceLabels is None else list(choiceLabels)

        def chosen(text: str) -> list[T]:
            picked = []
            for name in _CHOICES.parse(text):
                if name not in labels:
                    raise ValueError(f"the choices are {', '.join(labels)}")
                picked.append(choices[labels.index(name)])
            return picked

        return self._ask(_key(title, message), chosen)

    # Headless control, after `HeadlessScript`

    def storeHeadlessValue(self, key: str, value: object) -> None:
        self.headless.stored[key] = value

    def getStoredHeadlessValue(self, key: str) -> object:
        return self.headless.stored.get(key)

    def headlessStorageContainsKey(self, key: str) -> bool:
        return key in self.headless.stored

    def setHeadlessContinuationOption(self, option: HeadlessContinuationOption) -> None:
        """What becomes of the program; it takes effect once this script ends."""
        self.own = option

    def getHeadlessContinuationOption(self) -> HeadlessContinuationOption:
        return self.own or HeadlessContinuationOption.CONTINUE

    def enableHeadlessAnalysis(self, b: bool) -> None:
        """Analysis on or off for this program and the ones after it; a script that
        turns it off runs before the analysis, as a pre-script."""
        self.headless.analysis_enabled = b

    def isHeadlessAnalysisEnabled(self) -> bool:
        return self.headless.analysis_enabled

    def isImporting(self) -> bool:
        return self.headless.importing

    def setHeadlessImportDirectory(self, importDir: str | None) -> None:
        """Where in the project imports are saved from now on, from its top; None goes
        back to the folder the command line named. It means nothing in -process mode."""
        self.headless.import_directory = importDir

    def analysisTimeoutOccurred(self) -> bool:
        return self.current is not None and self.current.timed_out

    def getHeadlessAnalysisTimeoutStatus(self) -> bool:
        return self.analysisTimeoutOccurred()


def run(
    headless: Headless,
    current: Current | None,
    name: str,
    args: Sequence[str] = (),
    parent: Script | None = None,
) -> Script:
    """Run the script `name` on the current program, or on none."""
    # A shipped script is a file of its own only while it runs, when ouro is a zipapp.
    with as_file(find(name, headless.script_paths)) as path:
        script = Script(headless, current, path, args)
        token = _RUNNING.set(script)
        try:
            with importable(headless.modules), _as_program(path, args):
                code = compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
                exec(code, script.namespace())
        finally:
            _RUNNING.reset(token)
            script.release()
    if script.own is not None:
        if parent is not None:
            parent.own = (parent.own or HeadlessContinuationOption.CONTINUE).then(script.own)
        elif current is not None:
            current.option = current.option.then(script.own)
    return script
