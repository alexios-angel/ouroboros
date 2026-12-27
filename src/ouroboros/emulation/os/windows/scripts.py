"""PowerShell, and scripts for the Windows script host, read without being run.

A program that lives off the land hands text to `powershell`, `cscript`,
`wscript` or `mshta`. Nothing is run. The text is read for what it plainly
says: which commands it names (aliases undone, backticks and joined strings put
back together, base64 decoded), which objects a script makes (`WScript.Shell`,
`Scripting.FileSystemObject`, an HTTP request) and what it calls on them. Each
is said as an event, and what has a model is done to the made-up machine: a
file written or deleted, a registry value set, a shortcut saved, a process or
service stopped, a command handed on to `cmdshell`.

These are readers of straight-line text, not interpreters.

ponytail: no functions, loops, conditions or arithmetic are followed in either
language; a value is known only when it is a literal, joined literals, or a
variable given one. A statement that is not understood is counted and passed
over. `.vbe` and `.jse` (encoded scripts) and `.wsf` are not read. Grow this
into an interpreter only when samples are seen to hide what they do behind
control flow.
"""

from __future__ import annotations

import base64
import binascii
import ntpath
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from lark import Token, Transformer, Tree, v_args
from lark.exceptions import LarkError
from lark.visitors import Interpreter

import ouroboros.emulation.os.windows.cmdshell as cmdshell
import ouroboros.emulation.os.windows.lolbins as lolbins
import ouroboros.emulation.os.windows.shell_commands as shell_commands
import ouroboros.emulation.os.windows.winfs as winfs
from ouroboros.core.grammar import Grammar, Words
from ouroboros.emulation.os.windows.lolbins import Command, Told
from ouroboros.emulation.os.windows.network import RUNNING, STOPPED
from ouroboros.emulation.os.windows.shell_line import WROTE, Session, expand

DEPTH = 6


def _file(session: Session, written: str) -> str | None:
    """The text of a script on the made-up disk."""
    os = session.os
    full = session.path(written)
    if winfs.kind(os, full) != winfs.ARCHIVE:
        os.engine.emit(lolbins.KIND, f"script {full}: not on the made-up disk, not read")
        return None
    low = full.lower()
    data = winfs.read_at(os, low, 0, winfs.size_of(os, low))
    wide = data[:2] == b"\xff\xfe"
    return data[2:].decode("utf-16-le", "replace") if wide else data.decode("cp1252", "replace")


# PowerShell.

# PowerShell text. A statement is a run of items; brackets nest, a script block holds
# statements of its own, and text handed to `FromBase64String` is a rule, so it is found
# however deep it sits. The lexer takes the quotes off a string and the backticks out of a
# name (`I`EX`), which only hide it.
POWERSHELL = r"""
    start: _statements
    _statements: _END* (statement _END+)* [statement]
    statement: item+
    ?item: STRING | PARAMETER | PUNCT | WORD | encoded | block | group
    encoded: _FROM64 "(" STRING ")"
    block: "{" _statements "}"
    group: "(" (item | _END)* ")" | "[" (item | _END)* "]"
    STRING: "'" (/[^']/ | "''")* "'" | "\"" (/[^"`]/ | "`" /./ | "\"\"")* "\""
    _FROM64.3: _PLAIN* "frombase64string"i
    PARAMETER.2: /-[a-z][a-z0-9]*:?(?=[\s)}]|$)/i
    PUNCT: "," | "=" | "+"
    WORD: _PLAIN+
    _PLAIN: /[^\s'";|(){}\[\],=+]/
    _END: ";" | "\n" | "|"
    %import ouro.BLANK
    %ignore BLANK
"""


def _unquoted(token: Token) -> Token:
    body, double = token[1:-1], token[0] == '"'
    return token.update(
        value=body.replace('""', '"').replace("`", "") if double else body.replace("''", "'")
    )


