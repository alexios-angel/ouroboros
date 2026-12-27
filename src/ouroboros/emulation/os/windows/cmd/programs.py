"""Windows' own programs whose effect on the made-up machine is modelled (`EFFECTS`).

Each has a grammar of its arguments, whose rules are the things it can be asked to do, and a
method for each rule that does it.
"""

from __future__ import annotations

import base64
import ntpath
from collections.abc import Callable
from typing import Any, ClassVar

from lark import Discard, Token, Transformer, v_args
from lark.exceptions import LarkError

import ouroboros.emulation.os.windows.hide as hide
import ouroboros.emulation.os.windows.winfs as winfs
from ouroboros.core.grammar import Grammar, Words
from ouroboros.emulation.os.windows.cmd.changes import (
    REG_SZ,
    TYPES,
    delete_key,
    delete_shadows,
    delete_value,
    end_processes,
    key_of,
    make_key,
    make_service,
    note,
    noted,
    set_service,
    set_value,
)
from ouroboros.emulation.os.windows.cmd.command import ROUNDS, Command, command_of, read
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.os.windows.network import NO_SERVICE, RUNNING, STOPPED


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
