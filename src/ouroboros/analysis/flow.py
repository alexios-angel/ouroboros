"""Finds the body of each function, and which functions never return.

A function's body is everything reachable from its entry without following a
call. A jump that lands on another function's entry is a tail call: the other
function returns on this one's behalf. A function with no way to return
(every path ends in a call to `exit`, say) is marked so that its callers know
control does not come back.
"""

from __future__ import annotations

from itertools import islice

from ouroboros.abi import mangled
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_analyzer
from ouroboros.db.program import HIGHEST, InstructionRow, ProgramDB, Xref
from ouroboros.emulation.vm import INDIRECT, VM

# Library functions that do not return to their caller.
NORETURN_NAMES = frozenset({
    "exit", "_exit", "_Exit", "abort", "__assert_fail", "__assert_rtn", "__stack_chk_fail",
    "__cxa_throw", "__cxa_rethrow", "_Unwind_Resume", "longjmp", "siglongjmp", "__longjmp_chk",
    "quick_exit", "err", "errx", "verr", "verrx", "__libc_fatal", "__fortify_fail",
    "__chk_fail", "pthread_exit", "ExitProcess", "ExitThread", "TerminateProcess",
    "FatalExit", "RaiseFailFastException", "__fastfail", "_CxxThrowException", "_invoke_watson",
    "__libc_start_main",
})  # fmt: skip

# An import read by the emulator comes back as its slot's address with this tag on top.
IMPORT_TAG_SHIFT = 4
# The most instructions read at once from a function's entry on.
NEAR = 4096


def never_returns(name: str | None) -> bool:
    """Whether a library function is known not to return, by its plain or its mangled name."""
    return name in NORETURN_NAMES or mangled.never_returns(name or "")


def comes_back(program: ProgramDB, name: str) -> bool:
    """Whether a call of a function by its name returns to the caller. One of the program's
    own goes by what was found of it, whatever a library's function of that name does."""
    function = program.function_named(name)
    if function is not None and (function.noreturn or not function.thunk):
        return not function.noreturn
    return not never_returns(name)


def import_tag(pointer_size: int) -> int:
    return 0xF << (8 * pointer_size - IMPORT_TAG_SHIFT)


class ImportVM(VM):
    """A machine in which reading an import slot gives a value that names the slot. A program
    can have hundreds of thousands of them, so nobody looks for one before it is read."""

    __slots__ = ()

    def read_memory(self, address: int, size: int) -> int | None:
        is_slot = size == self.analysis.pointer_size and address <= HIGHEST
        is_slot = is_slot and self.analysis.program.import_at(address) is not None
        if is_slot and not self._memory_byte(address)[0]:
            return import_tag(size) | address
        return super().read_memory(address, size)


def imported_name(analysis: Analysis, value: int | None) -> str | None:
    """The import a value from an `ImportVM` stands for, if it is one."""
    tag = import_tag(analysis.pointer_size)
    if value is None or value & tag != tag:
        return None
    return analysis.program.import_at(value & ~tag)


def thunk_target(analysis: Analysis, entry: int) -> str | None:
    """The import a function jumps straight to, for a stub that does nothing else. One that
    sets an argument or stores something first is a function that ends in a call."""
    vm = ImportVM(analysis)
    vm.budget = 64
    prototype = analysis.conventions.default
    passed = (*prototype.integer_arguments, *prototype.float_arguments)
    given = {name: mark for mark, name in enumerate(passed, 1) if analysis.language.register(name)}
    for name, mark in given.items():
        vm.set_register(name, mark)
    stored: list[int] = []
    vm.on_store = lambda _, address, length: stored.append(address)
    if vm.run(entry) != INDIRECT or stored:
        return None
    name = imported_name(analysis, vm.target)
    if name == "__cxa_atexit" and [vm.get_register(one) for one in [*given][:2]] == [1, 0]:
        # Each program has a copy of `atexit`, which adds which program it is.
        return "atexit"
    if any(vm.get_register(name) != mark for name, mark in given.items()):
        return None
    return name


