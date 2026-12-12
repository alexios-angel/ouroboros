"""Names the kernel service each raw system call instruction asks for."""

from __future__ import annotations

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_analyzer
from ouroboros.emulation.vm import STOPPED, VM


def service_number(analysis: Analysis, address: int) -> int | None:
    """The service number in force at the system call at `address`, when it is a constant."""
    abi = analysis.abi
    row = analysis.program.execute(
        "SELECT start FROM blocks WHERE start <= ? AND ? < stop ORDER BY start DESC LIMIT 1",
        (address, address),
    ).fetchone()
    if abi is None or row is None:
        return None
    vm = VM(analysis)
    vm.budget = 512
    # ponytail: only the block the instruction is in is run, so a number set
    # in an earlier block is not found. The decompiler's constant propagation
    # sees further.
    if row[0] != address and (vm.run(row[0], {address}) != STOPPED or vm.pc != address):
        return None
    return vm.get_register(abi.syscall_number)


@register_analyzer
class Syscalls:
    name = "syscalls"
    priority = 50

    def seed(self, analysis: Analysis) -> None:
        analysis.schedule(self.name, 0)

    def run(self, analysis: Analysis, address: int) -> None:
        abi = analysis.abi
        program = analysis.program
        if abi is None:
            return
        for mnemonic in abi.syscall_mnemonics:
            found = [
                row[0]
                for row in program.execute(
                    "SELECT address FROM instructions WHERE text = ? OR text LIKE ?",
                    (mnemonic, mnemonic + " %"),
                )
            ]
            for site in found:
                number = service_number(analysis, site)
                if number is None:
                    continue
                name = abi.syscall_name(number) or "service"
                program.set_comment(site, f"{name} ({number})", "syscall")
