"""The programs of the user's own that are started: compilers that read source, and Claude Code."""

from __future__ import annotations

import os
import shutil
from collections.abc import Generator
from contextlib import contextmanager


@contextmanager
def environment(**more: str) -> Generator[None]:
    """Has the programs that are started meanwhile find these variables. Then all is as before:
    the environment belongs to whoever uses this package."""
    before = {name: os.environ[name] for name in more if name in os.environ}
    os.environ.update(more)
    try:
        yield
    finally:
        for name in more:
            os.environ.pop(name, None)
        os.environ.update(before)


def on_path(name: str) -> str | None:
    """Where a program lies that is on the user's PATH. Windows would look in the current folder
    first, and what lies there may have come with the file that is read."""
    with environment(NODEFAULTCURRENTDIRECTORYINEXEPATH="1"):
        return shutil.which(name)