def function_containing(analysis: Analysis, address: int) -> int | None:
    row = analysis.program.execute(
        "SELECT function, stop FROM blocks WHERE start <= ? ORDER BY start DESC LIMIT 1", (address,)
    ).fetchone()
    return row[0] if row is not None and address < row[1] else None


class _Near:
    """The instructions from a function's entry up to the next function, and the
    references made from them, read in one go: the walk of a function asks of nearly
    every one. Whatever lies outside them is asked of the file when it is wanted."""

    __slots__ = ("entry", "following", "high", "program", "refs", "rows")

    def __init__(self, program: ProgramDB, entry: int) -> None:
        self.program, self.entry = program, entry
        # Where the next function begins. None begins between.
        (self.following,) = program.execute(
            "SELECT min(entry) FROM functions WHERE entry > ?", (entry,)
        ).fetchone()
        rows = list(islice(program.instructions(entry, self.following), NEAR))
        self.rows = {row.address: row for row in rows}
        # Every instruction from the entry up to here is in `rows`.
        self.high = rows[-1].address + 1 if rows else entry
        self.refs: dict[int, list[Xref]] = {}
        for xref in program.xrefs_within(entry, self.high):
            self.refs.setdefault(xref.source, []).append(xref)

    def row(self, address: int) -> InstructionRow | None:
        if self.entry <= address < self.high:
            return self.rows.get(address)
        return self.program.instruction_at(address)

    def xrefs(self, address: int) -> list[Xref]:
        """The references made from `address`, in the order of their targets."""
        if self.entry <= address < self.high:
            return self.refs.get(address, [])
        return list(self.program.xrefs_from(address))

    def starts_function(self, address: int) -> bool:
        if address in (self.entry, self.following):
            return True
        if self.entry < address and (self.following is None or address < self.following):
            return False
        return self.program.function_at(address) is not None


@register_analyzer
class FunctionAnalyzer:
    """Works out the blocks of one function and whether it returns."""

    name = "function"
    priority = 20

    def seed(self, analysis: Analysis) -> None:
        pass

    def run(self, analysis: Analysis, entry: int) -> None:
        program = analysis.program
        function = program.function_at(entry)
        if function is None or program.instruction_at(entry) is None:
            return
        thunk = thunk_target(analysis, entry)
        if thunk is not None and function.thunk != thunk:
            program.set_function(entry, thunk=thunk)
            # A mangled import goes by its identifier, and what has a name of its own by that.
            shown = program.meta(f"cname.{thunk}", thunk)
            if function.name != shown and not program.symbols_at(entry):
                program.rename_function(entry, shown)

        hop = program.trampoline_at(entry)
        retpoline = hop is not None and hop.kind == "retpoline"
        # Each instruction of the body, by its address.
        body: dict[int, InstructionRow] = {}
        leaders = {entry}
        returns = thunk is not None and not never_returns(thunk)
        near = _Near(program, entry)
        work = [entry]
        while work:
            address = work.pop()
            while address not in body:
                row = near.row(address)
                if row is None:
                    # Code that was never decoded: assume the function can return.
                    returns = True
                    break
                body[address] = row
                xrefs = near.xrefs(address)
                targets = {x.kind: x.target for x in xrefs}
                jumps = [x.target for x in xrefs if x.kind == "jump"]
                for target in jumps:
                    callee = (
                        program.function_at(target)
                        if target != entry and near.starts_function(target)
                        else None
                    )
                    if callee is not None:
                        program.add_xref(address, target, "tailcall")
                        returns = returns or not callee.noreturn
                    else:
                        leaders.add(target)
                        work.append(target)
                if "r" in row.flow:
                    returns = True
                if "J" in row.flow and not jumps and thunk is None:
                    # A computed jump nobody resolved may go anywhere.
                    returns = True
                stops = not row.fallthrough
                if "c" in row.flow and "call" in targets:
                    if retpoline:
                        # What it calls is a piece of its own, which returns for it.
                        program.remove_function(targets["call"])
                        leaders.add(targets["call"])
                        work.append(targets["call"])
                    callee = program.function_at(targets["call"])
                    stops = stops or (callee is not None and callee.noreturn)
                if "C" in row.flow and "slot" in targets:
                    stops = stops or never_returns(program.import_at(targets["slot"]))
                if stops:
                    break
                address += row.length
                if near.starts_function(address):
                    # Running into the next function is not part of this one. It
                    # happens after a call that turns out never to return.
                    break
                if jumps:
                    leaders.add(address)

        self._blocks(analysis, entry, body, leaders)
        analysis.schedule("sweep", 0)
        analysis.schedule("trampolines", entry)
        # A runtime's own panic and throw helpers are known by name.
        written = program.meta(f"mangled.{function.name}")
        noreturn = not returns or (written is not None and mangled.never_returns(written))
        if noreturn != function.noreturn:
            program.set_function(entry, noreturn=noreturn)
            # Callers were analysed on the old answer.
            for xref in program.xrefs_to(entry):
                caller = function_containing(analysis, xref.source)
                if caller is not None and caller != entry:
                    analysis.schedule(self.name, caller)

    def _blocks(
        self, analysis: Analysis, entry: int, body: dict[int, InstructionRow], leaders: set[int]
    ) -> None:
        """Stores the runs of instructions of a body that are entered at their first alone."""
        analysis.program.execute("DELETE FROM blocks WHERE function = ?", (entry,))
        start = None
        previous = None
        for address, row in sorted(body.items()):
            enters = address in leaders or address != previous
            if start is not None and enters:
                self._block(analysis, start, previous, entry)
            if start is None or enters:
                start = address
            previous = address + row.length
            if not row.fallthrough or "b" in row.flow or "j" in row.flow:
                self._block(analysis, start, previous, entry)
                start = None
        if start is not None:
            self._block(analysis, start, previous, entry)

    def _block(self, analysis: Analysis, start: int, stop: int | None, function: int) -> None:
        analysis.program.execute(
            "INSERT OR IGNORE INTO blocks VALUES (?, ?, ?)", (start, stop, function)
        )


