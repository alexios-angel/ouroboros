"""Processes and threads: those a program finds, opens and starts, and what it is told of its own.

Nothing is started. Whoever is in `STARTED` is told the command line, as the made-up
machine's shell is.
"""

from __future__ import annotations

import struct
from collections.abc import Callable

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.os.threads import Waitable
from ouroboros.emulation.os.windows.declare import (
    INSUFFICIENT_BUFFER,
    INVALID_HANDLE,
    INVALID_PARAMETER,
    both,
    encoded,
    fail,
    native,
    number,
    windows,
)
from ouroboros.emulation.os.windows.model import PARAMETERS, Windows
from ouroboros.emulation.vm import Value


def _listed(os: Windows, args: list[Value], wide: bool, first: bool) -> Value:
    """The next process of a snapshot, as a PROCESSENTRY32; error 18 when there are no more.

    The layout is tlhelp32.h's. ponytail: every snapshot lists processes, whatever its
    flags; heaps (Heap32First and the rest) have no model.
    """
    handle, entry = args
    if handle is None or not entry:
        return None
    rows = (*alive(os), (hide.PID, hide.SHELL, 1, os.path.rsplit("\\", 1)[-1]))
    index = walked(os, handle, 0, first)
    if index >= len(rows):
        return fail(os, 18)
    pid, parent, threads, name = rows[index]
    os.put(entry + 8, pid)
    os.words(entry + (16 if os.word == 8 else 12), 0)
    at = entry + (24 if os.word == 8 else 16)
    os.engine.write(at, struct.pack("<5I", 0, threads, parent, 8, 0) + encoded(name, wide))
    return 1


def alive(os: Windows) -> list[tuple[int, int, int, str]]:
    """The made-up machine's other processes, less those a command ended."""
    return [row for row in hide.PROCESSES if row[3].lower() not in os.store.ended]


def walked(os: Windows, handle: int, kind: int, first: bool) -> int:
    """Where a snapshot's walk of one kind of thing now stands."""
    key = handle + (kind << 40)
    index = 0 if first else os.store.walks.get(key, 0) + 1
    os.store.walks[key] = index
    return index


def _thread_listed(os: Windows, args: list[Value], first: bool) -> Value:
    """The next thread, as a THREADENTRY32: the program's own threads, owned by it."""
    # ponytail: the threads of the machine's other processes are not listed.
    handle, entry = args
    if handle is None or not entry:
        return None
    index = walked(os, handle, 2, first)
    # There is no list before the program makes a second thread, only the first one.
    ids = [thread.id for thread in os.threads.all] or [os.main_thread]
    if index >= len(ids):
        return fail(os, 18)
    for place, value in enumerate((0, ids[index], hide.PID, 8, 0, 0)):
        os.put(entry + 4 + 4 * place, value)
    return 1


windows("Thread32First", 2)(lambda os, args: _thread_listed(os, args, True))
windows("Thread32Next", 2)(lambda os, args: _thread_listed(os, args, False))