_POWERSHELL = Grammar(
    POWERSHELL,
    lexer_callbacks={
        "STRING": _unquoted,
        "WORD": lambda token: token.update(value=token.replace("`", "")),
        "PARAMETER": lambda token: token.update(value=token[1:].lower().rstrip(":")),
    },
)
ALIASES = {
    "iex": "invoke-expression", "iwr": "invoke-webrequest", "wget": "invoke-webrequest",
    "curl": "invoke-webrequest", "irm": "invoke-restmethod", "saps": "start-process",
    "start": "start-process", "rm": "remove-item", "del": "remove-item", "ri": "remove-item",
    "erase": "remove-item", "rd": "remove-item", "rmdir": "remove-item", "ni": "new-item",
    "md": "mkdir", "sc": "set-content", "ac": "add-content", "gc": "get-content",
    "cat": "get-content", "type": "get-content", "cp": "copy-item", "copy": "copy-item",
    "cpi": "copy-item", "mv": "move-item", "move": "move-item", "mi": "move-item",
    "ren": "rename-item", "rni": "rename-item", "sp": "set-itemproperty",
    "rp": "remove-itemproperty", "spps": "stop-process", "kill": "stop-process",
    "spsv": "stop-service", "sasv": "start-service", "gwmi": "get-wmiobject",
    "gcim": "get-ciminstance", "icm": "invoke-command", "sleep": "start-sleep",
    "gps": "get-process", "ps": "get-process", "gsv": "get-service", "sv": "set-variable",
    "nal": "new-alias", "sal": "set-alias", "echo": "write-output", "write": "write-output",
    "ipmo": "import-module", "gp": "get-itemproperty", "ls": "get-childitem",
    "dir": "get-childitem", "gci": "get-childitem",
}  # fmt: skip
# What a command of PowerShell's own does, and the technique it is evidence of.
CMDLETS: dict[str, tuple[str, str]] = {
    "invoke-expression": ("runs text as a script", "T1059.001"),
    "invoke-webrequest": ("fetches from the network", "T1105"),
    "invoke-restmethod": ("fetches from the network", "T1105"),
    "start-bitstransfer": ("downloads a file as a background job", "T1197"),
    "start-process": ("starts a program", "T1106"),
    "invoke-command": ("runs a script block, on another machine when one is named", "T1021.006"),
    "invoke-wmimethod": ("calls a WMI method", "T1047"),
    "invoke-cimmethod": ("calls a WMI method", "T1047"),
    "get-wmiobject": ("asks through WMI", "T1047"),
    "get-ciminstance": ("asks through WMI", "T1047"),
    "remove-item": ("deletes files", "T1070.004"),
    "new-item": ("makes a file, a directory or a registry key", ""),
    "mkdir": ("makes a directory", ""),
    "set-content": ("writes a file", ""),
    "add-content": ("adds to a file", ""),
    "out-file": ("writes a file", ""),
    "copy-item": ("copies a file", ""),
    "move-item": ("moves a file", ""),
    "rename-item": ("renames a file", ""),
    "set-itemproperty": ("sets a registry value", "T1112"),
    "new-itemproperty": ("sets a registry value", "T1112"),
    "remove-itemproperty": ("deletes a registry value", "T1112"),
    "stop-process": ("ends processes", "T1489"),
    "stop-service": ("stops a service", "T1489"),
    "start-service": ("starts a service", "T1569.002"),
    "set-service": ("changes a service", "T1543.003"),
    "new-service": ("makes a service", "T1543.003"),
    "set-mppreference": ("changes Defender's settings", "T1562.001"),
    "add-mppreference": ("adds a Defender exclusion", "T1562.001"),
    "register-scheduledtask": ("makes a scheduled task", "T1053.005"),
    "unregister-scheduledtask": ("deletes a scheduled task", "T1053.005"),
    "new-localuser": ("makes an account", "T1136.001"),
    "add-localgroupmember": ("adds an account to a group", "T1098"),
    "clear-eventlog": ("clears an event log", "T1070.001"),
    "set-executionpolicy": ("sets the script policy", "T1059.001"),
    "import-module": ("loads a module", "T1059.001"),
    "add-type": ("compiles and loads code", "T1059.001"),
    "get-process": ("lists processes", "T1057"),
    "get-service": ("asks about services", "T1007"),
    "get-childitem": ("lists files", "T1083"),
    "get-content": ("reads a file", ""),
    "get-itemproperty": ("reads the registry", "T1012"),
    "compress-archive": ("packs files into an archive", "T1560.001"),
    "new-netfirewallrule": ("adds a firewall rule", "T1562.004"),
    "set-netfirewallprofile": ("changes the firewall", "T1562.004"),
    "start-sleep": ("waits", ""),
}


