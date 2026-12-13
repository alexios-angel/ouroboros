"""Kernel service numbers, by platform.

ponytail: these list the services a small program is likely to use, not all of
them. A number that is missing is reported by number. Extend the tables from
the kernel's own headers when a fuller list is wanted.
"""

from __future__ import annotations

LINUX_X86_64: dict[int, str] = {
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

LINUX_AARCH64: dict[int, str] = {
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
ARITY: dict[str, int] = {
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
    "NtReadFile": 9, "NtWriteFile": 9, "NtClose": 1, "NtAllocateVirtualMemory": 6,
    "NtQueryInformationProcess": 5, "NtOpenProcess": 4, "NtTerminateProcess": 2,
    "NtWriteVirtualMemory": 5, "NtProtectVirtualMemory": 5, "NtCreateFile": 11,
}  # fmt: skip

# macOS puts a class in the top byte of a service number on x86-64. On AArch64
# a negative number is a Mach trap.
XNU_CLASSES = {1: "Mach trap", 2: "BSD", 3: "machine-dependent", 4: "diagnostic"}


def xnu_class(number: int, width: int = 32) -> str:
    """The class of a macOS service number, as words."""
    if number >> (width - 1):
        return "Mach trap"
    return XNU_CLASSES.get(number >> 24, "BSD" if number < 1 << 24 else "unknown class")
