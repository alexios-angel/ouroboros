"""The programs of the user's own that are started: compilers that read source, and Claude Code."""

from __future__ import annotations

import os
import shutil


def on_path(name: str) -> str | None:
    """Where a program lies that is on the user's PATH. Windows would look in the current folder
    first, and what lies there may have come with the file that is read."""
    os.environ["NODEFAULTCURRENTDIRECTORYINEXEPATH"] = "1"
    return shutil.which(name)
