"""`ouro headless`, after Ghidra's `analyzeHeadless`, on `ouro`'s projects.

    ouro headless <location> <name>[/<folder>] [-import <file or folder>...]
        [-process [<pattern>]] [-preScript <Name.py> [<arg>...]] [-postScript ...] ...

It takes Ghidra's options as Ghidra spells them, in any case, and each also as
`ouro` spells its own (`-preScript` and `--pre-script`), so a command line
written for Ghidra works with the program's name changed. `ouro` run under the
name `analyzeHeadless`, or as `ouro ghidra analyzeHeadless`, is this command.

A project is the folder `<location>/<name>`, marked by a file `.ouro-project`;
its folders are folders. A program in it is a copy of its bytes, written
without the execute bit, and its `.ouro` file beside them, which names the bytes
relative to itself, so a project can be moved or copied whole.

A program being imported is made and worked on in the project's `.work` folder,
and moved into place once its scripts and analysis are done; one being processed
is worked on as a copy there, which takes the place of the program at the end.
So a project never holds half of anything, and a program a script throws away
was never changed. Nothing imported is ever run.
"""

from __future__ import annotations

import argparse
import fnmatch
import glob
import json
import math
import os
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import time
import traceback
import zipfile
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import closing, contextmanager
from importlib.resources import files
from pathlib import Path, PurePosixPath
from string import Template
from types import ModuleType
from typing import IO, Any, TextIO

from lark import LarkError, Token, Transformer, v_args

from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.api.flat import FlatProgramAPI
from ouroboros.api.libraries import READERS, Libraries, Loaded
from ouroboros.api.libraries import Settings as LibrarySettings
from ouroboros.api.script import SHIPPED, Current, Headless, ScriptError, run
from ouroboros.core.grammar import Grammar
from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import PluginError, registry
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import LoaderError, load_binary
from ouroboros.passes.pipeline import PassPipeline, processes
from ouroboros.passes.shared import report_unguarded
from ouroboros.sleigh.specs import all_languages

MARK = ".ouro-project"
WORK = ".work"
SUFFIX = ".ouro"
INTERRUPTED = 130

# Ghidra's names for loaders, as `ouro`'s.
LOADERS = {
    "BinaryLoader": "raw",
    "ElfLoader": "elf",
    "PeLoader": "pe",
    "MachoLoader": "macho",
    "IntelHexLoader": "ihex",
    "MotorolaHexLoader": "srec",
    "JavaLoader": "class",
}
# Ghidra's names for the options of its loaders, as `ouro`'s.
GHIDRA_OPTIONS = {
    "baseAddr": "base",
    "imagebase": "base",
    "blockName": "block",
    "fileOffset": "file_offset",
    "length": "length",
}
# Ghidra writes an address in hexadecimal, with or without `0x`.
ADDRESSES = frozenset({"baseAddr", "imagebase"})
# `ouro`'s own names, and whether the value is a number.
OURO_OPTIONS = {
    "base": True,
    "entry": True,
    "block": False,
    "file_offset": True,
    "length": True,
    "compiler": False,
    "os": False,
    "arch": False,
    "os_build": False,
}
# Read by the analysis, whatever the loader.
EVERY_LOADER = frozenset({"os_build"})
# Options of Ghidra's loaders that `ouro`'s have nothing for, and why.
NOT_HERE = {
    "applyLabels": "ouro's loaders always name what the file names",
    "anchorLabels": "ouro's loaders always name what the file names",
    "applyRelocations": "ouro's loaders always apply what they read of relocations",
    "applyUndefinedData": "ouro has no data types to apply",
    "dataImageBase": "ouro places a program's data with its code",
    "includeOtherBlocks": "ouro's loaders read the blocks a program is run from",
    "maxSegmentDiscardSize": "ouro's loaders read the blocks a program is run from",
    "loadOnlyLibraries": "ouro loads a program's libraries as it imports the program",
    "ordinalLookup": "ouro names an import by ordinal by its number",
    "parseCliHeaders": "ouro does not read .NET headers",
    "showDebugLineNumbers": "ouro does not read line numbers from debug information yet",
    "reexport": "ouro does not follow re-exports from one library to another",
}
# Ghidra's options for the libraries a program names, as `libraries.Settings` names them.
LIBRARY_OPTIONS = {
    "loadLibraries": "load",
    "libraryLoadDepth": "depth",
    "libraryDestinationFolder": "destination",
    "linkExistingProjectLibraries": "link",
    "projectLibrarySearchFolder": "link_folder",
    "libraryMirrorLayout": "mirror",
}
# Options of Ghidra's that this command takes, to refuse them by name.
NO_SERVER = "ouro has no project server; a project is a folder"
REFUSED = {
    "-connect": NO_SERVER,
    "-p": NO_SERVER,
    "-keystore": NO_SERVER,
    "-commit": NO_SERVER,
    "-allowAllAccess": NO_SERVER,
}


