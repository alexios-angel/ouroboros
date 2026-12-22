"""Finds functions whose only job is to pass control somewhere else.

A small function is run in the bounded emulator from its entry, with a mark
in every register a caller may have set. It is a trampoline when the run
leaves the function having changed no argument, no register a callee must
keep, and no memory but its own stack slot. Where it left to says what kind:

- `jump`: a direct jump to another function;
- `computed`: a jump to an address built in a register;
- `pushed`: a return to an address the function pushed;
- `register`, `retpoline`: a jump, or a return, to whatever the caller left
  in a register, so a call of it is an indirect call through that register;
- `import`: a jump through an import's slot, which flow analysis names.

A call of a trampoline is lifted as a call of where the chain of them ends.
The trampoline itself is kept in the `trampolines` table and reported as a
finding, and a function that starts by jumping out of the program's own code
is reported as detoured.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from ouroboros.analysis.flow import import_vm, imported_name
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_analyzer
from ouroboros.emulation.vm import CALLED, INDIRECT, RETURNED, STOPPED, VM
from ouroboros.sleigh.types import RawPcodeOp

# Steps the emulator may take, and the most bytes a trampoline's body may have.
BUDGET = 64
SMALL = 64
# How many trampolines may follow one another before the chain is given up.
CHAIN_LIMIT = 16
# How far below its entry stack pointer a trampoline may write.
OWN_STACK = 256
# Registers that hold where to return to, which no caller sets as an argument.
LINK_REGISTERS = frozenset({"x30", "lr"})

TRAMPOLINE = "trampoline"
RING = "trampoline ring"
DETOUR = "detoured function"

IMPORT, DETOURED = "import", "detour"
THROUGH_REGISTER = ("register", "retpoline")


@dataclass(slots=True, frozen=True)
class Hop:
    """Where one trampoline goes next: an address, or the register it jumps through."""

    kind: str
    target: int | None = None
    register: str = ""


def classify(analysis: Analysis, entry: int) -> Hop | None:
    """What kind of trampoline the function at `entry` is, or None when it is not one."""
    program = analysis.program
    language = analysis.language
    conventions = analysis.conventions
    prototype = conventions.default
    size = analysis.pointer_size
    top = 8 * size - 16
    stack = (0x7E55 << top) + 0x8000

    vm = import_vm(analysis)
    vm.budget = BUDGET
    # Each register a caller or the function could care about starts with a
    # value of its own, so that it shows when one was changed or jumped to.
    kept = {*prototype.integer_arguments, *prototype.float_arguments, *prototype.unaffected}
    expected: dict[str, int] = {}
    marks: dict[int, str] = {}
    names = sorted((kept | prototype.killed_by_call) - LINK_REGISTERS)
    for index, name in enumerate(names):
        found = language.register(name)
        if found is None or name == conventions.stack_pointer:
            continue
        mark = ((0x7E57 << top) + ((index + 1) << 8)) & ((1 << (8 * found[2])) - 1)
        vm.set_register(name, mark)
        if name in kept:
            expected[name] = mark
        if found[2] == size:
            marks[mark] = name
    vm.set_register(conventions.stack_pointer, stack)

    # Anything the run does that a caller could notice ends the question.
    noticed: list[str] = []

    def stored(_: VM, address: int, length: int) -> None:
        if not (stack - OWN_STACK <= address and address + length <= stack):
            noticed.append("store")

    def userop(_: VM, op: RawPcodeOp) -> None:
        noticed.append("userop")

    # The run stops where it enters another function or leaves the code.
    inside = {entry}
    previous = entry
    left: int | None = None
    left_from = entry

    def leaving(_: VM, pc: int) -> bool | None:
        nonlocal previous, left, left_from
        came_from, previous = previous, pc
        if pc in inside:
            return None
        if _is_code(analysis, pc) and program.function_at(pc) is None:
            return None
        row = program.instruction_at(came_from)
        # Running off the end into the next function is not a jump to it.
        if row is None or not row.fallthrough or came_from + row.length != pc:
            left, left_from = pc, came_from
        return False

    vm.pre.append(leaving)
    vm.on_store = stored
    vm.on_callother = userop
    result = vm.run(entry)
    first = program.instruction_at(entry)
    if (
        result == CALLED
        and vm.pc == entry
        and first is not None
        and prototype.extra_pop == size
        and vm.target is not None
        and entry < vm.target <= entry + SMALL
    ):
        # A retpoline calls a few bytes ahead and replaces the return address
        # that call pushed. The call is followed as the processor would.
        callee = vm.target
        vm.set_register(conventions.stack_pointer, stack - size)
        vm.write_memory(stack - size, size, entry + first.length)
        inside.add(callee)
        previous = callee
        result = vm.run(callee)

    if noticed or vm.get_register(conventions.stack_pointer) != stack:
        return None
    if any(vm.get_register(name) != mark for name, mark in expected.items()):
        return None
    if result == STOPPED and left is not None:
        kind, target = "jump", left
    elif result in (INDIRECT, RETURNED) and vm.target is not None:
        target, left_from = vm.target, vm.pc
        if imported_name(analysis, target) is not None:
            return Hop(IMPORT)
        if target in marks:
            return Hop("retpoline" if result == RETURNED else "register", register=marks[target])
        if target >> top in (0x7E55, 0x7E57):
            # An address worked out from a mark or from the stack is not a constant.
            return None
        kind = "pushed" if result == RETURNED else "computed"
    else:
        return None
    if not _is_code(analysis, target):
        # Only a function that jumps away before doing anything is a detour.
        return Hop(DETOURED, target) if left_from == entry else None
    return Hop(kind, target)


def _is_code(analysis: Analysis, address: int) -> bool:
    """Whether `address` is in the program's own code, as it is in the file or as unpacked."""
    program = analysis.program
    segment = program.segment_at(address)
    if segment is None:
        return False
    return (segment.executable and not segment.writable) or program.is_recovered(address)


