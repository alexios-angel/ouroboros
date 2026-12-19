"""Everything a POSIX program opens is a file descriptor.

A file, a pipe, a socket, a terminal, a device, an event counter, a timer and
a set of descriptors being watched are all the same thing to the program: a
small number it reads, writes, waits on, duplicates and closes. So they are
one thing here too. `Open` is what a descriptor is a number for; each kind is
a subclass that says only how it differs; `Descriptors` is a process's table.
The calls below never ask what kind a descriptor is, so `read` works on a
timer and `poll` on a pipe, as on a real system.

Nothing leaves the model. A file the program makes is kept here and read
back from here; a file of the made-up machine is a line of the table below;
any other path does not exist. A read that would wait sets its thread aside
until another thread writes, and is let through at once when no other thread
could ever write.

The calls are models of system calls, answered as the kernel answers: a
result, or a negative error number. `Process` offers each to a program that
imports it from the C library as well, with the library's convention.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import ouroboros.emulation.os.machine as machine
from ouroboros.emulation.os.threads import FOREVER, STEPS_PER_MS, Again
from ouroboros.emulation.vm import Value

if TYPE_CHECKING:
    from ouroboros.emulation.os.process import Process, Service

ENOENT, EBADF, EEXIST, ENOTDIR, EISDIR, EINVAL, ENOTTY, ESPIPE, EPIPE = (
    2,
    9,
    17,
    20,
    21,
    22,
    25,
    29,
    32,
)
# Numbers the two families of system disagree on: Linux's, then macOS's.
EAGAIN = {"linux": 11, "macos": 35}
CREATE = {"linux": 0x40, "macos": 0x200}
EXCLUSIVE = {"linux": 0x80, "macos": 0x800}
TRUNCATE = {"linux": 0x200, "macos": 0x400}
APPEND = {"linux": 0x400, "macos": 0x8}
NO_WAIT = {"linux": 0x800, "macos": 0x4}
BYTES_WAITING = {"linux": 0x541B, "macos": 0x4004667F}  # ioctl FIONREAD
TERMINAL_STATE = {"linux": 0x5401, "macos": 0x40487413}  # ioctl TCGETS, TIOCGETA
# The kinds of file a `stat` tells apart, as the bits of its mode.
FIFO, DEVICE, DIRECTORY, REGULAR, SOCKET = 0o010000, 0o020000, 0o040000, 0o100000, 0o140000
# Where `stat` leaves the mode and the size: the record's length, then each field's place
# and the mode's width. By system, processor family and word size.
STAT = {
    ("linux", True, 8): (144, 24, 4, 48),
    ("linux", True, 4): (96, 16, 4, 44),  # stat64
    ("linux", False, 8): (128, 16, 4, 48),
    ("macos", True, 8): (144, 4, 2, 96),
    ("macos", False, 8): (144, 4, 2, 96),
}
READABLE, WRITABLE, HUNG_UP = 1, 4, 0x10  # poll's and epoll's bits, the same on both
# Every waiter on more than one descriptor waits here, and every change wakes them.
ANY = -(1 << 62)


class Open:
    """What a descriptor is a number for. A kind of open thing says only how it differs."""

    kind, mode = "thing", DEVICE

    def __init__(self, name: str = "") -> None:
        self.name, self.flags, self.key = name, 0, 0

    def read(self, os: Process, count: int) -> bytes | int | None:
        """Up to `count` bytes; an error number; or `None` when there is nothing yet."""
        return b""

    def write(self, os: Process, data: bytes) -> int:
        return len(data)

    def readable(self, os: Process) -> bool:
        return True

    def hung_up(self) -> bool:
        return False

    def due(self, os: Process) -> Value:
        """How many milliseconds until a read need wait no longer, when only time decides."""
        return FOREVER

    def seek(self, offset: int, whence: int) -> int:
        return -ESPIPE

    def size(self) -> int:
        return 0

    def closed(self, os: Process) -> None:
        """The last descriptor for this was closed."""


class Terminal(Open):
    """Standard input, output and error. What is written is the record's to show."""

    kind = "terminal"

    def read(self, os: Process, count: int) -> bytes:
        given = os.files.input
        taken = bytes(given[:count])
        del given[:count]
        return taken


