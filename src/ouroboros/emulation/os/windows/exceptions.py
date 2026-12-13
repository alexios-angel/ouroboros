"""Structured exceptions on 64-bit Windows: the handler is found as the system finds it.

An exception is a record and a context. The order is the system's (checked
against Wine's `dlls/ntdll/exception.c` and `signal_x86_64.c`): the vectored
handlers the program added, then the functions the program is inside, from the
innermost out, then the filter it set for exceptions nobody handled. A handler
that says to go on is obeyed as the context then reads, so one that moves the
instruction pointer or changes a register has done so.

For the functions the program is inside, each one's entry in the image's function
table says whether it has a handler, and for the C handler the table of
guarded ranges that follows names a filter and where to go on. A filter is the
program's own code and is called in the model; its answer decides.

ponytail: registers a called function saved are not put back when a handler in
an outer function is run (that needs the unwind codes to be replayed); the
stack pointer is. Handlers other than the C one are skipped and said so.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING, Any

from ouroboros.emulation.os.process import CONTINUE
from ouroboros.emulation.vm import Value

if TYPE_CHECKING:
    from ouroboros.emulation.os.windows.model import Windows

EXCEPTION = "exception"
C_HANDLER = "__C_specific_handler"
ACCESS_VIOLATION, BREAKPOINT = 0xC0000005, 0x80000003
NAMES = {
    ACCESS_VIOLATION: "access violation",
    BREAKPOINT: "breakpoint",
    0xC0000094: "integer division by zero",
    0xC000001D: "illegal instruction",
}
# A filter slot holding this means "run the handler" with no filter to ask.
EXECUTE_HANDLER = 1
# The general registers in the order a context holds them, from offset 0x78; the
# instruction pointer follows.
GENERAL = ("RAX", "RCX", "RDX", "RBX", "RSP", "RBP", "RSI", "RDI")
GENERAL += tuple(f"R{n}" for n in range(8, 16))


def _function(os: Windows, pc: int) -> tuple[int, int, int] | None:
    """The function table's entry for `pc`: where the function begins, ends, and its unwind data."""
    engine, base = os.engine, os.base
    header = base + int.from_bytes(engine.read(base + 0x3C, 4), "little")
    table, size = struct.unpack("<II", engine.read(header + 0x18 + 0x70 + 3 * 8, 8))
    low, high = 0, size // 12
    while low < high:
        middle = (low + high) // 2
        begin, end, unwind = struct.unpack("<III", engine.read(base + table + middle * 12, 12))
        if pc < base + begin:
            high = middle
        elif pc >= base + end:
            low = middle + 1
        else:
            return base + begin, base + end, base + unwind
    return None


def _guarded(os: Windows, pc: int) -> list[tuple[int, int]]:
    """The (filter, where to go on) of each guarded range of `pc`'s function that holds `pc`."""
    engine, base = os.engine, os.base
    entry = _function(os, pc)
    if entry is None:
        return []
    unwind = entry[2]
    flags, _, codes = struct.unpack("<BBB", engine.read(unwind, 3))
    if not (flags >> 3) & 3:
        return []
    at = unwind + 4 + 2 * ((codes + 1) & ~1)
    handler = base + int.from_bytes(engine.read(at, 4), "little")
    name = os.thunk_name(handler)
    if name != C_HANDLER:
        engine.emit(EXCEPTION, f"the handler at {handler:#x} ({name or 'no name'}) has no model")
        return []
    count = int.from_bytes(engine.read(at + 4, 4), "little")
    found = []
    for index in range(min(count, 256)):
        begin, end, check, target = struct.unpack("<IIII", engine.read(at + 8 + index * 16, 16))
        if base + begin <= pc < base + end and target:
            found.append((check if check == EXECUTE_HANDLER else base + check, base + target))
    return found


