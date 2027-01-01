"""The program that the C is of, and the new code beside it."""

from __future__ import annotations

import operator
import re
from collections import Counter
from collections.abc import Iterator, Sequence
from functools import cache
from itertools import chain
from pathlib import Path
from typing import Any

from ouroboros.abi.libraries import interfaces
from ouroboros.abi.syscalls import ARITY, LINUX_X86_64, sysv
from ouroboros.analysis import flow
from ouroboros.core.io import BinaryBuffer
from ouroboros.core.languages import LANGUAGES
from ouroboros.db.program import ProgramDB, Segment
from ouroboros.loaders.elf import Elf

from .listing import ANOTHER, QUESTIONS, TESTED, NotToldError

PAGE = 0x1000
# Where things are that the program does not have. It lies far below them.
NEW = 0x6000_0000_0000
CALLED = 0x6100_0000_0000
# A database holds no number above this one, and no program an address.
HIGHEST = (1 << 63) - 1
# Each thing that is called has so many bytes in the place that `CALLED` starts.
STRIDE = 16

# Who is called where the code asks the system itself for something: this one with a number
# first, or the service by its name with this before it. A library's function of the same name
# is another one: that gives back -1 where the system gives the number of what went wrong.
SERVICE, KERNEL = "syscall", "sys_"
# What a linker writes beside the place of a slot that is for the best of several functions, and
# before the place of the function that says which that is (`R_X86_64_IRELATIVE`).
CHOSEN = (37).to_bytes(8, "little")
# What a linker writes for what somebody else may have: a jump to the address in a slot, maybe
# behind a mark that jumps may lead there and before a prefix that keeps the bounds of arrays.
STUB = re.compile(rb"(?:\xf3\x0f\x1e\xfa)?\xf2?\xff\x25(.{4})", re.DOTALL)
# What nobody comes back from.
NEVER = {"abort", "exit", "_exit", "longjmp", "__longjmp", "__stack_chk_fail", "__assert_fail"}
NEVER |= {"sys_exit", "sys_exit_group", "invalidInstructionException"}
# Where a block leads to, by a jump and by going on behind it.
LEADS_TO = """
SELECT target FROM xrefs WHERE source >= ?1 AND source < ?2 AND kind = 'jump'
UNION SELECT ?2 FROM instructions
WHERE address >= ?1 AND address < ?2 AND address + length = ?2 AND fallthrough"""
# How much of a text is looked at.
TEXT = 256
# What the numbers in an ELF file stand for: kinds of sections, and what one is for.
SYMBOLS, RELOCATIONS, EMPTY, IN_MEMORY, IS_CODE = 2, 4, 8, 2, 4
# How many bytes each kind of relocation fills in, and whether it counts from there.
WIDTHS = {1: (8, False), 2: (4, True), 4: (4, True), 10: (4, False), 11: (4, False), 24: (8, True)}


def address_in(name: str) -> int | None:
    """The address that a name made from one has, such as `FUN_00101020`."""
    prefix, _, digits = name.partition("_")
    made = prefix in ("FUN", "DAT") and digits and not digits.strip("0123456789abcdef")
    return int(digits, 16) if made else None


@cache
def services() -> dict[int, tuple[str, int | None]]:
    """The services of the system by their numbers: what each is called, and how much it takes.
    Where `ouro` does not know that, the library's function of the same name says it. For what
    neither knows it is None."""
    found: dict[int, tuple[str, int | None]] = {}
    found |= {number: (name, ARITY[name]) for number, name in LINUX_X86_64.items()}
    for name, numbers in sysv()["calls"].items():
        header = interfaces().functions.get(name)
        says = len(header.takes) if header and not header.variadic else None
        if "linux" in numbers:
            found.setdefault(numbers["linux"], (name, says))
    return found


def chosen_in(data: bytes) -> Iterator[tuple[int, int]]:
    """What comes before and behind each `CHOSEN` in some data."""
    at = data.find(CHOSEN)
    while at >= 0:
        before, behind = data[max(at - 8, 0) : at], data[at + 8 : at + 16]
        yield int.from_bytes(before, "little"), int.from_bytes(behind, "little")
        at = data.find(CHOSEN, at + 1)


def signed(number: int) -> int:
    """What a number of 128 bits is if its highest bit is its sign."""
    return number - (number >> 127 << 128)


def divided(one: int, other: int) -> int:
    """The quotient of two numbers with a sign, cut towards zero as a machine does it."""
    one, other = signed(one), signed(other)
    whole = abs(one) // abs(other)
    return (whole if (one < 0) == (other < 0) else -whole) & (1 << 128) - 1


