"""Windows network functions. Nothing is ever sent: each call is recorded and answered.

A program is told a server is there (or, as the other answer, that nobody is),
that it replied 200, and that the reply has no body. What it asked for (the
host, the port, the path) is in the record, which is what a defender wants.
Arguments and error codes follow Wine's dlls/winhttp/session.c and request.c.
"""

from __future__ import annotations

from ouroboros.emulation.os.windows.kernel32 import fail, windows
from ouroboros.emulation.os.windows.model import Windows, quiet
from ouroboros.emulation.vm import Value

CANNOT_CONNECT, HEADER_NOT_FOUND = 12029, 12150
# What a program asks `WinHttpQueryHeaders` for when it wants the status as a number.
STATUS_CODE, AS_NUMBER = 19, 0x2000_0000


def _handle(os: Windows, _args: list[Value]) -> Value:
    return os.handle()


for _name, _count in (("WinHttpOpen", 5), ("WinHttpConnect", 4), ("WinHttpOpenRequest", 7)):
    windows(_name, _count)(_handle)

quiet(
    {
        "WinHttpCloseHandle": 1, "WinHttpSetOption": 4, "WinHttpSetTimeouts": 5,
        "WinHttpAddRequestHeaders": 4, "WinHttpReceiveResponse": 2, "WinHttpSetCredentials": 6,
    },
    1,
)  # fmt: skip


@windows("WinHttpSendRequest", 7)
def _send(os: Windows, _args: list[Value]) -> Value:
    sent = os.choose("does anyone answer (WinHttpSendRequest)", 1, 0)
    return sent or fail(os, CANNOT_CONNECT)


@windows("WinHttpQueryHeaders", 6)
def _headers(os: Windows, args: list[Value]) -> Value:
    asked = args[1] or 0
    if asked & 0xFFFF != STATUS_CODE or not asked & AS_NUMBER:
        return fail(os, HEADER_NOT_FOUND)
    os.put(args[3], 200)
    os.put(args[4], 4)
    return 1


@windows("WinHttpQueryDataAvailable", 2)
def _available(os: Windows, args: list[Value]) -> Value:
    os.put(args[1], 0)
    return 1


@windows("WinHttpReadData", 4)
def _read(os: Windows, args: list[Value]) -> Value:
    os.put(args[3], 0)  # the end of the reply: it has no body
    return 1
