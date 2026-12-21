"""What well-known library functions take and give back.

ponytail: a short list of the C library functions small programs call. A
function that is missing has its arguments guessed from what the caller sets
up. A fuller list would come from the library's headers.
"""

from __future__ import annotations

from typing import NamedTuple


class Known(NamedTuple):
    # How many fixed arguments there are.
    arguments: int
    returns: bool = True
    # The argument that is a printf-style format, when more arguments follow it.
    format: int | None = None
    # Whether the arguments after the format are where to store what is read, as
    # `scanf`'s are, and not values to write.
    scans: bool = False


LIBRARY: dict[str, Known] = {
    "printf": Known(1, format=0), "__printf_chk": Known(2, format=1),
    "fprintf": Known(2, format=1), "__fprintf_chk": Known(3, format=2),
    "sprintf": Known(2, format=1), "snprintf": Known(3, format=2),
    "__sprintf_chk": Known(4, format=3), "__snprintf_chk": Known(5, format=4),
    "scanf": Known(1, format=0, scans=True), "__isoc99_scanf": Known(1, format=0, scans=True),
    "sscanf": Known(2, format=1, scans=True), "__isoc99_sscanf": Known(2, format=1, scans=True),
    "puts": Known(1), "putchar": Known(1), "fputs": Known(2), "fputc": Known(2),
    "putc": Known(2), "getchar": Known(0), "fgets": Known(3), "fopen": Known(2),
    "fclose": Known(1), "fread": Known(4), "fwrite": Known(4), "fflush": Known(1),
    "malloc": Known(1), "calloc": Known(2), "realloc": Known(2), "free": Known(1, False),
    "memcpy": Known(3), "memmove": Known(3), "memset": Known(3), "memcmp": Known(3),
    "strlen": Known(1), "strcpy": Known(2), "strncpy": Known(3), "strcmp": Known(2),
    "strncmp": Known(3), "strcat": Known(2), "strchr": Known(2), "strrchr": Known(2),
    "strstr": Known(2), "strdup": Known(1), "strtol": Known(3), "strtoul": Known(3),
    "atoi": Known(1), "atol": Known(1), "abs": Known(1), "rand": Known(0),
    "srand": Known(1, False), "time": Known(1), "exit": Known(1, False),
    "_exit": Known(1, False), "abort": Known(0, False), "__stack_chk_fail": Known(0, False),
    "__cxa_finalize": Known(1, False), "__libc_start_main": Known(5),
    "__assert_fail": Known(4, False), "open": Known(2), "close": Known(1),
    "read": Known(3), "write": Known(3), "getenv": Known(1), "system": Known(1),
    "qsort": Known(4, False), "sleep": Known(1), "usleep": Known(1),
    "GetStdHandle": Known(1), "ExitProcess": Known(1, False), "Sleep": Known(1, False),
    "GetLastError": Known(0), "CloseHandle": Known(1), "VirtualAlloc": Known(4),
    "VirtualFree": Known(3), "VirtualProtect": Known(4), "GetModuleHandleA": Known(1),
    "GetProcAddress": Known(2), "LoadLibraryA": Known(1), "WriteFile": Known(5),
}  # fmt: skip


class Real(NamedTuple):
    """A library function of floating-point numbers, which come first among its arguments."""

    # How many arguments are such numbers, how many are not, and how many bytes wide each
    # number is, the result among them.
    reals: int
    others: int
    width: int


_ONE = [
    "sqrt", "cbrt", "sin", "cos", "tan", "asin", "acos", "atan", "sinh", "cosh", "tanh",
    "asinh", "acosh", "atanh", "exp", "exp2", "expm1", "log", "log2", "log10", "log1p", "ceil",
    "floor", "trunc", "round", "rint", "nearbyint", "fabs", "erf", "erfc", "tgamma", "lgamma",
]  # fmt: skip
_TWO = [
    "pow", "atan2", "fmod", "remainder", "hypot", "fmin", "fmax", "fdim", "copysign", "nextafter",
]  # fmt: skip
REALS: dict[str, Real] = {
    f"{name}{suffix}": Real(reals, others, width)
    for names, reals, others in ((_ONE, 1, 0), (_TWO, 2, 0), (["ldexp", "frexp", "modf"], 1, 1))
    for name in names
    for suffix, width in (("", 8), ("f", 4))
} | {"atof": Real(0, 1, 8), "strtod": Real(0, 2, 8), "strtof": Real(0, 2, 4)}


def conversions(text: str) -> int:
    """How many arguments a printf-style format asks for."""
    count = 0
    at = 0
    while (at := text.find("%", at)) >= 0:
        at += 1
        if text[at : at + 1] == "%":
            at += 1
            continue
        while text[at : at + 1] and text[at] in "-+ #0123456789.*hlLqjzt":
            count += text[at] == "*"
            at += 1
        count += 1
    return count
