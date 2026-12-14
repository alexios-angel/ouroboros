"""Windows' own programs, as a program that lives off the land uses them.

When a program asks for another to be started, nothing is started. The command
line is still worth reading: `cmd /c`, `powershell -enc`, `reg add`,
`vssadmin delete shadows` and the like say what the program wants done by tools
every Windows machine has. Here a command line is taken apart as `cmd.exe`
would (commands joined by `&`, `&&`, `||` and `|`, one `cmd /c` inside another,
a PowerShell command in base64), each command is looked up in a table of
programs, and what it would do is an event with the ATT&CK technique it is
evidence of. Indicators, not verdicts: administrators run the same commands.

The table is data. A rule is words that must all be in the command, what the
command does, and a technique; a program's last rule has no words and says what
the program is. The programs are those the LOLBAS project and ATT&CK list most.

ponytail: only `reg add` and `reg delete` change the made-up machine, because a
program reads its own registry values back. The other commands are recorded and
change nothing (no shadow copies, services, tasks or accounts exist to change).
Give a command an effect when a program is seen to check for it.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterator

from lark import Lark, Token

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.os.windows.kernel32 import STARTED, arguments_of, encoded
from ouroboros.emulation.os.windows.model import Windows

# A line as `cmd.exe` cuts it into commands: quotes keep a separator as text, and a
# caret before a character makes it text too.
GRAMMAR = r"""
    start: command (_SEPARATOR command)*
    command: (QUOTED | WORD | SPACE)*
    _SEPARATOR: "&&" | "||" | "&" | "|"
    QUOTED: /"[^"]*"?/
    WORD: /(\^.|[^"&| \t])+/
    SPACE: (" " | "\t")+
"""
_PARSER = Lark(GRAMMAR, parser="lalr")
KIND = "living off the land"
DEPTH = 4
Rule = tuple[tuple[str, ...], str, str]

PROGRAMS: dict[str, tuple[Rule, ...]] = {
    "cmd": (((), "the command interpreter", "T1059.003"),),
    "powershell": (
        (("downloadstring",), "downloads and runs text", "T1105"),
        (("downloadfile",), "downloads a file", "T1105"),
        (("invoke-webrequest",), "downloads a file", "T1105"),
        (("net.webclient",), "makes a web client", "T1105"),
        (("mppreference",), "changes Defender's settings", "T1562.001"),
        (("win32_shadowcopy",), "reaches the shadow copies", "T1490"),
        (("hidden",), "runs with no window", "T1564.003"),
        (("bypass",), "sets the script policy aside", "T1059.001"),
        ((), "PowerShell", "T1059.001"),
    ),
    "reg": (
        (("add", "currentversion\\run"), "makes a program start at each logon", "T1547.001"),
        (("add",), "sets a registry value", "T1112"),
        (("delete",), "deletes from the registry", "T1112"),
        (("save", "\\sam"), "saves the account database", "T1003.002"),
        (("save", "\\system"), "saves the system hive", "T1003.002"),
        (("save", "\\security"), "saves the security hive", "T1003.004"),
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
        (("/node:",), "asks another machine through WMI", "T1047"),
        (("antivirusproduct",), "asks which security product is there", "T1518.001"),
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
        (("/w",), "overwrites free disk space", "T1485"),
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
        (("comsvcs", "minidump"), "writes a process's memory to a file", "T1003.001"),
        (("javascript:",), "runs script through a library loader", "T1218.011"),
        ((), "runs a function of a library", "T1218.011"),
    ),
    "regsvr32": (
        (("scrobj",), "runs a script component", "T1218.010"),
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
        (("firewall", "off"), "turns the firewall off", "T1562.004"),
        (("firewall",), "changes the firewall", "T1562.004"),
        (("portproxy",), "forwards a port", "T1090.001"),
        (("wlan", "key=clear"), "shows saved wireless keys", "T1552.001"),
        ((), "changes or shows network settings", "T1016"),
    ),
    "esentutl": (((), "copies or repairs a database, locked files too", "T1003.003"),),
    "ntdsutil": (((), "reaches the directory database", "T1003.003"),),
    "dism": (
        (("defender",), "removes or turns off Defender", "T1562.001"),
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


def _reg(os: Windows, arguments: list[str]) -> None:
    """`reg add` and `reg delete`, done to the made-up registry."""
    if len(arguments) < 2 or arguments[0].lower() not in ("add", "delete"):
        return
    root, _, sub = arguments[1].partition("\\")
    if (short := ROOTS.get(root.lower())) is None:
        return
    key = f"{short}\\{sub}".rstrip("\\")
    given = {
        flag.lower(): value
        for flag, value in zip(arguments[2:], [*arguments[3:], ""], strict=True)
        if flag[:1] == "/"
    }
    name = "" if "/ve" in given else given.get("/v")
    if arguments[0].lower() == "delete":
        if name is None:
            for held in [
                one for one in os.store.keys if (one.lower() + "\\").startswith(key.lower() + "\\")
            ]:
                del os.store.keys[held]
        else:
            os.store.keys.get(key, {}).pop(name, None)
        return
    values = os.store.keys.setdefault(key, {})
    if name is None:
        return
    kind = TYPES.get(given.get("/t", "reg_sz").lower(), 1)
    data = given.get("/d", "")
    try:
        held = int(data, 0).to_bytes(4, "little") if kind == 4 else encoded(data, True)
    except (ValueError, OverflowError):
        return
    # ponytail: text is kept wide, as the registry holds it; a narrow read gets it wide.
    values[name] = (kind, held)
    if key.lower().endswith(hide.STARTS):
        os.engine.emit("persistence", f"set {key}\\{name}: runs at each logon", "T1547.001")


def seen(os: Windows, line: str) -> None:
    """Say what each command of `line` would do, and do the little that is modelled."""
    for name, arguments, text in commands(line):
        rules = PROGRAMS.get(name)
        if rules is None:
            continue
        low = f"{' '.join(arguments)} {text}".lower()
        _, what, technique = next(rule for rule in rules if all(word in low for word in rule[0]))
        if name in ("powershell", "pwsh") and _encoded([name, *arguments]) is not None:
            os.engine.emit("decoded command", repr(text), "T1027.010")
        os.engine.emit(KIND, f"{name}: {what}: {text!r}", technique)
        if name == "reg":
            _reg(os, arguments)


STARTED.append(seen)
