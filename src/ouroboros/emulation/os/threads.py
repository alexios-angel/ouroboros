"""Threads of the emulated process, and the scheduler that runs them in turn.

Each thread has registers and a stack of its own over memory they share. The
scheduler runs them one after another, in the order they were made, each for
the same number of steps, so a run always repeats exactly. A thread of a
higher priority goes first, and one passed over too often has a turn anyway.
A thread that waits (for another to end, for an event, a lock, a count, a
time) is passed over until what it waits for is there, or until the time it
gave has gone by on the machine's clock. The clock is the step count, plus
the time skipped when every thread slept at once.

A fiber is code with registers and a stack of its own that runs only when
the running thread switches to it; it is kept here beside the threads.

Nothing here knows a system: a system makes threads and things to wait for
through this module and says what a wait answers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ouroboros.emulation.vm import Value

if TYPE_CHECKING:
    from ouroboros.emulation.os.process import Process

# How many steps a thread runs before the next has its turn, and a thread's stack.
SLICE, STACK = 20_000, 0x4_0000
# The machine's clock: this many steps are one millisecond (as its tick counters count).
STEPS_PER_MS = 1000
# Where a thread's first function returns to: the thread has ended.
ENDED = 0xFFFF_C000
FOREVER = 0xFFFF_FFFF
# What a sleeping thread waits for: nothing ever sets it, so only its time ends the wait.
NEVER = -1
# A thread that could run and was passed over this many turns has one whatever its priority.
# ponytail: Windows raises a starved thread's priority after about four seconds; this is
# a count of turns, which keeps a run the same on every machine.
STARVED = 10


# What a wait is answered with: a value, or how to work it out when the wait ends (a read
# that waited for bytes does its reading then).
@dataclass(frozen=True, slots=True)
class Again:
    """A call to ask once more when a wait ends: its name and arguments, which is plain
    data, so a machine with a waiting thread can be kept in a file."""

    name: str
    arguments: tuple[Value, ...]


Answer = Value | Again


@dataclass(slots=True)
class Waitable:
    """A thing a thread can wait for: an event, a lock, or a count."""

    kind: str  # "event", "lock" or "count"
    # An event: whether it is set, and whether it stays set when a waiter is let through.
    set: bool = False
    manual: bool = False
    # A lock: the thread that holds it and how many times over.
    owner: int = 0
    depth: int = 0
    # A count: how many more waiters may pass, and the most it may hold.
    count: int = 0
    most: int = 0


@dataclass(slots=True)
class Thread:
    id: int
    pc: int
    # Its registers while another thread runs; the processor holds them while it does.
    cells: dict[tuple[int, int], Value] | None
    calls: list[tuple[int, int, int]]
    after: int
    # What the process model keeps per thread (see `Process.hold`).
    held: tuple[Any, ...]
    handle: int = 0
    suspended: bool = False
    done: bool = False
    result: Value = None
    # What it waits for (handles, or the address of a lock), whether for all of them, the
    # step at which it gives up, and what it is to be answered once it runs again.
    waits: tuple[int, ...] = ()
    every: bool = False
    deadline: int | None = None
    answer: Answer | None = field(default=None)
    answered: bool = False
    # What a wait that was let through answers, when that is not which thing let it through.
    gives: Answer | None = None
    # A wait nobody needs told about in the record (a sleep, a lock).
    quiet: bool = False
    # Where to leave the result of the thread waited for, and that thread's number.
    joins: tuple[int, int] | None = None
    priority: int = 0
    passed: int = 0
    # A word to set to zero, and whose waiters to wake, when the thread ends (Linux).
    cleared: int = 0


def spot(address: int) -> int:
    """What waiters on the memory word at `address` wait for (a futex, `WaitOnAddress`)."""
    return -address - 16


class Threads:
    """The threads of one process and whose turn it is."""

    def __init__(self, os: Process) -> None:
        self.os = os
        self.all: list[Thread] = []
        self.current: Thread | None = None
        # Things to wait for, by handle or, for one the program keeps itself, by address.
        self.things: dict[int, Waitable] = {}
        self.next_id = 1008
        # Steps the clock was moved on by while nothing could run.
        self.skipped = 0
        # Fibers not running now, by the address of each one's block:
        # registers, where it goes on, its calls, and the model's state for it.
        self.fibers: dict[int, tuple[Any, ...]] = {}

    def clock(self) -> int:
        """The machine's time, in steps."""
        return self.os.engine.cpu.steps + self.skipped

    # Making and ending threads

    def _begin(self) -> Thread:
        """The thread the program started as, once there is to be a second one."""
        if self.current is None:
            os, engine = self.os, self.os.engine
            self.current = Thread(os.main_thread, 0, None, engine.calls, engine.after, ())
            self.all.append(self.current)
            engine.gates[ENDED] = lambda engine: self.finish(os.result())
            engine.on_slice, engine.slice_end = self.switch, engine.cpu.steps + SLICE
        return self.current

    def fresh(
        self, start: int, arguments: list[Value], identity: int | None
    ) -> tuple[dict[tuple[int, int], Value], tuple[Any, ...]]:
        """Registers and model state for code about to run `start(arguments)` on a new stack.

        With an `identity` it is a thread and gets a thread block; without, a fiber.
        """
        os, engine = self.os, self.os.engine
        cpu = engine.cpu
        # They are set up in the processor, which is then given back as it was.
        live, held = cpu._cells, os.hold()
        cpu._cells = dict(live)
        stack = os.allocate(STACK)
        top = stack + STACK - 0x100
        # The slot the return address goes in: on x86-64 a function is entered 8 off 16.
        slot = top - (0 if not os.x86 else 0x28 if os.word == 8 else 0x10)
        engine.reg_write(os.analysis.conventions.stack_pointer, slot)
        os.take(os.fresh())
        if identity is not None:
            os.thread_block(identity, stack, stack + STACK)
        os.enter(start, arguments, ENDED)
        os.goes = None
        made = (cpu._cells, os.hold())
        cpu._cells = live
        os.take(held)
        return made

    def spawn(
        self,
        start: int,
        arguments: list[Value],
        suspended: bool = False,
        waits: tuple[int, ...] = (),
        milliseconds: Value = None,
    ) -> Thread:
        """A new thread that will run `start(arguments)`; it has its turn after the others.

        With `waits` or `milliseconds` it first waits for those, or sleeps that long.
        """
        self._begin()
        identity, self.next_id = self.next_id, self.next_id + 4
        cells, held = self.fresh(start, arguments, identity)
        made = Thread(identity, start, cells, [], 0, held, suspended=suspended, quiet=True)
        if waits or milliseconds is not None:
            made.waits = waits or (NEVER,)
            if milliseconds not in (None, FOREVER):
                made.deadline = self.clock() + (milliseconds or 0) * STEPS_PER_MS
        self.all.append(made)
        return made

    def clone(self, pc: int, stack: Value, pointer: Value = 0) -> Thread:
        """A new thread that goes on at `pc` with the running one's registers, on `stack`."""
        now = self._begin()
        os, engine = self.os, self.os.engine
        cpu = engine.cpu
        identity, self.next_id = self.next_id, self.next_id + 4
        live = cpu._cells
        cpu._cells = dict(live)
        if stack:
            engine.reg_write(os.analysis.conventions.stack_pointer, stack)
        if pointer:
            os.thread_pointer(pointer)
        os.answer_with(0)  # the new thread is told it is the new one
        made = Thread(identity, pc, cpu._cells, list(engine.calls), engine.after, os.hold())
        made.handle, made.quiet = identity, True
        cpu._cells = live
        self.all.insert(self.all.index(now) + 1, made)
        return made

    def _ended(self, thread: Thread, result: Value) -> None:
        thread.done, thread.result = True, result
        if thread.cleared:
            self.os.engine.write(thread.cleared, bytes(4))
            self.wake(spot(thread.cleared), True)
        self.os.engine.emit("thread", f"thread {thread.id} ended with {self.os.show(result)}")
        if all(other.done for other in self.all):
            self.os.engine.stop("every thread has ended")

    def finish(self, result: Value, thread: Thread | None = None) -> int | None:
        """End `thread` (the running one unless given) from a gate; say where to go on."""
        thread = thread or self._begin()
        self._ended(thread, result)
        if thread is not self.current:
            return None
        return thread.pc if all(other.done for other in self.all) else self.switch(thread.pc)

    def end(self, result: Value) -> None:
        """End the running thread from inside an instruction (a system call)."""
        self._ended(self._begin(), result)
        self.os.engine.give_way()

    def by_handle(self, handle: Value) -> Thread | None:
        if handle is not None and handle & 0xFFFFFFFF == 0xFFFFFFFE:
            return self.current  # the handle that means "this thread"
        return next((t for t in self.all if handle and t.handle == handle), None)

    # Waiting

    def _ready(self, handle: int, thread: Thread) -> bool:
        if handle == NEVER:
            return False
        other = self.by_handle(handle)
        if other is not None:
            return other.done
        thing = self.things.get(handle)
        if thing is None:
            return True  # a file, a process, anything not modelled: always ready
        if thing.kind == "event":
            return thing.set
        if thing.kind == "lock":
            return thing.depth == 0 or thing.owner == thread.id
        return thing.count > 0

    def _take(self, handle: int, thread: Thread) -> None:
        """Pass `thread` through what it waited for, as the wait's ending does."""
        thing = self.things.get(handle)
        if thing is None:
            return
        if thing.kind == "event":
            thing.set = thing.manual
        elif thing.kind == "lock":
            thing.owner, thing.depth = thread.id, thing.depth + 1
        else:
            thing.count -= 1

    def _through(self, thread: Thread) -> list[bool] | None:
        """Which of the things `thread` waits for are there, if that ends its wait."""
        ready = [self._ready(handle, thread) for handle in thread.waits]
        return ready if (all(ready) if thread.every else any(ready)) else None

    def _passes(self, thread: Thread) -> Answer | None:
        """The answer of `thread`'s wait if it can end now: which thing let it through."""
        ready = self._through(thread)
        if ready is None:
            return None
        taken = thread.waits if thread.every else (thread.waits[ready.index(True)],)
        for handle in taken:
            self._take(handle, thread)
        answer = 0 if thread.every else ready.index(True)
        return answer if thread.gives is None else thread.gives

    def wait(
        self,
        handles: list[int],
        every: bool,
        milliseconds: Value,
        timed_out: Answer,
        gives: Answer | None = None,
        quiet: bool = False,
    ) -> Value:
        """Wait for `handles`: the answer now, or the running thread is set aside for it.

        `timed_out` is what the system answers when the time given runs out, and `gives`
        what it answers when the wait is let through, if not which thing it was.
        """
        thread = self.current
        if thread is None:
            thread = Thread(self.os.main_thread, 0, None, [], 0, ())
        thread.waits, thread.every, thread.gives = tuple(handles), every, gives
        answer = self._passes(thread)
        if answer is not None or not milliseconds or self.current is None:
            thread.waits, thread.gives = (), None
            if answer is not None:
                return self.os.now(answer)
            if milliseconds == FOREVER:
                # With one thread nothing can ever change what it waits for; a wait with
                # no end is let through, as `switch` does when every thread waits.
                return 0 if gives is None else self.os.now(gives)
            # Nothing else can run, so the time asked for is taken as gone by.
            self.skipped += (milliseconds or 0) * STEPS_PER_MS
            return self.os.now(timed_out)
        thread.deadline = (
            None if milliseconds == FOREVER else self.clock() + milliseconds * STEPS_PER_MS
        )
        thread.answer, thread.answered, thread.quiet = timed_out, False, quiet
        self.os.waits = not quiet
        self.os.engine.give_way()
        return None if isinstance(timed_out, Again) else timed_out

    def sleep(self, milliseconds: Value) -> None:
        """The running thread does nothing for so long; with no time, it only gives way."""
        if milliseconds:
            self.wait([NEVER], False, milliseconds, 0, quiet=True)
        else:
            self.os.engine.give_way()

    def lock(self, address: int) -> None:
        """Take the lock the program keeps at `address`, waiting while another thread has it."""
        self.things.setdefault(address, Waitable("lock"))
        self.wait([address], False, FOREVER, 0, quiet=True)

    def unlock(self, key: int) -> bool:
        """Give back one taking of a lock; whether the running thread held it."""
        thing, thread = self.things.get(key), self.current
        mine = thread.id if thread else self.os.main_thread
        if thing is None or thing.kind != "lock" or not thing.depth or thing.owner != mine:
            return False
        thing.depth -= 1
        return True

    def park(
        self,
        key: int,
        lock: int = 0,
        milliseconds: Value = FOREVER,
        timed_out: Answer = 0,
        gives: Answer = 0,
    ) -> Value:
        """Wait until another thread wakes those waiting at `key`.

        `lock` is given up for the wait and taken again, together with the waking, before
        the thread goes on.
        ponytail: when the time runs out the lock is not taken again; a thread that then
        gives it back is refused. Take it in `switch` when a timed-out waiter matters.
        """
        self.things.setdefault(key, Waitable("count", most=1 << 30))
        if lock:
            thing = self.things.setdefault(lock, Waitable("lock"))
            thing.depth = 0
        answer = self.wait([key, *([lock] if lock else [])], True, milliseconds, timed_out, gives)
        if lock and self.current is None:
            self.lock(lock)
        return answer

    def wake(self, key: int, everyone: bool) -> int:
        """Let one waiter at `key` through, or all of them; how many wait there."""
        thing = self.things.get(key)
        waiting = sum(key in thread.waits for thread in self.all if not thread.done)
        if thing is not None:
            thing.count = waiting if everyone else min(thing.count + 1, waiting)
        return waiting

    # Fibers

    def fiber(self, start: int, argument: Value) -> tuple[Any, ...]:
        """A fiber that will run `start(argument)` when first switched to."""
        self._begin()
        cells, held = self.fresh(start, [argument], None)
        return (cells, start, [], 0, held)

    def to_fiber(self, leaving: int, entering: int, back: int) -> int | None:
        """Put the running code aside as fiber `leaving`, to go on at `back`; run `entering`."""
        os, engine = self.os, self.os.engine
        cpu = engine.cpu
        kept = self.fibers.pop(entering, None)
        if kept is None:
            return None
        self.fibers[leaving] = (cpu._cells, back, engine.calls, engine.after, os.hold())
        cpu._cells, pc, engine.calls, engine.after, held = kept
        os.take(held)
        return pc

    # Whose turn

    def _able(self, thread: Thread) -> bool:
        if thread.done or thread.suspended:
            return False
        if not thread.waits or self._through(thread) is not None:
            return True
        return thread.deadline is not None and self.clock() >= thread.deadline

    def _wake(self, thread: Thread, forced: bool = False) -> None:
        """End `thread`'s wait: by what let it through, by its time, or because nothing else can."""
        if not thread.waits:
            return
        answer = self._passes(thread)
        if answer is None and forced:
            answer = 0 if thread.gives is None else thread.gives
        if answer is not None:
            thread.answer = answer
            if thread.joins is not None:
                at, target = thread.joins
                ended = next(t for t in self.all if t.id == target)
                self.os.words(at, (ended.result or 0) & ((1 << 8 * self.os.word) - 1))
        thread.waits, thread.deadline, thread.gives, thread.joins = (), None, None, None
        thread.answered = True

    def switch(self, pc: int) -> int:
        """The running thread stops before `pc`; give the next one its turn and say where."""
        os, engine = self.os, self.os.engine
        cpu = engine.cpu
        now = self._begin()
        now.pc, now.cells, now.calls, now.after = pc, cpu._cells, engine.calls, engine.after
        now.held = os.hold()
        at = self.all.index(now)
        order = self.all[at + 1 :] + self.all[: at + 1]
        able = [thread for thread in order if self._able(thread)]
        if able:
            starved = [thread for thread in able if thread.passed >= STARVED]
            top = max(thread.priority for thread in able)
            chosen = starved[0] if starved else next(t for t in able if t.priority == top)
            for thread in able:
                thread.passed = 0 if thread is chosen else thread.passed + 1
            self._wake(chosen)
        else:
            alive = [thread for thread in order if not thread.done and not thread.suspended]
            timed = [thread for thread in alive if thread.deadline is not None]
            if not alive:
                engine.stop("no thread is left that can run")
                chosen = now
            elif timed:
                # Nothing can run until a wait's time is up, so the clock is moved on to it.
                chosen = min(timed, key=lambda thread: thread.deadline or 0)
                self.skipped += max(0, (chosen.deadline or 0) - self.clock())
                self._wake(chosen)
            else:
                # A real machine would hang here. A reader wants to see what the program
                # does next, so the wait made first is let through, and it is said.
                chosen = min(alive, key=self.all.index)
                engine.emit("threads", f"every thread waits; thread {chosen.id} is let through")
                self._wake(chosen, forced=True)
        self.current = chosen
        assert chosen.cells is not None
        cpu._cells, engine.calls, engine.after = chosen.cells, chosen.calls, chosen.after
        chosen.cells = None
        os.take(chosen.held)
        if chosen.answered:
            chosen.answered = False
            chosen.answer = os.now(chosen.answer)
            os.answer_with(chosen.answer)
            if not chosen.quiet:
                gave = os.show(chosen.answer)
                engine.emit("thread", f"thread {chosen.id} goes on: its wait gave {gave}")
        engine.slice_end = cpu.steps + SLICE
        return chosen.pc

    # Keeping and putting back, for a snapshot

    @staticmethod
    def _copied(kept: tuple[Any, ...]) -> tuple[Any, ...]:
        """A fiber's record with the parts that change copied."""
        cells, pc, calls, after, held = kept
        return (dict(cells), pc, list(calls), after, held)

    def save(self) -> tuple[Any, ...]:
        threads = [[getattr(thread, name) for name in Thread.__slots__] for thread in self.all]
        for one in threads:
            one[2], one[3] = None if one[2] is None else dict(one[2]), list(one[3])
        things = {key: Waitable(*(getattr(w, n) for n in Waitable.__slots__))
                  for key, w in self.things.items()}  # fmt: skip
        running = None if self.current is None else self.all.index(self.current)
        fibers = {key: self._copied(kept) for key, kept in self.fibers.items()}
        clock = (self.next_id, self.os.engine.slice_end, self.skipped)
        return threads, things, running, fibers, clock

    def reload(self, held: tuple[Any, ...]) -> None:
        threads, things, running, fibers, clock = held
        self.next_id, slice_end, self.skipped = clock
        engine = self.os.engine
        self.all = [Thread(*one) for one in threads]
        for thread in self.all:
            thread.calls = list(thread.calls)
            thread.cells = None if thread.cells is None else dict(thread.cells)
        self.things = {key: Waitable(*(getattr(w, n) for n in Waitable.__slots__))
                       for key, w in things.items()}  # fmt: skip
        self.fibers = {key: self._copied(kept) for key, kept in fibers.items()}
        self.current = None if running is None else self.all[running]
        if self.current is not None:
            # The running thread's calls are the engine's own list, put back before this.
            self.current.calls = engine.calls
        engine.on_slice = self.switch if self.all else None
        if self.all:
            # A process loaded afresh, going on from a kept machine, has no such gate yet.
            engine.gates[ENDED] = lambda engine: self.finish(self.os.result())
        engine.slice_end = slice_end
