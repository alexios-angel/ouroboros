"""What a program asks to learn whether it is watched.

Each question is answered from `hide.py`, which holds what an ordinary machine says and the
other answer, and each is an event in the record.
"""

from __future__ import annotations

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.os.process import Process, library
from ouroboros.emulation.os.windows.declare import ask, native
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value


@library("IsDebuggerPresent", 0)
def _debugger(os: Process, _args: list[Value]) -> Value:
    return ask(os, "is a debugger attached (IsDebuggerPresent)")


@library("CheckRemoteDebuggerPresent", 2)
def _remote_debugger(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    os.put(args[1], ask(os, "is a debugger attached (CheckRemoteDebuggerPresent)") or 0)
    return 1


@native("NtQueryInformationProcess")
def _query_process(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    _, kind, buffer, size, _ = args
    if kind == hide.DEBUG_PORT:
        os.put(buffer, ask(os, "the debug port (NtQueryInformationProcess)") or 0, size or os.word)
        return hide.SUCCESS
    if kind == hide.DEBUG_FLAGS:
        os.put(buffer, ask(os, "the debug flags (NtQueryInformationProcess)") or 0)
        return hide.SUCCESS
    if kind == hide.DEBUG_OBJECT:
        return ask(os, "is there a debug object (NtQueryInformationProcess)")
    return None


@native("NtSetInformationThread")
def _set_thread(os: Process, args: list[Value]) -> Value:
    if args[1] == hide.HIDE_THREAD:
        os.engine.emit(
            "environment check", "asked to hide a thread from a debugger; accepted", "T1622"
        )
    return hide.SUCCESS


@native("NtQuerySystemInformation")
def _query_system(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    if args[0] == hide.KERNEL_DEBUGGER:
        on = ask(os, "is a kernel debugger on (NtQuerySystemInformation)") or 0
        # Two bytes: debugger enabled, debugger not present.
        os.put(args[1], on | ((1 - on) << 8), 2)
        return hide.SUCCESS
    return None


@native("NtClose")
def _nt_close(os: Process, args: list[Value]) -> Value:
    if args[0] is not None and (args[0] > os.handles or args[0] % 4):
        # A debugger turns this into an exception; an ordinary machine gives an error code.
        return ask(os, "did closing a bad handle raise (NtClose)")
    return hide.SUCCESS


@native("NtSetDebugFilterState")
def _debug_filter(os: Process, _args: list[Value]) -> Value:
    return ask(os, "is the debug filter settable (NtSetDebugFilterState)")


@library("OutputDebugStringA", 1)
@library("OutputDebugStringW", 1)
def _debug_string(os: Process, _args: list[Value]) -> Value:
    return ask(os, "did the debug string reach a debugger (OutputDebugString)")


@library("FindWindowA", 2)
@library("FindWindowW", 2)
@library("FindWindowExA", 4)
@library("FindWindowExW", 4)
def _find_window(os: Process, _args: list[Value]) -> Value:
    return ask(os, "is there a window of an analysis tool (FindWindow)")


@native("NtGetContextThread")
def _get_context(os: Process, args: list[Value]) -> Value:
    # The debug registers read as zero: no hardware breakpoint is set on a model.
    if args[1]:
        os.engine.write(args[1] + (0x48 if os.word == 8 else 0x04), bytes(6 * os.word))
        os.engine.emit("environment check", "read its own debug registers; told none set", "T1622")
    return hide.SUCCESS
