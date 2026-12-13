"""Names the kernel service each raw system call instruction asks for."""

from __future__ import annotations

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_analyzer
from ouroboros.emulation.vm import STOPPED, VM

RAW_CALL = "raw system call"
UNKNOWN_SERVICE = "unknown service number"
MODE_SWITCH = "processor mode switch"


def service_number(analysis: Analysis, address: int) -> int | None:
    """The service number in force at the system call at `address`, when it is a constant."""
    abi = analysis.abi
    row = analysis.program.execute(
        "SELECT start FROM blocks WHERE start <= ? AND ? < stop ORDER BY start DESC LIMIT 1",
        (address, address),
    ).fetchone()
    if abi is None or row is None:
        return None
    # ponytail: only the block the instruction is in is run, so a number set
    # in an earlier block is not found. The decompiler's constant propagation
    # sees further.
    vm = VM(analysis)
    vm.budget = 512
    start = row[0]
    while start != address:
        if vm.run(start, {address}) == STOPPED and vm.pc == address:
            break
        # The run ended early, at a call or another system call. It gives its
        # answer in the register the number goes in, so that is unknown now;
        # the other registers a system call keeps. Go on after it.
        after = analysis.program.execute(
            "SELECT min(address) FROM instructions WHERE address > ? AND address <= ?",
            (max(vm.pc, start), address),
        ).fetchone()[0]
        if after is None:
            return None
        vm.set_register(abi.syscall_number, None)
        start = after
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
                    program.add_finding(site, UNKNOWN_SERVICE, "the number is not a constant")
                    continue
                program.set_service(site, number)
                name = abi.syscall_name(number, program.meta("option.os_build", ""))
                note = abi.syscall_note(number)
                detail = f"{name or 'service'} ({number:#x})" + (f", {note}" if note else "")
                program.set_comment(site, f"{name or 'service'} ({number})", "syscall")
                program.add_finding(site, RAW_CALL if name else UNKNOWN_SERVICE, detail)
        for site, text in program.execute(
            "SELECT address, text FROM instructions WHERE text LIKE 'JMPF %' "
            "OR text LIKE 'CALLF %' OR text = 'RETF' OR text LIKE 'RETF %'"
        ).fetchall():
            # ponytail: reported only. Decoding the far side in the other mode
            # needs a second language loaded for the same program.
            program.add_finding(site, MODE_SWITCH, text)
