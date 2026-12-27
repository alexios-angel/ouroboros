"""How a function of Windows is given its model, and what the models share.

A model is a Python function of the process and the arguments. `windows` declares one for
one name, `both` one for the narrow and the wide form (`GetTempPathA`, `GetTempPathW`),
`native` one for a service of the kernel, and `quiet` says of many names at once that they
only answer a number. None as an answer means that nobody knows. The files beside this one
hold the models, sorted by what they are about; each file in this folder is read.

The models of kernel32's functions were checked against Wine's implementation of the same
function for what it returns, the error it sets and what it writes: `dlls/kernelbase/`
(`thread.c`, `locale.c`, `process.c`, `loader.c`, `file.c`, `console.c`, `memory.c`) and
`dlls/ntdll/` (`heap.c`, `rtl.c`). None of Wine's code is used: these are a few lines each
over the model's own memory.

What the program is told about the machine (names, the environment, how many processors)
is data in `hide.py`, and a question a sandbox check asks is an event with a second
answer, like the debugger checks.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.os.process import Process, Service, library
from ouroboros.emulation.os.windows.model import NATIVE, Windows, service
from ouroboros.emulation.vm import Value

Model = Callable[[Windows, list[Value]], Value]


INVALID_HANDLE, INVALID_PARAMETER, INSUFFICIENT_BUFFER = 6, 87, 122
INVALID_FLAGS = 1004
MOD_NOT_FOUND, ENVVAR_NOT_FOUND, NO_MORE_ITEMS = 126, 203, 259


def windows(name: str, count: int) -> Callable[[Model], Model]:
    """Register a model that is only ever asked on Windows."""

    def register(model: Model) -> Model:
        library(name, count)(lambda os, args: model(cast("Windows", os), args))
        return model

    return register


def both(name: str, count: int) -> Callable[[Callable[[Windows, list[Value], bool], Value]], None]:
    """Register one model as the narrow (`A`) and the wide (`W`) form of a function."""

    def register(model: Callable[[Windows, list[Value], bool], Value]) -> None:
        windows(name + "A", count)(lambda os, args: model(os, args, False))
        windows(name + "W", count)(lambda os, args: model(os, args, True))

    return register


def fail(os: Windows, error: int, answer: int = 0) -> int:
    os.last_error = error
    return answer


def number(os: Process, at: int, size: int = 0) -> int:
    return int.from_bytes(os.engine.read(at, size or os.word), "little")


def encoded(text: str, wide: bool) -> bytes:
    return text.encode("utf-16-le") + b"\0\0" if wide else text.encode("cp1252", "replace") + b"\0"


def native(name: str) -> Callable[[Service], Service]:
    """A function that is both a kernel service and an export of the system library."""

    def register(model: Service) -> Service:
        service(name, "Zw" + name[2:])(model)
        library(name, NATIVE[name])(model)
        library("Zw" + name[2:], NATIVE[name])(model)
        return model

    return register


def ask(os: Process, question: str) -> Value:
    return os.choose(question, *hide.ANSWERS[question])


def quiet(names: dict[str, int], answer: int = 0) -> None:
    for name, count in names.items():
        library(name, count)(lambda _os, _args, answer=answer: answer)