@dataclass
class _Call:
    """One PowerShell command with its arguments sorted out."""

    name: str
    plain: list[str] = field(default_factory=list)
    named: dict[str, str] = field(default_factory=dict)

    def get(self, *names: str, at: int = 0) -> str | None:
        """A parameter by any unambiguous start of its name, else the argument at `at`."""
        for name in names:
            for given, value in self.named.items():
                if given and name.startswith(given):
                    return value
        return self.plain[at] if len(self.plain) > at else None


def _do(session: Session, call: _Call) -> None:
    """Give one PowerShell command its effect on the made-up machine."""
    os = session.os
    name = call.name
    target = call.get("path", "literalpath", "filepath", "name")
    # A path PowerShell writes may name a registry key (`HKCU:\Software\x`).
    key = lolbins.key_of(target) if target else None
    if name == "start-process" and target:
        cmdshell.follow(session, Command(target, call.get("argumentlist", at=1) or ""))
    elif name == "remove-item" and target:
        if key is not None:
            lolbins.delete_key(os, key)
        else:
            shell_commands.delete_files(session, target)
    elif name in ("mkdir", "new-item") and target:
        folder = (
            name == "mkdir" or (call.get("itemtype", "type", at=9) or "").lower() == "directory"
        )
        if key is not None:
            lolbins.make_key(os, key)
        elif folder:
            shell_commands.make_folder(session, target)
        else:
            winfs.write_path(os, session.path(target), (call.get("value", at=9) or "").encode())
    elif name in ("set-content", "add-content", "out-file") and target:
        # PowerShell ends what it writes with a new line unless told not to.
        # ponytail: the system's one-byte encoding; Windows PowerShell's Out-File writes
        # UTF-16, do that when a sample reads such a file back.
        text = call.get("value", "inputobject", at=1) or ""
        text += "" if "nonewline" in call.named else "\r\n"
        winfs.write_path(os, session.path(target), text.encode("cp1252", "replace"),
                         append=name == "add-content" or "append" in call.named)  # fmt: skip
        os.engine.emit(WROTE, f"{session.path(target)}: {len(text)} bytes, by PowerShell")
    elif name in ("copy-item", "move-item") and target and call.get("destination", at=1):
        shell_commands.copy_files(
            session, target, call.get("destination", at=1), move=name == "move-item"
        )
    elif name == "rename-item" and target and call.get("newname", at=1):
        shell_commands.rename_file(session, target, call.get("newname", at=1) or "")
    elif name in ("set-itemproperty", "new-itemproperty", "remove-itemproperty") and target:
        value = call.get("name", at=1)
        if key is None or value is None:
            return
        if name == "remove-itemproperty":
            lolbins.delete_value(os, key, value)
        else:
            kind = (call.get("propertytype", "type", at=9) or "").lower()
            data = call.get("value", at=2) or ""
            lolbins.set_value(os, key, value, lolbins.TYPES.get(kind, lolbins.REG_SZ), data)
    elif name == "stop-process":
        named, number = call.get("name", "processname"), call.get("id", at=9)
        if named:
            lolbins.end_processes(os, images=[f"{named}.exe"])
        elif number:
            lolbins.end_processes(os, pids=[number])
    elif name in ("stop-service", "start-service") and (service := call.get("name")):
        lolbins.set_service(os, service.lower(), RUNNING if name == "start-service" else STOPPED)
    elif name in ("set-mppreference", "add-mppreference"):
        for setting, value in call.named.items():
            lolbins.note(os, "defender", setting, value or "set")
    elif name == "register-scheduledtask":
        lolbins.note(os, "task", (call.get("taskname") or "").lower(), "made by PowerShell")
    elif name == "unregister-scheduledtask":
        lolbins.noted(os, "task").pop((call.get("taskname") or "").lower(), None)
    elif name == "new-localuser" and call.get("name"):
        lolbins.note(os, "account", (call.get("name") or "").lower(), "made by PowerShell")
    elif name == "clear-eventlog" and call.get("logname"):
        lolbins.note(os, "event log", (call.get("logname") or "").lower(), "cleared")
    elif name not in CMDLETS and (name in lolbins.PROGRAMS or name in cmdshell.BUILTINS):
        # A program of Windows named inside PowerShell is run as any other.
        rest = " ".join([*call.plain, *(f"-{k} {v}" for k, v in call.named.items())])
        cmdshell.follow(session, Command(name, rest))