# What a compiler calls to divide numbers of 128 bits.
DIVISIONS = {
    "__udivti3": operator.floordiv,
    "__umodti3": operator.mod,
    "__divti3": divided,
    "__modti3": lambda one, other: one - divided(one, other) * other & (1 << 128) - 1,
}
COPIES = ["memcpy", "memmove", "memset"]
# Who calls one of these says how much room there is. If that is too little, it ends the program.
CHECKED = [f"__{name}_chk" for name in COPIES]
DONE_HERE = [*DIVISIONS, *COPIES, *CHECKED]


class Program:
    """What is known of the program: its memory, and who is where in it."""

    def __init__(self, project: Path) -> None:
        self.db = ProgramDB(project)
        self.segments = self.db.segments()
        slots = [(slot, name) for slot, name, _library in self.db.imports()]
        # What the program takes from libraries, each at a place of its own.
        self.imports = sorted({name for _slot, name in slots})
        places = {name: CALLED + STRIDE * at for at, name in enumerate(self.imports)}
        # Where the program looks for each, which the system would fill in.
        self.slots = {slot: places[name] for slot, name in slots}
        fitting = LANGUAGES["c"].fitting
        symbols = self.db.execute("SELECT name, address FROM symbols")
        functions = self.db.execute("SELECT name, entry FROM functions WHERE name NOT LIKE 'FUN%'")
        named = [(fitting(name), address) for name, address in [*symbols, *functions]]
        named.sort(key=operator.itemgetter(1), reverse=True)
        self.places = dict(named) | places
        # Of several with one name, C may call all but the first with the address behind it.
        self.behind = {f"{name}_{address:x}": address for name, address in named}
        # If it does not, it cannot say which it means: all are the first.
        self.first = {address: self.places[name] for name, address in named}
        # The slot that each stub jumps through to what is chosen when the program starts.
        self.stubs: dict[int, int] = {}
        for name, stub, slot in self._chosen():
            self.places[fitting(name)] = stub
            self.stubs[stub] = slot
        # Where a call of each address leads, for those that were asked about.
        self.led: dict[int, int] = {}
        # Who has each name in the C that was asked about: a large function asks it for every call.
        self.holders: dict[str, str | int] = {}
        # What the program has no code for and the C may call all the same.
        self.known = {self.plain_name(name) for name in self.imports}
        self.known |= {SERVICE, *ANOTHER, *DONE_HERE, *QUESTIONS}
        self.known |= {f"{KERNEL}{name}" for name, _count in services().values()}
        self.known |= {another.plain for another in ANOTHER.values()}
        # How often in a row a function did the same though something else was passed, by who
        # called it, by the function, and by each place that was in.
        self.ignored = Counter[tuple[int, int, int]]()
        # Where the code of a function is, for those that were asked about.
        self.owned: dict[int, list[tuple[int, int]]] = {}
        # Where the C has functions, if that is known.
        self.written: frozenset[int | None] | None = None
        # Which functions change nothing, and which give nothing back, for those that were asked
        # about.
        self.harmless: dict[str | int, bool] = {}
        self.silent: dict[str | int, bool] = {}
        # And which clear what is above the 32 bits that they give back.
        self.short: dict[str | int, bool] = {}
        # In which registers each leaves something else, and whom it calls.
        self.spoils: dict[int, tuple[set[int], list[str | int]]] = {}

    def _chosen(self) -> Iterator[tuple[str, int, int]]:
        """The names of what is chosen when the program starts, with the stub that jumps there
        and its slot. A linker gives these names the place of the function that chooses, which
        has one of its own."""
        query = (
            "SELECT name, function, target FROM symbols, xrefs JOIN blocks"
            " ON xrefs.source >= start AND xrefs.source < stop"
            " WHERE address = ? AND symbols.kind = 'label' AND target = ? AND xrefs.kind = 'slot'"
        )
        rows = (self.db.execute(query, (whom, slot)) for slot, whom in self.choosers())
        return chain.from_iterable(rows)

    def choosers(self) -> Iterator[tuple[int, int]]:
        """The slots that are for the best of several functions, and who says for each which
        that is. The file has both as they are where it is loaded at 0."""
        base = int(self.db.meta("base") or 0)
        read_only = (one for one in self.segments if not one.writable and not one.executable)
        told = (self.db.read(one.start, one.file_size) for one in read_only)
        for chosen in chain.from_iterable(map(chosen_in, told)):
            slot, whom = (base + one for one in chosen)
            place, code = map(self._segment, (slot, whom))
            if place and place.writable and code and code.executable:
                yield slot, whom

    def _segment(self, address: int) -> Segment | None:
        """What part of the program an address is in, if it is in any."""
        return self.db.segment_at(address) if address <= HIGHEST else None

    def place_of(self, name: str) -> int | None:
        """The address of what a name in the C stands for."""
        address = address_in(name)
        if address is not None:
            return address
        # One that a header has another use for is called so.
        known = self.places.get(name, self.places.get(name.removeprefix("own_")))
        return self.behind.get(name.rstrip("_")) if known is None else known

    def who(self, address: int) -> str | int:
        """Who is at an address: the name of what a library has, else where the function is."""
        known = [*self.imports, *DONE_HERE]
        if CALLED <= address < CALLED + STRIDE * len(known):
            return self.plain_name(known[(address - CALLED) // STRIDE])
        if address > HIGHEST:
            return address
        if address not in self.led:
            self.led[address] = self._led_on(self.db.call_target(address))
        address = self.led[address]
        function = self.db.function_at(address)
        if function is None or not function.thunk:
            # A library's function of this name does no more than ask.
            asks = function is not None and function.name == SERVICE
            return SERVICE if asks else self.first.get(address, address)
        place = self.places.get(function.thunk, address)
        return address if place == address else self.who(place)

    def _led_on(self, address: int) -> int:
        """The function of the program that a stub at an address leads to, if it is one. A shared
        library calls by these what others may have in its place. The loader fills the slot."""
        part = self._segment(address)
        if part is None or not part.name.startswith(".plt") or address in self.stubs:
            return address
        jump = STUB.match(self.db.read(address, 11))
        if jump is None:
            return address
        slot = address + jump.end() + int.from_bytes(jump[1], "little", signed=True)
        told = self.db.execute("SELECT data FROM patches WHERE address = ?", (slot,)).fetchone()
        held = int.from_bytes(told[0], "little") if told else address
        return held if self._segment(held) and self.db.function_at(held) else address

    def who_is(self, name: str) -> str | int:
        """Who has a name in the C."""
        if name not in self.holders:
            place = self.place_of(name)
            self.holders[name] = self.plain_name(name) if place is None else self.who(place)
        return self.holders[name]

    def knows(self, name: str) -> bool:
        """Whether there is somebody of a name in the C, or an operation of that name is meant
        that nobody has written out."""
        who = self.who_is(name)
        return isinstance(who, int) or who in self.known

    def plain_name(self, name: str) -> str:
        """What a header calls a function that a linker knows by another name."""
        known = interfaces().functions.get(name)
        return known.name if known else name

    def done_here(self, name: str) -> int:
        """The address of a function that is not called but done here, whoever has it."""
        return CALLED + STRIDE * (len(self.imports) + DONE_HERE.index(name))

    def name_of(self, who: str | int) -> str:
        if isinstance(who, str):
            return who
        function = self.db.function_at(who)
        return function.name if function else f"what is at {who:#x}"

    def never_returns(self, who: str | int) -> bool:
        if isinstance(who, str):
            return who in NEVER or flow.never_returns(who)
        function = self.db.function_at(who)
        return self.name_of(who) in NEVER or (function is not None and function.noreturn)

    def _pieces(self, entry: int) -> dict[int, int]:
        """The blocks that can be reached from a function's start without a call, up to where
        another function starts. Two functions may share some, and the project gives these to
        one of them. It also takes some for functions of their own that the C has in the one
        that jumps there. To run on from a jump is what the program does in any case."""
        found: dict[int, int] = {}
        todo = [entry, *(start for start, _stop in self.db.spans(entry))]
        while todo:
            start = todo.pop()
            row = self.db.execute("SELECT stop FROM blocks WHERE start = ?", (start,)).fetchone()
            if row is None or start in found or (start != entry and self._begins(start)):
                continue
            found[start] = row[0]
            todo += [target for (target,) in self.db.execute(LEADS_TO, (start, *row))]
        return found

    def _begins(self, start: int) -> bool:
        """Whether a function begins at a block, for the C as well. It has none for a stub."""
        function = self.db.function_at(start)
        if function is None:
            return False
        stub = function.thunk is not None or start in self.stubs
        return stub or self.written is None or start in self.written

    def _sized(self, entry: int) -> Iterator[tuple[int, int]]:
        """The code of a function by the size that its symbol has. Where nobody saw what a jump
        leads to, there are no blocks for all of it."""
        query = "SELECT max(size) FROM symbols WHERE address = ?"
        ((size,),) = self.db.execute(query, (entry,))
        if size:
            yield entry, entry + size

    def own(self, entry: int) -> list[tuple[int, int]]:
        """Where the code of a function is. What fills the room between two pieces of it
        counts as part of it, but not another function."""
        if entry not in self.owned:
            self.owned[entry] = self._joined(entry) if entry <= HIGHEST else []
        return self.owned[entry]

    def _joined(self, entry: int) -> list[tuple[int, int]]:
        found: list[tuple[int, int]] = []
        for start, stop in sorted([*self._sized(entry), *self._pieces(entry).items()]):
            between = (found[-1][1], start - 1) if found else (0, start - 1)
            query = "SELECT count(*) FROM functions WHERE entry BETWEEN ? AND ?"
            if found and not self.db.execute(query, between).fetchone()[0]:
                found[-1] = found[-1][0], max(found[-1][1], stop)
            else:
                found.append((start, stop))
        return found

    def page(self, start: int, other: bytes) -> bytes | None:
        """What a page of the program's memory holds, or None where it has none. What the
        file says nothing of is as in `other`."""
        held = [one for one in self.segments if one.start < start + PAGE and start < one.stop]
        if not held:
            return None
        data = bytearray(other)
        for one in held:
            low, high = max(one.start, start), min(one.start + one.file_size, start + PAGE)
            if low < high:
                data[low - start : high - start] = self.db.read(low, high - low)
        for slot in range(start, start + PAGE, 8):
            if slot in self.slots:
                data[slot - start : slot - start + 8] = self.slots[slot].to_bytes(8, "little")
        return bytes(data)

    def text(self, address: int) -> bytes | None:
        """What is at an address that is only read, up to the first zero byte."""
        segment = self._segment(address)
        if segment is None or segment.writable or segment.executable:
            return None
        return self.db.read(address, TEXT).partition(b"\0")[0]


class Built:
    """The new code in memory, beside the program."""

    def __init__(self, path: Path, places: Any) -> None:
        self.parts: dict[int, bytearray] = {}
        self.at: dict[int, int] = {}
        # What gives the address of a name that the new code does not have itself.
        self.places = places
        with BinaryBuffer(path) as buf:
            elf = Elf(buf)
            self._place(elf, buf)
            table = next(section for section in elf.sections if section.type == SYMBOLS)
            symbols = elf.symbols(table)
            for start, section in self._relocated(elf):
                self._fill(start, symbols, elf.relocations(section))
        tested = next(symbol for symbol in symbols if symbol.name == TESTED)
        self.start = self.at[tested.section] + tested.value

    def _place(self, elf: Elf, buf: BinaryBuffer) -> None:
        """Give each section a place, the code first."""
        at = NEW
        kept = [(i, one) for i, one in enumerate(elf.sections) if one.flags & IN_MEMORY]
        for index, section in sorted(kept, key=lambda one: not one[1].flags & IS_CODE):
            data = bytes(section.size)
            if section.type != EMPTY:
                data = buf.read(section.offset, section.size)
            self.at[index], self.parts[at] = at, bytearray(data)
            at += (section.size + 2 * PAGE) & -PAGE
            if section.flags & IS_CODE:
                self.stop = at

    def _relocated(self, elf: Elf) -> Iterator[tuple[int, Any]]:
        """Where each section is that addresses are missing in, and the one that has them."""
        named = {elf.sections[index].name: start for index, start in self.at.items()}
        for section in elf.sections:
            target = section.name.removeprefix(".rela")
            if section.type == RELOCATIONS and target in named:
                yield named[target], section

    def _fill(self, start: int, symbols: Sequence[Any], wanted: Sequence[Any]) -> None:
        """Write the addresses that a section asks for."""
        for offset, kind, number, addend in wanted:
            self._write(start, offset, kind, self._found(symbols[number]) + (addend or 0))

    def _found(self, symbol: Any) -> int:
        """Where a symbol is: where the program has it, else where the new code does."""
        known = self.places(symbol.name) if symbol.name else None
        if known is not None:
            return known
        if symbol.section in self.at:
            return self.at[symbol.section] + symbol.value
        raise NotToldError(f"`{symbol.name}` is nowhere in the program")

    def _write(self, start: int, offset: int, kind: int, value: int) -> None:
        if kind not in WIDTHS:
            raise NotToldError(f"the new code has a relocation of type {kind}")
        size, relative = WIDTHS[kind]
        value = value - start - offset if relative else value
        self.parts[start][offset : offset + size] = (value & (1 << 8 * size) - 1).to_bytes(
            size, "little"
        )

    def text(self, address: int) -> bytes | None:
        """What is at an address of the new code's own, up to the first zero byte."""
        for start, data in self.parts.items():
            if start <= address < start + len(data):
                return bytes(data[address - start :][:TEXT]).partition(b"\0")[0]
        return None
