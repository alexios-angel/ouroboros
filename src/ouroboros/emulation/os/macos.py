"""macOS: a Mach-O program's start, and BSD system calls.

The entry a Mach-O file names is `main` itself (the loader calls it), so the
program starts as a call of it with a count and the arguments.
"""

from __future__ import annotations

from ouroboros.emulation.os.linux import SERVICES
from ouroboros.emulation.os.process import RETURNED, STACK_TOP, Process


class MacOS(Process):
    system = "macos"
    # The BSD calls keep their POSIX names, so the models written for Linux answer them.
    # ponytail: Mach traps have no models yet; each is recorded and answered with an unknown.
    services = SERVICES

    def start(self, arguments: tuple[str, ...]) -> None:
        engine = self.engine
        places = self.strings(STACK_TOP - 0x1000, arguments)
        vector = STACK_TOP - 0x1800
        self.words(vector, *places, 0, 0)
        sp = STACK_TOP - 0x2000
        self.words(sp, RETURNED)
        engine.reg_write(self.analysis.conventions.stack_pointer, sp)
        self.enter(self.entry, [len(arguments), vector, 0], RETURNED)
        self.goes = None