def _joined(item: Token | Tree[Token]) -> Token | Tree[Token]:
    """Brackets that hold only strings joined by `+` are that one text: `('a'+'b')`."""
    parts = item.children if isinstance(item, Tree) and item.data == "group" else []
    strings = [one for one in parts if isinstance(one, Token) and one.type == "STRING"]
    if not strings or any(one not in strings and one != "+" for one in parts):
        return item
    return strings[0].update(value="".join(strings))


class _PowerShell(Interpreter[Token, Any]):
    """Says each command of PowerShell text and does what has a model."""

    def __init__(self, session: Session, depth: int) -> None:
        self.session, self.depth = session, depth
        # Text a variable was given, and text found in base64 in the statement being read.
        self.known: dict[str, str] = {}
        self.decoded: list[str] = []

    def encoded(self, tree: Tree[Token]) -> None:
        try:
            raw = base64.b64decode(str(tree.children[0]), validate=True)
        except binascii.Error:
            return
        text = raw.decode("utf-16-le" if raw[1:2] == b"\0" else "utf-8", "replace")
        if text.isprintable() or "\n" in text:
            self.session.os.engine.emit("decoded command", repr(text), "T1027.010")
            self.decoded.append(text)

    def statement(self, tree: Tree[Token]) -> None:
        os = self.session.os
        self.decoded = []
        self.visit_children(tree)
        # What stands outside brackets is the command: `'a' + 'b'` is one text, and a
        # variable given text stands for it.
        items: list[Token] = []
        for item in (one for one in map(_joined, tree.children) if isinstance(one, Token)):
            joins = items[-2:-1] and items[-1] == "+" and items[-2].type == item.type == "STRING"
            if joins:
                items[-2:] = [items[-2].update(value=items[-2] + item)]
            else:
                held = self.known.get(item.lower()) if item.type == "WORD" else None
                items.append(item if held is None else item.update(type="STRING", value=held))
        items = [one for one in items if one not in ("&", ".") or one.type != "WORD"]
        if len(items) == 3 and items[1] == "=" and items[2].type == "STRING":
            self.known[items[0].lower()] = str(items[2])
            return
        if not items or items[0].type != "WORD":
            return
        call = _Call(ALIASES.get(items[0].lower(), items[0].lower()))
        flag: str | None = None
        for item in (one for one in items[1:] if one.type != "PUNCT"):
            if item.type == "PARAMETER":
                flag = str(item)
                call.named[flag] = ""
            elif flag is not None:
                call.named[flag], flag = str(item), None
            else:
                call.plain.append(str(item))
        found = CMDLETS.get(call.name)
        if found is not None:
            said = " ".join(str(one) for one in items)
            os.engine.emit(lolbins.KIND, f"powershell {call.name}: {found[0]}: {said!r}", found[1])
        if call.name == "invoke-expression":
            for text in (*call.plain[:1], *self.decoded):
                powershell_text(self.session, text, self.depth + 1)
        else:
            _do(self.session, call)