class Device(Open):
    """`/dev/null`, `/dev/zero` and the random devices, which give the same bytes every run."""

    kind = "device"

    def read(self, os: Process, count: int) -> bytes:
        if self.name.endswith("null"):
            return b""
        if self.name.endswith("zero"):
            return bytes(count)
        files = os.files
        files.drawn += count
        # ponytail: a counter, not randomness: a run must repeat. Good enough to see a key
        # being made; give the profile a seed if a program is seen to test its quality.
        return bytes((files.drawn - count + n) * 167 + 13 & 0xFF for n in range(count))


class File(Open):
    """A file's bytes and a place in them. The bytes are shared by all who open the file."""

    kind, mode = "file", REGULAR

    def __init__(self, name: str, data: bytearray, changes: bool) -> None:
        super().__init__(name)
        self.data, self.at, self.changes = data, 0, changes

    def read(self, os: Process, count: int) -> bytes:
        taken = bytes(self.data[self.at : self.at + count])
        self.at += len(taken)
        return taken

    def write(self, os: Process, data: bytes) -> int:
        if not self.changes:
            return -EBADF
        if self.flags & APPEND[os.system]:
            self.at = len(self.data)
        self.data += bytes(max(0, self.at - len(self.data)))
        self.data[self.at : self.at + len(data)] = data
        self.at += len(data)
        return len(data)

    def seek(self, offset: int, whence: int) -> int:
        at = (offset, self.at + offset, len(self.data) + offset)[whence] if whence < 3 else -1
        if at < 0:
            return -EINVAL
        self.at = at
        return at

    def size(self) -> int:
        return len(self.data)


class Folder(Open):
    kind, mode = "directory", DIRECTORY

    def read(self, os: Process, count: int) -> int:
        return -EISDIR


class Channel:
    """Bytes on their way from those who write to those who read: half a pipe or socket."""

    def __init__(self, key: int) -> None:
        self.data, self.readers, self.writers, self.key = bytearray(), 1, 1, key


class Stream(Open):
    """An end of a pipe (one channel) or of a pair of sockets (one each way)."""

    def __init__(self, kind: str, source: Channel | None, sink: Channel | None) -> None:
        super().__init__(kind)
        self.kind, self.mode = kind, FIFO if kind == "pipe" else SOCKET
        self.source, self.sink = source, sink
        self.key = source.key if source else 0

    def read(self, os: Process, count: int) -> bytes | int | None:
        source = self.source
        if source is None:
            return -EBADF
        if not source.data:
            return None if source.writers else b""
        taken = bytes(source.data[:count])
        del source.data[:count]
        return taken

    def write(self, os: Process, data: bytes) -> int:
        sink = self.sink
        if sink is None:
            return -EBADF
        if not sink.readers:
            return -EPIPE
        sink.data += data
        woken(os, sink.key)
        return len(data)

    def readable(self, os: Process) -> bool:
        return self.source is not None and bool(self.source.data or not self.source.writers)

    def hung_up(self) -> bool:
        return self.source is not None and not self.source.writers

    def closed(self, os: Process) -> None:
        for channel, mine in ((self.source, "readers"), (self.sink, "writers")):
            if channel is not None:
                setattr(channel, mine, 0)
                woken(os, channel.key, True)


class Socket(Open):
    """A socket to the network. Nobody is there: what is sent is taken, and nothing comes."""

    kind, mode = "socket", SOCKET


class Counter(Open):
    """An event descriptor: a number that writes add to and a read takes."""

    kind = "event"

    def __init__(self, count: int, one_at_a_time: bool, key: int) -> None:
        super().__init__("event")
        self.count, self.one_at_a_time, self.key = count, one_at_a_time, key

    def read(self, os: Process, count: int) -> bytes | int | None:
        if count < 8:
            return -EINVAL
        if not self.count:
            return None
        taken = 1 if self.one_at_a_time else self.count
        self.count -= taken
        return taken.to_bytes(8, "little")

    def write(self, os: Process, data: bytes) -> int:
        if len(data) < 8:
            return -EINVAL
        self.count += int.from_bytes(data[:8], "little")
        woken(os, self.key)
        return 8

    def readable(self, os: Process) -> bool:
        return self.count > 0