class HeadlessError(ValueError):
    """What makes the whole run impossible: no project, an option that will not do."""


class Spelled:
    """A parser's option names, so that one written in another case is found."""

    def __init__(self, parser: argparse.ArgumentParser) -> None:
        self.parser = parser
        self.names: dict[str, str] = {}

    def add(self, *names: str, group: Any = None, **settings: Any) -> None:
        (group or self.parser).add_argument(*names, **settings)
        self.names.update((name.lower(), name) for name in names)

    def words(self, argv: Sequence[str]) -> list[str]:
        """The command line with each option written as the parser has it."""
        return [self.names.get(word.lower(), word) for word in argv]


def parser(prog: str) -> tuple[argparse.ArgumentParser, Spelled]:
    made = argparse.ArgumentParser(
        prog=prog,
        allow_abbrev=False,
        description="Import programs into a project, analyse them and run scripts on them, as "
        "Ghidra's analyzeHeadless does. Each option is taken as Ghidra spells it too, in any case.",
    )
    made.add_argument("location", type=Path, help="the folder the project is in")
    made.add_argument("project", help="the project's name, and a folder in it: name/folder/inner")
    spelled = Spelled(made)
    add = spelled.add
    mode = made.add_mutually_exclusive_group()
    add(
        "-import",
        "--import",
        group=mode,
        dest="imports",
        nargs="+",
        action="extend",
        type=Path,
        metavar="FILE",
        help="files, folders or patterns to import; may be given again",
    )
    add(
        "-process",
        "--process",
        group=mode,
        nargs="?",
        const="*",
        metavar="PATTERN",
        help="work on the programs of the folder whose names match, with * and ?",
    )
    for names, dest, when in (
        (("-preScript", "--pre-script"), "pre", "before"),
        (("-postScript", "--post-script"), "post", "after"),
    ):
        add(
            *names,
            dest=dest,
            nargs="+",
            action="append",
            default=[],
            metavar=("NAME", "ARG"),
            help=f"a script to run {when} the analysis, and its arguments; may be given again",
        )
    add(
        "-scriptPath",
        "--script-path",
        dest="script_path",
        metavar="FOLDERS",
        help="folders to look for scripts in, between ;",
    )
    add(
        "-propertiesPath",
        "--properties-path",
        dest="properties_path",
        metavar="FOLDERS",
        help="folders to look for .properties files in, between ;",
    )
    add(
        "-scriptlog",
        "--script-log",
        dest="script_log",
        type=Path,
        metavar="FILE",
        help="a file to add what the scripts print to",
    )
    add("-log", "--log", type=Path, metavar="FILE", help="a file to add this run's report to")
    add("-overwrite", "--overwrite", action="store_true", help="replace a program the project has")
    add(
        "-mirror",
        "--mirror",
        action="store_true",
        help="keep each imported file's whole path, as folders",
    )
    add(
        "-recursive",
        "--recursive",
        nargs="?",
        const=-1,
        type=int,
        metavar="DEPTH",
        help="go into folders; with a depth, into that many levels of zip, tar and ar files",
    )
    add("-readOnly", "--read-only", dest="read_only", action="store_true", help="save nothing")
    add(
        "-deleteProject",
        "--delete-project",
        dest="delete_project",
        action="store_true",
        help="delete the project at the end, if this run made it",
    )
    add(
        "-noanalysis",
        "--no-analysis",
        dest="no_analysis",
        action="store_true",
        help="do not analyse",
    )
    add(
        "-processor",
        "--processor",
        metavar="LANGUAGE",
        help="the language to read the programs as, such as x86:LE:64:default",
    )
    add(
        "-cspec",
        "--cspec",
        metavar="COMPILER",
        help="the compiler specification, with -processor: gcc, windows",
    )
    add(
        "-analysisTimeoutPerFile",
        "--analysis-timeout-per-file",
        dest="timeout",
        type=float,
        metavar="SECONDS",
        help="stop a program's analysis after this long; what was done is kept",
    )
    add(
        "-okToDelete",
        "--ok-to-delete",
        dest="ok_to_delete",
        action="store_true",
        help="let a script delete a program in -process mode",
    )
    add(
        "-max-cpu",
        "--max-cpu",
        dest="max_cpu",
        type=int,
        default=1,
        metavar="N",
        help="processes to decompile with, with -decompile",
    )
    add(
        "-loader",
        "--loader",
        help="the loader to read the programs with, by Ghidra's name or ouro's",
    )
    add(
        "-decompile",
        "--decompile",
        action="store_true",
        help="decompile every function and keep its C (ouro's own)",
    )
    add(
        "-librarySearchPaths",
        "--library-search-paths",
        dest="library_search_paths",
        metavar="PATHS",
        help="where to look for the libraries a program names, between ;, instead of the usual",
    )
    for name in dict.fromkeys([*GHIDRA_OPTIONS, *OURO_OPTIONS, *LIBRARY_OPTIONS, *NOT_HERE]):
        add(f"-loader-{name}", f"--loader-{name}", dest=f"loader_{name}", help=argparse.SUPPRESS)
    for name in REFUSED:
        add(name, dest="refused_" + name.lstrip("-"), nargs="?", const=True, help=argparse.SUPPRESS)
    return made, spelled