def powershell_text(session: Session, text: str, depth: int = 0) -> None:
    """Read PowerShell text: say each command, and do what has a model."""
    if depth > DEPTH:
        return
    low = text.lower()
    if "win32_shadowcopy" in low and "delete" in low:
        lolbins.note(session.os, "shadow copies", "all", "deleted")
    try:
        tree = _POWERSHELL.parse(text)
    except LarkError:
        return
    _PowerShell(session, depth).visit(tree)


def _powershell(session: Session, command: Command) -> None:
    """PowerShell: the script its command line carries, or the file it names."""
    script = command.script or lolbins.Script()
    text = script.text if script.file is None else _file(session, script.file)
    powershell_text(session, text or "")


# The script host: VBScript and JScript.

# A script as statements: strings and comments are found first, so that a separator inside
# one is text. VBScript separates with a new line or a colon and comments with `'`;
# JScript separates with `;`, a new line or a brace.
PIECES = {
    "vbs": r"""
        start: (STRING | COMMENT | SEP | OTHER)*
        STRING: "\"" (/[^"\n]/ | "\"\"")* "\""
        COMMENT: "'" /[^\n]/*
        SEP: ":" | "\n"
        OTHER: /[^"':\n]/+
    """,
    "js": r"""
        start: (STRING | COMMENT | SEP | OTHER | SLASH)*
        STRING: DOUBLE_QUOTED | SINGLE_QUOTED
        COMMENT: CPP_COMMENT | C_COMMENT
        SEP: ";" | "\n" | "{" | "}"
        OTHER: /[^"';\n{}\/]/+
        SLASH: "/"
        %import common (CPP_COMMENT, C_COMMENT)
        %import ouro (DOUBLE_QUOTED, SINGLE_QUOTED)
    """,
}
_PIECES = {language: Grammar(grammar) for language, grammar in PIECES.items()}
# One statement of either language, as far as it is read: a value given to a name or to a
# property, or a method called, with or without parentheses.
STATEMENT = r"""
    ?start: assign | call
    assign: _keyword? target "=" value
    _keyword: _SET | _VAR | _DIM | _LET | _CONST
    call: _CALL? target (_OPEN values ")" | values)
        | _CALL? reference "." target (_OPEN values ")" | values) -> chained
    target: NAME ("." NAME)*
    values: [value ("," [value])*]
    value: term (_JOIN term)*
    ?term: STRING | NUMBER | reference
    reference: [NEW] target [_OPEN values ")"]
    // A name that is exactly one of these words is that word where the grammar allows it.
    _SET: "set"i
    _VAR: "var"i
    _DIM: "dim"i
    _LET: "let"i
    _CONST: "const"i
    _CALL: "call"i
    NEW: "new"i
    _OPEN: "("
    _JOIN: "&" | "+"
    // VBScript writes a quote inside a string as two.
    STRING: "\"" (/[^"\\\n]/ | "\\" /./ | "\"\"")* "\"" | SINGLE_QUOTED
    %import ouro.DOLLAR_NAME -> NAME
    %import ouro (NUMBER, SINGLE_QUOTED, BLANK)
    %ignore BLANK
    // What an `mshta` one-liner ends with to shut its window.
    %ignore "(window.close)"i
"""
_STATEMENT = Grammar(STATEMENT)
# What making an object says, by the start of its name.
OBJECTS = {
    "wscript.shell": ("runs programs and reaches the registry", "T1059"),
    "shell.application": ("runs programs through the shell", "T1059"),
    "scripting.filesystemobject": ("reaches files", ""),
    "msxml2.": ("asks the network", "T1105"),
    "microsoft.xmlhttp": ("asks the network", "T1105"),
    "winhttp.": ("asks the network", "T1105"),
    "adodb.stream": ("writes bytes to a file", "T1105"),
    "schedule.service": ("reaches scheduled tasks", "T1053.005"),
    "wscript.network": ("asks about the network and its shares", "T1016"),
    "winmgmts": ("asks through WMI", "T1047"),
}


