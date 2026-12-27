"""Models of operating systems: what a program is given and what it is answered.

What the systems share is here (`process.py`, `machine.py`); what is one system's own is
in that system's folder.
"""

import ouroboros.emulation.os.libc
import ouroboros.emulation.os.pthreads  # noqa: F401
from ouroboros.emulation.os.linux import Linux
from ouroboros.emulation.os.macos import MacOS
from ouroboros.emulation.os.process import Process
from ouroboros.emulation.os.windows import Windows

# A system's name, as a project file records it, to its process model.
SYSTEMS: dict[str, type[Process]] = {"linux": Linux, "windows": Windows, "macos": MacOS}

__all__ = ["SYSTEMS", "Linux", "MacOS", "Process", "Windows"]
