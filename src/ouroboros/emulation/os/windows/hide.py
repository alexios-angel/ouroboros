"""What a program is told when it asks whether it is watched: the answers of a machine that is not.

The list of checks follows the documentation of ScyllaHide, a debugger plug-in
that makes a debugged program see an ordinary machine. None of its code is
used: in an emulator there is nothing to hook, and each check is a model that
gives the answer below. Every asking is still an event, and `ouro emulate
--both` runs on with the second answer to show what the check decides.

Each row is a question, the answer of an unwatched machine, and the answer of
a watched one. The table is plain data: a user may change a row, and a run's
record says what was told.
"""

from __future__ import annotations

from ouroboros.emulation.os.machine import NAME

# Status codes the native functions answer with.
SUCCESS = 0
INVALID_HANDLE = 0xC0000008
PORT_NOT_SET = 0xC0000353
INVALID_INFO_CLASS = 0xC0000003

ANSWERS: dict[str, tuple[int, int]] = {
    "is a debugger attached (IsDebuggerPresent)": (0, 1),
    "is a debugger attached (CheckRemoteDebuggerPresent)": (0, 1),
    "the debug port (NtQueryInformationProcess)": (0, 0xFFFFFFFF),
    "the debug flags (NtQueryInformationProcess)": (1, 0),
    "is there a debug object (NtQueryInformationProcess)": (PORT_NOT_SET, SUCCESS),
    "is a kernel debugger on (NtQuerySystemInformation)": (0, 1),
    "did closing a bad handle raise (NtClose)": (INVALID_HANDLE, INVALID_HANDLE),
    "is there a window of an analysis tool (FindWindow)": (0, 0x10010),
    "did the debug string reach a debugger (OutputDebugString)": (0, 1),
    "is the debug filter settable (NtSetDebugFilterState)": (0xC0000022, SUCCESS),
    # What a desk has and a small sandbox often has not.
    "how many processors (GetSystemInfo)": (4, 1),
    "how much memory (GlobalMemoryStatusEx)": (8 << 30, 1 << 30),
}

# Fields of the process block a program reads for the same reason, by word size:
# (offset in the block, size, question, what a watched machine holds).
FIELDS: dict[int, list[tuple[int, int, str, int]]] = {
    8: [
        (0x02, 1, "PEB.BeingDebugged", 1),
        (0xBC, 4, "PEB.NtGlobalFlag", 0x70),
    ],
    4: [
        (0x02, 1, "PEB.BeingDebugged", 1),
        (0x68, 4, "PEB.NtGlobalFlag", 0x70),
    ],
}
# The process heap's flags and forced flags: (offset in the heap, plain value, under a debugger).
HEAP_FLAGS: dict[int, list[tuple[int, int, int]]] = {
    8: [(0x70, 2, 0x50000062), (0x74, 0, 0x40000060)],
    4: [(0x40, 2, 0x50000062), (0x44, 0, 0x40000060)],
}
# Process information classes that ask about a debugger.
DEBUG_PORT, DEBUG_OBJECT, DEBUG_FLAGS = 7, 0x1E, 0x1F
# Thread information class "hide from debugger": accepted, and nothing is hidden from a model.
HIDE_THREAD = 0x11
# System information class for the kernel debugger's state.
KERNEL_DEBUGGER = 0x23

