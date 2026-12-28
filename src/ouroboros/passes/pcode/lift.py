"""What lifting asks of a program: where a call goes, whether it comes back, where a
computed jump leads, and which service a system call asks for.

Lifting turns one function of an analysed program into p-code. It is compiled
(`crates/ouro-ir/src/lift.rs`), and `lifted` in `heritage.py` runs it.
"""

from __future__ import annotations

from xdsl.dialects import func
from xdsl.dialects.builtin import IntAttr, ModuleOp
from xdsl.ir import Region

from ouroboros.analysis.flow import NORETURN_NAMES
from ouroboros.analysis.session import WINDOW, Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.dialects.pcode import AT
from ouroboros.sleigh.types import Varnode


def module_of(program: ProgramDB, entry: int, region: Region) -> ModuleOp:
    """A module that holds the function at `entry`, with `region` for its body."""
    function = program.function_at(entry)
    name = function.name if function is not None else f"FUN_{entry:08x}"
    body = func.FuncOp(name, ((), ()), region)
    body.attributes[AT] = IntAttr(entry)
    return ModuleOp([body])


# What a `CALLOTHER` stands for: the name the language declares or, for a raw system
# call, the service's name, the registers its arguments are in and that of its result.
Userop = str | tuple[str, list[Varnode], Varnode]


class Facts:
    """What lifting asks of a program."""

    __slots__ = ("abi", "language", "program")

    def __init__(self, analysis: Analysis) -> None:
        self.program = analysis.program
        self.language = analysis.language
        self.abi = analysis.abi

    def read(self, address: int) -> bytes:
        """The bytes to decode the instruction at `address` from."""
        return self.program.read(address, WINDOW)

    def callee(self, target: int) -> int | Varnode:
        """Where a call of `target` really goes: an address, or the register a stub jumps by."""
        hop = self.program.trampoline_at(target)
        if hop is None:
            return target
        if hop.final is not None:
            return hop.final
        found = self.language.register(hop.register) if hop.register else None
        # The stub jumps to whatever the caller left in this register.
        return target if found is None else Varnode(*found)

    def no_return(self, address: int, direct: int | None) -> bool:
        """Whether the call at `address` never comes back. `direct` is where it says it goes."""
        if direct is not None:
            callee = self.program.function_at(self.program.call_target(direct))
            return callee is not None and (callee.noreturn or callee.thunk in NORETURN_NAMES)
        slots = [x.target for x in self.program.xrefs_from(address) if x.kind == "slot"]
        return any(self.program.import_at(slot) in NORETURN_NAMES for slot in slots)

    def jumps(self, address: int) -> list[int]:
        """Where the computed jump at `address` is known to lead."""
        return [x.target for x in self.program.xrefs_from(address) if x.kind == "jump"]

    def userop(self, address: int, index: int, has_output: bool) -> Userop:
        """What the `CALLOTHER` at `address` stands for, which names the language's `index`.

        An interrupt that is a system call is the call of a service, not a lookup of a
        handler and a call of it.
        """
        name = self.language.userop_name(index)
        abi = self.abi
        number = self.program.service_at(address)
        if abi is None or name not in abi.syscall_userops or (has_output and number is None):
            return name
        build = self.program.meta("option.os_build", "")
        label = None if number is None else abi.syscall_name(number, build)
        if number is None or (label is None and "linux" in abi.systems):
            # Nobody could say which service, so the number is shown as it is: Linux has a
            # library function of this name that takes one.
            label, taken = "syscall", [abi.syscall_number]
        else:
            label = label or f"syscall_{number:#x}"
            taken = list(abi.syscall_arguments[: abi.syscall_arity(label)])
        result = self._register(abi.syscall_result)
        return label, [self._register(taken_in) for taken_in in taken], result

    def _register(self, name: str) -> Varnode:
        found = self.language.register(name)
        assert found is not None, name
        return Varnode(*found)
