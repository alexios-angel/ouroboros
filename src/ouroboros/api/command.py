"""What the commands of `ouro` share: the program a command is about, where it says how far it
has got, and what becomes of a program's text on the way to the terminal."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Generator, Iterable
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from typing import Any, TextIO, cast

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import PluginError
from ouroboros.core.text import visible
from ouroboros.loaders.common import LoaderError, open_project, project_path

# The exit status of a command the user interrupted.
INTERRUPTED = 130


@contextmanager
def opened(args: argparse.Namespace) -> Generator[Analysis]:
    """The analysis session of the command's target, its project made if need be."""
    # Loader settings; they are read only when the project file is made.
    options: dict[str, str | int] = {
        name: value
        for name in ("os_build", "language", "base", "entry")
        if (value := getattr(args, name, None)) is not None
    }
    project = getattr(args, "project", None)
    where = project_path(args.target, project)
    if where not in (args.target, project) and where.exists():
        # Somebody else may have made it, and then it shows what they want to be seen.
        say(f"going on with {where}")
    program = open_project(args.target, where, getattr(args, "loader", None), options)
    analysis = Analysis(program)
    try:
        yield analysis
    finally:
        analysis.close()
        program.close()


class Shown:
    """A stream that is written to as another one, but what is written can steer nothing."""

    def __init__(self, stream: TextIO) -> None:
        self.stream = stream

    def __getattr__(self, name: str) -> Any:
        return getattr(self.stream, name)

    def write(self, text: str) -> int:
        return self.stream.write(visible(text))

    def writelines(self, lines: Iterable[str]) -> None:
        for line in lines:
            self.write(line)


@contextmanager
def shown() -> Generator[None]:
    """While this lasts, no text of a program that is printed steers the user's terminal."""
    out, error = cast("TextIO", Shown(sys.stdout)), cast("TextIO", Shown(sys.stderr))
    with redirect_stdout(out), redirect_stderr(error):
        yield


def carried_out(args: argparse.Namespace) -> int:
    """Run a command, and say what stopped it if something did."""
    try:
        result: int = args.run(args)
    except KeyboardInterrupt:
        say("stopped; `ouro resume` carries on from here")
        return INTERRUPTED
    except (OSError, ValueError, PluginError, LoaderError) as error:
        say(f"ouro: {error}")
        return 1
    return result


def say(text: str) -> None:
    """Progress goes to the error stream, so that output can be piped."""
    print(text, file=sys.stderr)
