"""Windows' own programs, as a program that lives off the land uses them.

When a program asks for another to be started, nothing is started. The command
line is still worth reading: `cmd /c`, `powershell -enc`, `reg add`,
`vssadmin delete shadows` and the like say what the program wants done by tools
every Windows machine has. Here a command line is taken apart as `cmd.exe`
would (commands joined by `&`, `&&`, `||` and `|`, one `cmd /c` inside another,
a PowerShell command in base64), each command is looked up in a table of
programs, and what it would do is an event with the ATT&CK technique it is
evidence of. Indicators, not verdicts: administrators run the same commands.

The table is data. A rule is words that must each be one of the command's
arguments (a `*` stands for any text, so `*firewall` is also `advfirewall`), what
the command does, and a technique; a program's last rule has no words and says
what the program is. The programs are those the LOLBAS project and ATT&CK list
most.

This module is the table, the matching, and what a program does to the made-up
machine (`EFFECTS`): the registry, services, the process list, file attributes
and shadow copies are changed where a model reads them back, and what has no
model (a task, an account, a boot setting) is noted in the store, so a later
command that asks finds it. `cmdshell` reads the line and calls in here.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable, Iterator
from fnmatch import fnmatchcase

from lark import Token

import ouroboros.emulation.os.windows.hide as hide
import ouroboros.emulation.os.windows.winfs as winfs
from ouroboros.core.grammar import compiled
from ouroboros.emulation.os.windows.kernel32 import arguments_of, encoded
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.os.windows.network import NO_SERVICE, RUNNING, STOPPED

# A line as `cmd.exe` cuts it into commands: quotes keep a separator as text, and a
# caret before a character makes it text too.
GRAMMAR = r"""
    start: command (_SEPARATOR command)*
    command: (QUOTED | WORD | SPACE)*
    _SEPARATOR: "&&" | "||" | "&" | "|"
    WORD: (CARET_ESCAPED | /[^"&| \t]/)+
    %import ouro.CARET_ESCAPED
    %import ouro.OPEN_QUOTED -> QUOTED
    SPACE: (" " | "\t")+
"""
_PARSER = compiled(GRAMMAR)
KIND = "living off the land"
DEPTH = 4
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
ROOTS = {
    "hkey_current_user": "HKCU",
    "hkey_local_machine": "HKLM",
    "hkey_classes_root": "HKCR",
    "hkey_users": "HKU",
    "hkcu": "HKCU",
    "hklm": "HKLM",
    "hkcr": "HKCR",
    "hku": "HKU",
}
TYPES = {"reg_sz": 1, "reg_expand_sz": 2, "reg_binary": 3, "reg_dword": 4, "reg_multi_sz": 7}


def split(line: str) -> list[str]:
    """The commands of a line, as `cmd.exe` separates them."""
    return [
        text
        for command in _PARSER.parse(line).children
        if not isinstance(command, Token)
        and (text := "".join(str(token) for token in command.children).strip())
    ]


def name_of(program: str) -> str:
    """A program as the table names it: no directory, no `.exe`, lower case."""
    return program.replace("/", "\\").rpartition("\\")[2].lower().removesuffix(".exe")


def _inner(command: str) -> str | None:
    """What `cmd /c` is asked to run. More than two quotes, or a first quote alone, and
    `cmd` drops the first and the last quote (its own help says so, under `/S`)."""
    low = command.lower()
    found = [at for flag in (" /c", " /k") if (at := low.find(flag)) >= 0]
    if not found:
        return None
    rest = command[min(found) + 3 :].strip()
    if rest.startswith('"') and rest.count('"') != 2:
        rest = rest[1:]
        rest = rest[: rest.rfind('"')] + rest[rest.rfind('"') + 1 :] if '"' in rest else rest
    return rest


def _encoded(arguments: list[str]) -> str | None:
    """The text of a PowerShell command given in base64, when one is given."""
    for index, argument in enumerate(arguments[:-1]):
        flag = argument.lower()
        if len(flag) > 1 and flag != "-ex" and "-encodedcommand".startswith(flag):
            try:
                return base64.b64decode(arguments[index + 1], validate=True).decode("utf-16-le")
            except (binascii.Error, UnicodeDecodeError):
                return None
    return None


def commands(line: str, depth: int = 0) -> Iterator[tuple[str, list[str], str]]:
    """Each command in a line, the ones inside it too: program, arguments, the text read."""
    for command in split(line):
        arguments = arguments_of(command)
        name = name_of(arguments[0])
        if name == "start":
            # `start` takes switches and a title in quotes, then the program.
            rest = command[5:].lstrip()
            while rest[:1] in ('"', "/"):
                rest = rest.partition('" ' if rest[0] == '"' else " ")[2].lstrip()
            if rest and depth < DEPTH:
                yield from commands(rest, depth + 1)
            continue
        text = " ".join(arguments[1:])
        if name in ("powershell", "pwsh") and (hidden := _encoded(arguments)) is not None:
            text = hidden
        yield name, arguments[1:], text
        if name == "cmd" and depth < DEPTH and (inner := _inner(command)):
            yield from commands(inner, depth + 1)


def tokens(arguments: list[str], text: str = "") -> set[str]:
    """What a rule's words are held against: each argument, and each word of the text read,
    in lower case, as given and without the dash or slash a switch begins with."""
    words = [word.lower() for word in (*arguments, *text.split())]
    return {*words, *(word.lstrip("-/") for word in words)}


def rule_for(name: str, arguments: list[str], text: str = "") -> tuple[str, str] | None:
    """What the table says a command does, and the technique; nothing for a program it
    does not hold."""
    rules = PROGRAMS.get(name)
    if rules is None:
        return None
    held = tokens(arguments, text)
    return next(
        (what, technique)
        for words, what, technique in rules
        if all(any(fnmatchcase(one, word) for one in held) for word in words)
    )


def report(os: Windows, name: str, arguments: list[str], text: str) -> bool:
    """Say what one command would do; false for a program the table does not hold."""
    found = rule_for(name, arguments, text)
    if found is not None:
        os.engine.emit(KIND, f"{name}: {found[0]}: {text!r}", found[1])
    return found is not None


def read(os: Windows, line: str) -> None:
    """Say what the commands of `line` would do and change nothing: for a command that is
    only stored (a task's, a service's, a Run value's) and for a line the fuller reader in
    `cmdshell` could not take apart."""
    for name, arguments, text in commands(line):
        report(os, name, arguments, text)


# What a program does to the made-up machine. An effect is given the arguments and a
# function from a path as written to the full path, and gives the exit code.
Effect = Callable[[Windows, list[str], Callable[[str], str]], int]
READ_ONLY, HIDDEN, SYSTEM_FILE, ARCHIVE = 1, 2, 4, 0x20
LETTERS = {"r": READ_ONLY, "h": HIDDEN, "s": SYSTEM_FILE, "a": ARCHIVE}


def note(os: Windows, kind: str, name: str, said: str) -> None:
    """Keep what a command made or changed that has no model of its own."""
    os.store.made.setdefault(kind, {})[name] = said


def given(arguments: list[str]) -> dict[str, str]:
    """Each switch of a command with the argument after it."""
    return {
        flag.lower(): value
        for flag, value in zip(arguments, [*arguments[1:], ""], strict=False)
        if flag[:1] in "/-"
    }


def _reg(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    """`reg add` and `reg delete`, done to the made-up registry."""
    if len(arguments) < 2 or arguments[0].lower() not in ("add", "delete"):
        return 0
    root, _, sub = arguments[1].partition("\\")
    if (short := ROOTS.get(root.lower())) is None:
        return 1
    key = f"{short}\\{sub}".rstrip("\\")
    flags = given(arguments[2:])
    name = "" if "/ve" in flags else flags.get("/v")
    if arguments[0].lower() == "delete":
        if name is None:
            for held in [
                one for one in os.store.keys if (one.lower() + "\\").startswith(key.lower() + "\\")
            ]:
                del os.store.keys[held]
        else:
            os.store.keys.get(key, {}).pop(name, None)
        return 0
    values = os.store.keys.setdefault(key, {})
    if name is None:
        return 0
    kind = TYPES.get(flags.get("/t", "reg_sz").lower(), 1)
    data = flags.get("/d", "")
    try:
        held = int(data, 0).to_bytes(4, "little") if kind == 4 else encoded(data, True)
    except (ValueError, OverflowError):
        return 1
    # ponytail: text is kept wide, as the registry holds it; a narrow read gets it wide.
    values[name] = (kind, held)
    if key.lower().endswith(hide.STARTS):
        os.engine.emit("persistence", f"set {key}\\{name}: runs at each logon", "T1547.001")
        read(os, data)
    return 0


def _service(os: Windows, verb: str, name: str, rest: list[str]) -> int:
    """A service made, started, stopped, deleted or asked about, as `sc` and `net` do."""
    states = os.store.service_states
    if verb == "create":
        states.setdefault(name, STOPPED)
        note(os, "service", name, " ".join(rest))
        read(os, given(rest).get("/binpath", ""))
        return 0
    if verb == "config":
        note(os, "service", name, " ".join(rest))
        return 0
    if name not in states:
        return NO_SERVICE
    if verb == "start":
        states[name] = RUNNING
    elif verb == "stop":
        states[name] = STOPPED
    elif verb == "delete":
        del states[name]
    return 0


def _sc(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    if len(arguments) < 2:
        return 0
    # `sc` writes a setting as `binPath= value`: the name ends in the equals sign.
    rest = [f"/{word[:-1]}" if word.endswith("=") else word for word in arguments[2:]]
    return _service(os, arguments[0].lower(), arguments[1].lower(), rest)


def _net(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    words = [word for word in arguments if word[:1] != "/"]
    flags = {word.lower() for word in arguments if word[:1] == "/"}
    verb = words[0].lower() if words else ""
    if verb in ("start", "stop") and len(words) > 1:
        return 2 if _service(os, verb, words[1].lower(), []) else 0
    accounts = os.store.made.setdefault("account", {})
    if verb == "user" and len(words) > 1:
        name = words[1].lower()
        if "/add" in flags:
            accounts[name] = "made by net user"
        elif "/delete" in flags or "/del" in flags:
            return 0 if accounts.pop(name, None) is not None else 2
        else:
            return 0 if name in accounts or name == hide.USER.lower() else 2
    elif verb == "localgroup" and len(words) > 2 and "/add" in flags:
        note(os, "group", words[1].lower(), " ".join(sorted({*words[2:]})))
    return 0


def _taskkill(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    """The processes named or numbered are gone from the made-up machine's list."""
    wanted = [
        value.lower()
        for flag, value in zip(arguments, [*arguments[1:], ""], strict=True)
        if flag.lower() in ("/im", "/pid")
    ]
    ended = {
        name.lower()
        for pid, _, _, name in hide.PROCESSES[2:]
        if any(fnmatchcase(name.lower(), one) or one == str(pid) for one in wanted)
    }
    os.store.ended |= ended
    return 0 if ended else 128


def _schtasks(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    flags = given(arguments)
    tasks = os.store.made.setdefault("task", {})
    name = flags.get("/tn", "").lower()
    if "/create" in flags:
        tasks[name] = flags.get("/tr", "")
        read(os, tasks[name])
    elif "/delete" in flags:
        return 0 if tasks.pop(name, None) is not None else 1
    elif name:
        return 0 if name in tasks else 1
    return 0


def _attrib(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    """Attributes set and cleared on each file named (`*` and `?` are followed)."""
    changes = [word.lower() for word in arguments if len(word) == 2 and word[0] in "+-"]
    done = 1
    for word in arguments:
        if word[:1] in "+-/":
            continue
        for full in winfs.matching(os, path(word)):
            held = winfs.attributes(os, full)
            for sign, letter in changes:
                bit = LETTERS.get(letter, 0)
                held = held | bit if sign == "+" else held & ~bit
            os.store.attributes[full.lower()] = held
            done = 0
    return done


def _shadows(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    held = tokens(arguments)
    if "delete" in held and held & {"shadows", "shadowcopy"}:
        note(os, "shadow copies", "all", "deleted")
    return 0


def _wmic(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    """`wmic shadowcopy delete`, and a process ended by name."""
    held = tokens(arguments)
    if "process" in held and held & {"delete", "terminate"}:
        # The name is what follows `name=` or `name like`, in quotes of either kind; `%`
        # is WQL's "any text".
        said = " ".join(arguments).lower().replace('"', "'")
        wanted = said.partition("name")[2].partition("'")[2].partition("'")[0].replace("%", "*")
        return _taskkill(os, ["/im", wanted], path)
    return _shadows(os, arguments, path)


def _bcdedit(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    words = [word for word in arguments if not word.startswith("{")]
    if len(words) >= 3 and words[0].lower() == "/set":
        note(os, "boot setting", words[1].lower(), words[2])
    return 0


def _netsh(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    held = tokens(arguments)
    if not any(word.endswith("firewall") for word in held):
        return 0
    if held & {"off", "disable"}:
        note(os, "firewall", "state", "off")
    named = next((word[5:] for word in arguments if word.lower().startswith("name=")), "")
    if "rule" in held and named:
        if "add" in held:
            note(os, "firewall rule", named.lower(), " ".join(arguments))
        elif "delete" in held:
            os.store.made.get("firewall rule", {}).pop(named.lower(), None)
    return 0


def _wevtutil(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    if len(arguments) > 1 and arguments[0].lower() in ("cl", "clear-log"):
        note(os, "event log", arguments[1].lower(), "cleared")
    return 0


def _access(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    # ponytail: no model reads who may open a file, so the change is only noted.
    target = next((word for word in arguments if word[:1] != "/"), "")
    if target:
        note(os, "access", path(target).lower(), " ".join(arguments))
    return 0


def _certutil(os: Windows, arguments: list[str], path: Callable[[str], str]) -> int:
    """`-decode`, `-decodehex` and `-encode` of a file on the made-up disk."""
    held = tokens(arguments)
    files = [path(word) for word in arguments if word[:1] not in "-/"]
    verb = next((one for one in ("decodehex", "decode", "encode") if one in held), None)
    if verb is None or len(files) != 2:
        return 0
    if winfs.kind(os, files[0]) != winfs.ARCHIVE:
        return 2
    low = files[0].lower()
    data = winfs.read_at(os, low, 0, winfs.size_of(os, low))
    try:
        if verb == "encode":
            made = b"-----BEGIN CERTIFICATE-----\r\n" + base64.encodebytes(data)
            made = made.replace(b"\n", b"\r\n") + b"-----END CERTIFICATE-----\r\n"
        elif verb == "decodehex":
            made = bytes.fromhex(data.decode("ascii"))
        else:
            lines = [line for line in data.splitlines() if not line.startswith(b"-----")]
            made = base64.b64decode(b"".join(lines))
    except (binascii.Error, ValueError):
        return 1
    winfs.write_path(os, files[1], made)
    os.engine.emit("command wrote a file", f"{files[1]}: {len(made)} bytes ({verb}d)", "T1140")
    return 0


EFFECTS: dict[str, Effect] = {
    "reg": _reg, "sc": _sc, "net": _net, "net1": _net, "taskkill": _taskkill,
    "schtasks": _schtasks, "attrib": _attrib, "vssadmin": _shadows, "wmic": _wmic,
    "bcdedit": _bcdedit, "netsh": _netsh, "wevtutil": _wevtutil, "icacls": _access,
    "cacls": _access, "takeown": _access, "certutil": _certutil,
}  # fmt: skip
