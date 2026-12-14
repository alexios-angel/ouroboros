"""Threads of the emulated process, and the scheduler that runs them in turn.

Each thread has registers and a stack of its own over memory they share. The
scheduler runs them one after another, in the order they were made, each for
the same number of steps, so a run always repeats exactly. A thread that
waits (for another to end, for an event, a lock, a count) is passed over
until what it waits for is there, or until the time it gave has gone by on
the machine's clock, which is the step count.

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
    answer: Value | None = field(default=None)
    answered: bool = False


class Threads:
    """The threads of one process and whose turn it is."""

    def __init__(self, os: Process) -> None:
        self.os = os
        self.all: list[Thread] = []
        self.current: Thread | None = None
        # Things to wait for, by handle or, for a lock the program keeps itself, by address.
        self.things: dict[int, Waitable] = {}
        self.next_id = 1008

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

    def spawn(self, start: int, argument: Value, suspended: bool = False) -> Thread:
        """A new thread that will run `start(argument)`; it has its turn after the others."""
        self._begin()
        os, engine = self.os, self.os.engine
        cpu = engine.cpu
        # The new thread's registers are set up in the processor, which is then given back.
        live, held = cpu._cells, os.hold()
        cpu._cells = dict(live)
        identity, self.next_id = self.next_id, self.next_id + 4
        stack = os.allocate(STACK)
        top = stack + STACK - 0x100
        # The slot the return address goes in: on x86-64 a function is entered 8 off 16.
        slot = top - (0 if not os.x86 else 0x28 if os.word == 8 else 0x10)
        engine.reg_write(os.analysis.conventions.stack_pointer, slot)
        os.take(os.fresh())
        os.thread_block(identity, stack, stack + STACK)
        os.enter(start, [argument], ENDED)
        os.goes = None
        made = Thread(identity, start, cpu._cells, [], 0, os.hold(), suspended=suspended)
        cpu._cells = live
        os.take(held)
        self.all.append(made)
        return made

    def finish(self, result: Value, thread: Thread | None = None) -> int | None:
        """End `thread` (the running one unless given) with `result`; say where to go on."""
        thread = thread or self._begin()
        thread.done, thread.result = True, result
        self.os.engine.emit("thread", f"thread {thread.id} ended with {self.os.show(result)}")
        if thread is not self.current:
            return None
        if all(other.done for other in self.all):
            self.os.engine.stop("every thread has ended")
            return thread.pc
        return self.switch(thread.pc)

    def by_handle(self, handle: Value) -> Thread | None:
        return next((t for t in self.all if handle and t.handle == handle), None)

    # Waiting

    def _ready(self, handle: int, thread: Thread) -> bool:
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

    def _passes(self, thread: Thread) -> Value | None:
        """The answer of `thread`'s wait if it can end now: which thing let it through."""
        ready = [self._ready(handle, thread) for handle in thread.waits]
        if thread.every and all(ready):
            for handle in thread.waits:
                self._take(handle, thread)
            return 0
        if not thread.every and any(ready):
            self._take(thread.waits[ready.index(True)], thread)
            return ready.index(True)
        return None

    def wait(self, handles: list[int], every: bool, milliseconds: Value, timed_out: int) -> Value:
        """Wait for `handles`: the answer now, or the running thread is set aside for it.

        `timed_out` is what the system answers when the time given runs out.
        """
        thread = self.current
        if thread is None:
            thread = Thread(self.os.main_thread, 0, None, [], 0, ())
        thread.waits, thread.every = tuple(handles), every
        answer = self._passes(thread)
        if answer is not None or not milliseconds or self.current is None:
            thread.waits = ()
            # With one thread nothing can ever change what it waits for; a wait with no
            # end is let through, as `switch` does when every thread waits.
            if answer is None:
                return 0 if milliseconds == FOREVER and self.current is None else timed_out
            return answer
        steps = self.os.engine.cpu.steps
        thread.deadline = None if milliseconds == FOREVER else steps + milliseconds * STEPS_PER_MS
        thread.answer, thread.answered = timed_out, False
        self.os.waits = True
        self.os.engine.give_way()
        return timed_out

    def lock(self, address: int) -> None:
        """Take the lock the program keeps at `address`, waiting while another thread has it."""
        self.things.setdefault(address, Waitable("lock"))
        self.wait([address], False, FOREVER, 0)

    def unlock(self, key: int) -> bool:
        """Give back one taking of a lock; whether the running thread held it."""
        thing, thread = self.things.get(key), self.current
        mine = thread.id if thread else self.os.main_thread
        if thing is None or thing.kind != "lock" or not thing.depth or thing.owner != mine:
            return False
        thing.depth -= 1
        return True

    # Whose turn

    def switch(self, pc: int) -> int:
        """The running thread stops before `pc`; give the next one its turn and say where."""
        os, engine = self.os, self.os.engine
        cpu = engine.cpu
        now = self._begin()
        now.pc, now.cells, now.calls, now.after = pc, cpu._cells, engine.calls, engine.after
        now.held = os.hold()
        at = self.all.index(now)
        order = self.all[at + 1 :] + self.all[: at + 1]
        chosen = None
        for thread in order:
            if thread.done or thread.suspended:
                continue
            if thread.waits:
                answer = self._passes(thread)
                if answer is None and (thread.deadline is None or cpu.steps < thread.deadline):
                    continue
                if answer is not None:
                    thread.answer = answer
                thread.waits, thread.deadline, thread.answered = (), None, True
            chosen = thread
            break
        if chosen is None:
            timed = [t for t in order if t.waits and t.deadline is not None and not t.done]
            stuck = [t for t in order if t.waits and not t.done and not t.suspended]
            if not timed and not stuck:
                engine.stop("no thread is left that can run")
                chosen = now
            elif not timed:
                # A real machine would hang here. A reader wants to see what the program
                # does next, so the wait made first is let through, and it is said.
                chosen = min(stuck, key=self.all.index)
                engine.emit("threads", f"every thread waits; thread {chosen.id} is let through")
                chosen.answer = 0
                chosen.waits, chosen.deadline, chosen.answered = (), None, True
            else:
                # Nothing can run until a wait's time is up, so that time is taken as gone by.
                chosen = min(timed, key=lambda thread: thread.deadline or 0)
                chosen.waits, chosen.deadline, chosen.answered = (), None, True
        self.current = chosen
        assert chosen.cells is not None
        cpu._cells, engine.calls, engine.after = chosen.cells, chosen.calls, chosen.after
        chosen.cells = None
        os.take(chosen.held)
        if chosen.answered:
            chosen.answered = False
            os.answer_with(chosen.answer)
            engine.emit(
                "thread", f"thread {chosen.id} goes on: its wait gave {os.show(chosen.answer)}"
            )
        engine.slice_end = cpu.steps + SLICE
        return chosen.pc

    # Keeping and putting back, for a snapshot

    def save(self) -> tuple[Any, ...]:
        threads = [
            (
                t.id, t.pc, None if t.cells is None else dict(t.cells), list(t.calls), t.after,
                t.held, t.handle, t.suspended, t.done, t.result, t.waits, t.every, t.deadline,
                t.answer, t.answered,
            )
            for t in self.all
        ]  # fmt: skip
        things = {key: Waitable(*(getattr(w, n) for n in Waitable.__slots__))
                  for key, w in self.things.items()}  # fmt: skip
        running = None if self.current is None else self.all.index(self.current)
        return threads, things, running, self.next_id, self.os.engine.slice_end

    def reload(self, held: tuple[Any, ...]) -> None:
        threads, things, running, self.next_id, slice_end = held
        engine = self.os.engine
        self.all = [Thread(*one) for one in threads]
        for thread in self.all:
            thread.calls = list(thread.calls)
            thread.cells = None if thread.cells is None else dict(thread.cells)
        self.things = {key: Waitable(*(getattr(w, n) for n in Waitable.__slots__))
                       for key, w in things.items()}  # fmt: skip
        self.current = None if running is None else self.all[running]
        if self.current is not None:
            # The running thread's calls are the engine's own list, put back before this.
            self.current.calls = engine.calls
        engine.on_slice = self.switch if self.all else None
        engine.slice_end = slice_end
