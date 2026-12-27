"""Windows: the process model, and the functions of its libraries a program is answered by."""

# Read for the models they register.
import ouroboros.emulation.os.windows.cmdshell
import ouroboros.emulation.os.windows.cng
import ouroboros.emulation.os.windows.com
import ouroboros.emulation.os.windows.crypt
import ouroboros.emulation.os.windows.kernel32
import ouroboros.emulation.os.windows.lolbins
import ouroboros.emulation.os.windows.msvcp
import ouroboros.emulation.os.windows.network
import ouroboros.emulation.os.windows.scripts
import ouroboros.emulation.os.windows.shell_commands
import ouroboros.emulation.os.windows.threading
import ouroboros.emulation.os.windows.winfs
import ouroboros.emulation.os.windows.winsock  # noqa: F401
from ouroboros.emulation.os.windows.model import Windows

__all__ = ["Windows"]