# What the program is told of the machine and the person at it: plain names, no tool's.
COMPUTER, USER, SYSTEM = NAME.upper(), "m.keller", "C:\\Windows\\System32"
# The program's own process, and the others a snapshot lists on an ordinary desktop with
# no analysis tool running: (id, parent, threads, name). The program comes last, started
# from the desktop shell.
PID, SHELL = 1000, 3464
PROCESSES = (
    (0, 0, 4, "[System Process]"), (4, 0, 164, "System"), (348, 4, 2, "smss.exe"),
    (452, 440, 11, "csrss.exe"), (528, 440, 1, "wininit.exe"), (536, 520, 13, "csrss.exe"),
    (616, 520, 5, "winlogon.exe"), (660, 528, 7, "services.exe"), (680, 528, 9, "lsass.exe"),
    (792, 660, 14, "svchost.exe"), (848, 660, 9, "svchost.exe"), (1124, 660, 21, "svchost.exe"),
    (1380, 616, 15, "dwm.exe"), (2096, 660, 8, "spoolsv.exe"), (2912, 660, 12, "MsMpEng.exe"),
    (SHELL, 3420, 68, "explorer.exe"), (4020, 792, 6, "RuntimeBroker.exe"),
)  # fmt: skip
ENVIRONMENT = {
    "ALLUSERSPROFILE": "C:\\ProgramData",
    "APPDATA": f"C:\\Users\\{USER}\\AppData\\Roaming",
    "COMPUTERNAME": COMPUTER,
    "ComSpec": f"{SYSTEM}\\cmd.exe",
    "LOCALAPPDATA": f"C:\\Users\\{USER}\\AppData\\Local",
    "NUMBER_OF_PROCESSORS": "4",
    "OS": "Windows_NT",
    "Path": f"{SYSTEM};C:\\Windows",
    "PROCESSOR_ARCHITECTURE": "AMD64",
    "SystemDrive": "C:",
    "SystemRoot": "C:\\Windows",
    "TEMP": f"C:\\Users\\{USER}\\AppData\\Local\\Temp",
    "TMP": f"C:\\Users\\{USER}\\AppData\\Local\\Temp",
    "USERNAME": USER,
    "USERPROFILE": f"C:\\Users\\{USER}",
    "windir": "C:\\Windows",
}