def link(analysis: Analysis) -> None:
    """Follow every trampoline to where its chain ends, and store that.

    A chain that comes back to itself, or is longer than the limit, ends
    nowhere: it is reported, and its functions are printed as they are. So is
    a function the program names that ends in a plain jump: its author wrote
    it as a function, and it stays one.
    """
    program = analysis.program
    rows = {
        entry: Hop(kind, target, register)
        for entry, kind, target, register in program.execute(
            "SELECT entry, kind, target, register FROM trampolines ORDER BY entry"
        )
    }
    program.execute("DELETE FROM findings WHERE kind IN (?, ?)", (TRAMPOLINE, RING))
    for entry, first in rows.items():
        function = program.function_at(entry)
        if first.kind == IMPORT or function is None:
            continue
        chain: list[int] = [entry]
        hop = first
        ring = False
        while (target := hop.target) is not None and target in rows:
            if rows[target].kind == IMPORT:
                break
            if target in chain or len(chain) >= CHAIN_LIMIT:
                ring = True
                break
            chain.append(target)
            hop = rows[target]
        ends_at = program.function_at(hop.target) if hop.target is not None else None
        if ends_at is not None and not ring:
            chain.append(ends_at.entry)
        named = first.kind == "jump" and bool(program.symbols_at(entry))
        final, register, thunk = None, first.register, None
        if ring:
            program.add_finding(entry, RING, "goes round: " + _path(analysis, chain))
        elif named:
            pass
        elif ends_at is not None:
            final, thunk = ends_at.entry, ends_at.name
            # Whoever orders functions by what they call sees where this one ends.
            program.add_xref(entry, final, "tailcall")
        elif hop.kind in THROUGH_REGISTER:
            register, thunk = hop.register, f"*{hop.register}"
        program.execute(
            "UPDATE trampolines SET final = ?, register = ?, chain = ? WHERE entry = ?",
            (final, register, json.dumps(chain), entry),
        )
        if function.thunk != thunk:
            program.set_function(entry, thunk=thunk)
        if not ring and (named or thunk is not None):
            where = f"through {hop.register}" if ends_at is None else f"to {ends_at.name}"
            kept = ", and is kept as a function" if named else ""
            program.add_finding(entry, TRAMPOLINE, f"{first.kind}: passes control on {where}{kept}")


def _path(analysis: Analysis, chain: list[int]) -> str:
    names = [f.name if (f := analysis.program.function_at(a)) else f"{a:#x}" for a in chain]
    return " -> ".join(names)


@register_analyzer
class Trampolines:
    """Decides whether one function is a trampoline, after its body is known."""

    name = "trampolines"
    # Before the sweep, which removes the code after a call that does not come back.
    priority = 24

    def seed(self, analysis: Analysis) -> None:
        pass

    def run(self, analysis: Analysis, entry: int) -> None:
        program = analysis.program
        function = program.function_at(entry)
        known = program.trampoline_at(entry)
        hop = None
        if function is not None:
            (size,) = program.execute(
                "SELECT sum(stop - start) FROM blocks WHERE function = ?", (entry,)
            ).fetchone()
            if size is not None and size <= SMALL:
                hop = classify(analysis, entry)
        if hop is not None and hop.kind == DETOURED:
            assert hop.target is not None
            program.add_finding(entry, DETOUR, f"starts with a jump to {hop.target:#x}")
            hop = None
        if hop is None:
            if known is None:
                return
            program.execute("DELETE FROM trampolines WHERE entry = ?", (entry,))
            if function is not None and known.kind != IMPORT:
                program.set_function(entry, thunk=None)
        else:
            program.execute(
                "INSERT OR REPLACE INTO trampolines (entry, kind, target, register)"
                " VALUES (?, ?, ?, ?)",
                (entry, hop.kind, hop.target, hop.register),
            )
            if hop.kind == "retpoline" and function is not None and function.noreturn:
                # All its body showed is the loop that holds a processor which guesses wrong.
                analysis.schedule("function", entry)
        link(analysis)
