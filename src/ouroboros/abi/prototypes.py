"""What is known of the functions of libraries beyond what their headers (`abi/libraries`)
declare: which take a text that says what follows it, and those no header here has.

ponytail: a short list for Windows. A function that is missing has its arguments
guessed from what the caller sets up; harvest its headers for more.
"""

from __future__ import annotations

from typing import NamedTuple

from ouroboros.abi.libraries import interfaces


class Known(NamedTuple):
    # How many fixed arguments there are.
    arguments: int
    # The argument that is a printf-style format, when more arguments follow it.
    format: int | None = None
    # Whether the arguments after the format are where to store what is read, as
    # `scanf`'s are, and not values to write.
    scans: bool = False


# The functions no header here has.
LIBRARY: dict[str, Known] = {
    "__stack_chk_fail": Known(0), "__cxa_finalize": Known(1), "__libc_start_main": Known(5),
    "__assert_fail": Known(4), "GetStdHandle": Known(1), "ExitProcess": Known(1),
    "Sleep": Known(1), "GetLastError": Known(0), "CloseHandle": Known(1),
    "VirtualAlloc": Known(4), "VirtualFree": Known(3), "VirtualProtect": Known(4),
    "GetModuleHandleA": Known(1), "GetProcAddress": Known(2), "LoadLibraryA": Known(1),
    "WriteFile": Known(5),
}  # fmt: skip


# Of the functions that are told how many bytes they may write, which argument says where
# to, and which says how many.
WRITES: dict[str, tuple[int, int]] = {
    "bzero": (0, 1), "fgets": (0, 1), "getcwd": (0, 1), "memcpy": (0, 2), "memmove": (0, 2),
    "memset": (0, 2), "read": (1, 2), "recv": (1, 2), "snprintf": (0, 1), "strncpy": (0, 2),
    "vsnprintf": (0, 1),
}  # fmt: skip


# The last argument a header names of a function that takes a format.
FORMATS = {("const char *", name) for name in ("format", "fmt", "zFormat")}


def known(name: str | None) -> Known | None:
    """What is known of a library function besides what its header declares."""
    described = interfaces().functions.get(name or "")
    if described is None:
        return LIBRARY.get(name or "")
    fixed = len(described.parameters)
    if not described.variadic or not FORMATS.intersection(described.parameters[-1:]):
        return None
    return Known(fixed, fixed - 1, described.name.endswith("scanf"))


def conversions(text: str) -> int:
    """How many arguments a printf-style format asks for."""
    return len(asked(text))


def asked(text: str) -> str:
    """What a printf-style format says of each argument it asks for: the letter of its
    conversion, or `*` for a width or a precision."""
    found = ""
    at = 0
    while (at := text.find("%", at)) >= 0:
        at += 1
        if text[at : at + 1] == "%":
            at += 1
            continue
        while text[at : at + 1] and text[at] in "-+ #0123456789.*hlLqjzt":
            found += "*" * (text[at] == "*")
            at += 1
        found += text[at : at + 1] or "?"
    return found


# Functions that have the program's own run in the middle of others, or are told of memory
# that others write to later on.
UNSETTLING = (
    "clone", "fopencookie", "mmap", "pthread_create", "setbuf", "setbuffer", "setvbuf", "shmat",
    "sigaction", "signal", "sigset", "thrd_create", "timer_create", "__sysv_signal",
)  # fmt: skip
# Headers of the C library whose functions touch no memory of the program but what their
# parameters say, and functions of other headers that are like them.
PLAIN = {"ctype.h", "math.h", "stdio.h", "string.h", "strings.h", "wctype.h"}
ALSO_PLAIN = {
    "abs", "atof", "atoi", "atol", "atoll", "close", "getpid", "isatty", "labs", "malloc",
    "rand", "sleep", "srand", "usleep", "write",
}  # fmt: skip


def reaches(name: str) -> tuple[bool, bool]:
    """Whether a function of the C library may read memory of the program it is called by,
    and whether it may write it. One that takes a format may write by a `%n`, which only
    who has the text can tell."""
    found = interfaces().functions.get(name)
    if found is None or found.library != "libc":
        return True, True
    if name not in ALSO_PLAIN and not PLAIN.intersection(found.headers):
        return True, True
    # A stream is the library's own, and a list of arguments may hold where to write.
    kinds = [kind for kind, _ in found.parameters if kind != "FILE *"]
    told = [kind for kind in kinds if "*" in kind or kind.endswith("_list")]
    writes = any(not kind.startswith("const ") for kind in told) or found.name.endswith("scanf")
    return bool(told), writes
