"""Windows: the process model, and the functions of its libraries a program is answered by."""

from importlib import import_module
from pkgutil import walk_packages

from ouroboros.emulation.os.windows.model import Windows

# Every file here is read, and in the folders here, for the models it registers.
for _file in walk_packages(__path__, f"{__name__}."):
    import_module(_file.name)

__all__ = ["Windows"]