@dataclass(frozen=True)
class _Reference:
    """A name a script reads or calls: as written in lower case, whether `new` stands
    before it, and its arguments when it is called."""

    name: str
    new: bool = False
    arguments: list[str | None] | None = None


@v_args(inline=True)
class _Script(Transformer[Token, Any]):
    """Evaluates one statement at a time: says what a script makes and calls, and does
    what has a model. A value is text when that is plain, else None."""

    def __init__(self, session: Session, language: str) -> None:
        super().__init__()
        self.session, self.language = session, language
        # What each name holds: text, or an object by its kind; and an object's properties.
        self.text: dict[str, str] = {}
        self.objects: dict[str, str] = {}
        self.properties: dict[str, dict[str, str]] = {}

    def STRING(self, token: Token) -> str:
        body = token[1:-1]
        if self.language == "vbs":
            return body.replace('""', '"')
        return body.replace("\\\\", "\0").replace("\\", "").replace("\0", "\\")

    def NUMBER(self, token: Token) -> str:
        return str(token)

    def target(self, *names: Token) -> str:
        return ".".join(names).lower()

    def values(self, *given: object) -> list[str | None]:
        return [one if isinstance(one, str) else None for one in given]

    def value(self, *terms: object) -> object:
        if len(terms) == 1:
            return terms[0]
        return "".join(map(str, terms)) if all(isinstance(one, str) for one in terms) else None

    def reference(self, new: Token | None, name: str, arguments: list[str | None] | None) -> object:
        base, _, member = name.rpartition(".")
        if arguments is None and new is None:
            return self.text.get(name, self.properties.get(base, {}).get(member))
        return _Reference(name, new is not None, arguments or [])

    def assign(self, name: str, value: object) -> None:
        base, _, member = name.rpartition(".")
        if isinstance(value, _Reference):
            made = self._made(value)
            if made is not None:
                self.objects[name] = made
            else:
                self.call(value.name, value.arguments or [])
        elif isinstance(value, str) and base in self.objects:
            self.properties.setdefault(base, {})[member] = value
        elif isinstance(value, str):
            self.text[name] = value

    def _made(self, called: _Reference) -> str | None:
        """The kind of object a call gives: a new COM object, a shortcut, a file to write."""
        session = self.session
        base, _, method = called.name.rpartition(".")
        first = (called.arguments or [None])[0]
        if method in ("createobject", "getobject", "activexobject"):
            kind = (first or "").lower()
            said = next((one for start, one in OBJECTS.items() if kind.startswith(start)), None)
            if said is not None:
                session.os.engine.emit("script object", f"{first}: {said[0]}", said[1])
            return kind or None
        held = self.objects.get(base, "")
        if held == "wscript.shell" and method == "createshortcut" and first:
            return f"shortcut:{session.path(first)}"
        opens = method in ("createtextfile", "opentextfile")
        if held == "scripting.filesystemobject" and opens and first:
            return f"file:{session.path(first)}"
        return None

    def chained(self, made: object, name: str, arguments: list[str | None]) -> None:
        """A method called on what another call gave: `CreateObject("x").Run(...)`."""
        kind = self._made(made) if isinstance(made, _Reference) else None
        if kind is not None:
            self.objects[""] = kind
            self.call(f".{name}", arguments)

    def call(self, name: str, arguments: list[str | None]) -> None:
        """A method called on an object the script made."""
        session = self.session
        os = session.os
        base, _, method = name.rpartition(".")
        if name in ("execute", "executeglobal", "eval") and arguments[:1] not in ([], [None]):
            # Text run as script is read as script.
            script_text(session, str(arguments[0]), self.language, name, self)
            return
        held = self.objects.get(base, "")
        first, second, third, fourth = ([*arguments, None, None, None, None])[:4]
        network = held.startswith(("msxml2.", "microsoft.xmlhttp", "winhttp."))
        shell = held in ("wscript.shell", "shell.application")
        if shell and first is not None and method in ("run", "exec"):
            # The shell object puts the environment's variables into its command line.
            os.engine.emit("process asked for", f"{first!r} (by a script)", "T1106")
            cmdshell.follow(session, lolbins.command_of(expand(session, first)))
        elif shell and first is not None and method == "shellexecute":
            if fourth == "runas":
                said = f"asks for {first} to be started as administrator"
                os.engine.emit("script", said, "T1548.002")
            line = " ".join(filter(None, (first, second)))
            os.engine.emit("process asked for", f"{line!r} (by a script)", "T1106")
            cmdshell.follow(session, Command(first, second or ""))
        elif held == "wscript.shell" and method in ("regwrite", "regdelete") and first is not None:
            self._registry(method, first, second, third)
        elif held.startswith("shortcut:") and method == "save":
            full = held.partition(":")[2]
            told = self.properties.get(base, {})
            target = f"{told.get('targetpath', '')} {told.get('arguments', '')}".strip()
            winfs.write_path(os, full, f"A shortcut to {target}\r\n".encode("cp1252", "replace"))
            os.engine.emit("shortcut made", f"{full}: starts {target!r}", "T1547.009")
            lolbins.read(os, target)
        elif held.startswith("file:") and method in ("write", "writeline") and first is not None:
            data = (first + ("\r\n" if method == "writeline" else "")).encode("cp1252", "replace")
            winfs.write_path(os, held.partition(":")[2], data, append=True)
        elif held == "scripting.filesystemobject" and first is not None:
            if method == "deletefile":
                shell_commands.delete_files(session, first)
            elif method == "deletefolder":
                shell_commands.remove_folder(session, first, deep=True)
            elif method in ("copyfile", "movefile") and second is not None:
                shell_commands.copy_files(session, first, second, move=method == "movefile")
            elif method == "createfolder":
                shell_commands.make_folder(session, first)
        elif network and method == "open" and second is not None:
            said = f"asks the network: {first} {second}: nothing is sent"
            os.engine.emit("script", said, "T1105")
        elif held == "adodb.stream" and method == "savetofile" and first is not None:
            said = f"saves a stream to {session.path(first)}: its bytes are not known"
            os.engine.emit("script", said, "T1105")

    def _registry(self, method: str, written: str, data: str | None, kind: str | None) -> None:
        """`RegWrite` and `RegDelete`: a name ended by a backslash is a key, and any other
        is a value of the key above it."""
        os = self.session.os
        key = lolbins.key_of(written)
        if key is None:
            return
        above, name = (key, "") if key.ended else key.parted()
        if method == "regwrite":
            os.engine.emit("script", f"sets the registry value {written}", "T1112")
            held = lolbins.TYPES.get((kind or "").lower(), lolbins.REG_SZ)
            lolbins.set_value(os, above, name, held, data or "")
        elif key.ended:
            os.engine.emit("script", f"deletes the registry key {written}", "T1112")
            lolbins.delete_key(os, key)
        else:
            os.engine.emit("script", f"deletes the registry value {written}", "T1112")
            lolbins.delete_value(os, above, name)


