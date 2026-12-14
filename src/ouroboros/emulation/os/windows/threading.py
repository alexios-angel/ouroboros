"""Windows threads and the things they wait for, on the scheduler of `os/threads.py`.

Return values and error codes follow Wine's dlls/kernelbase/sync.c and
thread.c: a wait answers the index of what let it through, 258 when its time
ran out and 0xFFFFFFFF with error 6 for a handle that is none; a second
`CreateMutex` or `CreateEvent` of one name gives the first one back with
error 183.
"""

from __future__ import annotations

from ouroboros.emulation.os.threads import FOREVER, Waitable
from ouroboros.emulation.os.windows.kernel32 import INVALID_HANDLE, both, fail, number, windows
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value

SUSPENDED, STILL_ACTIVE, TIMED_OUT, FAILED, ALREADY_EXISTS = 4, 259, 258, 0xFFFFFFFF, 183


# Threads


def _starts(os: Windows, start: Value, parameter: Value, flags: Value, tid: Value) -> Value:
    if start is None or flags is None:
        return None
    thread = os.threads.spawn(start, parameter, bool(flags & SUSPENDED))
    thread.handle = os.handle()
    os.put(tid, thread.id)
    how = "suspended" if thread.suspended else "to run"
    detail = f"thread {thread.id} made at {start:#x} with {os.show(parameter)}, {how}"
    os.engine.emit("thread", detail, "T1106")
    return thread.handle


@windows("CreateThread", 6)
@windows("_beginthreadex", 6)
def _create_thread(os: Windows, args: list[Value]) -> Value:
    return _starts(os, args[2], args[3], args[4], args[5])


@windows("_beginthread", 3)
def _begin_thread(os: Windows, args: list[Value]) -> Value:
    return _starts(os, args[0], args[2], 0, 0)


@windows("ResumeThread", 1)
@windows("SuspendThread", 1)
def _suspend(os: Windows, args: list[Value]) -> Value:
    """Both answer how often the thread had been suspended before the call."""
    thread = os.threads.by_handle(args[0])
    if thread is None:
        return fail(os, INVALID_HANDLE, FAILED)
    was = int(thread.suspended)
    # Which of the two this is: the name of the function the gate stands for.
    thread.suspended = os.import_names.get(os.engine.at) == "SuspendThread"
    return was


@windows("GetExitCodeThread", 2)
def _exit_code(os: Windows, args: list[Value]) -> Value:
    thread = os.threads.by_handle(args[0])
    if thread is None:
        return fail(os, INVALID_HANDLE)
    code = thread.result if thread.done else STILL_ACTIVE
    os.put(args[1], (code or 0) & 0xFFFFFFFF)
    return 1


@windows("ExitThread", 1)
@windows("_endthreadex", 1)
def _exit_thread(os: Windows, args: list[Value]) -> Value:
    os.goes = os.threads.finish(args[0])
    return 0


@windows("TerminateThread", 2)
def _terminate(os: Windows, args: list[Value]) -> Value:
    thread = os.threads.by_handle(args[0])
    if thread is None:
        return fail(os, INVALID_HANDLE)
    went = os.threads.finish(args[1], thread)
    if went is not None:
        os.goes = went
    return 1


@windows("Sleep", 1)
@windows("SleepEx", 2)
@windows("SwitchToThread", 0)
@windows("NtYieldExecution", 0)
def _sleep(os: Windows, _args: list[Value]) -> Value:
    """The rest of the turn is given up; the clock is the step count and does not jump."""
    os.engine.give_way()
    return 0


# Things to wait for. A name is remembered so a second making of it finds the first,
# which is how a program asks whether another copy of it is running.


def _named(os: Windows, name_at: Value, wide: bool, made: Waitable) -> Value:
    name = os.text(name_at, wide) if name_at else None
    known = os.store.named.get(name) if name else None
    if known is not None:
        os.last_error = ALREADY_EXISTS
        return known
    handle = os.handle()
    os.threads.things[handle] = made
    if name:
        os.store.named[name] = handle
    os.last_error = 0
    return handle