# Where a program started with no directory of its own finds itself.
HOME = ENVIRONMENT["USERPROFILE"]
# The folders the shell knows by number (CSIDL), as an ordinary desktop has them. The
# numbers are Windows' own; Wine's dlls/shell32/shellpath.c was read for which exist.
ROAMING, LOCAL, MENU = (HOME + tail for tail in (
    "\\AppData\\Roaming", "\\AppData\\Local",
    "\\AppData\\Roaming\\Microsoft\\Windows\\Start Menu",
))  # fmt: skip
FOLDERS = {
    0x00: HOME + "\\Desktop", 0x02: MENU + "\\Programs", 0x05: HOME + "\\Documents",
    0x06: HOME + "\\Favorites", 0x07: MENU + "\\Programs\\Startup", 0x0B: MENU,
    0x0D: HOME + "\\Music", 0x0E: HOME + "\\Videos", 0x10: HOME + "\\Desktop",
    0x14: "C:\\Windows\\Fonts", 0x15: ROAMING + "\\Microsoft\\Windows\\Templates",
    0x16: "C:\\ProgramData\\Microsoft\\Windows\\Start Menu",
    0x18: "C:\\ProgramData\\Microsoft\\Windows\\Start Menu\\Programs\\Startup",
    0x19: "C:\\Users\\Public\\Desktop", 0x1A: ROAMING, 0x1C: LOCAL,
    0x20: LOCAL + "\\Microsoft\\Windows\\INetCache",
    0x21: LOCAL + "\\Microsoft\\Windows\\INetCookies",
    0x22: LOCAL + "\\Microsoft\\Windows\\History", 0x23: "C:\\ProgramData",
    0x24: "C:\\Windows", 0x25: SYSTEM, 0x26: "C:\\Program Files", 0x27: HOME + "\\Pictures",
    0x28: HOME, 0x29: "C:\\Windows\\SysWOW64", 0x2A: "C:\\Program Files (x86)",
    0x2B: "C:\\Program Files\\Common Files", 0x2E: "C:\\Users\\Public\\Documents",
}  # fmt: skip
# The shell's folders by their newer identifiers (knownfolders.h), as the text of each one.
KNOWN_FOLDERS = {
    "b4bfcc3a-db2c-424c-b029-7fe99a87c641": FOLDERS[0x00],
    "a77f5d77-2e2b-44c3-a6a2-aba601054a51": FOLDERS[0x02],
    "fdd39ad0-238f-46af-adb4-6c85480369c7": FOLDERS[0x05],
    "1777f761-68ad-4d8a-87bd-30b759fa33dd": FOLDERS[0x06],
    "b97d20bb-f46a-4c97-ba10-5e3608430854": FOLDERS[0x07],
    "625b53c3-ab48-4ec1-ba1f-a1ef4146fc19": FOLDERS[0x0B],
    "4bd8d571-6d19-48d3-be97-422220080e43": FOLDERS[0x0D],
    "18989b1d-99b5-455b-841c-ab7c74e4ddfc": FOLDERS[0x0E],
    "fd228cb7-ae11-4ae3-864c-16f3910ab8fe": FOLDERS[0x14],
    "a63293e8-664e-48db-a079-df759e0509f7": FOLDERS[0x15],
    "82a5ea35-d9cd-47c5-9629-e15d2f714e6e": FOLDERS[0x18],
    "3eb685db-65f9-4cf6-a03a-e3ef65729f3d": FOLDERS[0x1A],
    "f1b32785-6fba-4fcf-9d55-7b8e7f157091": FOLDERS[0x1C],
    "352481e8-33be-4251-ba85-6007caedcf9d": FOLDERS[0x20],
    "2b0f765d-c0e9-4171-908e-08a611b84ff6": FOLDERS[0x21],
    "d9dc8a3b-b784-432e-a781-5a1130a75963": FOLDERS[0x22],
    "62ab5d82-fdc1-4dc3-a9dd-070d1d495d97": FOLDERS[0x23],
    "f38bf404-1d43-42f2-9305-67de0b28fc23": FOLDERS[0x24],
    "1ac14e77-02e7-4e5d-b744-2eb1ae5198b7": FOLDERS[0x25],
    "905e63b6-c1bf-494e-b29c-65b732d3d21a": FOLDERS[0x26],
    "33e28130-4e1e-4676-835a-98395c3bc3bb": FOLDERS[0x27],
    "5e6c858f-0e22-4760-9afe-ea3317b67173": FOLDERS[0x28],
    "d65231b0-b2f1-4857-a4ce-a8e7c6ea7d27": FOLDERS[0x29],
    "7c5a40ef-a0fb-4bfc-874a-c0f2e0b9fa8e": FOLDERS[0x2A],
    "374de290-123f-4565-9164-39c4925e467b": HOME + "\\Downloads",
    "dfdf76a2-c82a-4d63-906a-5644ac457385": "C:\\Users\\Public",
    "a520a1a4-1780-4ff6-bd18-167343c5af16": HOME + "\\AppData\\LocalLow",
    "ae50c081-ebd2-438a-8655-8a092e34987a": ROAMING + "\\Microsoft\\Windows\\Recent",
    "8983036c-27c0-404b-8f08-102d10dcfd74": ROAMING + "\\Microsoft\\Windows\\SendTo",
}
# What exists on the disk beyond what the program makes: lower-cased, no trailing backslash.
DIRECTORIES = (
    {"c:", "c:\\users", "c:\\program files", "c:\\programdata"}
    | {value.lower() for value in ENVIRONMENT.values() if value.startswith("C:\\")}
    | {SYSTEM.lower()}
)
FILES = {
    f"{SYSTEM}\\{name}".lower()
    for name in ("ntdll.dll", "kernel32.dll", "kernelbase.dll", "user32.dll", "advapi32.dll",
                 "cmd.exe", "svchost.exe", "explorer.exe", "rundll32.exe", "drivers\\etc\\hosts")
}  # fmt: skip
# What WMI holds about the made-up machine: a class (lower case) to its instances, each a
# property to its text. Ordinary hardware, and one shadow copy for a program to find.
WMI: dict[str, list[dict[str, str]]] = {
    "win32_shadowcopy": [{
        "ID": "{3A7C91E2-5B4D-4F60-9A1E-2D8C6B7F0A13}",
        "VolumeName": "\\\\?\\Volume{5c1e0f6a-0000-0000-0000-100000000000}\\",
        "InstallDate": "20240312093015.000000-000",
    }],
    # ponytail: Win32_OperatingSystem stays empty, as a committed fixture expects; give it
    # rows together with a fixture that reads them.
    "win32_computersystem": [{
        "Name": COMPUTER, "Manufacturer": "Dell Inc.", "Model": "OptiPlex 7080",
        "Domain": "WORKGROUP", "UserName": f"{COMPUTER}\\{USER}",
    }],
    "win32_bios": [{"Manufacturer": "Dell Inc.", "SerialNumber": "7F3K2Q1", "Version": "DELL - 2"}],
}  # fmt: skip
# A made-up user's own files, so that a program which walks the disk has something to find.
# Each is a few plain bytes; none is a real document.
DOCUMENTS = {
    f"{HOME}\\{name}": f"A made-up file of the emulated desk: {name}\r\n".encode() * 8
    for name in (
        "Desktop\\todo.txt", "Documents\\budget 2024.xlsx", "Documents\\notes.txt",
        "Documents\\letter.docx", "Documents\\backup.zip", "Pictures\\holiday.jpg",
        "Downloads\\setup.exe", "Documents\\customers.sql",
    )
}  # fmt: skip
DIRECTORIES |= {path.rsplit("\\", 1)[0].lower() for path in DOCUMENTS}
# Parts of a file or key name that belong to a virtual machine or an analysis tool. Asking
# for one is a question: not there on this machine, there on the other answer.
MARKS = ("vbox", "virtualbox", "vmware", "vmtools", "qemu", "sandboxie", "\\wine",
         "xenservice", "wireshark", "procmon", "x64dbg", "ollydbg", "idaq")  # fmt: skip
