"""POSIX threads as a C library offers them, on the scheduler of `os/threads.py`.

Linux and macOS programs that are linked to their system's C library call
these by name, so one set of models answers both. A thread is known by its
number, a mutex, a condition and a semaphore by its address.
"""

from __future__ import annotations

from ouroboros.emulation.os.process import Process, library
from ouroboros.emulation.os.threads import FOREVER, Waitable
from ouroboros.emulation.vm import Value

NO_SUCH_THREAD, BUSY = 3, 16


def _quiet(names: dict[str, int]) -> None:
    for name, count in names.items():
        library(name, count)(lambda _os, _args: 0)


_quiet({
    "pthread_mutex_init": 2, "pthread_mutex_destroy": 1, "pthread_cond_init": 2,
    "pthread_cond_destroy": 1, "pthread_attr_init": 1, "pthread_attr_destroy": 1,
    "pthread_attr_setdetachstate": 2, "pthread_attr_setstacksize": 2, "pthread_detach": 1,
    "sem_destroy": 1, "pthread_mutexattr_init": 1, "pthread_mutexattr_destroy": 1,
    "pthread_mutexattr_settype": 2,
})  # fmt: skip


@library("pthread_create", 4)
def _create(os: Process, args: list[Value]) -> Value:
    if not args[2]:
        return None
    thread = os.threads.spawn(args[2], [args[3]])
    thread.handle = thread.id
    if args[0]:
        os.words(args[0], thread.id)
    detail = f"thread {thread.id} made at {args[2]:#x} with {os.show(args[3])}, to run"
    os.engine.emit("thread", detail, "T1106")
    return 0


@library("pthread_join", 2)
def _join(os: Process, args: list[Value]) -> Value:
    thread = os.threads.by_handle(args[0])
    if thread is None:
        return NO_SUCH_THREAD
    done = thread.done
    os.threads.wait([args[0] or 0], False, FOREVER, 0, gives=0)
    if args[1]:
        # What the thread gave back is left where asked, now or when the wait ends.
        running = os.threads.current
        if done or running is None:
            os.words(args[1], (thread.result or 0) & ((1 << 8 * os.word) - 1))
        else:
            running.joins = (args[1], thread.id)
    return 0


@library("pthread_exit", 1)
def _exit(os: Process, args: list[Value]) -> Value:
    os.goes = os.threads.finish(args[0])
    return 0


@library("pthread_self", 0)
def _self(os: Process, _args: list[Value]) -> Value:
    running = os.threads.current
    return running.id if running else os.main_thread


@library("pthread_mutex_lock", 1)
def _lock(os: Process, args: list[Value]) -> Value:
    if args[0]:
        os.threads.lock(args[0])
    return 0


@library("pthread_mutex_trylock", 1)
def _try_lock(os: Process, args: list[Value]) -> Value:
    os.threads.things.setdefault(args[0] or 0, Waitable("lock"))
    return 0 if os.threads.wait([args[0] or 0], False, 0, BUSY) == 0 else BUSY


@library("pthread_mutex_unlock", 1)
def _unlock(os: Process, args: list[Value]) -> Value:
    os.threads.unlock(args[0] or 0)
    return 0


@library("pthread_cond_wait", 2)
@library("pthread_cond_timedwait", 3)
def _cond_wait(os: Process, args: list[Value]) -> Value:
    # ponytail: a timed wait is given a date, which is not read; it waits until woken.
    if not args[0]:
        return None
    return os.threads.park(args[0], args[1] or 0)


@library("pthread_cond_signal", 1)
@library("pthread_cond_broadcast", 1)
def _cond_wake(os: Process, args: list[Value]) -> Value:
    everyone = os.import_names.get(os.engine.at, "").endswith("broadcast")
    os.threads.wake(args[0] or 0, everyone)
    return 0


@library("sem_init", 3)
def _sem_init(os: Process, args: list[Value]) -> Value:
    os.threads.things[args[0] or 0] = Waitable("count", count=args[2] or 0, most=1 << 30)
    return 0


@library("sem_wait", 1)
def _sem_wait(os: Process, args: list[Value]) -> Value:
    os.threads.things.setdefault(args[0] or 0, Waitable("count", most=1 << 30))
    return os.threads.wait([args[0] or 0], False, FOREVER, 0, gives=0, quiet=True)


@library("sem_post", 1)
def _sem_post(os: Process, args: list[Value]) -> Value:
    os.threads.things.setdefault(args[0] or 0, Waitable("count", most=1 << 30)).count += 1
    return 0


@library("usleep", 1)
@library("sleep", 1)
@library("sched_yield", 0)
def _sleep(os: Process, args: list[Value]) -> Value:
    name = os.import_names.get(os.engine.at, "")
    if args and args[0] is None:
        return None
    time = (args[0] or 0) if args else 0
    os.threads.sleep(time * 1000 if name.endswith("sleep") and name[0] == "s" else time // 1000)
    return 0
