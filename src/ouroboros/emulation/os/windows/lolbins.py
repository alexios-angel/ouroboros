"""Windows' own programs, as a program that lives off the land uses them.

When a program asks for another to be started, nothing is started. The command
line is still worth reading: `cmd /c`, `powershell -enc`, `reg add`,
`vssadmin delete shadows` and the like say what the program wants done by tools
every Windows machine has. Each command is looked up in a table of programs, and
what it would do is an event with the ATT&CK technique it is evidence of.
Indicators, not verdicts: administrators run the same commands.

The table is data. A rule is words that must each be one of the command's words
(a `*` stands for any text, so `*firewall` is also `advfirewall`), what the
command does, and a technique; a program's last rule has no words and says what
the program is. The programs are those the LOLBAS project and ATT&CK list most.

A command is read once, by grammars, and what they give is typed: a `Command` is
the program and the text after it, its arguments are cut as Windows cuts them,
and each program whose effect is modelled (`EFFECTS`) has a grammar of its own
arguments whose rules are the things it can be asked to do. The registry,
services, the process list, file attributes and shadow copies are changed where
a model reads them back, and what has no model (a task, an account, a boot
setting) is noted in the store, so a later command that asks finds it.

`read` says what the commands of a line would do and changes nothing; `cmdshell`
follows a line as `cmd.exe` does and calls in here for each command.
"""

from __future__ import annotations

import base64
import ntpath
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import cached_property
from typing import Any, ClassVar

from lark import Discard, Token, Transformer, v_args
from lark.exceptions import LarkError

import ouroboros.emulation.os.windows.hide as hide
import ouroboros.emulation.os.windows.winfs as winfs
from ouroboros.core.grammar import Grammar, Words, abbreviated
from ouroboros.emulation.os.windows.command_line import arguments_in, program_of
from ouroboros.emulation.os.windows.declare import encoded
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.os.windows.network import NO_SERVICE, RUNNING, STOPPED

KIND = "living off the land"
# How deep one command inside another is read, and how many times a command that goes
# round (once for each file, for each value) is followed.
DEPTH, ROUNDS = 4, 256
Rule = tuple[tuple[str, ...], str, str]