def raise_exception(
    os: Windows,
    code: int,
    address: int,
    parameters: list[int],
    resume: tuple[int, int],
    inside: bool,
) -> int | None:
    """Deliver an exception; gives where the run goes on, or None when nobody handles it.

    `resume` is where, and with what stack pointer, the program goes on if a
    handler says to continue and leaves the context alone. `inside` says the
    exception arose at `address` in running code; otherwise the innermost function
    is the caller of what raised it.
    """
    engine, record, context, pointers = os.engine, os.record, os.record + 0x100, os.record + 0x600
    sp_name = os.analysis.conventions.stack_pointer
    sp = engine.reg_read(sp_name) or 0
    engine.emit(
        EXCEPTION, f"{NAMES.get(code, 'raised by the program')} ({code:#x}) at {address:#x}"
    )
    engine.write(
        record,
        struct.pack("<IIQQI4x", code, 0, 0, address, len(parameters))
        + b"".join(one.to_bytes(8, "little") for one in parameters[:15]),
    )
    held = bytearray(0x4D0)
    held[0x30:0x34] = (0x10000B).to_bytes(4, "little")
    # What the context says of each register when the handlers are asked: a register
    # nobody knows reads as zero, and is put back only if a handler changes it.
    told = [engine.reg_read(name) or 0 for name in GENERAL] + [resume[0]]
    told[GENERAL.index("RSP")] = resume[1]
    held[0x78:0x100] = struct.pack("<17Q", *told)
    engine.write(context, bytes(held))
    engine.write(pointers, struct.pack("<QQ", record, context))
    # Each function the program is inside: an address in it, its stack pointer, and how
    # many calls are left standing if its handler is the one run.
    frames = [(address, sp, len(engine.calls))] if inside else []
    frames += [
        (returns - 1, at + 8, index)
        for index, (_, returns, at) in reversed(list(enumerate(engine.calls)))
    ]
    found = [
        (frame_sp, keep, check, target)
        for pc, frame_sp, keep in frames
        for check, target in _guarded(os, pc)
    ]

    # Who is asked, in order: ("vectored", handler), ("frame", a guarded range), ("last", filter).
    asks: list[tuple[str, Any]] = [("vectored", handler) for handler in os.vectored]
    asks += [("frame", one) for one in found]
    asks += [("last", os.unhandled)] if os.unhandled else []

    def handle(frame: tuple[int, int, int, int]) -> int:
        frame_sp, keep, _, target = frame
        del engine.calls[keep:]
        engine.reg_write(sp_name, frame_sp)
        engine.emit(EXCEPTION, f"handled: the run goes on at {target:#x}")
        return target

    def go_on() -> int:
        """Continue as the context now reads: a handler may have changed it."""
        now = struct.unpack("<17Q", engine.read(context + 0x78, 0x88))
        engine.reg_write(sp_name, resume[1])
        for name, before, after in zip(GENERAL, told, now, strict=False):
            if after != before:
                engine.reg_write(name, after)
        engine.emit(EXCEPTION, f"a handler said to go on at {now[16]:#x}")
        return now[16]

    def decide(at: int, verdict: Value) -> int | None:
        if verdict is None:
            engine.stop("a handler's answer to an exception is not known")
            return None
        kind, what = asks[at]
        answer = (verdict & 0xFFFFFFFF) - ((verdict & 0x80000000) << 1)
        if answer < 0:
            return go_on()
        if kind == "frame" and answer > 0:
            return handle(what)
        return search(at + 1)

    def search(first: int) -> int | None:
        for at in range(first, len(asks)):
            kind, what = asks[at]
            if kind == "frame" and what[2] == EXECUTE_HANDLER:
                return handle(what)
            # Ask the program's own code, on a part of the stack below everything in use.
            engine.reg_write(sp_name, ((sp - 0x400) & ~0xF) - 8)
            os.then = lambda verdict, at=at: decide(at, verdict)
            if kind == "frame":
                os.enter(what[2], [pointers, what[0]], CONTINUE)
            else:
                os.enter(what, [pointers], CONTINUE)
            goes, os.goes = os.goes, None
            return goes
        engine.stop(f"exception {code:#x} at {address:#x} was not handled")
        return None

    return search(0)