class Log:
    """The run's report, to the error stream and, when it is named, a file."""

    def __init__(self, path: Path | None) -> None:
        self.file: TextIO | None = None if path is None else path.open("a", encoding="utf-8")

    def __call__(self, text: str) -> None:
        print(text, file=sys.stderr)
        if self.file is not None:
            self.file.write(text + "\n")
            self.file.flush()

    def close(self) -> None:
        if self.file is not None:
            self.file.close()


def _paths(text: str | None) -> list[Path]:
    """Folders between `;`, which may begin with `$USER_HOME` or `$GHIDRA_HOME`."""
    homes = {"USER_HOME": str(Path.home()), "GHIDRA_HOME": str(files("ouroboros"))}
    return [Path(Template(one).safe_substitute(homes)) for one in (text or "").split(";") if one]


def _safe(name: str) -> tuple[str, ...] | None:
    """The folders and name in a path that stays where it is put, or None if it would
    reach out (from the top, by `..`, by a drive or a backslash)."""
    parts = PurePosixPath(name).parts
    if not parts or parts[0] == "/":
        return None
    if any(part in (".", "..") or {"\\", ":", "\0"} & set(part) for part in parts):
        return None
    return parts


# A whole number as Ghidra reads a loader's number option, with Java's `Integer.decode`:
# a sign, then hexadecimal after `0x` or `#`, octal after a `0`, decimal otherwise.
_DECODED = Grammar(
    r"""
    start: number | "+" number | "-" number -> negative
    ?number: C_HEX | "#" HEX_DIGITS -> hexadecimal | C_OCTAL | C_DECIMAL
    HEX_DIGITS: HEXDIGIT+
    %import common.HEXDIGIT
    %import ouro (C_HEX, C_OCTAL, C_DECIMAL)
    """
)


@v_args(inline=True)
class _Decoded(Transformer[Token, int]):
    def start(self, value: int) -> int:
        return value

    def negative(self, value: int) -> int:
        return -value

    def hexadecimal(self, digits: Token) -> int:
        return int(digits, 16)

    def C_HEX(self, token: Token) -> int:
        return int(token, 16)

    def C_OCTAL(self, token: Token) -> int:
        return int(token, 8)

    def C_DECIMAL(self, token: Token) -> int:
        return int(token)


def _decoded(text: str) -> int | None:
    """The number, or None where Ghidra refuses it (Java's `int` holds 32 bits)."""
    # ponytail: digits are ASCII; Java also reads the digits of other scripts (`١٢` is 12).
    try:
        value = _Decoded().transform(_DECODED.parse(text))
    except LarkError:
        return None
    return value if -(2**31) <= value < 2**31 else None


def container(path: Path) -> str | None:
    """Which kind of archive the file is, of those this command goes into."""
    with path.open("rb") as handle:
        if handle.read(8) == b"!<arch>\n":
            return "ar"
    if zipfile.is_zipfile(path):
        return "zip"
    if tarfile.is_tarfile(path):
        return "tar"
    return None


Members = Iterator[tuple[tuple[str, ...], Callable[[Path], None]]]


def members(path: Path, kind: str) -> Members:
    """Each plain file in an archive, as its folders and name and a way to write it out.

    A link, a device, a folder and a name that would reach out of the archive are
    passed over, so that what is written is plain files, where they are put.
    """
    if kind == "ar":
        yield from _ar_members(path)
    elif kind == "zip":
        with zipfile.ZipFile(path) as zipped:
            for info in zipped.infolist():
                mode = info.external_attr >> 16
                parts = _safe(info.filename)
                # A member's mode may say only who can read it, and not what it is.
                kind_of = stat.S_IFMT(mode)
                if info.is_dir() or kind_of not in (0, stat.S_IFREG) or parts is None:
                    continue
                yield parts, lambda target, info=info: _copy(zipped.open(info), target)
    else:
        with tarfile.open(path) as tarred:
            for member in tarred:
                parts = _safe(member.name)
                if member.isfile() and parts is not None:
                    yield (
                        parts,
                        lambda target, member=member: _copy(tarred.extractfile(member), target),
                    )