@windows("EnumProcesses", 3)
@windows("K32EnumProcesses", 3)
def _enum_processes(os: Windows, args: list[Value]) -> Value:
    """The ids of the machine's processes, as many as there is room for, and the bytes
    used (Wine's `dlls/kernelbase/debug.c`)."""
    to, room, used = args
    if not to or room is None:
        return None
    ids = [row[0] for row in alive(os)] + [hide.PID]
    ids = ids[: room // 4]
    os.engine.write(to, b"".join(pid.to_bytes(4, "little") for pid in ids))
    os.put(used, 4 * len(ids))
    return 1


for _name, _wide in (("Process32First", False), ("Process32FirstW", True)):
    windows(_name, 2)(lambda os, args, wide=_wide: _listed(os, args, wide, True))
for _name, _wide in (("Process32Next", False), ("Process32NextW", True)):
    windows(_name, 2)(lambda os, args, wide=_wide: _listed(os, args, wide, False))


OWN_PROCESS = 1000


@windows("OpenProcess", 3)
def _open_process(os: Windows, args: list[Value]) -> Value:
    """A handle of a process on the made-up machine's list; any other id is error 87, as
    Wine's `dlls/kernelbase/process.c` passes on from the kernel."""
    if args[2] is None:
        return None
    if args[2] != OWN_PROCESS and args[2] not in {row[0] for row in alive(os)[1:]}:
        return fail(os, INVALID_PARAMETER)
    handle = os.handle()
    os.store.processes[handle] = args[2]
    return handle


@windows("ProcessIdToSessionId", 2)
def _session(os: Windows, args: list[Value]) -> Value:
    """Every process of the made-up machine is in session 1; an id that is none is error 87."""
    if args[0] is None or not args[1]:
        return None
    if args[0] != OWN_PROCESS and args[0] not in {row[0] for row in alive(os)[1:]}:
        return fail(os, INVALID_PARAMETER)
    os.put(args[1], 1)
    return 1


# Who is told of each command line a program asks to be started.
STARTED: list[Callable[[Windows, str], None]] = []


def _starts(os: Windows, command: str, how: str) -> int | None:
    """A program asked to be started: recorded, and nothing is started. The program is told
    the child ran and ended at once with exit code 0, so a wait for it comes back. Gives the
    child's process handle, or None when `--both` asks for the answer "could not start"."""
    os.engine.emit("process asked for", f"{command!r} ({how})", "T1106")
    for told in STARTED:
        told(os, command)
    if not os.choose(f"does it start ({how})", 1, 0):
        os.last_error = 2
        return None
    handle = os.handle()
    # ponytail: the child never runs, so it is over as soon as it is made; a program that
    # talks to its child through a pipe finds nobody there.
    os.threads.things[handle] = Waitable("event", set=True, manual=True)
    os.store.started[handle] = 4000 + 4 * len(os.store.started)
    return handle


@both("CreateProcess", 10)
def _create_process(os: Windows, args: list[Value], wide: bool) -> Value:
    """Checked against Wine's `dlls/kernelbase/process.c`: no program and no command line is
    error 87; the four fields of PROCESS_INFORMATION are filled in."""
    program, line = (os.text(at, wide) if at else None for at in args[:2])
    if program is None and line is None:
        return fail(os, INVALID_PARAMETER)
    process = _starts(os, line or program or "", "CreateProcess")
    if process is None:
        return 0
    if into := args[9]:
        thread, pid = os.handle(), os.store.started[process]
        os.threads.things[thread] = Waitable("event", set=True, manual=True)
        os.put(into, process, os.word)
        os.put(into + os.word, thread, os.word)
        os.put(into + 2 * os.word, pid)
        os.put(into + 2 * os.word + 4, pid + 4)
    return 1


def _system(wide: bool) -> Callable[[Windows, list[Value]], Value]:
    def asked(os: Windows, args: list[Value]) -> Value:
        """C's `system`: the command goes to `cmd /c`; with no command, whether there is
        a command interpreter (Wine: msvcrt/process.c)."""
        if not args[0]:
            return 1
        text = os.text(args[0], wide)
        if text is None:
            return None
        return 0 if _starts(os, f"cmd.exe /c {text}", "system") is not None else MINUS

    return asked


MINUS = 0xFFFFFFFF
windows("system", 1)(_system(False))
windows("_wsystem", 1)(_system(True))


@windows("WinExec", 2)
def _win_exec(os: Windows, args: list[Value]) -> Value:
    """33 when the program started and the error (2) when not, as Wine's
    `dlls/kernel32/process.c` answers."""
    if not args[0]:
        return None
    return 33 if _starts(os, os.text(args[0], False) or "", "WinExec") is not None else 2


@both("ShellExecute", 6)
def _shell_execute(os: Windows, args: list[Value], wide: bool) -> Value:
    """The shell asked to open something: verb, file and parameters are the indicators. More
    than 32 means it worked (Wine's `dlls/shell32/shlexec.c` gives 33)."""
    verb, file, rest = (os.text(at, wide) if at else "" for at in args[1:4])
    if not file:
        return None
    started = _starts(os, " ".join(filter(None, (file, rest))), f"ShellExecute {verb or 'open'}")
    return 33 if started is not None else 2


@both("ShellExecuteEx", 1)
def _shell_execute_ex(os: Windows, args: list[Value], wide: bool) -> Value:
    """SHELLEXECUTEINFO as shellapi.h lays it out: mask, window, verb, file, parameters,
    directory, show, instance, and the process handle when the mask asks for it (0x40)."""
    if not (info := args[0]):
        return None
    # The first two fields are four bytes each; pointers start at the word boundary.
    at = info + (16 if os.word == 8 else 12)
    verb, file, rest = (
        os.text(pointer, wide) if (pointer := number(os, at + index * os.word, os.word)) else ""
        for index in range(3)
    )
    mask = number(os, info + 4, 4)
    started = _starts(os, " ".join(filter(None, (file, rest))), f"ShellExecuteEx {verb or 'open'}")
    instance = at + 4 * os.word + os.word  # past the directory and the show number
    os.put(instance, 33 if started is not None else 2, os.word)
    if started is None:
        return 0
    if mask & 0x40:
        os.put(info + (0x68 if os.word == 8 else 0x38), started, os.word)
    return 1


@windows("GetExitCodeProcess", 2)
def _exit_code(os: Windows, args: list[Value]) -> Value:
    """0 for a program this one asked to start (it is told the child ended), 259 (still
    running) for itself and the machine's other processes, error 6 for any other handle."""
    handle, to = args
    if handle is None or not to:
        return None
    if handle in os.store.started:
        code = 0
    elif handle & 0xFFFFFFFF == 0xFFFFFFFF or handle in os.store.processes:
        code = 259
    else:
        return fail(os, 6)
    os.put(to, code)
    return 1


@windows("GetProcessId", 1)
def _process_id(os: Windows, args: list[Value]) -> Value:
    handle = args[0]
    if handle is None:
        return None
    if handle & 0xFFFFFFFF == 0xFFFFFFFF:
        return OWN_PROCESS
    found = os.store.started.get(handle, os.store.processes.get(handle))
    return found if found is not None else fail(os, 6)


def image_of(os: Windows, handle: Value) -> str | None:
    """The file a process was started from: the program's own, or a system file's."""
    if handle is not None and handle & 0xFFFFFFFF == 0xFFFFFFFF:
        return os.path
    identity = os.store.processes.get(handle or 0)
    if identity is None:
        return None
    if identity == OWN_PROCESS:
        return os.path
    name = next(row[3] for row in hide.PROCESSES if row[0] == identity)
    # ponytail: the shell from the Windows folder, every other process from System32.
    folder = "C:\\Windows\\" if name == "explorer.exe" else "C:\\Windows\\System32\\"
    return folder + name


@both("QueryFullProcessImageName", 4)
def _process_image(os: Windows, args: list[Value], wide: bool) -> Value:
    """Checked against Wine's `dlls/kernelbase/process.c`: the room is given and the length
    is left in characters, and too little room is error 122."""
    handle, _flags, to, counted = args
    path = image_of(os, handle)
    if path is None:
        return fail(os, INVALID_HANDLE)
    if not to or not counted:
        return fail(os, INVALID_PARAMETER)
    room = int.from_bytes(os.engine.read(counted, 4), "little")
    if room <= len(path):
        return fail(os, INSUFFICIENT_BUFFER)
    os.engine.write(to, encoded(path, wide))
    os.put(counted, len(path))
    return 1


def _native_image(os: Windows, args: list[Value], wide: bool) -> Value:
    """A process's file by its device path, and the length; too little room is error 122."""
    handle, to, room = args
    if (path := image_of(os, handle)) is None:
        return fail(os, INVALID_HANDLE)
    if not to or room is None:
        return None
    path = "\\Device\\HarddiskVolume2" + path[2:]
    if room <= len(path):
        return fail(os, INSUFFICIENT_BUFFER)
    os.engine.write(to, encoded(path, wide))
    return len(path)


both("GetProcessImageFileName", 3)(_native_image)
both("K32GetProcessImageFileName", 3)(_native_image)


@windows("GetCurrentProcessId", 0)
def _own_process(_os: Windows, _args: list[Value]) -> Value:
    return hide.PID


@windows("GetCurrentThreadId", 0)
def _own_thread(os: Windows, _args: list[Value]) -> Value:
    running = os.threads.current
    return os.main_thread if running is None else running.id


@windows("GetCurrentProcess", 0)
def _current_process(os: Windows, _args: list[Value]) -> Value:
    return (1 << (8 * os.word)) - 1


@windows("GetCommandLineA", 0)
def _command_line(os: Windows, _args: list[Value]) -> Value:
    return PARAMETERS + 0x800


@windows("GetCommandLineW", 0)
def _command_line_wide(_os: Windows, _args: list[Value]) -> Value:
    return PARAMETERS + 0x100


@windows("ExitProcess", 1)
@windows("TerminateProcess", 2)
@native("NtTerminateProcess")
def _exit_process(os: Windows, args: list[Value]) -> Value:
    os.engine.stop(f"the program exited with {os.show(args[-1])}")
    return 0
