"""Windows threads and the things they wait for, on the scheduler of `os/threads.py`.

Return values and error codes follow Wine's dlls/kernelbase/sync.c and
thread.c: a wait answers the index of what let it through, 258 when its time
ran out and 0xFFFFFFFF with error 6 for a handle that is none; a second
`CreateMutex` or `CreateEvent` of one name gives the first one back with
error 183. Condition variables and waits on an address follow
dlls/ntdll/sync.c, the pool and timer callbacks dlls/ntdll/threadpool.c
(what each callback is passed), and fibers dlls/kernelbase/thread.c.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ouroboros.emulation.os.threads import FOREVER, Again, Waitable, spot
from ouroboros.emulation.os.windows.declare import (
    INVALID_HANDLE,
    Model,
    both,
    fail,
    number,
    quiet,
    windows,
)
from ouroboros.emulation.os.windows.hide import PID
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value

SUSPENDED, STILL_ACTIVE, TIMED_OUT, FAILED, ALREADY_EXISTS = 4, 259, 258, 0xFFFFFFFF, 183
ACCESS_DENIED = 0xC0000022


# Threads


def _starts(os: Windows, start: Value, parameter: Value, flags: Value, tid: Value) -> Value:
    if start is None or flags is None:
        return None
    thread = os.threads.spawn(start, [parameter], bool(flags & SUSPENDED))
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


@windows("RtlCreateUserThread", 10)
def _user_thread(os: Windows, args: list[Value]) -> Value:
    """The native way to start a thread, as Wine's dlls/ntdll/thread.c has it: a status
    for an answer, the handle and the two ids written where asked. A thread asked for
    in another process is recorded and refused: there is no other process to put it in."""
    process, suspended, start = args[0], args[2], args[6]
    if process is None or suspended is None or start is None:
        return None
    if process != (1 << (8 * os.word)) - 1:
        os.engine.emit(
            "thread", f"a thread at {start:#x} asked for in process {process:#x}", "T1055"
        )
        return ACCESS_DENIED
    handle = _starts(os, start, args[7], SUSPENDED if suspended & 0xFF else 0, 0)
    thread = os.threads.by_handle(handle)
    if args[8] and handle is not None:
        os.put(args[8], handle, os.word)
    if args[9] and thread is not None:
        os.put(args[9], PID, os.word)
        os.put(args[9] + os.word, thread.id, os.word)
    return 0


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
def _sleep(os: Windows, args: list[Value]) -> Value:
    """The thread sleeps so long on the machine's clock; with no time it only gives way."""
    if args and args[0] is None:
        return None
    os.threads.sleep(args[0] if args else 0)
    return 0


@windows("SetThreadPriority", 2)
@windows("GetThreadPriority", 1)
def _priority(os: Windows, args: list[Value]) -> Value:
    thread = os.threads.by_handle(args[0])
    if len(args) == 1:
        return (thread.priority if thread else 0) & 0xFFFFFFFF
    if thread is not None and args[1] is not None:
        # The priority is a small signed number, from idle (-15) to time critical (15).
        thread.priority = (args[1] & 0xFFFFFFFF ^ 0x80000000) - 0x80000000
    return 1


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


def _opens(kind: str) -> None:
    """`OpenMutex` and its like: the handle of a named thing made earlier, of that kind."""

    def model(os: Windows, args: list[Value], wide: bool) -> Value:
        if args[2] is None:
            return None
        name = os.text(args[2], wide) if args[2] else None
        if name is None:
            return fail(os, 87)  # no name: an invalid parameter
        handle = os.store.named.get(name)
        if handle is None:
            return fail(os, 2)  # nothing of that name
        return handle if os.threads.things[handle].kind == kind else fail(os, INVALID_HANDLE)

    both({"lock": "OpenMutex", "event": "OpenEvent", "count": "OpenSemaphore"}[kind], 3)(model)


for _kind in ("lock", "event", "count"):
    _opens(_kind)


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


# Lists a program links through its own memory (SLIST). Entries are taken newest first.
# ponytail: only the head's first word is kept (the newest entry); its depth and sequence
# fields stay zero, so a program reading the header itself sees an empty one.