def _copy(source: IO[bytes] | None, target: Path) -> None:
    assert source is not None, "a plain file of an archive can be read"
    # ponytail: a member is written out whole however large it says it is; a cap is for
    # when archives nobody has looked at are imported in bulk.
    with source, target.open("wb") as out:
        shutil.copyfileobj(source, out)


def _ar_members(path: Path) -> Members:
    """The members of an `ar` archive (a static library), with GNU's and BSD's long names."""
    with path.open("rb") as handle:
        handle.seek(8)
        long_names = b""
        while len(header := handle.read(60)) == 60:
            if header[58:60] != b"`\n":
                raise LoaderError(f"{path} is not a whole ar archive")
            name, size = header[:16].rstrip(b" "), int(header[48:58])
            start, length = handle.tell(), size
            if name.startswith(b"#1/"):
                # BSD's: the name is the first bytes of the member.
                skip = int(name[3:])
                name = handle.read(skip).rstrip(b"\0")
                start, length = start + skip, size - skip
            elif name == b"//":
                long_names = handle.read(size)
            elif name[:1] == b"/" and name[1:].isdigit():
                at = int(name[1:])
                name = long_names[at : long_names.index(b"/\n", at)]
            else:
                name = name.removesuffix(b"/")
            handle.seek(start + length + (size & 1))
            parts = _safe(name.decode("utf-8", "replace"))
            if name in (b"", b"//", b"__.SYMDEF", b"__.SYMDEF SORTED") or parts is None:
                continue
            yield (
                parts,
                lambda target, start=start, length=length: _copy_run(path, start, length, target),
            )


def _copy_run(path: Path, start: int, length: int, target: Path) -> None:
    with path.open("rb") as source, target.open("wb") as out:
        source.seek(start)
        while length > 0 and (data := source.read(min(length, 1 << 20))):
            out.write(data)
            length -= len(data)


def make_project(root: Path) -> bool:
    """Make the project `root`, in a folder that is not there or holds nothing; whether the
    folder was made for it."""
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise HeadlessError(f"{root} is not an ouro project, nor an empty folder")
    made = not root.exists()
    root.mkdir(parents=True, exist_ok=True)
    (root / MARK).write_text("")
    return made


def _remove(project: Path) -> None:
    """A program of a project: its `.ouro` file and the bytes beside it."""
    for suffix in ("", "-wal", "-shm"):
        Path(f"{project}{suffix}").unlink(missing_ok=True)
    project.with_suffix("").unlink(missing_ok=True)


