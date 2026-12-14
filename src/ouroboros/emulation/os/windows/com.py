"""COM start-up. No class is registered on the made-up machine, so none can be made.

A program is told COM started, and that the class it asks for does not exist;
the class it asked for is in the record, which is what a defender wants
(the WMI locator, the shadow-copy service, a task scheduler). Error codes
follow Wine's dlls/combase/combase.c.
"""

from __future__ import annotations

import uuid

from ouroboros.emulation.os.windows.kernel32 import windows
from ouroboros.emulation.os.windows.model import Windows, quiet
from ouroboros.emulation.vm import Value

NOT_REGISTERED, BAD_POINTER = 0x80040154, 0x80004003

quiet({"CoInitializeSecurity": 9, "CoSetProxyBlanket": 8, "CoTaskMemFree": 1, "OleInitialize": 1})


@windows("CoCreateInstance", 5)
def _create(os: Windows, args: list[Value]) -> Value:
    if not args[0] or not args[4]:
        return None if None in (args[0], args[4]) else BAD_POINTER
    name = uuid.UUID(bytes_le=os.engine.read(args[0], 16))
    os.engine.emit("object asked for", f"COM class {{{str(name).upper()}}}: told it is not there")
    os.put(args[4], 0, os.word)
    return NOT_REGISTERED
