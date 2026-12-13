"""Models of operating systems: what a program is given and what it is answered."""

# Read for the models it registers.
import ouroboros.emulation.os.kernel32
import ouroboros.emulation.os.winfs  # noqa: F401
from ouroboros.emulation.os.linux import Linux
from ouroboros.emulation.os.macos import MacOS
from ouroboros.emulation.os.process import Process
from ouroboros.emulation.os.windows import Windows

# A system's name, as a project file records it, to its process model.
SYSTEMS: dict[str, type[Process]] = {"linux": Linux, "windows": Windows, "macos": MacOS}

__all__ = ["SYSTEMS", "Linux", "MacOS", "Process", "Windows"]
