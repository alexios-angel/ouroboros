"""Windows' clocks, and the forms it writes a time in.

Clocks advance with the step count, so the time between two readings is that of a fast
machine. The made-up machine keeps UTC, so a local file time is the same file time.
"""

from __future__ import annotations

import struct
from datetime import datetime, timedelta

from ouroboros.emulation.os.process import Process, Service, library
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value


@library("GetTickCount", 0)
@library("GetTickCount64", 0)
@library("timeGetTime", 0)
def _ticks(os: Process, _args: list[Value]) -> Value:
    return 600_000 + os.threads.clock() // 1000


def _seconds(size: int | None) -> Service:
    """C's `time`: seconds since 1970 on the same clock as the system time, stored too if asked."""

    def model(os: Process, args: list[Value]) -> Value:
        assert isinstance(os, Windows)
        now = (133_480_000_000_000_000 - 116_444_736_000_000_000) // 10_000_000
        now += os.threads.clock() // 1_000_000
        os.put(args[0], now, size or os.word)
        return now

    return model


for _name, _size in (("time", None), ("_time32", 4), ("_time64", 8)):
    library(_name, 1)(_seconds(_size))


@library("QueryPerformanceCounter", 1)
@library("GetSystemTimeAsFileTime", 1)
def _counter(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    os.put(args[0], 133_480_000_000_000_000 + os.threads.clock() * 10, 8)
    return 1


@library("GetSystemTime", 1)
@library("GetLocalTime", 1)
def _calendar(os: Process, args: list[Value]) -> Value:
    """Year, month, weekday, day, hour, minute, second and millisecond, a 16-bit number each.

    ponytail: the made-up machine keeps UTC, so local time is the same; a time zone in
    `hide.py` when a program's behaviour turns on one.
    """
    ticks = 133_480_000_000_000_000 + os.threads.clock() * 10
    now = datetime(1601, 1, 1) + timedelta(microseconds=ticks // 10)
    fields = (now.year, now.month, now.isoweekday() % 7, now.day, now.hour, now.minute,
              now.second, now.microsecond // 1000)  # fmt: skip
    if args[0]:
        os.engine.write(args[0], struct.pack("<8H", *fields))
    return 0


EPOCH = datetime(1601, 1, 1)


@library("SystemTimeToFileTime", 2)
def _to_file_time(os: Process, args: list[Value]) -> Value:
    """A date as the count of hundred-nanosecond ticks since 1601; a date that is none fails."""
    assert isinstance(os, Windows)
    if not args[0] or not args[1]:
        return None
    year, month, _, day, hour, minute, second, milli = struct.unpack(
        "<8H", os.engine.read(args[0], 16)
    )
    try:
        when = datetime(year, month, day, hour, minute, second, milli * 1000)
    except ValueError:
        os.last_error = 87
        return 0
    os.put(args[1], (when - EPOCH) // timedelta(microseconds=1) * 10, 8)
    return 1


@library("FileTimeToSystemTime", 2)
def _from_file_time(os: Process, args: list[Value]) -> Value:
    if not args[0] or not args[1]:
        return None
    ticks = int.from_bytes(os.engine.read(args[0], 8), "little")
    try:
        now = EPOCH + timedelta(microseconds=ticks // 10)
    except OverflowError:
        return 0
    fields = (now.year, now.month, now.isoweekday() % 7, now.day, now.hour, now.minute,
              now.second, now.microsecond // 1000)  # fmt: skip
    os.engine.write(args[1], struct.pack("<8H", *fields))
    return 1


@library("LocalFileTimeToFileTime", 2)
@library("FileTimeToLocalFileTime", 2)
def _same_file_time(os: Process, args: list[Value]) -> Value:
    if not args[0] or not args[1]:
        return None
    os.engine.write(args[1], os.engine.read(args[0], 8))
    return 1


@library("QueryPerformanceFrequency", 1)
def _frequency(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    os.put(args[0], 10_000_000, 8)
    return 1
