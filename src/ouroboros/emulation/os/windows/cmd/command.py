"""A command line, read: its commands, the program each one names, and its arguments.

When a program asks for another to be started, nothing is started. The command line is still
worth reading: `cmd /c`, `powershell -enc`, `reg add`, `vssadmin delete shadows` and the like
say what the program wants done by tools every Windows machine has.

A command is read once, by grammars, and what they give is typed: a `Command` is the program
and the text after it, and its arguments are cut as Windows cuts them. `report` says what one
command would do, as the table in `rules` has it. `read` says it of each command of a line and
changes nothing; `shell` follows a line as `cmd.exe` does and calls in here for each command.
"""

from __future__ import annotations

import base64
import ntpath
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import cached_property
from typing import Any

from lark import Token, Transformer, v_args
from lark.exceptions import LarkError

from ouroboros.core.grammar import Grammar, Words, abbreviated
from ouroboros.emulation.os.windows.cmd.rules import KIND, PROGRAMS
from ouroboros.emulation.os.windows.command_line import arguments_in, program_of
from ouroboros.emulation.os.windows.model import Windows

# How deep one command inside another is read, and how many times a command that goes
# round (once for each file, for each value) is followed.
DEPTH, ROUNDS = 4, 256


# Reading a command.


@v_args(inline=True)
class _Held(Transformer[Token, set[str]]):
    def start(self, *found: set[str]) -> set[str]:
        return set().union(*found)

    def switch(self, lead: Token, text: Token) -> set[str]:
        return {f"{lead}{text}", str(text)}

    def plain(self, text: Token) -> set[str]:
        return {str(text)}


_WORDS = Grammar(
    r"""
    start: (switch | plain)*
    switch: LEAD TEXT
    plain: TEXT
    LEAD.2: /[-\/]+(?=[^\s"])/
    TEXT: /[^\s"]+/
    %ignore /[\s"]+/
    """,
    transformer=_Held(),
    lexer_callbacks={"TEXT": lambda token: token.update(value=token.lower())},
)


def words(text: str) -> set[str]:
    """Each word of `text` in lower case, as written and without the dashes or slashes a
    switch begins with: what a rule's words are held against."""
    return _WORDS.parse(text)


@dataclass(frozen=True)
class Script:
    """What a PowerShell command line asks to have read: text or a file, and whether the
    text was given in base64."""

    text: str = ""
    file: str | None = None
    decoded: bool = False


@v_args(inline=True)
class _Asked(Transformer[Token, Script]):
    def start(self, asked: Script | None) -> Script:
        return asked or Script()

    def encoded(self, data: Token | None = None) -> Script:
        try:
            text = base64.b64decode(data or "", validate=True).decode("utf-16-le")
        except ValueError:
            return Script()
        return Script(text, decoded=bool(text))

    def command(self, *said: Token) -> Script:
        return Script(" ".join(said))

    def file(self, written: Token) -> Script:
        return Script(file=str(written))


# The switches of `powershell.exe`, each with the fewest letters it may be cut to, as its
# own reader of the command line has them: `-e`, `-enc` and `-ec` are `-EncodedCommand`,
# `-ex` and `-ep` are `-ExecutionPolicy`.
_SWITCHES = {
    "_ENCODED": (("encodedcommand", 1), ("ec", 2)),
    "_COMMAND": (("command", 1),),
    "_FILE": (("file", 1),),
    "_VALUED": (
        ("executionpolicy", 2), ("ep", 2), ("windowstyle", 1), ("inputformat", 2), ("if", 2),
        ("outputformat", 1), ("of", 2), ("version", 1), ("psconsolefile", 3),
        ("configurationname", 6), ("workingdirectory", 2), ("wd", 2), ("settingsfile", 8),
        ("encodedarguments", 8), ("ea", 2),
    ),
    "_FLAG": (
        ("noexit", 3), ("noninteractive", 4), ("nologo", 3), ("noprofile", 3), ("sta", 1),
        ("mta", 3), ("help", 1), ("?", 1),
    ),
}  # fmt: skip
# PowerShell's own command line. A switch that takes a value takes the next word whatever
# it is; the first word that is no switch begins the command, which is the rest joined; a
# dash may be any of the four characters PowerShell takes for one.
_POWERSHELL = Words(
    r"""
    start: (_VALUED _WORD | _FLAG)* [encoded | command | file]
    encoded: _ENCODED (WORD _WORD*)?
    command: _COMMAND WORD* | WORD WORD*
    file: _FILE WORD _WORD* | PS1 _WORD*
    PS1.2: /[^\x00]*\.ps1/i Z
    """
    '_LEAD: "-" | "/" | "\N{EN DASH}" | "\N{EM DASH}" | "\N{HORIZONTAL BAR}"\n'
    + "".join(
        f"{name}.3: _LEAD ({' | '.join(abbreviated(*form) for form in forms)}) Z\n"
        for name, forms in _SWITCHES.items()
    ),
    whole=("PS1",),
    transformer=_Asked(),
)