# The registry of an ordinary machine: a key to its values. A made-up desk, the same each run.
REGISTRY: dict[str, dict[str, str]] = {
    "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion": {
        "ProductName": "Windows 10 Pro",
        "CurrentBuild": "19045",
        "CurrentVersion": "6.3",
        "RegisteredOwner": USER,
    },
    "HKLM\\SOFTWARE\\Microsoft\\Cryptography": {
        "MachineGuid": "5a1c3e7d-2b4f-4c6a-9d8e-0f1a2b3c4d5e"
    },
    "HKLM\\HARDWARE\\DESCRIPTION\\System\\BIOS": {
        "SystemManufacturer": "Dell Inc.",
        "SystemProductName": "OptiPlex 7090",
    },
    "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run": {},
    "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run": {},
}
# The ends of the keys whose values Windows runs at each logon.
STARTS = ("\\currentversion\\run", "\\currentversion\\runonce")
# The ATT&CK technique a call is evidence of. An indicator, not a verdict: installers and
# games make the same calls.
TECHNIQUES = {
    name + suffix: technique
    for names, technique in (
        (("CreateRemoteThread", "WriteProcessMemory", "VirtualAllocEx", "QueueUserAPC"), "T1055"),
        (("CreateToolhelp32Snapshot", "Process32First", "Process32Next", "EnumProcesses"), "T1057"),
        (("GetComputerName", "GetSystemInfo", "GetNativeSystemInfo", "GetVersionEx",
          "GlobalMemoryStatusEx", "GetVolumeInformation"), "T1082"),
        (("GetUserName",), "T1033"),
        (("FindFirstFile", "FindFirstFileEx", "FindNextFile", "GetLogicalDrives"), "T1083"),
        (("RegOpenKeyEx", "RegOpenKey", "RegQueryValueEx", "RegEnumKeyEx"), "T1012"),
        (("RegSetValueEx", "RegCreateKeyEx", "RegDeleteValue", "RegDeleteKey"), "T1112"),
        (("URLDownloadToFile", "InternetOpenUrl", "InternetReadFile"), "T1105"),
        (("InternetOpen", "InternetConnect", "HttpOpenRequest", "HttpSendRequest",
          "WinHttpOpen", "WinHttpConnect", "WinHttpSendRequest"), "T1071.001"),
        (("connect", "sendto", "WSAConnect"), "T1095"),
        (("CreateProcess", "WinExec", "ShellExecute", "ShellExecuteEx"), "T1106"),
        (("AdjustTokenPrivileges", "OpenProcessToken", "DuplicateTokenEx"), "T1134"),
        (("CreateService", "StartService", "OpenSCManager"), "T1543.003"),
        (("SetWindowsHookEx", "GetAsyncKeyState", "GetKeyState"), "T1056.001"),
        (("DeleteFile",), "T1070.004"),
        (("GetClipboardData",), "T1115"),
        (("BitBlt", "GetDC"), "T1113"),
    )
    for name in names
    for suffix in ("", "A", "W")
}  # fmt: skip
