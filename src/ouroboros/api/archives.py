"""The archives `ouro headless` goes into (zip, tar and ar), a member at a time."""

from __future__ import annotations

import shutil
import stat
import tarfile
import zipfile
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import IO

from ouroboros.api.project import safe
from ouroboros.loaders.common import LoaderError


def container(path: Path) -> str | None:
    """Which kind of archive the file is, of those this command goes into."""
    with path.open("rb") as handle:
        if handle.read(8) == b"!<arch>\n":
            return "ar"
    if zipfile.is_zipfile(path):
        return "zip"
    if tarfile.is_tarfile(path):
        return "tar"
    return None


Members = Iterator[tuple[tuple[str, ...], Callable[[Path], None]]]
Files = Iterator[tuple[str, Callable[[Path], None]]]


def members(path: Path, kind: str) -> Members:
    """Each plain file in an archive, as its folders and name and a way to write it out.

    A link, a device, a folder and a name that would reach out of the archive are
    passed over, so that what is written is plain files, where they are put.
    """
    for name, save in {"ar": _ar_files, "zip": _zip_files, "tar": _tar_files}[kind](path):
        parts = safe(name)
        if parts is not None:
            yield parts, save


def _zip_files(path: Path) -> Files:
    with zipfile.ZipFile(path) as zipped:
        for info in filter(_plain, zipped.infolist()):
            yield info.filename, lambda target, info=info: _copy(zipped.open(info), target)


def _plain(info: zipfile.ZipInfo) -> bool:
    # A member's mode may say only who can read it, and not what it is.
    return not info.is_dir() and stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG)


def _tar_files(path: Path) -> Files:
    with tarfile.open(path) as tarred:
        for one in filter(tarfile.TarInfo.isfile, tarred):
            yield one.name, lambda target, one=one: _copy(tarred.extractfile(one), target)


def _copy(source: IO[bytes] | None, target: Path) -> None:
    assert source is not None, "a plain file of an archive can be read"
    # ponytail: a member is written out whole however large it says it is; a cap is for
    # when archives nobody has looked at are imported in bulk.
    with source, target.open("wb") as out:
        shutil.copyfileobj(source, out)


def _ar_files(path: Path) -> Files:
    """The files of an `ar` archive (a static library)."""
    with path.open("rb") as handle:
        handle.seek(8)
        for name, start, length in _ar_runs(handle, path):
            yield name.decode("utf-8", "replace"), partial(_copy_run, path, start, length)


def _number(digits: bytes, most: int, path: Path) -> int:
    """A number of an `ar` header, which counts bytes of what there are at most so many. It
    has no sign: one would lead back to where a member began, and that member would come
    again for ever."""
    if not digits.isdigit() or int(digits) > most:
        raise LoaderError(f"{path} is not a whole ar archive")
    return int(digits)


def _ar_runs(handle: IO[bytes], path: Path) -> Iterator[tuple[bytes, int, int]]:
    """Each file from where `handle` stands on, by its GNU or BSD long name if it has one:
    where its bytes start, and how many they are."""
    long_names = b""
    whole = path.stat().st_size
    while len(header := handle.read(60)) == 60:
        if header[58:60] != b"`\n":
            raise LoaderError(f"{path} is not a whole ar archive")
        start, name = handle.tell(), header[:16].rstrip(b" ")
        size = _number(header[48:58].rstrip(b" "), whole - start, path)
        length = size
        if name.startswith(b"#1/"):
            # BSD's: the name is the first bytes of the member.
            skip = _number(name[3:], size, path)
            name = handle.read(skip).rstrip(b"\0")
            start, length = start + skip, size - skip
        elif name == b"//":
            long_names = handle.read(size)
        elif name[:1] == b"/" and name[1:].isdigit():
            at = _number(name[1:], len(long_names), path)
            name = long_names[at:].partition(b"/\n")[0]
        else:
            name = name.removesuffix(b"/")
        handle.seek(start + length + (size & 1))
        if name not in (b"//", b"__.SYMDEF", b"__.SYMDEF SORTED"):
            yield name, start, length


def _copy_run(path: Path, start: int, length: int, target: Path) -> None:
    with path.open("rb") as source, target.open("wb") as out:
        source.seek(start)
        while length > 0 and (data := source.read(min(length, 1 << 20))):
            out.write(data)
            length -= len(data)