@both("CreateEvent", 4)
def _event(os: Windows, args: list[Value], wide: bool) -> Value:
    return _named(os, args[3], wide, Waitable("event", set=bool(args[2]), manual=bool(args[1])))


@both("CreateMutex", 3)
def _mutex(os: Windows, args: list[Value], wide: bool) -> Value:
    owned = Waitable("lock")
    if args[1]:
        running = os.threads.current
        owned.owner, owned.depth = (running.id if running else os.main_thread), 1
    return _named(os, args[2], wide, owned)


@both("CreateSemaphore", 4)
def _semaphore(os: Windows, args: list[Value], wide: bool) -> Value:
    return _named(os, args[3], wide, Waitable("count", count=args[1] or 0, most=args[2] or 0))


def _signal(os: Windows, handle: Value, kind: str) -> Waitable | None:
    thing = os.threads.things.get(handle or 0)
    if thing is None or thing.kind != kind:
        os.last_error = INVALID_HANDLE
        return None
    return thing


@windows("SetEvent", 1)
@windows("ResetEvent", 1)
def _set_event(os: Windows, args: list[Value]) -> Value:
    thing = _signal(os, args[0], "event")
    if thing is None:
        return 0
    thing.set = os.import_names.get(os.engine.at) != "ResetEvent"
    return 1


@windows("ReleaseMutex", 1)
def _release_mutex(os: Windows, args: list[Value]) -> Value:
    return int(_signal(os, args[0], "lock") is not None and os.threads.unlock(args[0] or 0))


@windows("ReleaseSemaphore", 3)
def _release_semaphore(os: Windows, args: list[Value]) -> Value:
    thing = _signal(os, args[0], "count")
    if thing is None or thing.count + (args[1] or 0) > thing.most:
        return 0
    os.put(args[2], thing.count)
    thing.count += args[1] or 0
    return 1


# Locks the program keeps in its own memory: one is known by its address.


@windows("EnterCriticalSection", 1)
@windows("AcquireSRWLockExclusive", 1)
@windows("AcquireSRWLockShared", 1)
def _enter(os: Windows, args: list[Value]) -> Value:
    # ponytail: a shared lock is taken as an exclusive one; readers never run side by side.
    if args[0]:
        os.threads.lock(args[0])
    return 0


@windows("TryEnterCriticalSection", 1)
def _try_enter(os: Windows, args: list[Value]) -> Value:
    os.threads.things.setdefault(args[0] or 0, Waitable("lock"))
    return int(os.threads.wait([args[0] or 0], False, 0, TIMED_OUT) == 0)


@windows("LeaveCriticalSection", 1)
@windows("ReleaseSRWLockExclusive", 1)
@windows("ReleaseSRWLockShared", 1)
def _leave(os: Windows, args: list[Value]) -> Value:
    os.threads.unlock(args[0] or 0)
    return 0


# Waiting


def _wait(os: Windows, handles: list[int], every: bool, milliseconds: Value) -> Value:
    if milliseconds is None:
        return None
    if not all(handles):
        return fail(os, INVALID_HANDLE, FAILED)
    return os.threads.wait(handles, every, milliseconds & FOREVER, TIMED_OUT)


@windows("WaitForSingleObject", 2)
@windows("WaitForSingleObjectEx", 3)
def _wait_one(os: Windows, args: list[Value]) -> Value:
    return _wait(os, [args[0] or 0], False, args[1])


@windows("WaitForMultipleObjects", 4)
@windows("WaitForMultipleObjectsEx", 5)
def _wait_many(os: Windows, args: list[Value]) -> Value:
    count, at = args[0], args[1]
    if count is None or not at or args[2] is None or not 0 < count <= 64:
        return None if None in args[:3] else fail(os, 87, FAILED)
    handles = [number(os, at + index * os.word) for index in range(count)]
    return _wait(os, handles, bool(args[2]), args[3])
