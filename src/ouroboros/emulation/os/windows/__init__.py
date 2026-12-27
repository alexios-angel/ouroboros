"""Windows: the process model, and the functions of its libraries a program is answered by."""

from importlib import import_module
from pkgutil import iter_modules

from ouroboros.emulation.os.windows.model import Windows

# Every file here is read, for the models it registers.
for _file in iter_modules(__path__):
    import_module(f"{__name__}.{_file.name}")

__all__ = ["Windows"]