def script_text(
    session: Session,
    text: str,
    language: str,
    source: str,
    script: Transformer[Token, Any] | None = None,
) -> None:
    """Read a script for the script host, statement by statement."""
    os = session.os
    try:
        pieces = _PIECES[language].parse(text).children
    except LarkError:
        os.engine.emit("script", f"{source}: not text this reader takes apart")
        return
    statements, current = [], ""
    for piece in pieces:
        assert isinstance(piece, Token)
        if piece.type == "SEP":
            statements.append(current)
            current = ""
        elif piece.type != "COMMENT":
            current += piece
    script = script or _Script(session, language)
    read = 0
    passed = 0
    for statement in filter(None, (one.strip() for one in [*statements, current])):
        try:
            tree = _STATEMENT.parse(statement)
        except LarkError:
            passed += 1
            continue
        script.transform(tree)
        read += 1
    os.engine.emit("script", f"{source}: {read} statements read, {passed} passed over", "T1059")


@v_args(inline=True)
class _Hosted(Transformer[Token, dict[str, str]]):
    def start(self, *told: Told) -> dict[str, str]:
        return dict(told)

    def js(self) -> Told:
        return "engine", "js"

    def vbs(self) -> Told:
        return "engine", "vbs"

    def file(self, written: Token) -> Told:
        return "file", str(written)


