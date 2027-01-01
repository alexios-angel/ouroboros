"""What the commands of `ouro` share: the program a command is about, where it says how far it
has got, and what becomes of a program's text on the way to the terminal."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Generator, Iterable
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from typing import Any, TextIO, cast

from ouroboros.analysis.session import Analysis
from ouroboros.core.text import visible
from ouroboros.loaders.common import open_project


@contextmanager
def opened(args: argparse.Namespace) -> Generator[Analysis]:
    """The analysis session of the command's target, its project made if need be."""
    # Loader settings; they are read only when the project file is made.
    options: dict[str, str | int] = {
        name: value
        for name in ("os_build", "language", "base", "entry")
        if (value := getattr(args, name, None)) is not None
    }
    program = open_project(
        args.target, getattr(args, "project", None), getattr(args, "loader", None), options
    )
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


def say(text: str) -> None:
    """Progress goes to the error stream, so that output can be piped."""
    print(text, file=sys.stderr)