PROGRAMS: dict[str, tuple[Rule, ...]] = {
    "cmd": (((), "the command interpreter", "T1059.003"),),
    "powershell": (
        (("*downloadstring*",), "downloads and runs text", "T1105"),
        (("*downloadfile*",), "downloads a file", "T1105"),
        (("*invoke-webrequest*",), "downloads a file", "T1105"),
        (("*net.webclient*",), "makes a web client", "T1105"),
        (("*mppreference*",), "changes Defender's settings", "T1562.001"),
        (("*win32_shadowcopy*",), "reaches the shadow copies", "T1490"),
        (("hidden",), "runs with no window", "T1564.003"),
        (("bypass",), "sets the script policy aside", "T1059.001"),
        ((), "PowerShell", "T1059.001"),
    ),
    "reg": (
        (("add", "*currentversion\\run*"), "makes a program start at each logon", "T1547.001"),
        (("add",), "sets a registry value", "T1112"),
        (("delete",), "deletes from the registry", "T1112"),
        (("save", "*\\sam"), "saves the account database", "T1003.002"),
        (("save", "*\\system"), "saves the system hive", "T1003.002"),
        (("save", "*\\security"), "saves the security hive", "T1003.004"),
        ((), "reads the registry", "T1012"),
    ),
    "schtasks": (
        (("/create",), "makes a scheduled task", "T1053.005"),
        (("/run",), "runs a scheduled task", "T1053.005"),
        (("/delete",), "deletes a scheduled task", "T1053.005"),
        ((), "asks about scheduled tasks", "T1053.005"),
    ),
    "at": (((), "schedules a command", "T1053.002"),),
    "sc": (
        (("create",), "makes a service", "T1543.003"),
        (("config",), "changes a service", "T1543.003"),
        (("stop",), "stops a service", "T1489"),
        (("delete",), "deletes a service", "T1489"),
        (("start",), "starts a service", "T1569.002"),
        ((), "asks about services", "T1007"),
    ),
    "net": (
        (("stop",), "stops a service", "T1489"),
        (("start",), "starts a service", "T1569.002"),
        (("user", "/add"), "makes an account", "T1136.001"),
        (("localgroup", "/add"), "adds an account to a group", "T1098"),
        (("user",), "asks about accounts", "T1087.001"),
        (("localgroup",), "asks about groups", "T1069.001"),
        (("group",), "asks about domain groups", "T1069.002"),
        (("use",), "connects a network share", "T1021.002"),
        (("share",), "asks about or makes shares", "T1135"),
        (("view",), "lists machines and shares", "T1135"),
        ((), "the network command", ""),
    ),
    "vssadmin": (
        (("delete", "shadows"), "deletes the shadow copies", "T1490"),
        (("resize", "shadowstorage"), "shrinks shadow copy storage", "T1490"),
        ((), "asks about shadow copies", "T1490"),
    ),
    "wbadmin": (
        (("delete",), "deletes backups or their catalogue", "T1490"),
        ((), "the backup tool", "T1490"),
    ),
    "bcdedit": (
        (("recoveryenabled", "no"), "turns start-up repair off", "T1490"),
        (("bootstatuspolicy",), "has start-up ignore failures", "T1490"),
        (("safeboot",), "sets safe mode for the next start", "T1562.009"),
        ((), "changes how the machine starts", "T1490"),
    ),
    "wmic": (
        (("shadowcopy", "delete"), "deletes the shadow copies", "T1490"),
        (("process", "call", "create"), "starts a program through WMI", "T1047"),
        (("/node:*",), "asks another machine through WMI", "T1047"),
        (("*antivirusproduct*",), "asks which security product is there", "T1518.001"),
        ((), "asks through WMI", "T1047"),
    ),
    "wevtutil": (
        (("cl",), "clears an event log", "T1070.001"),
        (("clear-log",), "clears an event log", "T1070.001"),
        ((), "the event log tool", "T1070.001"),
    ),
    "fsutil": (
        (("usn", "deletejournal"), "deletes the change journal", "T1070"),
        ((), "the file system tool", ""),
    ),
    "cipher": (
        (("/w*",), "overwrites free disk space", "T1485"),
        ((), "the encrypting file system tool", ""),
    ),
    "taskkill": (((), "ends processes", "T1489"),),
    "tasklist": (((), "lists processes", "T1057"),),
    "whoami": (((), "asks who the user is", "T1033"),),
    "systeminfo": (((), "asks about the machine", "T1082"),),
    "hostname": (((), "asks the machine's name", "T1082"),),
    "ipconfig": (((), "asks about the network settings", "T1016"),),
    "arp": (((), "asks which machines are near", "T1018"),),
    "netstat": (((), "lists network connections", "T1049"),),
    "nltest": (((), "asks about the domain", "T1482"),),
    "nslookup": (((), "asks the name service", "T1016"),),
    "ping": (((), "pings a machine (often only to wait)", ""),),
    "certutil": (
        (("urlcache",), "downloads a file", "T1105"),
        (("verifyctl",), "downloads a file", "T1105"),
        (("decode",), "decodes a file", "T1140"),
        (("encode",), "encodes a file", "T1027"),
        ((), "the certificate tool", ""),
    ),
    "bitsadmin": (
        (("/transfer",), "downloads a file as a background job", "T1197"),
        (("/addfile",), "downloads a file as a background job", "T1197"),
        ((), "the background transfer tool", "T1197"),
    ),
    "curl": (((), "transfers a file", "T1105"),),
    "ftp": (((), "transfers a file", "T1105"),),
    "tftp": (((), "transfers a file", "T1105"),),
    "mshta": (((), "runs an HTML application", "T1218.005"),),
    "rundll32": (
        (("*comsvcs*", "*minidump*"), "writes a process's memory to a file", "T1003.001"),
        (("*javascript:*",), "runs script through a library loader", "T1218.011"),
        ((), "runs a function of a library", "T1218.011"),
    ),
    "regsvr32": (
        (("*scrobj*",), "runs a script component", "T1218.010"),
        ((), "registers a library, which runs it", "T1218.010"),
    ),
    "msiexec": (((), "runs an installer package", "T1218.007"),),
    "cmstp": (((), "installs a connection profile, which can run code", "T1218.003"),),
    "installutil": (((), "runs a .NET installer class", "T1218.004"),),
    "odbcconf": (((), "configures ODBC, which can load a library", "T1218.008"),),
    "regasm": (((), "registers a .NET assembly, which runs it", "T1218.009"),),
    "regsvcs": (((), "registers a .NET assembly, which runs it", "T1218.009"),),
    "msbuild": (((), "builds a project, which can hold code to run", "T1127.001"),),
    "wscript": (((), "runs a script", "T1059.005"),),
    "cscript": (((), "runs a script", "T1059.005"),),
    "forfiles": (((), "runs a command for each file", "T1202"),),
    "pcalua": (((), "runs a program through the compatibility assistant", "T1202"),),
    "attrib": (
        (("+h",), "hides files", "T1564.001"),
        (("+s",), "marks files as the system's", "T1564.001"),
        ((), "changes file attributes", "T1222.001"),
    ),
    "icacls": (
        (("/grant",), "gives access to files", "T1222.001"),
        ((), "changes or shows access to files", "T1222.001"),
    ),
    "cacls": (((), "changes or shows access to files", "T1222.001"),),
    "takeown": (((), "takes ownership of files", "T1222.001"),),
    "netsh": (
        (("*firewall", "off"), "turns the firewall off", "T1562.004"),
        (("*firewall", "disable"), "turns the firewall off", "T1562.004"),
        (("*firewall",), "changes the firewall", "T1562.004"),
        (("portproxy",), "forwards a port", "T1090.001"),
        (("wlan", "key=clear"), "shows saved wireless keys", "T1552.001"),
        ((), "changes or shows network settings", "T1016"),
    ),
    "esentutl": (((), "copies or repairs a database, locked files too", "T1003.003"),),
    "ntdsutil": (((), "reaches the directory database", "T1003.003"),),
    "dism": (
        (("*defender*",), "removes or turns off Defender", "T1562.001"),
        ((), "changes Windows features", ""),
    ),
    "del": (((), "deletes files", "T1070.004"),),
    "erase": (((), "deletes files", "T1070.004"),),
    "rd": (((), "deletes a directory", "T1070.004"),),
    "rmdir": (((), "deletes a directory", "T1070.004"),),
}
PROGRAMS["pwsh"] = PROGRAMS["powershell"]
PROGRAMS["net1"] = PROGRAMS["net"]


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
    `cmdshell` could not take apart."""
    for command in split(line):
        report(os, command)
        runs = RUNS.get(command.name)
        inner = runs(command.rest) if runs is not None and depth < DEPTH else None
        if inner:
            read(os, inner, depth + 1)


# What commands do to the made-up machine. These are the things themselves, for every
# reader: `reg`, PowerShell and a script each set a registry value through `set_value`.

ROOTS = {
    "hkey_current_user": "HKCU", "hkcu": "HKCU", "hkey_local_machine": "HKLM", "hklm": "HKLM",
    "hkey_classes_root": "HKCR", "hkcr": "HKCR", "hkey_users": "HKU", "hku": "HKU",
}  # fmt: skip
REG_SZ, REG_DWORD = 1, 4
# A value's type as `reg` and the script host name it, and as PowerShell does.
TYPES = {
    "reg_sz": 1, "reg_expand_sz": 2, "reg_binary": 3, "reg_dword": 4, "reg_multi_sz": 7,
    "string": 1, "expandstring": 2, "binary": 3, "dword": 4, "multistring": 7,
}  # fmt: skip


@dataclass(frozen=True)
class Key:
    """A registry key: its root in short, the keys under it, and whether it was written
    with a backslash at its end (the script host's way to mean the key's own value)."""

    root: str
    parts: tuple[str, ...] = ()
    ended: bool = False

    @property
    def text(self) -> str:
        return "\\".join((self.root, *self.parts))

    def parted(self) -> tuple[Key, str]:
        """The key as the key above it and its last name: a value's key and the value."""
        return Key(self.root, self.parts[:-1]), "".join(self.parts[-1:])