@windows("InitializeSListHead", 1)
def _slist(os: Windows, args: list[Value]) -> Value:
    if args[0]:
        os.engine.write(args[0], bytes(2 * os.word))
    return 0


def _interlocked(name: str, count: int, change: Callable[[int, list[int]], int], new: bool) -> None:
    """A 32-bit number changed in one step (Wine: kernel32/sync.c). Threads here take
    turns between instructions, so the change is whole without more being done."""

    @windows(name, count)
    def _changed(os: Windows, args: list[Value]) -> Value:
        if not args[0] or None in args:
            return None
        old = int.from_bytes(os.engine.read(args[0], 4), "little")
        result = change(old, [arg or 0 for arg in args[1:]]) & 0xFFFFFFFF
        os.put(args[0], result)
        return result if new else old


_interlocked("InterlockedIncrement", 1, lambda old, _: old + 1, True)
_interlocked("InterlockedDecrement", 1, lambda old, _: old - 1, True)
_interlocked("InterlockedExchange", 2, lambda _, given: given[0], False)
_interlocked("InterlockedExchangeAdd", 2, lambda old, given: old + given[0], False)
_interlocked(
    "InterlockedCompareExchange",
    3,
    lambda old, given: given[0] if old == given[1] & 0xFFFFFFFF else old,
    False,
)


@windows("InterlockedPushEntrySList", 2)
def _slist_push(os: Windows, args: list[Value]) -> Value:
    head, entry = args
    if not head or not entry:
        return None
    first = number(os, head)
    os.words(entry, first)
    os.words(head, entry)
    return first


@windows("InterlockedPopEntrySList", 1)
@windows("InterlockedFlushSList", 1)
def _slist_take(os: Windows, args: list[Value]) -> Value:
    """The newest entry, or with a flush the whole chain; the head is left without it."""
    if not args[0]:
        return None
    first = number(os, args[0])
    flush = os.import_names.get(os.engine.at) == "InterlockedFlushSList"
    os.words(args[0], 0 if flush or not first else number(os, first))
    return first


@windows("QueryDepthSList", 1)
def _slist_depth(os: Windows, args: list[Value]) -> Value:
    if not args[0]:
        return None
    depth, at = 0, number(os, args[0])
    while at and depth < 0xFFFF:
        depth, at = depth + 1, number(os, at)
    return depth


# Completion ports: a queue of finished work that threads wait on. After Wine's
# dlls/kernelbase/sync.c (CreateIoCompletionPort, GetQueuedCompletionStatus).


def post(os: Windows, port: int, packet: tuple[int, int, int, int]) -> None:
    """Queue (bytes, key, overlapped, error) on `port` and let one waiter through."""
    os.store.ports[port].append(packet)
    os.threads.things[port].count += 1


def complete(os: Windows, handle: Value, overlapped: Value, error: int, taken: int = 0) -> Value:
    """Finish an overlapped call: queued on the port its handle is tied to, else answered now.

    ponytail: with no port the call is answered at once and no event in the OVERLAPPED is
    set; set it when a program is seen to wait on one.
    """
    tied = os.store.bound.get(handle or 0)
    if overlapped and tied:
        post(os, tied[0], (taken, tied[1], overlapped, error))
        return fail(os, 997)
    return fail(os, error) if error else 1


@windows("CreateIoCompletionPort", 4)
def _port(os: Windows, args: list[Value]) -> Value:
    file, port, key, _ = args
    if port is None or file is None:
        return None
    if not port:
        port = os.handle()
        os.store.ports[port] = []
        os.threads.things[port] = Waitable("count", most=1 << 30)
    elif port not in os.store.ports:
        return fail(os, INVALID_HANDLE)
    if file != (1 << 8 * os.word) - 1:
        os.store.bound[file] = (port, key or 0)
    return port


@windows("PostQueuedCompletionStatus", 4)
def _post(os: Windows, args: list[Value]) -> Value:
    port, count, key, overlapped = args
    if port not in os.store.ports:
        return fail(os, INVALID_HANDLE)
    post(os, port or 0, (count or 0, key or 0, overlapped or 0, 0))
    return 1


