"""The shell's path functions (shlwapi, kernelbase).

They work on text only, but for the two that ask whether something is there. What they
answer is worked out as Wine's `dlls/kernelbase/path.c` does, and held to its tests in
`tests/unit/test_wine_parity.py`; none of its code is used.
"""

from __future__ import annotations

import ntpath
from collections.abc import Callable
from fnmatch import fnmatchcase

from ouroboros.emulation.os.windows.declare import both, encoded
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value


def _extension(path: str) -> int:
    """Where the extension starts: the last dot with no backslash or space after it."""
    last = len(path)
    for index, character in enumerate(path):
        if character in "\\ ":
            last = len(path)
        elif character == ".":
            last = index
    return last


def _file_name(path: str) -> int:
    """Where the file's name starts: after the last separator that something follows."""
    last = 0
    for index, character in enumerate(path[:-1]):
        if character in "\\/:" and path[index + 1] not in "\\/":
            last = index + 1
    return last


def _root_end(path: str) -> int | None:
    """Where the path goes on after its drive or its server and share; nothing with neither."""
    if path.startswith("\\\\"):
        share = path.find("\\", 2)
        rest = path.find("\\", share + 1) if share >= 0 else -1
        return rest + 1 if rest >= 0 else None
    return 3 if path[1:3] == ":\\" else None


def _relative(path: str) -> bool:
    return not path or not (path[0] == "\\" or path[1:2] == ":")


def _is_root(path: str) -> bool:
    if path.startswith("\\\\"):
        return path.count("\\", 2) <= 1 and not path.endswith("\\")
    return path == "\\" or (len(path) == 3 and path[1:] == ":\\")


def _without_file(path: str) -> str:
    start = len(path) - len(path.lstrip("\\")) if path[:1] == "\\" else 0
    index = min(start, 2)
    spec = index
    while index < len(path):
        if path[index] == "\\":
            spec = index
        elif path[index] == ":":
            index += 1
            spec = index + (path[index : index + 1] == "\\")
        index += 1
    return path[:spec]


def _combined(folder: str | None, file: str | None) -> str | None:
    """`file` under `folder`, tidied; nothing when neither is given."""
    if not folder and file is None:
        return None
    if not file:
        joined = folder or ""
    elif not folder or not _relative(file):
        whole = not folder or file[0] != "\\" or file.startswith("\\\\")
        joined = file if whole else folder[: _root_end(folder) or 0].rstrip("\\") + file
    else:
        joined = folder.rstrip("\\") + "\\" + file
    # ponytail: Python's tidying of dots and doubled separators, which also turns a
    # forward slash into a backslash; Windows leaves a forward slash alone.
    return ntpath.normpath(joined) if joined else "\\"


def _pointing(
    index_of: Callable[[str], int | None],
) -> Callable[[Windows, list[Value], bool], Value]:
    """A model of a function that answers with a place inside the path it was given."""

    def model(os: Windows, args: list[Value], wide: bool) -> Value:
        if not args[0]:
            return args[0]
        path = os.text(args[0], wide)
        index = None if path is None else index_of(path)
        return None if path is None else 0 if index is None else args[0] + index * (1 + wide)

    return model


def _rewriting(
    change: Callable[[str], str], answer: Callable[[int, str, str, bool], int]
) -> Callable[[Windows, list[Value], bool], Value]:
    """A model of a function that changes the path it was given where it lies."""

    def model(os: Windows, args: list[Value], wide: bool) -> Value:
        if not args[0]:
            return 0
        path = os.text(args[0], wide)
        if path is None:
            return None
        new = change(path)
        if new != path:
            os.engine.write(args[0], encoded(new, wide))
        return answer(args[0], path, new, wide)

    return model


def _end(at: int, _old: str, new: str, wide: bool) -> int:
    return at + len(new) * (1 + wide)


both("PathFindExtension", 1)(_pointing(_extension))
both("PathFindFileName", 1)(_pointing(_file_name))
both("PathSkipRoot", 1)(_pointing(_root_end))
both("PathRemoveFileSpec", 1)(
    _rewriting(_without_file, lambda _at, old, new, _wide: int(old != new))
)
both("PathRemoveExtension", 1)(_rewriting(lambda path: path[: _extension(path)], lambda *_: 0))
both("PathStripPath", 1)(_rewriting(lambda path: path[_file_name(path) :], lambda *_: 0))
both("PathAddBackslash", 1)(
    _rewriting(lambda path: path + "\\" if path and path[-1] != "\\" else path, _end)
)
both("PathRemoveBackslash", 1)(
    _rewriting(
        lambda path: path[:-1] if path.endswith("\\") and not _is_root(path) else path,
        lambda at, _old, new, wide: at + max(len(new) - 1, 0) * (1 + wide),
    )
)


def _asked(name: str, answer: Callable[[str], bool], missing: bool = False) -> None:
    """A model of a yes-or-no question about a path; `missing` answers for no path at all."""

    def model(os: Windows, args: list[Value], wide: bool) -> Value:
        path = os.text(args[0], wide) if args[0] else None
        return int(missing) if not args[0] else None if path is None else int(answer(path))

    both(name, 1)(model)


_asked("PathIsRelative", _relative, missing=True)
_asked("PathIsRoot", _is_root)
_asked("PathIsUNC", lambda path: path.startswith("\\\\"))


@both("PathCombine", 3)
def _path_combine(os: Windows, args: list[Value], wide: bool) -> Value:
    to, *parts = args
    if not to:
        return 0
    texts = [os.text(at, wide) if at else None for at in parts]
    if any(at and text is None for at, text in zip(parts, texts, strict=True)):
        return None
    joined = _combined(*texts)
    os.engine.write(to, encoded(joined or "", wide))
    return to if joined is not None else 0


@both("PathAppend", 2)
def _path_append(os: Windows, args: list[Value], wide: bool) -> Value:
    if not args[0] or not args[1]:
        return 0
    path, more = (os.text(at, wide) for at in args)
    if path is None or more is None:
        return None
    joined = _combined(path, more if more.startswith("\\\\") else more.lstrip("\\"))
    os.engine.write(args[0], encoded(joined or "", wide))
    return 1


@both("PathMatchSpec", 2)
def _path_matches(os: Windows, args: list[Value], wide: bool) -> Value:
    """Whether a name fits any of the patterns between semicolons, in any case."""
    name, patterns = (os.text(at, wide) if at else None for at in args)
    if name is None or patterns is None:
        return 0 if 0 in args else None
    # Spaces before a pattern are passed over; a bracket is a plain character here.
    wanted = [pattern.lstrip(" ").upper().replace("[", "[[]") for pattern in patterns.split(";")]
    return int(any(fnmatchcase(name.upper(), pattern) for pattern in wanted))


def _found(os: Windows, at: Value, wide: bool) -> Value:
    from ouroboros.emulation.os.process import LIBRARY

    return LIBRARY["GetFileAttributesW" if wide else "GetFileAttributesA"][1](os, [at])


@both("PathFileExists", 1)
def _path_exists(os: Windows, args: list[Value], wide: bool) -> Value:
    found = _found(os, args[0], wide) if args[0] else 0xFFFFFFFF
    return None if found is None else int(found & 0xFFFFFFFF != 0xFFFFFFFF)


@both("PathIsDirectory", 1)
def _path_is_folder(os: Windows, args: list[Value], wide: bool) -> Value:
    found = _found(os, args[0], wide) if args[0] else 0xFFFFFFFF
    return None if found is None else int(found & 0xFFFFFFFF != 0xFFFFFFFF and bool(found & 0x10))
