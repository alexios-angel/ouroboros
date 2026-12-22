"""What the headers of the libraries (`abi/libraries`) do not say of the functions in them:
which take a text that says what follows it, and those no header here declares.

ponytail: a short list for Windows. A function that is missing has its arguments
guessed from what the caller sets up; harvest its headers for more.
"""

from __future__ import annotations

from typing import NamedTuple


class Known(NamedTuple):
    # How many fixed arguments there are.
    arguments: int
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
    "__stack_chk_fail": Known(0), "__cxa_finalize": Known(1), "__libc_start_main": Known(5),
    "__assert_fail": Known(4), "GetStdHandle": Known(1), "ExitProcess": Known(1),
    "Sleep": Known(1), "GetLastError": Known(0), "CloseHandle": Known(1),
    "VirtualAlloc": Known(4), "VirtualFree": Known(3), "VirtualProtect": Known(4),
    "GetModuleHandleA": Known(1), "GetProcAddress": Known(2), "LoadLibraryA": Known(1),
    "WriteFile": Known(5),
}  # fmt: skip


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
