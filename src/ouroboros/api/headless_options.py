"""The options of `ouro headless`: Ghidra's `analyzeHeadless`'s as Ghidra spells them and as `ouro`
spells its own, what the options of its loaders are called here, and those refused by name.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from lark import LarkError, Token, Transformer, v_args

from ouroboros.core.grammar import Grammar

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
    for some in (_programs, _scripts, _storing, _analysing, _loading):
        some(spelled)
    return made, spelled


def _programs(spelled: Spelled) -> None:
    """Which programs a run works on: new ones, or those the project has."""
    mode = spelled.parser.add_mutually_exclusive_group()
    spelled.add(
        *("-import", "--import"),
        group=mode,
        dest="imports",
        nargs="+",
        action="extend",
        type=Path,
        metavar="FILE",
        help="files, folders or patterns to import; may be given again",
    )
    spelled.add(
        *("-process", "--process"),
        group=mode,
        nargs="?",
        const="*",
        metavar="PATTERN",
        help="work on the programs of the folder whose names match, with * and ?",
    )


def _scripts(spelled: Spelled) -> None:
    """The scripts a run runs, where they are, and where what is said goes."""
    add = spelled.add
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
    scripts = "folders to look for scripts in, between ;"
    add("-scriptPath", "--script-path", metavar="FOLDERS", help=scripts)
    properties = "folders to look for .properties files in, between ;"
    add("-propertiesPath", "--properties-path", metavar="FOLDERS", help=properties)
    printed = "a file to add what the scripts print to"
    add("-scriptlog", "--script-log", type=Path, metavar="FILE", help=printed)
    add("-log", "--log", type=Path, metavar="FILE", help="a file to add this run's report to")


def _storing(spelled: Spelled) -> None:
    """How the project keeps what is imported."""
    add = spelled.add
    add("-overwrite", "--overwrite", action="store_true", help="replace a program the project has")
    whole = "keep each imported file's whole path, as folders"
    add("-mirror", "--mirror", action="store_true", help=whole)
    add(
        *("-recursive", "--recursive"),
        nargs="?",
        const=-1,
        type=int,
        metavar="DEPTH",
        help="go into folders; with a depth, into that many levels of zip, tar and ar files",
    )
    add("-readOnly", "--read-only", action="store_true", help="save nothing")
    ended = "delete the project at the end, if this run made it"
    add("-deleteProject", "--delete-project", action="store_true", help=ended)


def _analysing(spelled: Spelled) -> None:
    """How each program is read, and what is done with it."""
    add = spelled.add
    add("-noanalysis", "--no-analysis", action="store_true", help="do not analyse")
    language = "the language to read the programs as, such as x86:LE:64:default"
    add("-processor", "--processor", metavar="LANGUAGE", help=language)
    compiler = "the compiler specification, with -processor: gcc, windows"
    add("-cspec", "--cspec", metavar="COMPILER", help=compiler)
    add(
        *("-analysisTimeoutPerFile", "--analysis-timeout-per-file"),
        dest="timeout",
        type=float,
        metavar="SECONDS",
        help="stop a program's analysis after this long; what was done is kept",
    )
    deleting = "let a script delete a program in -process mode"
    add("-okToDelete", "--ok-to-delete", action="store_true", help=deleting)
    processes = "processes to decompile with, with -decompile"
    add("-max-cpu", "--max-cpu", type=int, default=1, metavar="N", help=processes)
    loader = "the loader to read the programs with, by Ghidra's name or ouro's"
    add("-loader", "--loader", help=loader)
    every = "decompile every function and keep its C (ouro's own)"
    add("-decompile", "--decompile", action="store_true", help=every)


def _loading(spelled: Spelled) -> None:
    """The libraries a program names, the options of the loaders, and those refused."""
    add = spelled.add
    libraries = "where to look for the libraries a program names, between ;, instead of the usual"
    add("-librarySearchPaths", "--library-search-paths", metavar="PATHS", help=libraries)
    for name in dict.fromkeys([*GHIDRA_OPTIONS, *OURO_OPTIONS, *LIBRARY_OPTIONS, *NOT_HERE]):
        add(f"-loader-{name}", f"--loader-{name}", dest=f"loader_{name}", help=argparse.SUPPRESS)
    for name in REFUSED:
        add(name, dest="refused_" + name.lstrip("-"), nargs="?", const=True, help=argparse.SUPPRESS)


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


def decoded(text: str) -> int | None:
    """The number, or None where Ghidra refuses it (Java's `int` holds 32 bits)."""
    # ponytail: digits are ASCII; Java also reads the digits of other scripts (`١٢` is 12).
    try:
        value = _Decoded().transform(_DECODED.parse(text))
    except LarkError:
        return None
    return value if -(2**31) <= value < 2**31 else None
