"""Notes which globals a function reads and writes, and how, and tells which are shared.

Decompiling a function records each access of a global: plain, atomic, or
made while holding a lock. Once every function is done, the functions each
thread can reach say which globals more than one thread touches. `ouro`
reports what it sees; it never says a program has no races.
"""

from __future__ import annotations

from dataclasses import dataclass

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import SSAValue

from ouroboros.abi.profiles import Profile
from ouroboros.core.registry import register_pass
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import AT, LoadOp, StoreOp, size_of
from ouroboros.passes.context import FunctionContext, body_of

ATOMIC = "atomic"
LOCK = "lock "
THREAD = "thread local"
UNGUARDED = "unguarded shared write"
STARTS = "starts a program"
IPC = "name shared between processes"
# The calls the atomics pass writes.
ATOMIC_CALLS = ("atomic_", "__sync_")


def _global(program: ProgramDB, value: SSAValue) -> high.SymbolOp | None:
    """The global `value` is the address of, if it is one the program can write."""
    owner = value.owner
    if not isinstance(owner, high.SymbolOp) or owner.text is not None:
        return None
    segment = program.segment_at(owner.address.data)
    return owner if segment is not None and segment.writable else None


def note_accesses(module: ModuleOp, context: FunctionContext) -> None:
    abi = context.analysis.abi
    program = context.analysis.program
    if not isinstance(abi, Profile):
        return
    found: set[tuple[int, int, int, str]] = set()
    unlocks = set(abi.locks.values())
    for block in body_of(module).blocks:
        # ponytail: a lock counts as held to the end of the block it is taken
        # in or to its unlock. Held across a branch, the access reads as unguarded.
        held: list[str] = []
        for op in block.ops:
            if isinstance(op, high.CallOp):
                callee = op.callee.data
                first = op.arguments[0].owner if op.arguments else None
                named = first.symbol.data if isinstance(first, high.SymbolOp) else None
                if callee in abi.locks and named is not None:
                    held.append(named)
                elif callee in unlocks and named in held:
                    held.remove(named)
                elif callee.startswith(ATOMIC_CALLS) and op.arguments and op.results:
                    place = _global(program, op.arguments[0])
                    if place is not None:
                        size = size_of(op.arguments[-1])
                        found.add((place.address.data, size, 1, ATOMIC))
                elif callee in abi.starters and isinstance(first, high.SymbolOp) and first.text:
                    at = op.attributes.get(AT)
                    where = getattr(at, "data", context.entry)
                    context.notes.setdefault("findings", []).append(
                        (where, STARTS, first.text.data)
                    )
                elif callee in abi.ipc and len(op.arguments) > abi.ipc[callee]:
                    name = op.arguments[abi.ipc[callee]].owner
                    if isinstance(name, high.SymbolOp) and name.text:
                        at = op.attributes.get(AT)
                        where = getattr(at, "data", context.entry)
                        context.notes.setdefault("findings", []).append(
                            (where, IPC, name.text.data)
                        )
            elif isinstance(op, LoadOp | StoreOp):
                place = _global(program, op.address)
                if place is None:
                    continue
                write = isinstance(op, StoreOp)
                size = size_of(op.value if isinstance(op, StoreOp) else op.result)
                how = LOCK + held[0] if held else ""
                found.add((place.address.data, size, int(write), how))
    for _, offset, size in context.notes.get("thread_locals", ()):
        found.add((offset, size, 0, THREAD))
    context.notes["accesses"] = sorted(found)


@register_pass
class Shared:
    name = "shared"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        note_accesses(module, context)


