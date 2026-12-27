"""The C runtime's streams (`FILE *`), on the same made-up disk as handles.

A stream is a block of the program's own memory, so its pointer is real, kept with its
path, its position and whether the end was met. Checked against Wine's
`dlls/msvcrt/file.c`; none of its code is used.
"""

from __future__ import annotations

import ouroboros.abi.printf as printf
from ouroboros.core.bits import as_signed
from ouroboros.emulation.os.windows.declare import windows
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.os.windows.winfs import (
    ARCHIVE,
    LARGEST,
    kind,
    path_of,
    read_at,
    seek,
    size_of,
    write_file,
)
from ouroboros.emulation.vm import Value


# ponytail: every stream is binary; text mode's line-end translation and buffering
# (`ungetc`, `setvbuf`) are not modelled. Add them when a sample reads text by line ends.
def _stream_open(os: Windows, args: list[Value], wide: bool) -> Value:
    path, mode = path_of(os, args[0], wide), os.text(args[1], wide)
    if path is None or mode is None:
        return None
    how = mode.lstrip(" ")[:1].lower()
    low, exists = path.lower(), kind(os, path) == ARCHIVE
    if how not in ("r", "w", "a") or (how == "r" and not exists):
        return 0
    if how == "w" or not exists:
        os.store.files[low] = bytearray()
    stream = os.allocate(48)
    os.store.opened[stream] = [low, size_of(os, low) if how == "a" else 0, False]
    return stream


windows("fopen", 2)(lambda os, args: _stream_open(os, args, False))
windows("_wfopen", 2)(lambda os, args: _stream_open(os, args, True))


@windows("fclose", 1)
def _stream_close(os: Windows, args: list[Value]) -> Value:
    return 0 if os.store.opened.pop(args[0] or 0, None) else 0xFFFFFFFF


@windows("fread", 4)
def _stream_read(os: Windows, args: list[Value]) -> Value:
    buffer, size, count, stream = args
    entry = os.store.opened.get(stream or 0)
    if entry is None or buffer is None or size is None or count is None:
        return None
    if not size or not count:
        return 0
    data = read_at(os, entry[0], entry[1], min(size * count, LARGEST))
    os.engine.write(buffer, data)
    entry[1] += len(data)
    entry[2] = len(data) < size * count
    return len(data) // size  # whole items only


@windows("fwrite", 4)
def _stream_write(os: Windows, args: list[Value]) -> Value:
    buffer, size, count, stream = args
    entry = os.store.opened.get(stream or 0)
    if entry is None or size is None or count is None:
        return None
    write_file(os, [stream, buffer, size * count, 0, 0])
    return count if size else 0


@windows("fseek", 3)
def _stream_seek(os: Windows, args: list[Value]) -> Value:
    stream, distance, method = args
    entry = os.store.opened.get(stream or 0)
    if entry is None or distance is None:
        return None
    if seek(os, stream, as_signed(distance & 0xFFFFFFFF, 32), method) is None:
        return 0xFFFFFFFF
    entry[2] = False
    return 0


@windows("ftell", 1)
def _stream_tell(os: Windows, args: list[Value]) -> Value:
    entry = os.store.opened.get(args[0] or 0)
    return None if entry is None else entry[1]


@windows("rewind", 1)
def _stream_rewind(os: Windows, args: list[Value]) -> Value:
    return _stream_seek(os, [args[0], 0, 0])


@windows("feof", 1)
def _stream_ended(os: Windows, args: list[Value]) -> Value:
    entry = os.store.opened.get(args[0] or 0)
    return None if entry is None else int(entry[2])


@windows("fgets", 3)
def _stream_line(os: Windows, args: list[Value]) -> Value:
    buffer, room, stream = args
    entry = os.store.opened.get(stream or 0)
    if entry is None or buffer is None or room is None:
        return None
    data = read_at(os, entry[0], entry[1], max(room - 1, 0))
    line = data[: data.find(b"\n") + 1] or data
    entry[1] += len(line)
    entry[2] = not line
    if not line:
        return 0
    os.engine.write(buffer, line + b"\0")
    return buffer


@windows("fprintf", 2)
def _stream_prints(os: Windows, args: list[Value]) -> Value:
    """Text formatted into a stream; one that is not a file here (the console) takes it too."""
    template = os.text(args[1], False)
    if args[0] is None or template is None:
        return None
    places = iter(range(2, 256))
    text = printf.render(
        template,
        lambda: os.argument(next(places)),
        lambda at, unit: (
            None
            if (found := os.text(at, unit == 2)) is None
            else found.encode("utf-16-le" if unit == 2 else "cp1252", "replace")
        ),
        word=os.word,
        windows=True,
        wide=False,
    )
    if text is None:
        return None
    data = text.encode("cp1252", "replace")
    if args[0] in os.store.opened:
        at = os.allocate(len(data) + 1)
        os.engine.write(at, data)
        write_file(os, [args[0], at, len(data), 0, 0])
        os.release(at)
    return len(data)


@windows("fputs", 2)
def _stream_text(os: Windows, args: list[Value]) -> Value:
    text = os.text(args[0], False)
    if text is None or (args[1] or 0) not in os.store.opened:
        return None
    write_file(os, [args[1], args[0], len(text), 0, 0])
    return 0