@v_args(inline=True)
class _Keyed(Transformer[Token, "Key | None"]):
    def start(self, root: Token, *parts: Token | None) -> Key | None:
        short = ROOTS.get(root.lower())
        named = tuple(str(one) for one in parts if one is not None)
        return None if short is None else Key(short, named, parts[-1:] == (None,))


# A key as `reg` writes it (`HKCU\Software\x`), as PowerShell does (`HKCU:\Software\x`,
# `Registry::HKEY_USERS\x`) and as the script host does.
_KEY = Grammar(
    r"""
    start: _PROVIDER? ROOT _DRIVE? (_SEP [PART])*
    _PROVIDER.2: "registry::"i
    ROOT: /[^\\:]+/
    _DRIVE: ":"
    _SEP: "\\"
    PART: /[^\\]+/
    """,
    transformer=_Keyed(),
)


def key_of(written: str) -> Key | None:
    """The registry key `written` names, or nothing when it names none."""
    try:
        return _KEY.parse(written)
    except LarkError:
        return None


def note(os: Windows, kind: str, name: str, said: str) -> None:
    """Keep what a command made or changed that has no model of its own."""
    os.store.made.setdefault(kind, {})[name] = said


def noted(os: Windows, kind: str) -> dict[str, str]:
    """What commands have made of one kind, without making a place for it."""
    return os.store.made.get(kind, {})


def make_key(os: Windows, key: Key) -> None:
    os.store.keys.setdefault(key.text, {})


