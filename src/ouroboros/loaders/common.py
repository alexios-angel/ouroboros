"""What every loader shares, and the choice of a loader for a file."""

from __future__ import annotations

from pathlib import Path

from ouroboros.core.registry import registry
from ouroboros.db.program import ProgramDB


class LoaderError(Exception):
    """The file is not something this loader can read."""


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
        if loader is None:
            best = max(registry.all("loaders"), key=lambda plugin: plugin.sniff(buf))
            if best.sniff(buf) <= 0:
                raise LoaderError(f"no loader recognises {binary}")
        else:
            best = registry.get("loaders", loader)
        program.set_meta("loader", best.name)
        best.load(buf, program)
        program.commit()
    except BaseException:
        program.close()
        project.unlink(missing_ok=True)
        for suffix in ("-wal", "-shm"):
            Path(f"{project}{suffix}").unlink(missing_ok=True)
        raise
    return program
