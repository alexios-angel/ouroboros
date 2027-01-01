"""What every loader shares, and the choice of a loader for a file."""

from __future__ import annotations

import struct
from pathlib import Path

from ouroboros.core.io import Work
from ouroboros.core.registry import registry
from ouroboros.db.program import ProgramDB


class LoaderError(Exception):
    """The file is not something this loader can read."""


# What a loader runs into where a file is damaged: numbers that point to where nothing is, that
# are too large for where they go, or that lead round in a circle.
DAMAGE = (
    struct.error, ValueError, IndexError, KeyError, OverflowError, RecursionError, MemoryError,
)  # fmt: skip

# The kind of finding that says what made the file: a compiler and its version.
TOOLCHAIN = "toolchain"


def made_by(program: ProgramDB, toolchain: str) -> None:
    """Record what the file says made it. Nothing is recorded when it says nothing."""
    if toolchain:
        program.set_meta("toolchain", toolchain)
        program.add_finding(int(program.meta("entry", 0)), TOOLCHAIN, toolchain)


def load_binary(
    binary: Path | str,
    project: Path | str,
    loader: str | None = None,
    options: dict[str, str | int] | None = None,
) -> ProgramDB:
    """Create the project file of `binary` and fill it with what the file itself says.

    The loader is the one named, or else the one most sure of the file.
    `options` are loader settings, kept in the project as `option.<name>`.
    """
    project = Path(project)
    if project.exists():
        raise FileExistsError(project)
    program = ProgramDB(project, binary)
    try:
        for key, value in (options or {}).items():
            program.set_meta(f"option.{key}", value)
        buf = program.buffer
        buf.work = Work(len(buf))
        if loader is None:
            best = max(registry.all("loaders"), key=lambda plugin: plugin.sniff(buf))
            if best.sniff(buf) <= 0:
                raise LoaderError(f"no loader recognises {binary}")
        else:
            best = registry.get("loaders", loader)
        program.set_meta("loader", best.name)
        best.load(buf, program)
        buf.work = None
        program.commit()
    except BaseException as error:
        program.close()
        project.unlink(missing_ok=True)
        for suffix in ("-wal", "-shm"):
            Path(f"{project}{suffix}").unlink(missing_ok=True)
        if isinstance(error, DAMAGE):
            said = f"{type(error).__name__}: {error}"
            raise LoaderError(f"{binary} cannot be read, it is damaged ({said})") from error
        raise
    return program


# How an SQLite file, and so a project file, begins.
SQLITE_MAGIC = b"SQLite format 3\0"


def project_path(target: Path, project: Path | None = None) -> Path:
    """Where the project of `target` is: itself if it is one, else beside the binary."""
    if project is not None:
        return project
    with target.open("rb") as handle:
        if handle.read(len(SQLITE_MAGIC)) == SQLITE_MAGIC:
            return target
    return target.with_name(target.name + ".ouro")


def open_project(
    target: Path,
    project: Path | None = None,
    loader: str | None = None,
    options: dict[str, str | int] | None = None,
) -> ProgramDB:
    """The project of `target`, made by loading it when there is none yet."""
    where = project_path(target, project)
    if not where.exists():
        return load_binary(target, where, loader, options)
    program = ProgramDB(where)
    try:
        _settle_bytes(program, target if where != target and target.exists() else None)
    except BaseException:
        program.close()
        raise
    return program


def _settle_bytes(program: ProgramDB, named: Path | None) -> None:
    """Whose bytes a project reads: those of the program that the user names, or else of one
    beside the project. What the project says may be old, where both were moved, or a trap, where
    somebody else made it: any file of the user could go into what he exports and sends back."""
    says = program.binary_path.resolve()
    if named is None:
        if says.parent != program.path.resolve().parent:
            raise LoaderError(
                f"{program.path} is about {says}, which is not beside it; if that is right,"
                f" name that file, and the project with --project"
            )
    elif named.is_symlink() and program.meta("binary") != str(named.resolve()):
        # It came with the project, or it leads elsewhere now.
        raise LoaderError(f"{named} is a link, and not to the file that {program.path} is about")
    elif says != named.resolve():
        program.set_meta("binary", str(named.resolve()))
        program.commit()