def set_value(os: Windows, key: Key, name: str, kind: int = REG_SZ, data: str = "") -> int:
    """Set a registry value, and give the exit code `reg add` would. A value of a key that
    starts programs at logon is persistence, and the command it holds is said."""
    values = os.store.keys.setdefault(key.text, {})
    try:
        held = int(data, 0).to_bytes(4, "little") if kind == REG_DWORD else encoded(data, True)
    except (ValueError, OverflowError):
        return 1
    # ponytail: text is kept wide, as the registry holds it; a narrow read gets it wide.
    values[name] = (kind, held)
    if key.text.lower().endswith(hide.STARTS):
        os.engine.emit("persistence", f"set {key.text}\\{name}: runs at each logon", "T1547.001")
        read(os, data)
    return 0


def delete_value(os: Windows, key: Key, name: str) -> None:
    os.store.keys.get(key.text, {}).pop(name, None)


def delete_key(os: Windows, key: Key) -> None:
    """Delete a key and every key under it."""
    under = key.text.lower() + "\\"
    for held in [one for one in os.store.keys if (one.lower() + "\\").startswith(under)]:
        del os.store.keys[held]


def make_service(os: Windows, name: str, said: str) -> None:
    os.store.service_states.setdefault(name, STOPPED)
    note(os, "service", name, said)


def set_service(os: Windows, name: str, state: int | None) -> int:
    """Start or stop a service (its new state) or delete it (no state), and give the code
    `sc` would."""
    states = os.store.service_states
    if name not in states:
        return NO_SERVICE
    if state is None:
        del states[name]
    else:
        states[name] = state
    return 0


def end_processes(os: Windows, images: Iterable[str] = (), pids: Iterable[str] = ()) -> int:
    """End the made-up machine's processes of these image names (`*` and `?` are followed)
    and these numbers, and give the exit code `taskkill` would."""
    patterns, numbers = [one.lower() for one in images], {*pids}
    ended = {
        name.lower()
        for pid, _, _, name in hide.PROCESSES[2:]
        if str(pid) in numbers or any(fnmatchcase(name.lower(), one) for one in patterns)
    }
    os.store.ended |= ended
    return 0 if ended else 128


def delete_shadows(os: Windows) -> None:
    note(os, "shadow copies", "all", "deleted")


class Program(Transformer[Token, Any]):
    """A program given its effect on the made-up machine. `words` is the grammar of its
    arguments, whose rules are the things it can be asked to do; the method named after
    the rule that matched does it and gives the exit code. Arguments the grammar does not
    take change nothing."""

    words: ClassVar[Words]

    def __init__(self, os: Windows, path: Callable[[str], str]) -> None:
        super().__init__()
        self.os, self.path = os, path
        # What the program would start, for the reader to follow.
        self.started: list[Command] = []

    def run(self, command: Command) -> int:
        self.command = command
        try:
            tree = self.words.read(command.arguments)
        except LarkError:
            return 0
        code = self.transform(tree)
        return code if isinstance(code, int) else 0


Told = tuple[str, Any]


@v_args(inline=True)
class Reg(Program):
    """`reg add` and `reg delete`."""

    words = Words(
        r"""
        ?start: add | delete
        add: _ADD WORD (told | _WORD)*
        delete: _DELETE WORD (told | _WORD)*
        ?told: _V WORD -> value | _VE -> unnamed | _T WORD -> kind | _D WORD -> data
        _ADD.2: "add"i Z
        _DELETE.2: "delete"i Z
        _V.2: "/v"i Z
        _VE.2: "/ve"i Z
        _T.2: "/t"i Z
        _D.2: "/d"i Z
        """
    )

    def value(self, name: Token) -> Told:
        return "name", str(name)

    def unnamed(self) -> Told:
        return "name", ""

    def kind(self, kind: Token) -> Told:
        return "kind", TYPES.get(kind.lower(), REG_SZ)

    def data(self, data: Token) -> Told:
        return "data", str(data)

    def add(self, written: Token, *told: Told) -> int:
        key, asked = key_of(written), dict(told)
        if key is None:
            return 1
        if "name" not in asked:
            make_key(self.os, key)
            return 0
        kind, data = asked.get("kind", REG_SZ), asked.get("data", "")
        return set_value(self.os, key, asked["name"], kind, data)

    def delete(self, written: Token, *told: Told) -> int:
        key, asked = key_of(written), dict(told)
        if key is None:
            return 1
        if "name" in asked:
            delete_value(self.os, key, asked["name"])
        else:
            delete_key(self.os, key)
        return 0