# `cscript` and `wscript`: `//e:` names the language, any other word that begins with two
# slashes is a switch of the host's own, and the first word that is none is the script;
# what follows that is the script's own.
_HOST = Words(
    r"""
    start: (told | _SWITCH)* (file (told | _SWITCH | _WORD)*)?
    ?told: _JS -> js | _VBS -> vbs
    file: WORD
    _JS.3: "//e:j"i /[^\x00]/* Z
    _VBS.3: "//e:vb"i /[^\x00]/* Z
    _SWITCH.2: "//" /[^\x00]/* Z
    """,
    transformer=_Hosted(),
)
# The language of a script, by its file's extension.
LANGUAGES = {".vbs": "vbs", ".js": "js"}


def _host(session: Session, command: Command) -> None:
    """`cscript` and `wscript`: the script file named, read by its extension or `//e:`."""
    try:
        asked = _HOST.read(command.arguments)
    except LarkError:
        return
    written = asked.get("file")
    if written is None:
        return
    language = LANGUAGES.get(ntpath.splitext(written)[1].lower(), asked.get("engine"))
    if language is None:
        session.os.engine.emit("script", f"{written}: a kind of script that is not read")
    elif (held := _file(session, written)) is not None:
        script_text(session, held, language, session.path(written))


# `mshta` given a script in place of an address: `vbscript:` or `javascript:` and then
# the script, the whole in quotes or not. The rule's name is the language.
_MSHTA = Grammar(
    r"""
    ?start: _QUOTE _VBS [BEFORE] _LAST _ANY?    -> vbs
        | _QUOTE _JS [BEFORE] _LAST _ANY?       -> js
        | _QUOTE? _VBS [BODY]                   -> vbs
        | _QUOTE? _JS [BODY]                    -> js
    _VBS.2: "vbscript:"i
    _JS.2: "javascript:"i
    _QUOTE.2: "\""
    BEFORE.2: /(.|\n)+(?="[^"]*\Z)/
    _LAST.2: /"(?=[^"]*\Z)/
    BODY: /(.|\n)+/
    _ANY: /(.|\n)+/
    """
)


def _mshta(session: Session, command: Command) -> None:
    """`mshta vbscript:...` and `mshta javascript:...`: the script is on the command line."""
    try:
        asked = _MSHTA.parse(command.rest)
    except LarkError:
        return
    script_text(session, str(asked.children[0] or ""), asked.data, "mshta")


Reader = Callable[[Session, Command], None]
READERS: dict[str, Reader] = {
    "powershell": _powershell, "pwsh": _powershell, "cscript": _host, "wscript": _host,
    "mshta": _mshta,
}  # fmt: skip
cmdshell.RUNNERS.update(READERS)