@windows("GetQueuedCompletionStatus", 5)
def _dequeue(os: Windows, args: list[Value]) -> Value:
    """The oldest packet of a port; with none, the thread waits its turn or its time.

    ponytail: one thread waiting with no end on an empty port is told the time ran out
    (258), as nothing could ever arrive; `--both` on the calls that queue shows the rest.
    """
    port, count, key, overlapped, milliseconds = args
    queue = os.store.ports.get(port or 0)
    if queue is None:
        return fail(os, INVALID_HANDLE)
    if not os.retrying:
        again = Again("GetQueuedCompletionStatus", tuple(args))
        return os.threads.wait([port or 0], True, milliseconds, again, again)
    if not queue:
        os.put(overlapped, 0, os.word)
        return fail(os, TIMED_OUT)
    taken, tag, done, error = queue.pop(0)
    os.put(count, taken)
    os.put(key, tag, os.word)
    os.put(overlapped, done, os.word)
    return fail(os, error) if error else 1


@windows("GetQueuedCompletionStatusEx", 6)
def _dequeue_many(os: Windows, args: list[Value]) -> Value:
    port, entries, most, removed, milliseconds, _ = args
    queue = os.store.ports.get(port or 0)
    if queue is None:
        return fail(os, INVALID_HANDLE)
    if not os.retrying:
        again = Again("GetQueuedCompletionStatusEx", tuple(args))
        return os.threads.wait([port or 0], True, milliseconds, again, again)
    if not queue or not entries:
        return fail(os, TIMED_OUT)
    taken = [queue.pop(0) for _ in range(min(most or 1, len(queue)))]
    # The wait let one packet through; the rest taken here are no longer waited for.
    os.threads.things[port or 0].count -= len(taken) - 1
    word = os.word
    for index, (count, tag, done, error) in enumerate(taken):
        # An entry is the key, the OVERLAPPED, its status and the bytes moved.
        os.words(entries + index * 4 * word, tag, done, error)
        os.put(entries + index * 4 * word + 3 * word, count)
    os.put(removed, len(taken))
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


# The native forms answer a status: 0, 0x102 when the time ran out, 0xC0000008 for a
# handle that is none (Wine's dlls/ntdll/sync.c and unix/sync.c).

BAD_HANDLE, STATUS_TIMEOUT = 0xC0000008, 0x102


def _native(name: str, count: int) -> Callable[[Model], Model]:
    return lambda model: windows(name, count)(windows("Zw" + name[2:], count)(model))


@_native("NtCreateEvent", 5)
def _native_event(os: Windows, args: list[Value]) -> Value:
    """An event by type (0 stays set until reset, 1 lets one waiter through) and first state."""
    # ponytail: a name in the object attributes is not read, so two such events never
    # meet; read it through `_named` when a program shares one by name this way.
    if not args[0] or args[3] is None or args[4] is None:
        return None
    handle = os.handle()
    os.threads.things[handle] = Waitable("event", set=bool(args[4] & 0xFF), manual=args[3] == 0)
    os.put(args[0], handle, os.word)
    return 0


@_native("NtSetEvent", 2)
@_native("NtResetEvent", 2)
@_native("NtClearEvent", 1)
def _native_set(os: Windows, args: list[Value]) -> Value:
    thing = _signal(os, args[0], "event")
    if thing is None:
        return BAD_HANDLE
    if len(args) > 1 and args[1]:
        os.put(args[1], int(thing.set))
    thing.set = os.import_names.get(os.engine.at, "")[2:] not in ("ResetEvent", "ClearEvent")
    return 0


@_native("NtResumeThread", 2)
def _native_resume(os: Windows, args: list[Value]) -> Value:
    thread = os.threads.by_handle(args[0])
    if thread is None:
        return BAD_HANDLE
    if args[1]:
        os.put(args[1], int(thread.suspended))
    thread.suspended = False
    return 0