def _asked(arguments: list[str]) -> Script:
    try:
        return _POWERSHELL.read(arguments)
    except LarkError:
        return Script()


POWERSHELLS = {"powershell", "pwsh"}


@dataclass(frozen=True)
class Command:
    """One command: the program as written and the text after it. What is read out of
    them is read once and kept."""

    program: str
    rest: str = ""

    @cached_property
    def name(self) -> str:
        """The program as the table names it: no directory, no `.exe`, lower case."""
        base = ntpath.basename(self.program).lower()
        stem, extension = ntpath.splitext(base)
        return stem if extension == ".exe" else base

    @cached_property
    def extension(self) -> str:
        return ntpath.splitext(self.program)[1].lower()

    @cached_property
    def arguments(self) -> list[str]:
        """The arguments as Windows cuts them."""
        return arguments_in(self.rest)

    @cached_property
    def script(self) -> Script | None:
        """What PowerShell is asked to read, when the program is PowerShell."""
        return _asked(self.arguments) if self.name in POWERSHELLS else None

    @cached_property
    def hidden(self) -> str:
        """Text the command carries in a form that hides it, made plain."""
        script = self.script
        return script.text if script is not None and script.decoded else ""

    @cached_property
    def text(self) -> str:
        """What the command says: its hidden text when it has one, else the text after
        the program, without the blanks that `cmd` leaves at its end."""
        return self.hidden or self.rest.rstrip()

    @cached_property
    def held(self) -> set[str]:
        """What a rule's words are held against."""
        whole = {one.lower() for one in self.arguments}
        return whole | words(self.rest) | words(self.hidden)


def command_of(line: str) -> Command:
    """A command line as the program it names and what follows."""
    return Command(*program_of(line))


def rule_for(command: Command) -> tuple[str, str] | None:
    """What the table says a command does, and the technique; nothing for a program it
    does not hold."""
    rules = PROGRAMS.get(command.name)
    if rules is None:
        return None
    held = command.held
    return next(
        (what, technique)
        for wanted, what, technique in rules
        if all(any(fnmatchcase(one, word) for one in held) for word in wanted)
    )


def report(os: Windows, command: Command) -> bool:
    """Say what one command would do; false for a program the table does not hold."""
    found = rule_for(command)
    if found is not None:
        os.engine.emit(KIND, f"{command.name}: {found[0]}: {command.text!r}", found[1])
    return found is not None


# The arguments of `cmd.exe` itself, read for the line that `/c` or `/k` gives it. Its own
# help (`cmd /?`) says how the quotes of that line are read: with no `/s`, a line that has
# exactly two quotes, no special character and a blank between them, around the name of a
# program, is kept as written; any other line that begins with a quote loses that quote
# and its last one.
# ponytail: "the name of a program" is told by its extension, not by looking on the disk.
@v_args(inline=True)
class _Inner(Transformer[Token, "str | None"]):
    def stripped(self, *parts: Token | None) -> str:
        return "".join(one for one in parts if one is not None)


