"""Kernel service numbers, by platform.

The tables typed in here hold the kernels' own names for the services a small
program uses. Behind them stands a wider table harvested from Cosmopolitan
Libc (`sysv.json`, written by `tools/abi/harvest_sysv.py`), which numbers
about four hundred calls for Linux, macOS, FreeBSD, OpenBSD and NetBSD in one
row each. A harvested call is used where its argument count is known (`ARITY`);
where the two tables name a number differently, the name typed in here is the
one used. A number in neither is reported by number.
"""

from __future__ import annotations

import json
from functools import cache
from importlib.resources import files
from typing import Any


@cache
def sysv() -> dict[str, Any]:
    """The harvested table: calls by name with a number for each system, and constants."""
    return json.loads(files("ouroboros.abi").joinpath("sysv.json").read_text())


# How many arguments each service takes. A name is only given to a call whose count is
# here, so that no call is printed without its arguments.
ARITY: dict[str, int] = {
    "eventfd": 1, "eventfd2": 2, "epoll_create": 1, "epoll_create1": 1, "epoll_ctl": 4,
    "epoll_wait": 4, "epoll_pwait": 6, "ppoll": 5, "pselect6": 6, "socketpair": 4,
    "timerfd_create": 2, "timerfd_settime": 4, "readv": 3, "pread64": 4, "pwrite64": 4,
    "sendfile": 4, "signalfd4": 4, "inotify_init1": 1, "ftruncate": 2, "lstat": 2, "creat": 2,
    "send": 4, "recv": 4, "kqueue": 0,
    "read": 3, "write": 3, "open": 3, "close": 1, "stat": 2, "fstat": 2, "lseek": 3,
    "mmap": 6, "mprotect": 3, "munmap": 2, "brk": 1, "rt_sigaction": 4, "rt_sigprocmask": 4,
    "ioctl": 3, "access": 2, "pipe": 1, "pipe2": 2, "dup": 1, "dup2": 2, "dup3": 3,
    "nanosleep": 2, "getpid": 0, "socket": 3, "connect": 3, "accept": 3, "sendto": 6,
    "recvfrom": 6, "bind": 3, "listen": 2, "clone": 5, "fork": 0, "vfork": 0, "execve": 3,
    "exit": 1, "wait4": 4, "kill": 2, "uname": 1, "fcntl": 3, "getcwd": 2, "chdir": 1,
    "mkdir": 2, "mkdirat": 3, "unlink": 1, "unlinkat": 3, "readlink": 3, "readlinkat": 4,
    "gettimeofday": 2, "ptrace": 4, "getuid": 0, "getppid": 0, "arch_prctl": 2, "gettid": 0,
    "futex": 6, "getdents64": 3, "clock_gettime": 2, "exit_group": 1, "openat": 4,
    "newfstatat": 4, "faccessat": 3, "getrandom": 3, "memfd_create": 2, "execveat": 5,
    "sysctl": 6, "stat64": 2, "fstat64": 2,
    "waitpid": 3, "time": 1, "chmod": 2, "alarm": 1, "rename": 2, "rmdir": 1, "signal": 2,
    "setpgid": 2, "umask": 1, "sigaction": 3, "select": 5, "old_mmap": 1, "socketcall": 2,
    "sigprocmask": 3, "_llseek": 5, "getdents": 3, "_newselect": 5, "writev": 3, "poll": 3,
    "prctl": 5, "mmap2": 6, "fcntl64": 3, "set_thread_area": 1, "tgkill": 3, "accept4": 4,
    "getsockopt": 5, "setsockopt": 5, "getsockname": 3, "shutdown": 2,
    "NtReadFile": 9, "NtWriteFile": 9, "NtClose": 1, "NtAllocateVirtualMemory": 6,
    "NtQueryInformationProcess": 5, "NtOpenProcess": 4, "NtTerminateProcess": 2,
    "NtWriteVirtualMemory": 5, "NtProtectVirtualMemory": 5, "NtCreateFile": 11,
}  # fmt: skip


def harvested(system: str) -> dict[int, str]:
    """The calls of one system by number, for those whose argument count is known.

    Of two names for a number, the first in the alphabet. The whole table, counts or no,
    is `sysv()["calls"]`; a count added to `ARITY` brings its call in here for every system.
    """
    table: dict[int, str] = {}
    for name, row in sysv()["calls"].items():
        if system in row and name in ARITY:
            table.setdefault(row[system], name)
    return table


LINUX_X86_64: dict[int, str] = {
    **harvested("linux"),
    0: "read", 1: "write", 2: "open", 3: "close", 4: "stat", 5: "fstat", 8: "lseek",
    9: "mmap", 10: "mprotect", 11: "munmap", 12: "brk", 13: "rt_sigaction",
    14: "rt_sigprocmask", 16: "ioctl", 21: "access", 22: "pipe", 32: "dup", 33: "dup2",
    35: "nanosleep", 39: "getpid", 41: "socket", 42: "connect", 43: "accept", 44: "sendto",
    45: "recvfrom", 49: "bind", 50: "listen", 56: "clone", 57: "fork", 58: "vfork",
    59: "execve", 60: "exit", 61: "wait4", 62: "kill", 63: "uname", 72: "fcntl",
    79: "getcwd", 80: "chdir", 83: "mkdir", 87: "unlink", 89: "readlink", 96: "gettimeofday",
    101: "ptrace", 102: "getuid", 110: "getppid", 158: "arch_prctl", 186: "gettid",
    202: "futex", 217: "getdents64", 228: "clock_gettime", 231: "exit_group", 257: "openat",
    262: "newfstatat", 318: "getrandom", 319: "memfd_create", 322: "execveat",
}  # fmt: skip