@_native("NtWaitForSingleObject", 3)
def _native_wait(os: Windows, args: list[Value]) -> Value:
    """The time is a pointer: none is for ever, a negative count of 100 ns is from now."""
    if not args[0]:
        return BAD_HANDLE
    time = FOREVER
    if args[2]:
        # ponytail: a positive time is a date; it is taken as "do not wait".
        ticks = int.from_bytes(os.engine.read(args[2], 8), "little", signed=True)
        time = min(max(-ticks, 0) // 10_000, FOREVER - 1)
    return os.threads.wait([args[0]], False, time, STATUS_TIMEOUT)


# Condition variables and waits on a word of memory: each is known by its address.

quiet({"InitializeConditionVariable": 1, "InitializeSRWLock": 1})


@windows("SleepConditionVariableCS", 3)
@windows("SleepConditionVariableSRW", 4)
def _sleep_condition(os: Windows, args: list[Value]) -> Value:
    """Give the lock up, wait to be woken, and have the lock again; 0 when the time ran out."""
    if None in args[:3] or not args[0]:
        return None
    return os.threads.park(args[0], args[1] or 0, (args[2] or 0) & FOREVER, 0, gives=1)


@windows("WakeConditionVariable", 1)
@windows("WakeAllConditionVariable", 1)
def _wake_condition(os: Windows, args: list[Value]) -> Value:
    os.threads.wake(args[0] or 0, os.import_names.get(os.engine.at) == "WakeAllConditionVariable")
    return 0


@windows("WaitOnAddress", 4)
def _wait_on_address(os: Windows, args: list[Value]) -> Value:
    """Wait while the memory at an address still holds the value given."""
    at, compare, size, milliseconds = args
    if not at or not compare or not size or milliseconds is None:
        return None
    if os.engine.read(at, size) != os.engine.read(compare, size):
        return 1
    return os.threads.park(spot(at), 0, milliseconds & FOREVER, 0, gives=1)


@windows("WakeByAddressSingle", 1)
@windows("WakeByAddressAll", 1)
def _wake_address(os: Windows, args: list[Value]) -> Value:
    everyone = os.import_names.get(os.engine.at) == "WakeByAddressAll"
    os.threads.wake(spot(args[0] or 0), everyone)
    return 0


# Work handed to the system's pool of threads. Each piece of work is a thread of its own
# here, made when the work is handed over.
# ponytail: a pool has no limit on its threads, and a timer with a period fires once.

quiet({"CloseThreadpoolWork": 1, "CloseThreadpoolTimer": 1, "DeleteTimerQueueTimer": 3}, 1)
quiet({"UnregisterWait": 1, "UnregisterWaitEx": 2, "DeleteTimerQueueEx": 2}, 1)
quiet({"CreateTimerQueue": 0}, 0x7100)


def _work(os: Windows, callback: Value, arguments: list[Value], **when: Any) -> Value:
    if not callback:
        return None
    thread = os.threads.spawn(callback, arguments, **when)
    thread.handle = os.handle()
    os.engine.emit("thread", f"thread {thread.id} made for pool work at {callback:#x}", "T1106")
    return thread.handle


@windows("QueueUserWorkItem", 3)
def _queue_work(os: Windows, args: list[Value]) -> Value:
    return _work(os, args[0], [args[1]]) and 1


@windows("TrySubmitThreadpoolCallback", 3)
def _submit_callback(os: Windows, args: list[Value]) -> Value:
    return _work(os, args[0], [0, args[1]]) and 1


@windows("CreateThreadpoolWork", 3)
@windows("CreateThreadpoolTimer", 3)
def _pool_work(os: Windows, args: list[Value]) -> Value:
    if not args[0]:
        return None if args[0] is None else fail(os, 87)
    handle = os.handle()
    os.store.pool[handle] = [args[0], args[1], []]
    return handle


@windows("SubmitThreadpoolWork", 1)
def _submit_work(os: Windows, args: list[Value]) -> Value:
    work = os.store.pool.get(args[0] or 0)
    if work is not None:
        work[2].append(_work(os, work[0], [0, work[1], args[0]]))
    return 0


@windows("SetThreadpoolTimer", 4)
def _set_pool_timer(os: Windows, args: list[Value]) -> Value:
    """The time is 100-nanosecond units, counted from now when it is negative."""
    work = os.store.pool.get(args[0] or 0)
    if work is None or not args[1]:
        return 0
    due = number(os, args[1], 8)
    # ponytail: a time given as a date fires at once.
    after = (1 << 64) - due if due >> 63 else 0
    work[2].append(_work(os, work[0], [0, work[1], args[0]], milliseconds=after // 10_000))
    return 0


@windows("WaitForThreadpoolWorkCallbacks", 2)
@windows("WaitForThreadpoolTimerCallbacks", 2)
def _wait_work(os: Windows, args: list[Value]) -> Value:
    work = os.store.pool.get(args[0] or 0)
    if work is not None and work[2]:
        os.threads.wait(work[2], True, FOREVER, 0, quiet=True)
    return 0


@windows("CreateTimerQueueTimer", 7)
def _queue_timer(os: Windows, args: list[Value]) -> Value:
    """The callback is passed its parameter and that a timer fired."""
    if args[4] is None:
        return None
    handle = _work(os, args[2], [args[3], 1], milliseconds=args[4] & FOREVER)
    os.put(args[0], handle or 0, os.word)
    return int(bool(handle))


@windows("RegisterWaitForSingleObject", 6)
def _register_wait(os: Windows, args: list[Value]) -> Value:
    """The callback is passed its context and whether the time ran out.

    ponytail: it is always told the thing it waited for came; pass 1 when the time ran out.
    """
    if not args[1] or args[4] is None:
        return None
    handle = _work(os, args[2], [args[3], 0], waits=(args[1],), milliseconds=args[4] & FOREVER)
    os.put(args[0], handle or 0, os.word)
    return int(bool(handle))


# Fibers. A fiber is known by the address of its block, whose first word is the value it
# was made with; the thread block says which fiber is running.

FIBER = {8: 0x20, 4: 0x10}
quiet({"ConvertFiberToThread": 0}, 1)


def _fiber_block(os: Windows, parameter: Value) -> int:
    block = os.allocate(0x100)
    os.words(block, parameter or 0)
    return block


@windows("ConvertThreadToFiber", 1)
@windows("ConvertThreadToFiberEx", 2)
def _to_fiber(os: Windows, args: list[Value]) -> Value:
    block = _fiber_block(os, args[0])
    os.words(os.teb + FIBER[os.word], block)
    return block


@windows("CreateFiber", 3)
@windows("CreateFiberEx", 5)
def _create_fiber(os: Windows, args: list[Value]) -> Value:
    start, parameter = args[-2:]
    if not start:
        return None
    block = _fiber_block(os, parameter)
    os.threads.fibers[block] = os.threads.fiber(start, parameter)
    os.engine.emit("thread", f"fiber {block:#x} made at {start:#x} with {os.show(parameter)}")
    return block


@windows("IsThreadAFiber", 0)
def _is_fiber(os: Windows, _args: list[Value]) -> Value:
    return int(number(os, os.teb + FIBER[os.word]) != 0)


@windows("DeleteFiber", 1)
def _delete_fiber(os: Windows, args: list[Value]) -> Value:
    os.threads.fibers.pop(args[0] or 0, None)
    return 0


@windows("SwitchToFiber", 1)
def _switch_fiber(os: Windows, args: list[Value]) -> Value:
    """The running code is put aside, to go on after this call when it is switched back to."""
    engine, teb = os.engine, os.teb
    leaving = number(os, teb + FIBER[os.word])
    if not leaving or args[0] not in os.threads.fibers:
        return fail(os, INVALID_HANDLE)
    # The call is finished for the fiber being left, as it will find it when it goes on.
    back = os.leave()
    if back is None:
        return None
    if os.word == 4:
        sp = os.analysis.conventions.stack_pointer
        engine.reg_write(sp, (engine.reg_read(sp) or 0) + 4)
    os.goes = os.threads.to_fiber(leaving, args[0] or 0, back)
    # A fiber runs on whichever thread switches to it: the thread block stays this one's.
    os.teb = teb
    engine.reg_write("GS_OFFSET" if os.word == 8 else "FS_OFFSET", teb)
    os.words(teb + FIBER[os.word], args[0] or 0)
    return 0


@both("FindFirstChangeNotification", 3)
def _watch_folder(os: Windows, args: list[Value], wide: bool) -> Value:
    """A handle to wait on for a change in a folder; nothing changes on the made-up machine,
    so it is never set. The folder asked about is in the event."""
    return _named(os, 0, wide, Waitable("event", set=False, manual=True))


quiet({"FindNextChangeNotification": 1, "FindCloseChangeNotification": 1}, 1)
