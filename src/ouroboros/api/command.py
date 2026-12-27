"""What the commands of `ouro` share: the program a command is about, and where it says how
far it has got."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Generator
from contextlib import contextmanager

from ouroboros.analysis.session import Analysis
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


def say(text: str) -> None:
    """Progress goes to the error stream, so that output can be piped."""
    print(text, file=sys.stderr)
