"""What code looks like when it asks about its surroundings.

Each row names something a program can do to learn whether a debugger is
attached, whether it is in a virtual machine, which system it is on, or what
else is installed or running. Installers, games and licence checks ask the
same things, so a row says what is asked and nothing about why.
"""

from __future__ import annotations

from dataclasses import dataclass

DEBUGGER = "debugger"
MACHINE = "virtual machine"
VERSION = "system version"
SOFTWARE = "installed software"
TIMING = "timing"
ACTIVITY = "user activity"


@dataclass(slots=True, frozen=True)
class Indicator:
    category: str
    # What the answer tells the program.
    tells: str


def _rows(category: str, tells: str, *names: str) -> dict[str, Indicator]:
    return dict.fromkeys(names, Indicator(category, tells))


# Library and system functions, by the name they are imported under.
CALLS: dict[str, Indicator] = {
    **_rows(
        DEBUGGER,
        "whether a debugger is attached",
        "IsDebuggerPresent",
        "CheckRemoteDebuggerPresent",
        "NtQueryInformationProcess",
        "ZwQueryInformationProcess",
        "NtSetInformationThread",
        "OutputDebugStringA",
        "OutputDebugStringW",
        "ptrace",
    ),
    **_rows(
        VERSION,
        "which system and build this is",
        "GetVersion",
        "GetVersionExA",
        "GetVersionExW",
        "RtlGetVersion",
        "VerifyVersionInfoW",
        "uname",
    ),
    **_rows(
        SOFTWARE,
        "which programs are running or installed",
        "CreateToolhelp32Snapshot",
        "Process32First",
        "Process32FirstW",
        "Process32Next",
        "Process32NextW",
        "EnumProcesses",
        "FindWindowA",
        "FindWindowW",
        "RegOpenKeyExA",
        "RegOpenKeyExW",
    ),
    **_rows(
        MACHINE,
        "what hardware the system reports",
        "GetSystemFirmwareTable",
        "SetupDiGetClassDevsA",
        "SetupDiGetClassDevsW",
        "GetAdaptersInfo",
    ),
    **_rows(
        TIMING,
        "how much time passed, which stepping through code stretches",
        "GetTickCount",
        "GetTickCount64",
        "QueryPerformanceCounter",
    ),
    **_rows(
        ACTIVITY,
        "whether a person is using the machine",
        "GetCursorPos",
        "GetLastInputInfo",
        "GetForegroundWindow",
    ),
}

# Instructions, by mnemonic.
INSTRUCTIONS: dict[str, Indicator] = {
    **_rows(MACHINE, "the processor's maker and whether a hypervisor is present", "CPUID"),
    **_rows(
        MACHINE,
        "where a system table is, which differs under some hypervisors",
        "SIDT",
        "SGDT",
        "SLDT",
        "STR",
    ),
    **_rows(TIMING, "the processor's cycle count", "RDTSC", "RDTSCP"),
}

# Fields of system structures, as the `system` pass names them.
FIELDS: dict[str, Indicator] = {
    **_rows(
        DEBUGGER,
        "whether a debugger is attached",
        "PEB.BeingDebugged",
        "PEB.NtGlobalFlag",
        "KUSER_SHARED_DATA.KdDebuggerEnabled",
    ),
    **_rows(
        VERSION,
        "which system and build this is",
        "PEB.OSMajorVersion",
        "PEB.OSBuildNumber",
        "KUSER_SHARED_DATA.NtBuildNumber",
        "KUSER_SHARED_DATA.NtMajorVersion",
        "KUSER_SHARED_DATA.NtMinorVersion",
    ),
}

# Pieces of text, compared without regard to case.
STRINGS: dict[str, Indicator] = {
    **_rows(
        MACHINE,
        "the name of a hypervisor or of something it installs",
        "vmware",
        "virtualbox",
        "vbox",
        "qemu",
        "xenvmm",
        "xenbus",
        "hyper-v",
        "parallels",
        "/sys/class/dmi/id/",
        "hardware\\description\\system",
    ),
    **_rows(
        DEBUGGER,
        "where the system says who is tracing a process",
        "tracerpid",
        "/proc/self/status",
    ),
    **_rows(
        SOFTWARE,
        "where the system lists what is installed",
        "currentversion\\uninstall",
        "/var/lib/dpkg",
    ),
    **_rows(
        VERSION,
        "where the system says which release it is",
        "/etc/os-release",
        "/proc/version",
    ),
}
