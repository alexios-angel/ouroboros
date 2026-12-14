"""macOS: a Mach-O program's start, BSD system calls, Mach traps and the shared page.

The entry a Mach-O file names is `main` itself (the loader calls it), so the
program starts as a call of it with a count and the arguments.
"""

from __future__ import annotations

from collections.abc import Callable

from ouroboros.emulation.memory import READ
from ouroboros.emulation.os.linux.model import SERVICES
from ouroboros.emulation.os.process import RETURNED, STACK_TOP, SYSTEM_CALL, Process
from ouroboros.emulation.vm import Value

# Port names the program is told; they mean nothing outside this model.
TASK, THREAD, HOST, REPLY = 0x103, 0x203, 0x303, 0x403
KERN_SUCCESS = 0


def _allocate(os: Process, args: list[Value]) -> Value:
    _, where, size, _ = args
    if where is None:
        return None
    os.engine.write(where, os.allocate(size, whole=True).to_bytes(os.word, "little"))
    return KERN_SUCCESS


# Mach traps by number: a name, how many arguments, and what the model answers.
# ponytail: the handful a program makes for itself; messages (mach_msg) are named and not modelled.
TRAPS: dict[int, tuple[str, int, Callable[[Process, list[Value]], Value] | None]] = {
    10: ("_kernelrpc_mach_vm_allocate_trap", 4, _allocate),
    12: ("_kernelrpc_mach_vm_deallocate_trap", 3, lambda _os, _args: KERN_SUCCESS),
    14: ("_kernelrpc_mach_vm_protect_trap", 5, lambda _os, _args: KERN_SUCCESS),
    26: ("mach_reply_port", 0, lambda _os, _args: REPLY),
    27: ("thread_self_trap", 0, lambda _os, _args: THREAD),
    28: ("task_self_trap", 0, lambda _os, _args: TASK),
    29: ("host_self_trap", 0, lambda _os, _args: HOST),
    31: ("mach_msg_trap", 7, None),
    89: ("mach_timebase_info_trap", 1, None),
}


class MacOS(Process):
    system = "macos"
    posix = True
    # The BSD calls keep their POSIX names, so the models written for Linux answer them.
    services = SERVICES

    def start(self, arguments: tuple[str, ...]) -> None:
        engine = self.engine
        if not self.x86:
            # Apple's ARM64 convention: variable arguments never travel in registers.
            # ponytail: the descriptor calls only; the printf family joins when a sample needs it.
            self.stacked = {"open": 2, "openat": 3, "fcntl": 2, "ioctl": 2}
        places = self.strings(STACK_TOP - 0x1000, arguments)
        vector = STACK_TOP - 0x1800
        self.words(vector, *places, 0, 0)
        sp = STACK_TOP - 0x2000
        self.words(sp, RETURNED)
        engine.reg_write(self.analysis.conventions.stack_pointer, sp)
        self.enter(self.entry, [len(arguments), vector, 0], RETURNED)
        self.goes = None
        # The page the kernel shares with every process, at the address the profile names.
        for address in getattr(self.abi, "fixed", {}):
            page = bytearray(0x1000)
            page[0:16] = b"commpage 64-bit\0"
            page[0x1E:0x20] = (13).to_bytes(2, "little")  # the page's version
            page[0x22] = 1  # processors
            shared = bytes(page)
            engine.map(
                address,
                0x1000,
                READ,
                "commpage",
                lambda at, size, base=address, shared=shared: shared[at - base :][:size],
            )

    def system_call(self) -> None:
        """A Mach trap is told from a BSD call by the number's class, then answered here."""
        engine, abi = self.engine, self.abi
        assert abi is not None
        number = engine.reg_read(abi.syscall_number)
        bits = 8 * self.word
        if number is None:
            return super().system_call()
        if number >> 24 == 1:
            trap = number & 0xFFFFFF  # x86-64: class 1 in the top byte
        elif number >> (bits - 1):
            trap = (1 << bits) - number  # AArch64: a negative number
        else:
            return super().system_call()
        name, count, model = TRAPS.get(trap, (f"mach_trap_{trap}", 0, None))
        taken = [engine.reg_read(register) for register in abi.syscall_arguments[:count]]
        result = None if model is None else model(self, taken)
        told = "nobody knows (no model)" if model is None else self.show(result)
        engine.emit(SYSTEM_CALL, f"{name}({', '.join(map(self.show, taken))}) = {told}")
        engine.reg_write(abi.syscall_result, result)
        return None
