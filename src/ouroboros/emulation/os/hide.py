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
COMPUTER, USER, SYSTEM = "DESKTOP-7F3K2Q1", "m.keller", "C:\\Windows\\System32"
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