class Timer(Open):
    """A timer descriptor: readable once its time has come, by the model's own clock."""

    kind = "timer"

    def __init__(self, key: int) -> None:
        super().__init__("timer")
        self.key, self.at, self.every = key, -1, 0

    def readable(self, os: Process) -> bool:
        return 0 <= self.at <= os.threads.clock()

    def due(self, os: Process) -> Value:
        if self.at < 0:
            return FOREVER
        return max(0, -(-(self.at - os.threads.clock()) // STEPS_PER_MS))

    def read(self, os: Process, count: int) -> bytes | int | None:
        if count < 8:
            return -EINVAL
        if not self.readable(os):
            return None
        times = 1 + (os.threads.clock() - self.at) // self.every if self.every else 1
        self.at = self.at + times * self.every if self.every else -1
        return times.to_bytes(8, "little")


class Watch(Open):
    """An epoll descriptor: other descriptors, each with what to watch it for."""

    kind = "watch"

    def __init__(self) -> None:
        super().__init__("watch")
        self.watched: dict[int, tuple[int, int]] = {}

    def readable(self, os: Process) -> bool:
        return any(state(os, fd) & wanted for fd, (wanted, _) in self.watched.items())


class Never(Open):
    """A descriptor for something that never happens here: a signal, a change to a folder."""

    def read(self, os: Process, count: int) -> None:
        return None

    def readable(self, os: Process) -> bool:
        return False


# Files the made-up machine has, each as text. A line with a second part is a question a
# program asks about its surroundings by reading the file, and is recorded as one.
FILES: dict[str, tuple[str, str]] = {
    "/etc/hostname": ("desktop-7kq2\n", ""),
    "/etc/passwd": (
        "root:x:0:0:root:/root:/bin/bash\nm.keller:x:1000:1000::/home/m.keller:/bin/bash\n",
        "",
    ),
    "/proc/version": ("Linux version 6.8.0-45-generic (buildd@lcy02) #45-Ubuntu SMP\n", ""),
    "/proc/cpuinfo": (
        "processor\t: 0\nvendor_id\t: GenuineIntel\nmodel name\t: "
        + b"".join(word.to_bytes(4, "little") for word in machine.BRAND).decode().rstrip("\0")
        + "\nflags\t\t: fpu vme de pse tsc msr pae mce cx8 apic sep\n",
        "which processor, and is it a hypervisor's (/proc/cpuinfo)",
    ),
    "/proc/self/status": (
        "Name:\tprogram\nState:\tR (running)\nPid:\t1000\nPPid:\t1\nTracerPid:\t{tracer}\n",
        "is a tracer attached (/proc/self/status)",
    ),
    "/sys/class/dmi/id/product_name": ("OptiPlex 7060\n", "who made the machine (DMI)"),
    "/sys/class/dmi/id/sys_vendor": ("Dell Inc.\n", "who made the machine (DMI)"),
}
FOLDERS = ("/", "/tmp", "/etc", "/proc", "/dev", "/home", "/home/m.keller")
DEVICES = ("/dev/null", "/dev/zero", "/dev/urandom", "/dev/random")


class Descriptors:
    """A process's open things by number, and the files it has made."""

    def __init__(self) -> None:
        self.open: dict[int, Open] = {
            number: Terminal(name)
            for number, name in enumerate(("standard input", "standard output", "standard error"))
        }
        # Files the program made, by path; they live here and nowhere else.
        self.made: dict[str, bytearray] = {}
        # What standard input holds; empty unless whoever runs the model fills it.
        self.input = bytearray()
        self.keys = 0
        self.drawn = 0
        self.errno_at = 0

    def add(self, thing: Open, least: int = 0) -> int:
        """Give `thing` the lowest free number from `least` up, as the system does."""
        number = next(n for n in range(least, least + len(self.open) + 1) if n not in self.open)
        self.open[number] = thing
        return number

    def key(self) -> int:
        """A place for threads to wait at that no address or handle is."""
        self.keys += 1
        return ANY - self.keys

    def close(self, os: Process, number: int) -> bool:
        thing = self.open.pop(number, None)
        if thing is not None and all(other is not thing for other in self.open.values()):
            thing.closed(os)
        return thing is not None


def woken(os: Process, key: int, everyone: bool = False) -> None:
    """Something changed at `key`: let a waiter there through, and all who watch many."""
    os.threads.wake(key, everyone)
    os.threads.wake(ANY, True)


def state(os: Process, number: int) -> int:
    """What can be done with a descriptor now, as poll's bits."""
    thing = os.files.open.get(number)
    if thing is None:
        return 0
    return READABLE * thing.readable(os) | WRITABLE | HUNG_UP * thing.hung_up()


CALLS: dict[str, Service] = {}


def call(*names: str) -> Callable[[Callable[..., Value]], Callable[..., Value]]:
    """Register a call's model. It is given its arguments spread out, whole numbers all.

    An argument nobody knows gives an answer nobody knows, and an error number is given
    as the kernel gives it: negative, in a word.
    """

    def register(model: Callable[..., Value]) -> Callable[..., Value]:
        def answer(os: Process, args: list[Value]) -> Value:
            if None in args:
                return None
            os.again = Again(names[0], tuple(args))
            result = model(os, *args)
            return result if result is None else result & ((1 << 8 * os.word) - 1)

        for name in names:
            CALLS[name] = answer
        return model

    return register


def signed(os: Process, value: int) -> int:
    bits = 8 * os.word
    return value - (1 << bits) if value >> (bits - 1) else value


def number_of(os: Process, value: int) -> int:
    """A descriptor as the program passed it: the low four bytes, signed."""
    value &= 0xFFFF_FFFF
    return value - (1 << 32) if value >> 31 else value


def waits(os: Process, thing: Open) -> Value:
    """Set the thread aside until `thing` changes or its time comes, then ask the call again."""
    if thing.flags & NO_WAIT[os.system]:
        return -EAGAIN[os.system]
    if os.retrying:
        # Let through with still nothing there: nothing ever will be.
        return 0
    return os.threads.park(thing.key or ANY, 0, thing.due(os), os.again, os.again)


# Opening


def found(os: Process, path: str) -> Open | None:
    """The thing at `path` on the made-up machine, or nothing."""
    files = os.files
    if path in files.made:
        return File(path, files.made[path], True)
    if path in DEVICES:
        return Device(path)
    if path.rstrip("/") in FOLDERS or path == "/":
        return Folder(path)
    if path not in FILES:
        return None
    text, question = FILES[path]
    if "{tracer}" in text:
        text = text.format(tracer=os.choose(question, 0, 4321))
    elif question:
        os.engine.emit("environment check", f"read {path}: {question}", "T1497.001")
    return File(path, bytearray(text.encode()), False)


@call("open")
def _open(os: Process, at: int, flags: int, _mode: int = 0) -> Value:
    path, files, family = os.engine.text_at(at), os.files, os.system
    if path is None:
        return None
    thing = found(os, path)
    if thing is None and not flags & CREATE[family]:
        return -ENOENT
    if thing is not None and flags & CREATE[family] and flags & EXCLUSIVE[family]:
        return -EEXIST
    if thing is None:
        files.made[path] = bytearray()
        thing = File(path, files.made[path], True)
        os.engine.emit("file", f"{path} made: kept in the model only", "T1105")
    if isinstance(thing, File) and thing.changes and flags & TRUNCATE[family]:
        del thing.data[:]
    thing.flags = flags
    return files.add(thing)


@call("openat")
def _openat(os: Process, _folder: int, at: int, flags: int, mode: int = 0) -> Value:
    # ponytail: a path is taken from the root whatever folder is named; there is one
    # working directory and nothing changes it.
    return _open(os, at, flags, mode)


@call("creat")
def _creat(os: Process, at: int, mode: int) -> Value:
    return _open(os, at, CREATE[os.system] | TRUNCATE[os.system] | 1, mode)


@call("memfd_create")
def _memory_file(os: Process, at: int, _flags: int) -> Value:
    name = os.engine.text_at(at) or "?"
    # A file with no path, often the home of a program written out to be run.
    os.engine.emit("file", f"a file in memory only, named {name}, made", "T1620")
    return os.files.add(File(f"memfd:{name}", bytearray(), True))


@call("unlink")
def _unlink(os: Process, at: int) -> Value:
    """A name taken away. Those who have the file open keep its bytes, as on a real system."""
    path = os.engine.text_at(at)
    if path is None:
        return None
    return 0 if os.files.made.pop(path, None) is not None else -ENOENT


@call("close")
def _close(os: Process, number: int) -> Value:
    return 0 if os.files.close(os, number_of(os, number)) else -EBADF


# Numbers for the same thing


@call("dup")
def _dup(os: Process, number: int) -> Value:
    thing = os.files.open.get(number_of(os, number))
    return -EBADF if thing is None else os.files.add(thing)


@call("dup2", "dup3")
def _dup_to(os: Process, number: int, wanted: int, _flags: int = 0) -> Value:
    files = os.files
    number, wanted = number_of(os, number), number_of(os, wanted)
    thing = files.open.get(number)
    if thing is None or wanted < 0:
        return -EBADF
    if number != wanted:
        files.close(os, wanted)
        files.open[wanted] = thing
    return wanted


@call("fcntl", "fcntl64")
def _fcntl(os: Process, number: int, what: int, value: int = 0) -> Value:
    thing = os.files.open.get(number_of(os, number))
    if thing is None:
        return -EBADF
    if what in (0, 1030, 67):  # another number for it, from `value` up
        return os.files.add(thing, value)
    if what == 3:  # how it was opened
        return thing.flags
    if what == 4:  # change the ways that can change: append, and whether a read waits
        keeps = APPEND[os.system] | NO_WAIT[os.system]
        thing.flags = thing.flags & ~keeps | value & keeps
    return 0


# Reading and writing, the same for every kind


def _read_into(os: Process, number: int, at: int, count: int) -> Value:
    thing = os.files.open.get(number)
    if thing is None:
        return -EBADF
    data = thing.read(os, count)
    if data is None:
        return None
    if isinstance(data, bytes):
        os.engine.write(at, data)
        return len(data)
    return data


@call("read", "recv", "recvfrom")
def _read(os: Process, number: int, at: int, count: int, *_rest: int) -> Value:
    number = number_of(os, number)
    done = _read_into(os, number, at, count)
    if done is not None:
        return done
    # Nothing yet. When the thread is let through there is something, or never will be.
    return waits(os, os.files.open[number])


@call("write", "send", "sendto")
def _write(os: Process, number: int, at: int, count: int, *_rest: int) -> Value:
    thing = os.files.open.get(number_of(os, number))
    if thing is None:
        return -EBADF
    return thing.write(os, os.engine.read(at, count))


def _pieces(os: Process, at: int, count: int) -> list[tuple[int, int]]:
    """A list of buffers as `readv` and `writev` are given it: an address and a length each."""
    raw = os.engine.read(at, 2 * os.word * count)
    words = [int.from_bytes(raw[n : n + os.word], "little") for n in range(0, len(raw), os.word)]
    return list(zip(words[::2], words[1::2], strict=True))


@call("readv")
def _readv(os: Process, number: int, at: int, count: int) -> Value:
    total = 0
    for place, length in _pieces(os, at, count):
        done = _read(os, number, place, length)
        if done is None or done <= 0:
            return total or done
        total += done
    return total


@call("writev")
def _writev(os: Process, number: int, at: int, count: int) -> Value:
    total = 0
    for place, length in _pieces(os, at, count):
        done = _write(os, number, place, length)
        if done is None or done < 0:
            return done
        total += done
    return total


@call("lseek")
def _lseek(os: Process, number: int, offset: int, whence: int) -> Value:
    thing = os.files.open.get(number_of(os, number))
    return -EBADF if thing is None else thing.seek(signed(os, offset), whence)


@call("pread64", "pwrite64")
def _at_a_place(os: Process, number: int, at: int, count: int, offset: int) -> Value:
    thing = os.files.open.get(number_of(os, number))
    if not isinstance(thing, File):
        return -EBADF if thing is None else -ESPIPE
    was, thing.at = thing.at, offset
    done = (_read if os.serving == "pread64" else _write)(os, number, at, count)
    thing.at = was
    return done


@call("ftruncate")
def _ftruncate(os: Process, number: int, length: int) -> Value:
    thing = os.files.open.get(number_of(os, number))
    if not isinstance(thing, File) or not thing.changes:
        return -EBADF if thing is None else -EINVAL
    thing.data[length:] = bytes(max(0, length - len(thing.data)))
    return 0


@call("sendfile")
def _sendfile(os: Process, to: int, source: int, _offset_at: int, count: int) -> Value:
    """One descriptor's bytes written to another, without the program seeing them."""
    files = os.files
    taken, given = files.open.get(number_of(os, source)), files.open.get(number_of(os, to))
    if taken is None or given is None:
        return -EBADF
    data = taken.read(os, count)
    return given.write(os, data) if isinstance(data, bytes) else data or 0


# Pipes, sockets, counters and timers


def _numbers(os: Process, at: int, *things: Open) -> int:
    os.engine.write(at, b"".join(os.files.add(t).to_bytes(4, "little") for t in things))
    return 0


@call("pipe", "pipe2")
def _pipe(os: Process, at: int, flags: int = 0) -> Value:
    channel = Channel(os.files.key())
    ends = Stream("pipe", channel, None), Stream("pipe", None, channel)
    for end in ends:
        end.flags = flags
    return _numbers(os, at, *ends)


@call("socketpair")
def _socketpair(os: Process, _family: int, _kind: int, _protocol: int, at: int) -> Value:
    one, other = Channel(os.files.key()), Channel(os.files.key())
    return _numbers(os, at, Stream("socket", one, other), Stream("socket", other, one))


@call("socket", "accept", "accept4")
def _socket(os: Process, *_args: int) -> Value:
    # ponytail: `accept` is told somebody came, who then says nothing; make it a question
    # with a second answer, as `connect` is, when a server's two paths matter.
    return os.files.add(Socket("socket"))


@call("eventfd", "eventfd2")
def _eventfd(os: Process, count: int, flags: int = 0) -> Value:
    thing = Counter(count, bool(flags & 1), os.files.key())
    thing.flags = flags
    return os.files.add(thing)


@call("timerfd_create")
def _timer(os: Process, _clock: int, flags: int) -> Value:
    thing = Timer(os.files.key())
    thing.flags = flags
    return os.files.add(thing)


def _steps(os: Process, at: int) -> int:
    """A time as two words, seconds and nanoseconds, in steps of the model's clock."""
    raw = os.engine.read(at, 2 * os.word)
    seconds, nanos = (int.from_bytes(raw[n : n + os.word], "little") for n in (0, os.word))
    return (seconds * 1000 + nanos // 1_000_000) * STEPS_PER_MS


@call("timerfd_settime")
def _set_timer(os: Process, number: int, _flags: int, new_at: int, _old_at: int) -> Value:
    thing = os.files.open.get(number_of(os, number))
    if not isinstance(thing, Timer):
        return -EBADF if thing is None else -EINVAL
    # ponytail: the time given is always taken as from now; a time of day (flag 1) is not.
    first = _steps(os, new_at + 2 * os.word)
    thing.every, thing.at = _steps(os, new_at), os.threads.clock() + first if first else -1
    return 0


@call("inotify_init", "inotify_init1", "signalfd", "signalfd4", "kqueue")
def _never(os: Process, *_args: int) -> Value:
    return os.files.add(Never(os.serving))


# Waiting on many at once: three calls, one question


def _await(os: Process, look: Callable[[], int], milliseconds: Value) -> Value:
    """`look` writes what is ready and says how many; wait for one if none is."""
    ready = look()
    if ready or not milliseconds or os.retrying:
        return ready
    # ponytail: any change to any descriptor wakes every such waiter, and one woken for a
    # descriptor it does not watch is told the time ran out. A waiter per descriptor if a
    # program is seen to mind.
    return os.threads.park(ANY, 0, milliseconds, os.again, os.again)


def _limit(os: Process, value: int) -> Value:
    """A time limit in milliseconds as poll is given it: below zero is for ever."""
    return FOREVER if number_of(os, value) < 0 else number_of(os, value)


@call("poll")
def _poll(os: Process, at: int, count: int, limit: int) -> Value:
    def look() -> int:
        ready = 0
        for place in range(at, at + 8 * count, 8):
            raw = os.engine.read(place, 8)
            number, wanted = number_of(os, int.from_bytes(raw[:4], "little")), raw[4] | raw[5] << 8
            seen = state(os, number) & (wanted | HUNG_UP)
            os.engine.write(place + 6, seen.to_bytes(2, "little"))
            ready += bool(seen)
        return ready

    return _await(os, look, _limit(os, limit))


@call("ppoll")
def _ppoll(os: Process, at: int, count: int, time_at: int, *_mask: int) -> Value:
    limit = _steps(os, time_at) // STEPS_PER_MS if time_at else -1
    return _poll(os, at, count, limit & 0xFFFF_FFFF)


@call("select", "pselect6")
def _select(
    os: Process, count: int, reads: int, writes: int, _others: int, time_at: int, *_mask: int
) -> Value:
    size = -(-count // 8)

    def look() -> int:
        ready = 0
        for at, bit in ((reads, READABLE), (writes, WRITABLE)):
            if not at:
                continue
            asked = int.from_bytes(os.engine.read(at, size), "little")
            seen = sum(1 << n for n in range(count) if asked >> n & 1 and state(os, n) & bit)
            os.engine.write(at, seen.to_bytes(size, "little"))
            ready += seen.bit_count()
        return ready

    if not time_at:
        return _await(os, look, FOREVER)
    raw = os.engine.read(time_at, 2 * os.word)
    seconds, part = (int.from_bytes(raw[n : n + os.word], "little") for n in (0, os.word))
    # The second word is microseconds for `select` and nanoseconds for `pselect6`.
    return _await(os, look, seconds * 1000 + part // (1000 if os.serving == "select" else 10**6))


@call("epoll_create", "epoll_create1")
def _epoll(os: Process, _size: int) -> Value:
    return os.files.add(Watch())


def _event(os: Process) -> tuple[int, int]:
    """An epoll record's length and where its second field is: packed on x86 only."""
    return (12, 4) if os.x86 else (16, 8)


@call("epoll_ctl")
def _epoll_ctl(os: Process, number: int, what: int, target: int, at: int) -> Value:
    watch, target = os.files.open.get(number_of(os, number)), number_of(os, target)
    if not isinstance(watch, Watch) or target not in os.files.open:
        return -EBADF
    if what == 2:  # stop watching
        return 0 if watch.watched.pop(target, None) else -ENOENT
    if (what == 1) == (target in watch.watched):  # add one there already, or change one not
        return -EEXIST if what == 1 else -ENOENT
    length, second = _event(os)
    raw = os.engine.read(at, length)
    watch.watched[target] = (
        int.from_bytes(raw[:4], "little"),
        int.from_bytes(raw[second : second + 8], "little"),
    )
    return 0


@call("epoll_wait", "epoll_pwait")
def _epoll_wait(os: Process, number: int, at: int, most: int, limit: int, *_mask: int) -> Value:
    watch = os.files.open.get(number_of(os, number))
    if not isinstance(watch, Watch):
        return -EBADF
    length, second = _event(os)

    def look() -> int:
        ready = 0
        for target, (wanted, given) in watch.watched.items():
            seen = state(os, target) & (wanted | HUNG_UP)
            if seen and ready < most:
                record = bytearray(length)
                record[:4], record[second : second + 8] = (
                    seen.to_bytes(4, "little"),
                    given.to_bytes(8, "little"),
                )
                os.engine.write(at + length * ready, bytes(record))
                ready += 1
        return ready

    return _await(os, look, _limit(os, limit))


# Asking about a descriptor


def _described(os: Process, thing: Open, at: int) -> int:
    length, mode_at, mode_width, size_at = STAT[os.system, os.x86, os.word]
    record = bytearray(length)
    record[mode_at : mode_at + mode_width] = (thing.mode | 0o644).to_bytes(mode_width, "little")
    record[size_at : size_at + 8] = thing.size().to_bytes(8, "little")
    os.engine.write(at, bytes(record))
    return 0


@call("fstat", "fstat64")
def _fstat(os: Process, number: int, at: int) -> Value:
    thing = os.files.open.get(number_of(os, number))
    return -EBADF if thing is None else _described(os, thing, at)


@call("stat", "lstat", "stat64", "lstat64")
def _stat(os: Process, path_at: int, at: int) -> Value:
    path = os.engine.text_at(path_at)
    if path is None:
        return None
    thing = found(os, path)
    return -ENOENT if thing is None else _described(os, thing, at)


@call("newfstatat", "fstatat64")
def _stat_at(os: Process, number: int, path_at: int, at: int, _flags: int) -> Value:
    # With no path it is the descriptor itself that is asked about.
    return _stat(os, path_at, at) if os.engine.text_at(path_at) else _fstat(os, number, at)


@call("ioctl")
def _ioctl(os: Process, number: int, what: int, at: int = 0) -> Value:
    thing = os.files.open.get(number_of(os, number))
    if thing is None:
        return -EBADF
    if what == TERMINAL_STATE[os.system]:  # how `isatty` asks
        return 0 if isinstance(thing, Terminal) else -ENOTTY
    if what == BYTES_WAITING[os.system] and at:
        waiting = len(thing.source.data) if isinstance(thing, Stream) and thing.source else 0
        os.engine.write(at, waiting.to_bytes(4, "little"))
    return 0