class Run:
    """One run of the command: its options, its project and how it has gone."""

    def __init__(
        self,
        args: argparse.Namespace,
        *,
        modules: dict[str, ModuleType] | None = None,
        named: str | None = None,
    ) -> None:
        """`modules` are what a script imports besides Ghidra's and JPype's (`pyghidra`);
        `named` is the name a file imported is saved under in place of its own, as PyGhidra's
        `program_name` asks."""
        self.args = args
        self.named = named
        for name, why in REFUSED.items():
            if getattr(args, "refused_" + name.lstrip("-")) is not None:
                raise HeadlessError(f"{name}: {why}")
        if str(args.location).lower().startswith("ghidra:"):
            raise HeadlessError(f"{args.location}: {NO_SERVER}")
        parts = _safe(args.project)
        if parts is None:
            raise HeadlessError(f"{args.project} is not a project's name with folders after it")
        self.root: Path = args.location / parts[0]
        self.folder = parts[1:]
        self.loader = self._loader()
        self.options = self._loader_options()
        self.libraries = self._library_settings()
        self.language, self.compiler = self._language()
        self.failed = False
        self.problems: list[str] = []
        self.made_folder = False
        self.log = Log(args.log)
        script_log = (
            None if args.script_log is None else args.script_log.open("a", encoding="utf-8")
        )
        self.headless = Headless(
            script_paths=[*_paths(args.script_path), Path.home() / "ouro_scripts", SHIPPED],
            properties_paths=_paths(args.properties_path),
            importing=bool(args.imports),
            analysis_enabled=not args.no_analysis,
            script_log=script_log,
            modules=dict(modules or {}),
        )

    def _loader(self) -> str | None:
        """The loader named, by Ghidra's name or `ouro`'s, in any case."""
        if self.args.loader is None:
            return None
        ours = registry.names("loaders")
        names = {name.lower(): name for name in ours}
        names.update((name.lower(), mine) for name, mine in LOADERS.items())
        found = names.get(self.args.loader.lower())
        if found is None:
            raise HeadlessError(
                f"no loader {self.args.loader}; there are {', '.join([*LOADERS, *ours])}"
            )
        return found

    def _loader_options(self) -> dict[str, str | int]:
        options: dict[str, str | int] = {}
        for name in dict.fromkeys([*GHIDRA_OPTIONS, *OURO_OPTIONS, *NOT_HERE]):
            value = getattr(self.args, f"loader_{name}")
            if value is None:
                continue
            if name in NOT_HERE:
                raise HeadlessError(f"-loader-{name}: {NOT_HERE[name]}")
            ours = GHIDRA_OPTIONS.get(name, name)
            try:
                if name in ADDRESSES:
                    options[ours] = int(value, 16)
                else:
                    options[ours] = int(value, 0) if OURO_OPTIONS[ours] else value
            except ValueError:
                raise HeadlessError(f"-loader-{name} takes a number, not {value}") from None
        return options

    def _library_settings(self) -> LibrarySettings:
        settings = LibrarySettings()
        for name, field in LIBRARY_OPTIONS.items():
            value = getattr(self.args, f"loader_{name}")
            if value is None:
                continue
            # Ghidra takes these two words only as they are written here, and a number as
            # `_decoded` reads it; any other value stops the import.
            if field in ("load", "link", "mirror"):
                if value not in ("true", "false"):
                    raise HeadlessError(f"-loader-{name} takes true or false, not {value}")
                setattr(settings, field, value == "true")
            elif field == "depth":
                depth = _decoded(value)
                if depth is None:
                    raise HeadlessError(f"-loader-{name} takes a number, not {value}")
                settings.depth = depth
            else:
                inside = value.strip("/")
                if (value and not value.startswith("/")) or (inside and _safe(inside) is None):
                    raise HeadlessError(
                        f"-loader-{name} takes a folder of the project from its top, such as"
                        f" /libraries, not {value}"
                    )
                setattr(settings, field, value)
        if self.args.library_search_paths is not None:
            settings.paths = self.args.library_search_paths.split(";")
        return settings

    def _language(self) -> tuple[str | None, str | None]:
        """The language and compiler the command line names, of those `ouro` has."""
        language, compiler = self.args.processor, self.args.cspec
        if compiler is not None and language is None:
            raise HeadlessError("-cspec is given only with -processor")
        if language is None:
            return None, None
        known = {entry["id"]: entry for entry in all_languages()}
        if language not in known:
            raise HeadlessError(f"no language {language}; there are {', '.join(sorted(known))}")
        compilers = [one["id"] for one in known[language]["compilers"]]
        if compiler is not None and compiler not in compilers:
            raise HeadlessError(
                f"{language} has no compiler {compiler}; it has {', '.join(compilers)}"
            )
        return language, compiler

    def fail(self, text: str) -> None:
        self.failed = True
        self.problems.append(text)
        self.log(text)

    @contextmanager
    def _guard(self, label: str) -> Generator[None]:
        """A piece of the run: what goes wrong in it is reported, and the run goes on."""
        try:
            yield
        except (
            OSError,
            sqlite3.Error,
            ValueError,
            LoaderError,
            PluginError,
            ScriptError,
        ) as problem:
            self.fail(f"{label}: {problem}")
        except (zipfile.BadZipFile, tarfile.TarError) as problem:
            self.fail(f"{label}: {problem}")
        except Exception:
            self.fail(f"{label}:\n{traceback.format_exc().rstrip()}")

    # The project

    def _open(self) -> bool:
        """Open the project, or make it when this run imports. Whether this run made it."""
        if (self.root / MARK).is_file():
            self.headless.root = self.root
            return False
        if self.args.process is not None:
            raise HeadlessError(f"there is no project {self.root}")
        if not self.args.imports:
            return False
        self.made_folder = make_project(self.root)
        self.headless.root = self.root
        self.log(f"project: made {self.root}")
        return True

    def _delete(self) -> None:
        if self.made_folder:
            shutil.rmtree(self.root)
        else:
            # The folder was empty, so all it holds is this run's.
            for entry in self.root.iterdir():
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
        self.log(f"project: deleted {self.root}")

    def _work(self) -> Path:
        """A new folder in the project's work folder."""
        place = self.root / WORK
        place.mkdir(exist_ok=True)
        return Path(tempfile.mkdtemp(dir=place))

    def go(self) -> int:
        made = False
        try:
            made = self._open()
            if self.args.imports:
                for given in self.args.imports:
                    for path in self._expand(given):
                        self._import(path)
            elif self.args.process is not None:
                self._process_all()
            else:
                self._stages(None, "no program")
        finally:
            work = self.root / WORK
            if work.is_dir() and not any(work.iterdir()):
                work.rmdir()
            if made and (self.args.delete_project or self.args.read_only):
                self._delete()
            elif self.args.delete_project and self.headless.root is not None:
                self.log(f"project: {self.root} stays, as this run did not make it")
            self.log.close()
            if self.headless.script_log is not None:
                self.headless.script_log.close()
        return 1 if self.failed else 0

    # Scripts and analysis

    def _stages(self, current: Current | None, label: str) -> None:
        """The pre-scripts, the analysis and the post-scripts, until a script aborts."""
        for name, *args in self.args.pre:
            if current is not None and current.option.aborts:
                return
            self._script(current, name, args)
        if current is not None and not current.option.aborts and self.headless.analysis_enabled:
            self._analyse(current, label)
            if self.args.decompile:
                self._decompile(current, label)
        for name, *args in self.args.post:
            if current is not None and current.option.aborts:
                return
            self._script(current, name, args)
            # What the script changed is analysed before what comes next, as Ghidra does.
            if (
                current is not None
                and not current.option.aborts
                and self.headless.analysis_enabled
                and Scheduler(current.api.analysis).pending()
            ):
                self._analyse(current, label)

    def _script(self, current: Current | None, name: str, args: list[str]) -> None:
        self.log(f"script: {name}" + "".join(f" {arg}" for arg in args))
        with self._guard(f"script: {name}"):
            try:
                run(self.headless, current, name, args)
            except SystemExit as stop:
                if stop.code not in (None, 0):
                    raise ScriptError(f"it ended with status {stop.code}") from None

    def _analyse(self, current: Current, label: str) -> None:
        if current.deadline is None:
            # The time a program's analysis may take is counted from when it begins.
            limit = self.args.timeout
            current.deadline = time.monotonic() + limit if limit and limit > 0 else math.inf
        deadline = current.deadline
        scheduler = Scheduler(current.api.analysis)
        with self._guard(f"analysis: {label}"):
            done = scheduler.run(stop=lambda: time.monotonic() >= deadline)
            left = scheduler.pending()
            # The clock decides only where the work stops; `ouro resume` or a later
            # -process goes on from there.
            current.timed_out = left > 0 and time.monotonic() >= deadline
            said = "; the time ran out" if current.timed_out else ""
            self.log(f"analysis: {label}: {done} items done, {left} left{said}")

    def _decompile(self, current: Current, label: str) -> None:
        analysis = current.api.analysis
        program = analysis.program
        with self._guard(f"decompile: {label}"):
            stored = program.meta("pipeline")
            frontend = registry.get("frontends", analysis.frontend)
            pipeline = (
                PassPipeline(**json.loads(stored))
                if stored
                else PassPipeline(passes=frontend.passes, emitter=frontend.emitter)
            )
            # Ghidra's -max-cpu of 0 or less is one.
            jobs = processes(max(1, self.args.max_cpu))
            queued = pipeline.enqueue(analysis)
            done = 0
            failed = 0
            for _entry, result in pipeline.work(analysis, jobs=jobs):
                done += 1
                failed += isinstance(result, Exception)
            if done:
                report_unguarded(program)
                program.commit()
            self.log(f"decompile: {label}: {done} of {queued} functions done, {failed} failed")

    def _session(self, program: ProgramDB, label: str) -> Current:
        """The program's scripts and analysis, after which it is closed."""
        with program:
            analysis = Analysis(program)
            try:
                current = Current(FlatProgramAPI(analysis))
                self._stages(current, label)
            finally:
                analysis.close()
        return current

    # Import

    def _expand(self, given: Path) -> list[Path]:
        if given.exists():
            return [given]
        # A pattern the shell left as it is, as one on Windows does.
        found = sorted(Path(one) for one in glob.glob(str(given)))
        if not found:
            self.fail(f"import: there is no {given}")
        return found

    def _import(self, path: Path) -> None:
        base = self.folder
        if self.args.mirror:
            base += path.absolute().parent.parts[1:]
        # Without a depth, archives are gone into one level from a file named, and not at
        # all from a folder, as Ghidra has it.
        depth = None if self.args.recursive in (None, -1) else self.args.recursive
        if path.is_dir():
            self._directory(path, (*base, path.name), 0 if depth is None else depth)
        else:
            self._file(
                path, base, self.named or path.name, 1 if depth is None else depth,
                str(path.absolute()), path.absolute().parent,
            )  # fmt: skip

    def _directory(self, folder: Path, parts: tuple[str, ...], depth: int) -> None:
        for entry in sorted(folder.iterdir()):
            # A hidden file is imported only when it is named.
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                if self.args.recursive is not None and not entry.is_symlink():
                    self._directory(entry, (*parts, entry.name), depth)
            elif entry.is_file():
                self._file(
                    entry, parts, entry.name, depth, str(entry.absolute()), folder.absolute()
                )

    def _file(
        self,
        path: Path,
        parts: tuple[str, ...],
        name: str,
        depth: int,
        label: str,
        origin: Path | None,
    ) -> None:
        """One file to import; `origin` is the folder it is in, None for a file in an archive."""
        with self._guard(f"import: {label}"):
            kind = container(path) if depth > 0 else None
            if kind is not None and not self._is_program(path):
                self._archive(path, kind, (*parts, name), depth, label)
            else:
                self._program(path, parts, name, label, origin)

    def _is_program(self, path: Path) -> bool:
        """Whether a loader of a format takes the file, as one does an APE file or a jar,
        which are zip files too (`raw` takes anything)."""
        with BinaryBuffer(path) as buf:
            loaders = registry.all("loaders")
            return any(one.name != "raw" and one.sniff(buf) > 0 for one in loaders)

    def _archive(
        self, path: Path, kind: str, parts: tuple[str, ...], depth: int, label: str
    ) -> None:
        work = self._work()
        taken = 0
        try:
            for inner, save in members(path, kind):
                if any(part.startswith(".") for part in inner):
                    continue
                piece = work / "member"
                save(piece)
                inside = f"{label}!/{'/'.join(inner)}"
                self._file(piece, (*parts, *inner[:-1]), inner[-1], depth - 1, inside, None)
                taken += 1
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if not taken:
            self.log(f"import: {label} holds no file to import")

    def _program(
        self, source: Path, parts: tuple[str, ...], name: str, label: str, origin: Path | None
    ) -> None:
        where = "/".join((*parts, name))
        if (
            not self.args.read_only
            and not self.args.overwrite
            and self._saved(parts, name).exists()
        ):
            self.log(f"import: skipped {label}: the project has {where}; -overwrite replaces it")
            return
        work = self._work()
        try:
            shutil.copyfile(source, work / name)
            program = self._load(work / name, label)
            if program is None:
                return
            self.log(
                f"import: {label} as {where} ({program.meta('loader')}, {program.meta('language')})"
            )
            libraries = self._libraries(Loaded(program, parts, name, work), origin)
            current = self._session(program, label)
            if (
                self.args.read_only
                or current.option.deletes
                or current.api.currentProgram.temporary
            ):
                # Its libraries go with it, as in Ghidra.
                for one in (where, *(library.path.lstrip("/") for library in libraries)):
                    self.log(f"import: {one} is not saved")
            else:
                self._save(work, name, self._saved(parts, name))
                for library in libraries:
                    target = self.root.joinpath(*library.folder, library.name + SUFFIX)
                    self._save(library.work, library.name, target)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _libraries(self, primary: Loaded, origin: Path | None) -> list[Loaded]:
        """Find, load and link the libraries the program names, as Ghidra does on import."""
        loader = str(primary.program.meta("loader"))
        if loader not in READERS:
            return []
        return Libraries(
            self.libraries,
            self.root,
            primary,
            root_path=self.folder if self.args.mirror else primary.folder,
            mirror=self.args.mirror,
            origin=origin,
            load=lambda path: self._load_library(path, loader),
            say=lambda text: self.log(f"library: {text}"),
        ).run()

    def _load_library(self, bytes_path: Path, loader: str) -> ProgramDB | None:
        """A library read as the program that names it was read, or None when that program's
        loader cannot read it."""
        options = dict(self.options)
        if self.language is not None:
            options["language"] = self.language
        project = bytes_path.with_name(bytes_path.name + SUFFIX)
        try:
            program = load_binary(bytes_path, project, loader, options)
        except LoaderError:
            return None
        program.set_meta("binary", bytes_path.name)
        if self.compiler is not None:
            program.set_meta("compiler", self.compiler)
        program.commit()
        return program

    def _load(self, bytes_path: Path, label: str) -> ProgramDB | None:
        options = dict(self.options)
        if self.language is not None:
            options["language"] = self.language
        project = bytes_path.with_name(bytes_path.name + SUFFIX)
        program = load_binary(bytes_path, project, self.loader, options)
        loader = registry.get("loaders", str(program.meta("loader")))
        reads = frozenset(getattr(loader, "options", ())) | EVERY_LOADER
        problem = None
        if unread := sorted(set(self.options) - reads):
            problem = (
                f"no {', '.join(unread)}: the {loader.name} loader reads {', '.join(sorted(reads))}"
            )
        elif (
            given := [name for name in LIBRARY_OPTIONS if getattr(self.args, f"loader_{name}")]
        ) and loader.name not in READERS:
            problem = f"no {', '.join(given)}: the {loader.name} loader reads no libraries"
        elif self.language is not None and program.meta("language") != self.language:
            read_as = program.meta("language")
            problem = f"the {loader.name} loader reads it as {read_as}, not {self.language}"
        if problem is not None:
            program.close()
            self.fail(f"import: {label}: {problem}")
            return None
        # Ghidra's `BinaryLoader`, which a file of no format is loaded by, marks no entry
        # point, and nor does `ouro`'s here unless `-loader-entry` names one; the analysis
        # starts where the file is placed all the same (`Disassembler.seed`).
        if loader.name == "raw" and "entry" not in self.options:
            program.execute("DELETE FROM entries")
        # The bytes are beside the project file, and are named as such.
        program.set_meta("binary", bytes_path.name)
        program.set_meta("executable", label)
        if self.compiler is not None:
            program.set_meta("compiler", self.compiler)
        program.commit()
        return program

    def _saved(self, parts: tuple[str, ...], name: str) -> Path:
        """Where the program of that name is kept: under the folder the command line
        named, or under the one a script chose."""
        chosen = self.headless.import_directory
        if chosen is not None:
            top = _safe(chosen.strip("/")) if chosen.strip("/") else ()
            if top is None:
                raise HeadlessError(f"{chosen} is not a folder of the project")
            parts = (*top, *parts[len(self.folder) :])
        return self.root.joinpath(*parts, name + SUFFIX)

    def _save(self, work: Path, name: str, target: Path) -> None:
        """The program the work folder holds, of that name, saved as the project file named."""
        where = target.relative_to(self.root).with_suffix("").as_posix()
        if target.exists():
            if not self.args.overwrite:
                self.log(
                    f"import: {where} is not saved: the project has it; -overwrite replaces it"
                )
                return
            _remove(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(work / name, target.with_suffix(""))
        os.replace(work / (name + SUFFIX), target)
        self.log(f"import: saved {where}")

    # Process

    def _programs(self, folder: Path) -> Iterator[Path]:
        for entry in sorted(folder.iterdir()):
            if entry.name.startswith("."):
                continue
            if entry.is_dir() and not entry.is_symlink():
                if self.args.recursive is not None:
                    yield from self._programs(entry)
            elif (
                entry.suffix == SUFFIX
                and entry.with_suffix("").is_file()
                and fnmatch.fnmatchcase(entry.stem, self.args.process)
            ):
                yield entry

    def _process_all(self) -> None:
        folder = self.root.joinpath(*self.folder)
        if not folder.is_dir():
            raise HeadlessError(f"the project has no folder {'/'.join(self.folder)}")
        found = list(self._programs(folder))
        if not found:
            self.fail(f"process: no program matches {self.args.process}")
        for path in found:
            self._process(path)

    def _process(self, path: Path) -> None:
        where = path.relative_to(self.root).with_suffix("").as_posix()
        work = self._work()
        copy = work / path.name
        try:
            with self._guard(f"process: {where}"):
                with (
                    closing(sqlite3.connect(path)) as source,
                    closing(sqlite3.connect(copy)) as target,
                ):
                    source.backup(target)
                    (kept,) = target.execute(
                        "SELECT value FROM meta WHERE key = 'binary'"
                    ).fetchone()
                    # The copy reads the program's own bytes, where they are.
                    beside = str((path.parent / kept).absolute())
                    target.execute("UPDATE meta SET value = ? WHERE key = 'binary'", (beside,))
                    target.commit()
                self.log(f"process: {where}")
                current = self._session(ProgramDB(copy), where)
                with closing(sqlite3.connect(copy)) as again:
                    again.execute("UPDATE meta SET value = ? WHERE key = 'binary'", (kept,))
                    again.commit()
                if current.option.deletes:
                    if self.args.ok_to_delete and not self.args.read_only:
                        _remove(path)
                        self.log(f"process: deleted {where}")
                    else:
                        self.log(
                            f"process: a script asked to delete {where}; -okToDelete allows it"
                        )
                elif self.args.read_only or current.api.currentProgram.temporary:
                    self.log(f"process: the changes to {where} are not saved")
                else:
                    os.replace(copy, path)
        finally:
            shutil.rmtree(work, ignore_errors=True)


def main(
    argv: Sequence[str],
    prog: str = "ouro headless",
    modules: dict[str, ModuleType] | None = None,
) -> int:
    """The command; `modules` are what its scripts import besides Ghidra's and JPype's."""
    made, spelled = parser(prog)
    args = made.parse_args(spelled.words(argv))
    try:
        return Run(args, modules=modules).go()
    except (HeadlessError, OSError, PluginError) as problem:
        print(f"{prog}: {problem}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(
            f"{prog}: stopped; what was saved stays, and the program at work was not saved",
            file=sys.stderr,
        )
        return INTERRUPTED