@v_args(inline=True)
class Sc(Program):
    """`sc`: a service made, changed, started, stopped, deleted or asked about. It writes
    a setting as `binPath= value`: the name ends in the equals sign, and the value is
    the next word (or, as newer systems also take it, the rest of the same one)."""

    words = Words(
        r"""
        ?start: create | config | begin | stop | delete | ask
        create: _CREATE WORD (binpath | _WORD)*
        config: _CONFIG WORD _WORD*
        begin: _START WORD _WORD*
        stop: _STOP WORD _WORD*
        delete: _DELETE WORD _WORD*
        ask: _WORD WORD _WORD*
        binpath: (_BINPATH_ALONE | _BINPATH) WORD
        _CREATE.2: "create"i Z
        _CONFIG.2: "config"i Z
        _START.2: "start"i Z
        _STOP.2: "stop"i Z
        _DELETE.2: "delete"i Z
        _BINPATH_ALONE.3: "binpath="i Z
        _BINPATH.2: "binpath="i
        """
    )

    def _said(self) -> str:
        return " ".join(self.command.arguments[2:])

    def binpath(self, line: Token) -> str:
        return str(line)

    def create(self, name: Token, *lines: str) -> int:
        make_service(self.os, name.lower(), self._said())
        for line in lines:
            read(self.os, line)
        return 0

    def config(self, name: Token) -> int:
        note(self.os, "service", name.lower(), self._said())
        return 0

    def begin(self, name: Token) -> int:
        return set_service(self.os, name.lower(), RUNNING)

    def stop(self, name: Token) -> int:
        return set_service(self.os, name.lower(), STOPPED)

    def delete(self, name: Token) -> int:
        return set_service(self.os, name.lower(), None)

    def ask(self, name: Token) -> int:
        return 0 if name.lower() in self.os.store.service_states else NO_SERVICE


@v_args(inline=True)
class Net(Program):
    """`net`: a service started or stopped, an account made, deleted or asked about, an
    account put in a group."""

    words = Words(
        r"""
        ?start: _START _SWITCH* WORD _WORD*                 -> begin
            | _STOP _SWITCH* WORD _WORD*                    -> stop
            | _USER (WORD | ADD | DELETE | _SWITCH)*        -> user
            | _LOCALGROUP (WORD | ADD | DELETE | _SWITCH)*  -> group
        _START.3: "start"i Z
        _STOP.3: "stop"i Z
        _USER.3: "user"i Z
        _LOCALGROUP.3: "localgroup"i Z
        ADD.3: "/add"i Z
        DELETE.3: ("/delete"i | "/del"i) Z
        _SWITCH.2: "/" /[^\x00]/* Z
        """
    )

    def begin(self, name: Token) -> int:
        return 2 if set_service(self.os, name.lower(), RUNNING) else 0

    def stop(self, name: Token) -> int:
        return 2 if set_service(self.os, name.lower(), STOPPED) else 0

    def user(self, *parts: Token) -> int:
        marks = {one.type for one in parts}
        names = [one.lower() for one in parts if one.type == "WORD"]
        accounts = noted(self.os, "account")
        if not names:
            return 0
        if "ADD" in marks:
            note(self.os, "account", names[0], "made by net user")
            return 0
        if "DELETE" in marks:
            return 0 if accounts.pop(names[0], None) is not None else 2
        return 0 if names[0] in accounts or names[0] == hide.USER.lower() else 2

    def group(self, *parts: Token) -> int:
        names = [str(one) for one in parts if one.type == "WORD"]
        if len(names) > 1 and any(one.type == "ADD" for one in parts):
            note(self.os, "group", names[0].lower(), " ".join(sorted({*names[1:]})))
        return 0


@v_args(inline=True)
class Taskkill(Program):
    """`taskkill`: the processes named or numbered are gone from the list."""

    words = Words(
        r"""
        start: (image | number | _WORD)*
        image: _IM WORD
        number: _PID WORD
        _IM.2: "/im"i Z
        _PID.2: "/pid"i Z
        """
    )

    def image(self, name: Token) -> int:
        return end_processes(self.os, images=[name])

    def number(self, pid: Token) -> int:
        return end_processes(self.os, pids=[pid])

    def start(self, *codes: int) -> int:
        return min(codes, default=128)