@dataclass(slots=True)
class Global:
    """What is known about one global of a program that has more than one thread."""

    address: int
    name: str
    size: int
    # "thread local", "atomic", "lock <name>", or empty when nothing guards its writes.
    guard: str
    # The roots that reach it, by name.
    roots: list[str]
    # Functions that read it without the lock its writers hold.
    loose: list[str]

    def declaration(self, thread_local: str = "_Thread_local") -> str:
        """How C declares it; `thread_local` is that word as the asked-for version spells it."""
        kind = f"uint{8 * self.size}_t"
        if self.guard == THREAD:
            return f"{thread_local} {kind} {self.name};"
        shared = f"shared by {', '.join(self.roots)}"
        if self.guard == ATOMIC:
            return f"_Atomic {kind} {self.name}; /* {shared} */"
        if self.guard.startswith(LOCK):
            note = f"; read without it in {', '.join(self.loose)}" if self.loose else ""
            return f"{kind} {self.name}; /* {shared}; guarded by {self.guard[len(LOCK) :]}{note} */"
        return f"volatile {kind} {self.name}; /* {shared}; written without a lock */"


def _reach(program: ProgramDB, entry: int) -> set[int]:
    """The functions that can run once the one at `entry` does."""
    seen = {entry}
    work = [entry]
    while work:
        rows = program.execute(
            "SELECT DISTINCT xrefs.target FROM xrefs JOIN blocks"
            " ON xrefs.source >= blocks.start AND xrefs.source < blocks.stop"
            " WHERE blocks.function = ? AND xrefs.kind IN ('call', 'tailcall')",
            (work.pop(),),
        ).fetchall()
        for (callee,) in rows:
            if callee not in seen and program.function_at(callee) is not None:
                seen.add(callee)
                work.append(callee)
    return seen


def shared_globals(program: ProgramDB) -> list[Global]:
    """The thread-local variables, and the globals more than one thread of control touches."""

    def name_of(entry: int) -> str:
        function = program.function_at(entry)
        return function.name if function is not None else f"{entry:#x}"

    rows = program.execute(
        "SELECT function, address, size, write, how FROM accesses ORDER BY address, function"
    ).fetchall()
    found: list[Global] = []
    for offset in sorted({row[1] for row in rows if row[4] == THREAD}):
        known = program.thread_local_at(offset)
        size = max(row[2] for row in rows if row[1] == offset and row[4] == THREAD)
        found.append(Global(offset, known[0] if known else f"tls_{offset:x}", size, THREAD, [], []))
    started = program.execute("SELECT function, kind FROM roots ORDER BY site").fetchall()
    if not started:
        return found
    main = program.function_named("main")
    first = main.entry if main is not None else program.meta("entry")
    # Each start is a thread of its own, also when two start in the same function.
    roots = [(first, "main"), *((function, name_of(function)) for function, _ in started)]
    reach = {entry: _reach(program, entry) for entry in {entry for entry, _ in roots}}
    for address in sorted({row[1] for row in rows if row[4] != THREAD}):
        uses = [row for row in rows if row[1] == address and row[4] != THREAD]
        users = {row[0] for row in uses}
        writers = {row[0] for row in uses if row[3]}
        touching = [name for entry, name in roots if reach[entry] & users]
        writing = [name for entry, name in roots if reach[entry] & writers]
        if len(touching) < 2 or not writing:
            continue
        ways = {row[4] for row in uses if row[3]}
        guard = ways.pop() if len(ways) == 1 else ""
        loose = (
            sorted({name_of(row[0]) for row in uses if not row[3] and row[4] != guard})
            if guard.startswith(LOCK)
            else []
        )
        size = max(row[2] for row in uses)
        name = program.name_at(address) or f"DAT_{address:08x}"
        found.append(Global(address, name, size, guard, list(dict.fromkeys(touching)), loose))
    return found


def report_unguarded(program: ProgramDB) -> None:
    """Record a finding for each shared global written with no lock and no atomic operation."""
    program.execute("DELETE FROM findings WHERE kind = ?", (UNGUARDED,))
    for place in shared_globals(program):
        if not place.guard:
            detail = f"{place.name}, reached from {', '.join(place.roots)}"
            program.add_finding(place.address, UNGUARDED, detail)
