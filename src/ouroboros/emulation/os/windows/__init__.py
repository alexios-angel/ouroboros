"""Windows: the process model, and the functions of its libraries a program is answered by.

Its modules by what they are for:

- the system itself: `model`, `threading`, `exceptions`, and `declare`, by which a function is
  given its model;
- a program and others beside it: `modules`, `processes`, `command_line`, `resources`;
- what it keeps: `allocation`, `winfs`, `streams`, `shell_paths`, `registry`;
- the runtimes of C and C++, and text: `crt`, `msvcp`, `text`;
- the network: `network`, `winsock`;
- ciphers: `crypt`, `cng`;
- what the machine is like, and what a program that looks for a watcher is told: `clocks`,
  `surroundings`, `watched`, `hide`;
- COM, and what no other file is about: `com`, `kernel32`.

The folder `cmd` is the shell.
"""

from importlib import import_module
from pkgutil import walk_packages

from ouroboros.emulation.os.windows.model import Windows

# Every file here is read, and in the folders here, for the models it registers.
for _file in walk_packages(__path__, f"{__name__}."):
    import_module(_file.name)

__all__ = ["Windows"]