# 32-bit x86, entered with `int 0x80`. Sockets go through `socketcall` on older
# kernels and C libraries, and have numbers of their own on newer ones.
LINUX_I386: dict[int, str] = {
    1: "exit", 2: "fork", 3: "read", 4: "write", 5: "open", 6: "close", 7: "waitpid",
    10: "unlink", 11: "execve", 12: "chdir", 13: "time", 15: "chmod", 19: "lseek",
    20: "getpid", 24: "getuid", 26: "ptrace", 27: "alarm", 29: "pause", 33: "access",
    37: "kill", 38: "rename", 39: "mkdir", 40: "rmdir", 41: "dup", 42: "pipe", 45: "brk",
    48: "signal", 54: "ioctl", 55: "fcntl", 57: "setpgid", 60: "umask", 63: "dup2",
    64: "getppid", 66: "setsid", 67: "sigaction", 78: "gettimeofday", 82: "select",
    85: "readlink", 90: "old_mmap", 91: "munmap", 102: "socketcall", 106: "stat",
    108: "fstat", 114: "wait4", 119: "sigreturn", 120: "clone", 122: "uname",
    125: "mprotect", 126: "sigprocmask", 140: "_llseek", 141: "getdents",
    142: "_newselect", 146: "writev", 162: "nanosleep", 168: "poll", 172: "prctl",
    173: "rt_sigreturn", 174: "rt_sigaction", 175: "rt_sigprocmask", 183: "getcwd",
    190: "vfork", 192: "mmap2", 195: "stat64", 197: "fstat64", 199: "getuid32",
    220: "getdents64", 221: "fcntl64", 224: "gettid", 240: "futex",
    243: "set_thread_area", 252: "exit_group", 265: "clock_gettime", 270: "tgkill",
    295: "openat", 355: "getrandom", 359: "socket", 361: "bind", 362: "connect",
    363: "listen", 364: "accept4", 365: "getsockopt", 366: "setsockopt",
    367: "getsockname", 369: "sendto", 371: "recvfrom", 373: "shutdown",
}  # fmt: skip

LINUX_AARCH64: dict[int, str] = {
    **harvested("linux-arm64"),
    17: "getcwd", 23: "dup", 24: "dup3", 25: "fcntl", 29: "ioctl", 34: "mkdirat",
    35: "unlinkat", 48: "faccessat", 49: "chdir", 56: "openat", 57: "close", 59: "pipe2",
    61: "getdents64", 62: "lseek", 63: "read", 64: "write", 78: "readlinkat",
    79: "newfstatat", 80: "fstat", 93: "exit", 94: "exit_group", 98: "futex",
    101: "nanosleep", 113: "clock_gettime", 117: "ptrace", 129: "kill", 134: "rt_sigaction",
    135: "rt_sigprocmask", 160: "uname", 169: "gettimeofday", 172: "getpid", 173: "getppid",
    174: "getuid", 178: "gettid", 198: "socket", 200: "bind", 201: "listen", 202: "accept",
    203: "connect", 206: "sendto", 207: "recvfrom", 214: "brk", 215: "munmap", 220: "clone",
    221: "execve", 222: "mmap", 226: "mprotect", 260: "wait4", 278: "getrandom",
    279: "memfd_create", 281: "execveat",
}  # fmt: skip

XNU_ARM64: dict[int, str] = {
    **harvested("macos"),
    1: "exit", 2: "fork", 3: "read", 4: "write", 5: "open", 6: "close", 7: "wait4",
    10: "unlink", 12: "chdir", 20: "getpid", 24: "getuid", 26: "ptrace", 37: "kill",
    39: "getppid", 54: "ioctl", 59: "execve", 73: "munmap", 74: "mprotect", 92: "fcntl",
    97: "socket", 98: "connect", 104: "bind", 106: "listen", 116: "gettimeofday",
    133: "sendto", 197: "mmap", 199: "lseek", 202: "sysctl", 338: "stat64", 339: "fstat64",
}  # fmt: skip

# On x86-64 the BSD services carry class 2 in the top byte of the number.
XNU_X86_64: dict[int, str] = {0x2000000 | number: name for number, name in XNU_ARM64.items()}

# Windows renumbers its services from build to build, so its tables are kept
# per build. None of these numbers is documented by Microsoft.
# ponytail: one build and a handful of services. Add a build by adding a table.
WINDOWS_NT: dict[str, dict[int, str]] = {
    # Windows 10 22H2.
    "19045": {
        0x06: "NtReadFile", 0x08: "NtWriteFile", 0x0F: "NtClose",
        0x18: "NtAllocateVirtualMemory", 0x19: "NtQueryInformationProcess",
        0x26: "NtOpenProcess", 0x2C: "NtTerminateProcess", 0x3A: "NtWriteVirtualMemory",
        0x50: "NtProtectVirtualMemory", 0x55: "NtCreateFile",
    },
}  # fmt: skip

# How many arguments each service takes. A service that is not here is printed
# without arguments.

# macOS puts a class in the top byte of a service number on x86-64. On AArch64
# a negative number is a Mach trap.
XNU_CLASSES = {1: "Mach trap", 2: "BSD", 3: "machine-dependent", 4: "diagnostic"}


def xnu_class(number: int, width: int = 32) -> str:
    """The class of a macOS service number, as words."""
    if number >> (width - 1):
        return "Mach trap"
    return XNU_CLASSES.get(number >> 24, "BSD" if number < 1 << 24 else "unknown class")


# The BSDs, from the harvested table alone.
BSD: dict[str, dict[int, str]] = {
    system: harvested(system) for system in ("freebsd", "openbsd", "netbsd")
}