@v_args(inline=True)
class Schtasks(Program):
    """`schtasks`: a task made, deleted or asked about. Its command is said, not run."""

    words = Words(
        r"""
        ?start: _CREATE (told | _WORD)*     -> create
            | _DELETE (told | _WORD)*       -> delete
            | (told | _WORD)*               -> ask
        ?told: _TN WORD -> task | _TR WORD -> line
        _CREATE.2: "/create"i Z
        _DELETE.2: "/delete"i Z
        _TN.2: "/tn"i Z
        _TR.2: "/tr"i Z
        """
    )

    def task(self, name: Token) -> Told:
        return "name", name.lower()

    def line(self, text: Token) -> Told:
        return "line", str(text)

    def create(self, *told: Told) -> int:
        asked = {"name": "", "line": "", **dict(told)}
        note(self.os, "task", asked["name"], asked["line"])
        read(self.os, asked["line"])
        return 0

    def delete(self, *told: Told) -> int:
        name = dict(told).get("name", "")
        return 0 if noted(self.os, "task").pop(name, None) is not None else 1

    def ask(self, *told: Told) -> int:
        name = dict(told).get("name")
        return 0 if name is None or name in noted(self.os, "task") else 1


LETTERS = {"r": 1, "h": 2, "s": 4, "a": 0x20}


@v_args(inline=True)
class Attrib(Program):
    """`attrib`: attributes set and cleared on each file named (`*` and `?` are followed).
    A change is a sign and one letter; a later change of a letter undoes an earlier one."""

    words = Words(
        r"""
        start: (plus | minus | _SWITCH | WORD)*
        plus: _PLUS WORD
        minus: _MINUS WORD
        _PLUS.3: /\+(?=[^\x00]\x00)/
        _MINUS.3: /-(?=[^\x00]\x00)/
        _SWITCH.2: /[-+\/]/ /[^\x00]/* Z
        """
    )
    on = 0
    off = 0

    def plus(self, letter: Token) -> Any:
        bit = LETTERS.get(letter.lower(), 0)
        self.on, self.off = self.on | bit, self.off & ~bit
        return Discard

    def minus(self, letter: Token) -> Any:
        bit = LETTERS.get(letter.lower(), 0)
        self.on, self.off = self.on & ~bit, self.off | bit
        return Discard

    def start(self, *files: Token) -> int:
        os, done = self.os, 1
        for written in files:
            for full in winfs.matching(os, self.path(written)):
                held = winfs.attributes(os, full)
                os.store.attributes[full.lower()] = (held | self.on) & ~self.off
                done = 0
        return done


@v_args(inline=True)
class Vssadmin(Program):
    """`vssadmin delete shadows`."""

    words = Words(
        r"""
        start: _DELETE _SHADOWS _WORD*
        _DELETE.2: "delete"i Z
        _SHADOWS.2: "shadows"i Z
        """
    )

    def start(self) -> int:
        delete_shadows(self.os)
        return 0


# What `wmic ... where` asks of a process: its name, exactly or by a pattern of WQL, in
# which `%` is any text and `_` any one character.
_WILD = str.maketrans({"%": "*", "_": "?"})


@v_args(inline=True)
class _Named(Transformer[Token, str]):
    def exactly(self, name: Token | None) -> str:
        return str(name or "")

    def like(self, name: Token | None) -> str:
        return str(name or "").translate(_WILD)


_CONDITION = Grammar(
    r"""
    ?start: _OPEN? _NAME _IS _value _CLOSE?     -> exactly
        | _OPEN? _NAME _LIKE _value _CLOSE?     -> like
    _value: _SINGLE [IN_SINGLE] _SINGLE | _DOUBLE [IN_DOUBLE] _DOUBLE | BARE
    _OPEN: "("
    _CLOSE: ")"
    _NAME: "name"i
    _IS: "="
    _LIKE: "like"i
    _SINGLE: "'"
    _DOUBLE: "\""
    IN_SINGLE: /[^']+/
    IN_DOUBLE: /[^"]+/
    BARE: /[^\s'"()=]+/
    %import ouro.BLANK
    %ignore BLANK
    """,
    transformer=_Named(),
)


@v_args(inline=True)
class Wmic(Program):
    """`wmic`: the shadow copies deleted, processes ended by name, a program started. With
    a `/node:` it asks another machine: nothing changes here, and what it would start
    there is only said."""

    words = Words(
        r"""
        ?start: _SWITCH* (shadows | ended | created)
            | _SWITCH* _NODE (_SWITCH | _NODE)* _PROCESS _CALL _CREATE WORD* -> remote
        shadows: _SHADOWCOPY (_WHERE _WORD+)? _DELETE _WORD*
        ended: _PROCESS _WHERE WORD+ (_DELETE | _CALL _TERMINATE) _WORD*
        created: _PROCESS _CALL _CREATE WORD*
        _SHADOWCOPY.2: "shadowcopy"i Z
        _PROCESS.2: "process"i Z
        _WHERE.2: "where"i Z
        _DELETE.2: "delete"i Z
        _CALL.2: "call"i Z
        _TERMINATE.2: "terminate"i Z
        _CREATE.2: "create"i Z
        _NODE.3: "/node:"i /[^\x00]/* Z
        _SWITCH.2: "/" /[^\x00]/* Z
        """
    )

    def shadows(self) -> int:
        delete_shadows(self.os)
        return 0

    def ended(self, *condition: Token) -> int:
        # ponytail: one condition on the name; `or`, `and` and other properties end nothing.
        try:
            wanted = _CONDITION.parse(" ".join(condition))
        except LarkError:
            return 0
        return end_processes(self.os, images=[wanted])

    def created(self, *said: Token) -> int:
        self.started.append(command_of(" ".join(said)))
        return 0

    def remote(self, *said: Token) -> int:
        read(self.os, " ".join(said))
        return 0


