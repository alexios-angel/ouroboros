"""What a program that lives off the land uses Windows' own commands for, as a table.

A rule is words that must each be one of the command's words (a `*` stands for any text, so
`*firewall` is also `advfirewall`), what the command does, and the ATT&CK technique it is
evidence of; a program's last rule has no words and says what the program is. The programs
are those the LOLBAS project and ATT&CK list most. Indicators, not verdicts: administrators
run the same commands.
"""

from __future__ import annotations

KIND = "living off the land"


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