_CMD = Grammar(
    r"""
    ?start: _GAP? (_FLAG _GAP?)* _C _GAP? [KEPT | stripped | PLAIN]
        | _GAP? (_FLAG _GAP?)* _S _GAP? ((_FLAG | _S) _GAP?)* _C _GAP? [stripped | PLAIN]
    stripped: _QUOTE [BEFORE] _LAST [AFTER] | _QUOTE [AFTER]
    _C.3: "/" ("c"i | "k"i | "r"i)
    _S.3: "/s"i
    _FLAG.2: "/" LETTER (":" /[^ \t\/"]/+)?
    KEPT.3: /"[^"&<>()@^|]*[ \t][^"&<>()@^|]*\.(exe|com|bat|cmd)"[^"]*\Z/i
    _QUOTE.2: "\""
    BEFORE.2: /(.|\n)+(?="[^"]*\Z)/
    _LAST.2: /"(?=[^"]*\Z)/
    AFTER: /[^"]+/
    PLAIN: /[^"\s](.|\n)*/
    %import common.LETTER
    %import ouro.BLANK -> _GAP
    """,
    transformer=_Inner(),
)


def cmd_line(rest: str) -> str | None:
    """The line `cmd` is given to run, from the text after its name."""
    try:
        return _CMD.parse(rest)
    except LarkError:
        return None


@dataclass(frozen=True)
class Started:
    """What `start` is asked for: the command line, whether it is to share this console,
    and the directory it is to run in."""

    line: str = ""
    background: bool = False
    folder: str | None = None


@v_args(inline=True)
class _Start(Transformer[Token, Started]):
    def start(self, *told: tuple[str, Any]) -> Started:
        return Started(**dict(told))

    def background(self) -> tuple[str, Any]:
        return "background", True

    def folder(self, written: Token) -> tuple[str, Any]:
        return "folder", str(written)

    def line(self, text: Token) -> tuple[str, Any]:
        return "line", str(text)


# `start`: the first quoted text is the window's title, switches follow, and the rest is
# the command line.
_START = Grammar(
    r"""
    start: _GAP? (_TITLE _GAP?)? (_told _GAP?)* line?
    _told: background | folder | _VALUED _GAP _VALUE | _SWITCH
    background: _B
    folder: _D _GAP? (_QUOTE FOLDER _QUOTE | BARE)
    line: REST
    _TITLE.2: "\"" /[^"]/* "\""
    _B.3: "/b"i /(?=\s|\Z)/
    _D.3: "/d"i /(?=[\s"])/
    _VALUED.3: ("/node"i | "/affinity"i) /(?=\s)/
    _SWITCH.2: "/" /[^\s"\/]+/
    _VALUE: /\S+/
    _QUOTE: "\""
    FOLDER: /[^"]+/
    BARE: /[^\s"\/]\S*/
    REST: /[^\s\/](.|\n)*/
    %import ouro.BLANK -> _GAP
    """,
    transformer=_Start(),
)


def start_of(rest: str) -> Started:
    """What `start` is asked for, from the text after its name."""
    try:
        return _START.parse(rest)
    except LarkError:
        return Started()


# A line cut into its commands and no further: quotes keep a separator as text, and a
# caret before a character makes it text too.
_COMMANDS = Grammar(
    r"""
    start: command (_SEPARATOR command)*
    command: (QUOTED | WORD | SPACE)*
    _SEPARATOR: "&&" | "||" | "&" | "|"
    WORD: (CARET_ESCAPED | /[^"&| \t]/)+
    SPACE: (" " | "\t")+
    %import ouro.CARET_ESCAPED
    %import ouro.OPEN_QUOTED -> QUOTED
    """
)
# Programs that run a line they are given, each with what finds that line in the text
# after its name.
RUNS: dict[str, Callable[[str], str | None]] = {
    "cmd": cmd_line,
    "start": lambda rest: start_of(rest).line,
}


def split(line: str) -> list[Command]:
    """The commands of a line, as `cmd.exe` separates them."""
    found = (command_of("".join(one.children)) for one in _COMMANDS.parse(line).children)
    return [command for command in found if command.program]


def read(os: Windows, line: str, depth: int = 0) -> None:
    """Say what the commands of `line` would do and change nothing: for a command that is
    only stored (a task's, a service's, a Run value's) and for a line the fuller reader in
    `shell` could not take apart."""
    for command in split(line):
        report(os, command)
        runs = RUNS.get(command.name)
        inner = runs(command.rest) if runs is not None and depth < DEPTH else None
        if inner:
            read(os, inner, depth + 1)


# What commands do to the made-up machine. These are the things themselves, for every
# reader: `reg`, PowerShell and a script each set a registry value through `set_value`.