def _uncovered(analysis: Analysis) -> list[int]:
    """Instruction addresses that lie in no block.

    A block is a half-open range [start, stop); an address is covered when
    some block holds it. Both tables arrive ordered by their key (instructions
    by address, blocks by start), so one merge pass over the two finds the
    uncovered addresses in time linear in their sizes, where the old
    per-instruction search of every block was quadratic. The furthest stop
    among the blocks that start at or before the address is what decides
    coverage, which stays right when blocks overlap, as they can before the
    sweep has run.
    """
    program = analysis.program
    blocks = program.execute("SELECT start, stop FROM blocks ORDER BY start")
    pending: tuple[int, int] | None = next(blocks, None)
    reach = -1
    orphans: list[int] = []
    for (address,) in program.execute("SELECT address FROM instructions ORDER BY address"):
        while pending is not None and pending[0] <= address:
            reach = max(reach, pending[1])
            pending = next(blocks, None)
        if address >= reach:
            orphans.append(address)
    return orphans


@register_analyzer
class Sweep:
    """Removes what was decoded by mistake.

    The disassembler carries on after every call, because it cannot know yet
    that `abort` does not return. Once function bodies are known, anything
    outside all of them was reached only that way and is not code: it goes,
    with its references, and so do functions that only it called.
    """

    name = "sweep"
    priority = 25

    def seed(self, analysis: Analysis) -> None:
        analysis.schedule(self.name, 0)

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        while True:
            orphans = _uncovered(analysis)
            for orphan in orphans:
                program.execute("DELETE FROM instructions WHERE address = ?", (orphan,))
                program.execute("DELETE FROM xrefs WHERE source = ?", (orphan,))
            unused = [
                row[0]
                for row in program.execute(
                    "SELECT entry FROM functions AS f WHERE"
                    " NOT EXISTS (SELECT 1 FROM entries WHERE address = f.entry) AND"
                    " NOT EXISTS (SELECT 1 FROM xrefs WHERE target = f.entry) AND"
                    # Where the loader says the program starts, an entry point or not.
                    " f.entry IS NOT ?",
                    (program.meta("entry"),),
                )
            ]
            for entry in unused:
                program.execute("DELETE FROM functions WHERE entry = ?", (entry,))
                program.execute("DELETE FROM blocks WHERE function = ?", (entry,))
            if not orphans and not unused:
                return
