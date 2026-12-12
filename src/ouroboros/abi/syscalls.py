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

# ponytail: Windows renumbers its services with every build, so there is no
# table that holds for all of them. Fill this per build if raw Windows system
# calls ever need names.
WINDOWS_NT: dict[int, str] = {}