@v_args(inline=True)
class Bcdedit(Program):
    """`bcdedit /set`: a boot setting, which no model reads, is noted."""

    words = Words(
        r"""
        start: _SET _ID? WORD WORD _WORD*
        _SET.2: "/set"i Z
        _ID.2: "{" /[^\x00]/* Z
        """
    )

    def start(self, name: Token, value: Token) -> int:
        note(self.os, "boot setting", name.lower(), str(value))
        return 0


@v_args(inline=True)
class Netsh(Program):
    """`netsh`: the firewall turned off, a rule added or deleted."""

    words = Words(
        r"""
        ?start: _ADVFIREWALL _SET _WORD _STATE _OFF _WORD*                  -> off
            | _FIREWALL _SET _OPMODE (_DISABLE | _MODE_DISABLE) _WORD*      -> off
            | _ADVFIREWALL _FIREWALL _ADD _RULE (named | _WORD)*            -> add
            | _ADVFIREWALL _FIREWALL _DELETE _RULE (named | _WORD)*         -> delete
        named: _NAME WORD
        _ADVFIREWALL.2: "advfirewall"i Z
        _FIREWALL.2: "firewall"i Z
        _SET.2: "set"i Z
        _STATE.2: "state"i Z
        _OFF.2: "off"i Z
        _OPMODE.2: "opmode"i Z
        _DISABLE.2: "disable"i Z
        _MODE_DISABLE.2: "mode=disable"i Z
        _ADD.2: "add"i Z
        _DELETE.2: "delete"i Z
        _RULE.2: "rule"i Z
        _NAME.3: "name="i
        """
    )

    def named(self, name: Token) -> str:
        return name.lower()

    def off(self) -> int:
        note(self.os, "firewall", "state", "off")
        return 0

    def add(self, *names: str) -> int:
        for name in names[:1]:
            note(self.os, "firewall rule", name, " ".join(self.command.arguments))
        return 0

    def delete(self, *names: str) -> int:
        for name in names[:1]:
            noted(self.os, "firewall rule").pop(name, None)
        return 0


@v_args(inline=True)
class Wevtutil(Program):
    """`wevtutil cl`: an event log cleared."""

    words = Words(
        r"""
        start: _CLEAR WORD _WORD*
        _CLEAR.2: ("cl"i | "clear-log"i) Z
        """
    )

    def start(self, log: Token) -> int:
        note(self.os, "event log", log.lower(), "cleared")
        return 0


@v_args(inline=True)
class Access(Program):
    """`icacls`, `cacls` and `takeown`: who may open the file named first is changed."""

    words = Words(
        r"""
        start: _SWITCH* WORD _WORD*
        _SWITCH.2: "/" /[^\x00]/* Z
        """
    )

    def start(self, target: Token) -> int:
        # ponytail: no model reads who may open a file, so the change is only noted.
        note(self.os, "access", self.path(target).lower(), " ".join(self.command.arguments))
        return 0


# A file in the armour `certutil -encode` gives it: lines of base64 between two lines of
# dashes.
_ARMOURED = Grammar(
    r"""
    start: (_ARMOUR | TEXT)*
    _ARMOUR.2: "-----" /[^\n]*/
    TEXT: /[^\n]+/
    %ignore "\n"
    """
)


def _unarmoured(data: bytes) -> bytes:
    return base64.b64decode("".join(_ARMOURED.parse(data.decode("latin-1")).children))


def _armoured(data: bytes) -> bytes:
    body = base64.encodebytes(data).replace(b"\n", b"\r\n")
    return b"-----BEGIN CERTIFICATE-----\r\n" + body + b"-----END CERTIFICATE-----\r\n"


def _unhexed(data: bytes) -> bytes:
    return bytes.fromhex(data.decode("ascii"))


@v_args(inline=True)
class Certutil(Program):
    """`certutil -decode`, `-decodehex` and `-encode` of a file on the made-up disk."""

    words = Words(
        r"""
        start: _SWITCH* (decode | decodehex | encode)
        decode: _DECODE _SWITCH* WORD _SWITCH* WORD _SWITCH*
        decodehex: _DECODEHEX _SWITCH* WORD _SWITCH* WORD _WORD*
        encode: _ENCODE _SWITCH* WORD _SWITCH* WORD _SWITCH*
        _LEAD: "-" | "/"
        _DECODE.3: _LEAD "decode"i Z
        _DECODEHEX.3: _LEAD "decodehex"i Z
        _ENCODE.3: _LEAD "encode"i Z
        _SWITCH.2: _LEAD /[^\x00]/* Z
        """
    )

    def start(self, code: int) -> int:
        return code

    def decode(self, source: Token, target: Token) -> int:
        return self._made(source, target, "decode", _unarmoured)

    def decodehex(self, source: Token, target: Token) -> int:
        return self._made(source, target, "decodehex", _unhexed)

    def encode(self, source: Token, target: Token) -> int:
        return self._made(source, target, "encode", _armoured)

    def _made(self, source: str, target: str, verb: str, made_of: Callable[[bytes], bytes]) -> int:
        os, old, new = self.os, self.path(source), self.path(target)
        if winfs.kind(os, old) != winfs.ARCHIVE:
            return 2
        low = old.lower()
        data = winfs.read_at(os, low, 0, winfs.size_of(os, low))
        try:
            made = made_of(data)
        except ValueError:
            return 1
        winfs.write_path(os, new, made)
        os.engine.emit("command wrote a file", f"{new}: {len(made)} bytes ({verb}d)", "T1140")
        return 0


# The command `forfiles` runs for each file, in which `@file` and `@path` stand for the
# file.
_PLACES = Grammar(
    r"""
    start: (FILE | PATH | TEXT | AT)*
    FILE.2: "@file"i
    PATH.2: "@path"i
    TEXT: /[^@]+/
    AT: "@"
    """
)
# ponytail: `@file` and `@path` only; `@fname`, `@ext` and the rest stay as written.
PLACED: dict[str, Callable[[str], str]] = {
    "FILE": lambda full: f'"{ntpath.basename(full)}"',
    "PATH": lambda full: f'"{full}"',
}


def _placed(pieces: list[Token], full: str) -> str:
    """The command of `forfiles` for one file."""
    return "".join(PLACED[one.type](full) if one.type in PLACED else one for one in pieces)


@v_args(inline=True)
class Forfiles(Program):
    """`forfiles /p folder /m mask /c "command"`: the command once for each file."""

    words = Words(
        r"""
        start: (told | _WORD)*
        ?told: _P WORD -> folder | _M WORD -> mask | _C WORD -> line
        _P.2: "/p"i Z
        _M.2: "/m"i Z
        _C.2: "/c"i Z
        """
    )

    def folder(self, written: Token) -> Told:
        return "folder", str(written)

    def mask(self, written: Token) -> Told:
        return "mask", str(written)

    def line(self, text: Token) -> Told:
        return "line", str(text)

    def start(self, *told: Told) -> int:
        asked = {"folder": ".", "mask": "*", "line": "", **dict(told)}
        pieces = _PLACES.parse(asked["line"]).children
        found = winfs.matching(self.os, ntpath.join(self.path(asked["folder"]), asked["mask"]))
        if pieces:
            self.started += [command_of(_placed(pieces, full)) for full in found[:ROUNDS]]
        return 0


@v_args(inline=True)
class Pcalua(Program):
    """`pcalua -a program -c arguments`: the program, started through the compatibility
    assistant."""

    words = Words(
        r"""
        start: (told | _WORD)*
        ?told: _A WORD -> program | _C WORD -> given
        _A.2: "-a"i Z
        _C.2: "-c"i Z
        """
    )

    def program(self, written: Token) -> Told:
        return "program", str(written)

    def given(self, text: Token) -> Told:
        return "given", str(text)

    def start(self, *told: Told) -> int:
        asked = dict(told)
        if "program" in asked:
            self.started.append(Command(asked["program"], asked.get("given", "")))
        return 0


# A program's effect is made from the machine and from how it reads a path as written.
EFFECTS: dict[str, Callable[[Windows, Callable[[str], str]], Program]] = {
    "reg": Reg, "sc": Sc, "net": Net, "net1": Net, "taskkill": Taskkill, "schtasks": Schtasks,
    "attrib": Attrib, "vssadmin": Vssadmin, "wmic": Wmic, "bcdedit": Bcdedit, "netsh": Netsh,
    "wevtutil": Wevtutil, "icacls": Access, "cacls": Access, "takeown": Access,
    "certutil": Certutil, "forfiles": Forfiles, "pcalua": Pcalua,
}  # fmt: skip
