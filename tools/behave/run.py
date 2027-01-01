"""A code that runs in an emulator, and what it does there."""

from __future__ import annotations

import json
import math
import random
import struct
from collections import Counter, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import unicorn  # ty: ignore[import-not-found]
from unicorn import x86_const as x86  # ty: ignore[import-not-found]

from .listing import (
    ANOTHER,
    HOLLOW,
    QUESTIONS,
    STACKED,
    UNSET,
    WORD,
    Another,
    Kind,
    Site,
    given_back,
    shared,
)
from .program import (
    CALLED,
    CHECKED,
    DIVISIONS,
    DONE_HERE,
    KERNEL,
    NEVER,
    NEW,
    PAGE,
    SERVICE,
    STRIDE,
    Built,
    Program,
    services,
)
from .start import STACK, TOP, Start, filled, is_stack, made_up, places
from .vectors import MASKS, OLDER, VECTORS, WIDEST, Instruction, Place, unknown_in

# How long a code may run, how many calls it may make, and how many pages it may need.
STEPS, CALLS, ROOM = 100_000, 1000, 512
# Below this an address leads to nothing, as in any program, and neither does the highest
# page. The emulator knows no more than the lower 52 bits of an address.
LOWEST, ALL_THERE_IS = 0x10000, 1 << 52
# What belongs to the thread, and where in there the guard of the stack is. A function puts
# that behind its arrays, and looks before it returns whether it is still there.
THREAD = 0x6300_0000_0000
GUARD = THREAD + 0x28
# How far something in a frame can be from the register that tells where the frame is.
FARTHEST = 1 << 31
CALLED_SIZE = 0x40_0000
RETURN = CALLED + CALLED_SIZE - PAGE
# The calls in the C, by their number.
SITES = CALLED + CALLED_SIZE // 2
# What the registers held at the start, for C that asks for it, and how much room each has.
HELD, ROOMY = RETURN - PAGE, WIDEST // 8
# How a run ends: by going back to who called, or with a call that nobody comes back from.
RETURNS, STAYS = "returns", "ends in a call"
# How many bytes are copied at most.
MOST = 1 << 20
# How often a call that gives an address gives none, as `malloc` or `strchr` may. That is so
# from every second start: some code never asks.
NOWHERE = 0.25

RSP = x86.UC_X86_REG_RSP
INTEGER = [x86.UC_X86_REG_RDI, x86.UC_X86_REG_RSI, x86.UC_X86_REG_RDX,
           x86.UC_X86_REG_RCX, x86.UC_X86_REG_R8, x86.UC_X86_REG_R9]  # fmt: skip
REAL = [x86.UC_X86_REG_XMM0 + number for number in range(8)]
OTHER = [x86.UC_X86_REG_RAX, x86.UC_X86_REG_RBX, x86.UC_X86_REG_RBP, x86.UC_X86_REG_R10,
         x86.UC_X86_REG_R11, x86.UC_X86_REG_R12, x86.UC_X86_REG_R13, x86.UC_X86_REG_R14,
         x86.UC_X86_REG_R15]  # fmt: skip
# Where the system finds which service is wanted, and what is passed to it.
ASKED = [x86.UC_X86_REG_RAX, x86.UC_X86_REG_RDI, x86.UC_X86_REG_RSI, x86.UC_X86_REG_RDX,
         x86.UC_X86_REG_R10, x86.UC_X86_REG_R8, x86.UC_X86_REG_R9]  # fmt: skip
# The registers that C may ask for, by the names it has for them.
REGISTERS = {
    "FS_OFFSET": x86.UC_X86_REG_FS_BASE, "GS_OFFSET": x86.UC_X86_REG_GS_BASE,
    "FPUControlWord": x86.UC_X86_REG_FPCW, "MXCSR": x86.UC_X86_REG_MXCSR,
    "RAX": x86.UC_X86_REG_RAX, "RBX": x86.UC_X86_REG_RBX, "RCX": x86.UC_X86_REG_RCX,
    "RDX": x86.UC_X86_REG_RDX, "RSI": x86.UC_X86_REG_RSI, "RDI": x86.UC_X86_REG_RDI,
    "RBP": x86.UC_X86_REG_RBP, "R8": x86.UC_X86_REG_R8, "R9": x86.UC_X86_REG_R9,
    "R10": x86.UC_X86_REG_R10, "R11": x86.UC_X86_REG_R11, "R12": x86.UC_X86_REG_R12,
    "R13": x86.UC_X86_REG_R13, "R14": x86.UC_X86_REG_R14, "R15": x86.UC_X86_REG_R15,
    **{f"XMM{number}": x86.UC_X86_REG_XMM0 + number for number in range(16)},
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Passed:
    """The places where arguments are when something is called: the registers for whole
    numbers and for real ones, and the words above the address to return to."""

    whole: tuple[int, ...]
    real: tuple[int, ...]
    above: tuple[int, ...]

    @property
    def words(self) -> tuple[int, ...]:
        return *self.whole, *self.real, *self.above

    def value(self, place: tuple[str, int], kind: Kind | None) -> int:
        where, at = place
        held = getattr(self, where)
        number = held[at]
        if kind is None:
            return number
        if kind.bits == 128:
            number |= held[at + 1] << 64
        return same_number(kind.cut(number), kind)


def held_at(name: str) -> int | None:
    """Where the C finds what a register held at the start, or None if there is no such."""
    names = [*REGISTERS, STACKED, UNSET, HOLLOW]
    return HELD + ROOMY * names.index(name) if name in names else None


def named(register: str) -> int:
    """What the emulator has for a register."""
    return getattr(x86, f"UC_X86_REG_{register.upper()}")


def goes_over(address: int, held: bytes) -> bool:
    """Whether what is held from an address on goes beyond the frame that it begins in. Behind
    a frame is where to go back to, and no run of a program copies that."""
    return is_stack(address) and RETURN.to_bytes(8, "little") in held


def same_number(number: int, kind: Kind) -> int:
    """The number, but one and the same for all that are no number (NaN): which of them an
    operation gives depends on the order of its operands, and C does not say it."""
    if not kind.real:
        return number
    packed = number.to_bytes(kind.bits // 8, "little")
    (real,) = struct.unpack("<f" if kind.bits == 32 else "<d", packed)
    return -1 if math.isnan(real) else number


@dataclass(frozen=True, slots=True)
class Call:
    """A call that was made."""

    who: str | int
    passed: Passed
    # The pages that did not hold what they held at the start, but for the stack's, and those.
    memory: dict[int, bytes]
    stack: dict[int, bytes] = field(default_factory=dict)
    # Where the stack was.
    top: int = TOP
    # The call in the C that it is of, for the new code.
    site: Site | None = None
    # Says what it would have to pass, up to the first thing that it leaves out though who is
    # called makes something of it. None if there is no such.
    needs: Callable[[], Sequence[Kind | None]] | None = None

    @property
    def plain(self) -> str | int:
        """Who is called, or whom that stands for."""
        return ANOTHER[self.who].plain if self.who in ANOTHER else self.who


@dataclass(frozen=True, slots=True)
class Code:
    """A code to run: where it starts, where it is, and how long it may run."""

    start: int
    own: list[tuple[int, int]]
    steps: int = STEPS
    room: int = ROOM
    # The memory it brings with it.
    parts: dict[int, bytearray] = field(default_factory=dict)
    # The functions of the program that are in it.
    holds: frozenset[int] = frozenset()

    @classmethod
    def of(cls, program: Program, who: int) -> Code:
        """The code that a function of the program has."""
        return cls(who, program.own(who), holds=frozenset({who}))

    def has(self, address: int) -> bool:
        return any(start <= address < stop for start, stop in self.own)

    def brings(self, address: int, size: int) -> bool:
        """Whether it has the memory there with it."""
        return any(one <= address <= one + len(data) - size for one, data in self.parts.items())


@dataclass(slots=True)
class Setting:
    """What is known around a code: the program, what is given to it, and the calls in the C."""

    program: Program
    takes: Sequence[Kind]
    sites: Sequence[Site] = ()
    built: Built | None = None
    # Whether the C passes whatever is in a register, and says nothing of what is an argument.
    bare: bool = False
    # Who gives nothing back, and leaves alone what a result would be in.
    silent: frozenset[str | int] = frozenset()
    # Who gives back 32 bits, and nothing above them.
    short: frozenset[str | int] = frozenset()

    def site_at(self, address: int) -> Site | None:
        at = (address - SITES) // STRIDE
        return self.sites[at] if 0 <= at < len(self.sites) else None

    def sites_of(self, who: str | int) -> list[Site]:
        """The calls in the C that may be of somebody."""
        named = [site for site in self.sites if site.name and self._is_of(site.name, who)]
        return named or [site for site in self.sites if site.name is None]

    def _is_of(self, name: str, who: str | int) -> bool:
        own = self.program.who_is(name)
        return who == (ANOTHER[own].plain if own in ANOTHER else own)

    def plain(self, number: int) -> object:
        """A number, or what it leads to where two codes can have different addresses for the
        same thing: their own part of the stack, and a text."""
        if is_stack(number):
            return "the stack"
        text = self.built.text(number) if self.built else None
        text = self.program.text(number) if text is None else text
        return number if text is None else text

    def arguments(self, call: Call, takes: Sequence[Kind | None]) -> list[object]:
        """What is passed to the plain function that is called, or that this one stands for."""
        if not call.passed.words:
            # An instruction asks, or a copy that is done here ends the program. Neither passes
            # anything, and no call in the C says what would be passed.
            return []
        another = ANOTHER.get(call.who, Another(""))
        kinds = another.own(takes)
        found = [
            None if kind is None else self.plain(call.passed.value(place, kind))
            for place, kind in zip(places(kinds), kinds, strict=True)
        ]
        kept = [one for at, one in enumerate(found) if at not in another.more]
        return [*kept, *another.fixed]

    def shown(self, call: Call, takes: Sequence[Kind | None] | None = None) -> str:
        """A call as one would write it down, with what every call of it in the C passes if
        nothing else is said."""
        sites = [call.site] if call.site else self.sites_of(call.plain)
        takes = shared(sites) if takes is None else takes
        passed = ", ".join(map(written, self.arguments(call, takes))) if sites else "..."
        return f"{self.program.name_of(call.plain)}({passed})"


def written(value: object) -> str:
    """A value as C would have it."""
    if isinstance(value, bytes):
        return json.dumps(value.decode("latin-1"))
    if isinstance(value, int):
        return str(value) if -10 < value < 10 else hex(value)
    return "?" if value is None else str(value)


class Run:
    """A code, running once from a start."""

    def __init__(self, setting: Setting, code: Code, start: Start, last: int = CALLS) -> None:
        self.setting, self.code, self.start = setting, code, start
        # After how many calls nothing comes any more.
        self.last = last
        self.calls: list[Call] = []
        # The calls that it makes beside those of another code, which run in place.
        self.inside: list[Call] = []
        # How often each call was made, by how it is written down.
        self.met = Counter[str]()
        # Where the stack was when the code of a function was entered.
        self.entered = {code.start: start.top}
        # What each page of memory held at first, and what it held when it was last looked at.
        self.pages: dict[int, bytes] = {}
        self.latest: dict[int, bytes] = {}
        # Where the calls of an address in the C go, by the number of the call.
        self.targets: dict[int, int] = {}
        # The code that was run, by the pieces the emulator takes it in.
        self.seen: set[tuple[int, int]] = set()
        self.end = ""
        # What went wrong while memory was asked for. The emulator does not pass it on.
        self.wrong: Exception | None = None
        # What the emulator has no register for.
        self.beside: dict[str, int] = {}
        self.uc = unicorn.Uc(unicorn.UC_ARCH_X86, unicorn.UC_MODE_64)
        self._watch()
        self._lay_out()
        read = self.uc.reg_read
        # What was where a result is expected, before anything ran.
        self.first = read(x86.UC_X86_REG_RAX)
        self._go()
        self.memory, _stack = self._changed()
        self.left = read(x86.UC_X86_REG_RAX) | read(x86.UC_X86_REG_RDX) << 64
        self.left_real = read(REAL[0])
        # An emulator takes much memory, and it holds this object as this one holds it.
        del self.uc

    def _go(self) -> None:
        """Run the code to its end, and note what that was."""
        try:
            self.uc.emu_start(self.code.start, RETURN, count=self.code.steps)
        except unicorn.UcError as error:
            if self.wrong:
                raise self.wrong from error
            self._stop(f"stops: {error}")
        if not self.end:
            back = self.uc.reg_read(x86.UC_X86_REG_RIP) == RETURN
            self.end = RETURNS if back else f"runs for more than {self.code.steps:,} steps"

    def _lay_out(self) -> None:
        """Fill the registers and the memory that is needed at once."""
        for start, data in self.code.parts.items():
            self.uc.mem_map(start, (len(data) + PAGE) & -PAGE)
            self.uc.mem_write(start, bytes(data))
        self.uc.mem_map(CALLED, CALLED_SIZE)
        self._fill_registers()
        self.uc.reg_write(x86.UC_X86_REG_FS_BASE, THREAD)
        self.uc.reg_write(x86.UC_X86_REG_GS_BASE, THREAD)
        self.uc.reg_write(RSP, self.start.top)
        self._put(self.start.top, RETURN.to_bytes(8, "little"))
        takes = self.setting.takes
        for place, kind, number in zip(places(takes), takes, self.start.given, strict=True):
            self._give_argument(place, kind, number)
        for place, word in self.start.frame.items():
            self._put(place, word.to_bytes(8, "little"))
        for name, register in REGISTERS.items():
            self.uc.mem_write(held_at(name), self.uc.reg_read(register).to_bytes(ROOMY, "little"))
        for name in (STACKED, UNSET, HOLLOW):
            self.uc.mem_write(held_at(name), self._unwritten(name) * ROOMY)

    def _fill_registers(self) -> None:
        dice = random.Random(f"registers {self.start.seed}")
        for register in (*OTHER, *INTEGER, *REAL):
            self.uc.reg_write(register, dice.getrandbits(64))
        for number in range(VECTORS):
            vector = x86.UC_X86_REG_ZMM0 + number
            # What is above the 128 bits that older code knows of, and all of those it does not.
            more = dice.getrandbits(WIDEST) & (-1 << 128 if number < OLDER else -1)
            self.uc.reg_write(vector, self.uc.reg_read(vector) | more)
        self.beside = {f"k{number}": dice.getrandbits(64) for number in range(MASKS)}

    def _unwritten(self, name: str) -> bytes:
        """The byte that is everywhere where nobody has written. Where a compiler puts things
        on the stack is its own affair, and what is there has to be the same for both."""
        return bytes([random.Random(f"{name} {self.start.seed}").randrange(1, 256)])

    def _give_argument(self, place: tuple[str, int], kind: Kind, number: int) -> None:
        where, at = place
        words = [number & (1 << 64) - 1, number >> 64][: 2 if kind.bits == 128 else 1]
        for more, one in enumerate(words):
            if where == "above":
                self._put(self.start.top + 8 + 8 * (at + more), one.to_bytes(8, "little"))
            else:
                self.uc.reg_write((REAL if where == "real" else INTEGER)[at + more], one)

    def _watch(self) -> None:
        """Have the emulator say when the code needs memory, and when it leaves what is its
        own."""
        self.uc.hook_add(unicorn.UC_HOOK_MEM_UNMAPPED, self._missing)
        self.uc.hook_add(unicorn.UC_HOOK_EDGE_GENERATED, self._sees)
        low = 0
        for start, stop in [*self.code.own, (1 << 64, 0)]:
            # The emulator takes a range with nothing in it for all there is.
            if low < start:
                self.uc.hook_add(unicorn.UC_HOOK_CODE, self._leaves, begin=low, end=start - 1)
            low = max(low, stop)
        for start in self.code.holds:
            self.uc.hook_add(unicorn.UC_HOOK_CODE, self._enters, begin=start, end=start)
            # The first piece is no way from one to another, and is told of in this way alone.
            self.uc.hook_add(unicorn.UC_HOOK_BLOCK, self._begins, begin=start, end=start)
            for at, one in unknown_in(self.setting.program, start).items():
                behind = at + one.size
                self.uc.hook_add(unicorn.UC_HOOK_CODE, self._works_out, one, begin=at, end=at)
                self.uc.hook_add(unicorn.UC_HOOK_BLOCK, self._begins, begin=behind, end=behind)
        asks = {"begin": 1, "end": 0, "aux1": x86.UC_X86_INS_SYSCALL}
        self.uc.hook_add(unicorn.UC_HOOK_INSN, self._asks, **asks)

    def _begins(self, _uc: Any, address: int, size: int, *_more: Any) -> None:
        self.seen.add((address, size))

    def _sees(self, _uc: Any, block: Any, *_more: Any) -> None:
        self.seen.add((block.pc, block.size))

    def _stop(self, why: str) -> None:
        self.end = self.end or why
        self.uc.emu_stop()

    # Memory

    def _missing(self, _uc: Any, _access: int, address: int, size: int, *_more: Any) -> bool:
        """Give an address memory at the moment the code needs it."""
        return self._is_there(address, size)

    def _is_there(self, address: int, size: int) -> bool:
        """See to it that there is memory at an address, but not without end. The lowest and
        highest have none, and where the new code is, only that has some."""
        if NEW <= address < CALLED:
            return self.code.brings(address, size)
        if not LOWEST <= address <= ALL_THERE_IS - PAGE - size:
            return False
        try:
            return all(map(self._has, range(address & -PAGE, address + size, PAGE)))
        except Exception as wrong:
            self.wrong = wrong
            raise

    def _has(self, page: int) -> bool:
        """Bring a page that is not there yet, if the code may have one more."""
        if page in self.pages:
            return True
        if len(self.pages) >= self.code.room:
            self._stop(f"needs more than {self.code.room * PAGE >> 20} MiB of memory")
            return False
        self._bring(page)
        return True

    def _bring(self, page: int) -> None:
        seed = self.start.seed
        if is_stack(page):
            data = self._unwritten(STACKED) * PAGE
        else:
            other = filled(seed, page, self.start.hints)
            data = self.setting.program.page(page, other if seed % 2 else bytes(PAGE)) or other
        if page == THREAD:
            # The first word of what a thread has of its own is where that is.
            data = THREAD.to_bytes(8, "little") + data[8:]
        data = self.start.memory.get(page, data)
        self.uc.mem_map(page, PAGE)
        self.uc.mem_write(page, data)
        self.pages[page] = data
        self.latest[page] = data

    def _get(self, address: int, size: int) -> bytes:
        """What is in memory, or nothing if there is none: then the run is over."""
        address %= ALL_THERE_IS
        if not self._is_there(address, size):
            self._stop("stops: it copies from where no memory is")
            return b""
        return bytes(self.uc.mem_read(address, size))

    def _word(self, address: int) -> int:
        return int.from_bytes(self._get(address, 8), "little")

    def _put(self, address: int, data: bytes) -> None:
        if self._get(address, len(data)) or not data:
            self.uc.mem_write(address % ALL_THERE_IS, data)

    def _changed(self) -> tuple[dict[int, bytes], dict[int, bytes]]:
        """The pages that do not hold what they were made up to hold, those of the stack
        among them by themselves."""
        for page, last in self.latest.items():
            now = bytes(self.uc.mem_read(page, PAGE))
            # What did not change is kept once, however many calls there are.
            self.latest[page] = last if now == last else now
        held = {page: data for page, data in self.latest.items() if data != self.pages[page]}
        held = {**self.start.memory, **held}
        stack = {page: data for page, data in held.items() if is_stack(page)}
        return {page: data for page, data in held.items() if page not in stack}, stack

    # What the emulator does not know

    def _works_out(self, _uc: Any, address: int, _size: int, one: Instruction) -> None:
        """Do what an instruction does, and go on behind it."""
        if self.uc.reg_read(x86.UC_X86_REG_RIP) != address:
            # A function starts with it, and who called that has been given its result.
            return
        if one.asks:
            self._ask(one.name)
        elif not one.steps:
            self._stop(f"stops: nobody says what `{one.name}` does")
        for step in one.steps:
            numbers = [self._held(place) for place in step.takes]
            if not self.end:
                self._hold(step.to, step.made(*numbers))
        self.seen.add((address, one.size))
        self._go_to(address + one.size)

    def _held(self, place: Place) -> int:
        """The number that is in a register or in memory."""
        if not place.register:
            return int.from_bytes(self._get(self._address(place), place.bits // 8), "little")
        if place.register in self.beside:
            number = self.beside[place.register]
        else:
            number = self.uc.reg_read(named(place.register))
        return number & (1 << place.bits) - 1

    def _hold(self, place: Place, number: int) -> None:
        """Put a number there."""
        if place.register in self.beside:
            self.beside[place.register] = number
        elif place.register:
            self.uc.reg_write(named(place.register), number)
        else:
            self._put(self._address(place), number.to_bytes(place.bits // 8, "little"))

    def _address(self, place: Place) -> int:
        parts = (self.uc.reg_read(named(one)) * times for one, times in place.parts)
        address = sum(parts, place.number) % ALL_THERE_IS
        if place.aligned and address % (place.bits // 8):
            self._stop("stops: an address is not aligned")
        return address

    # Calls

    def _enters(self, uc: Any, address: int, *more: Any) -> None:
        """The code has come to the start of a function that is part of it. That is a call if
        the stack is not where it was when that was entered."""
        if self.entered.get(address) != self.uc.reg_read(RSP):
            self._leaves(uc, address, *more)

    def _leaves(self, _uc: Any, address: int, *_more: Any) -> None:
        """The code has come to something that is not its own. Note who is called, make up what
        is given back, and go on after the call."""
        site = self.setting.site_at(address)
        program = self.setting.program
        if site is None:
            who = program.who(address)
        elif site.name is not None:
            who = program.who_is(site.name)
        elif (address - SITES) % STRIDE == 0:
            # The new code asks for the way to an address it is about to call.
            self.targets[address] = self.uc.reg_read(INTEGER[0])
            self._give(address + STRIDE // 2)
            self._return()
            return
        else:
            who = program.who(self.targets[address - STRIDE // 2])
        name = program.name_of(who)
        if name in DONE_HERE:
            self._do(name)
        else:
            self._called(self._call(who, self._passed(), site))

    def _call(self, who: str | int, passed: Passed, site: Site | None = None) -> Call:
        return Call(who, passed, *self._changed(), self.uc.reg_read(RSP), site)

    def _passed(self) -> Passed:
        read = self.uc.reg_read
        above = self._get(read(RSP) + 8, 256) or bytes(256)
        real = tuple(read(one) & (1 << 64) - 1 for one in REAL)
        return Passed(tuple(map(read, INTEGER)), real, struct.unpack("<32Q", above))

    def _asks(self, _uc: Any, _more: Any) -> None:
        """The code asks the system for a service. That is a call of it if the C has one by
        its name, else one that passes the number of the service first."""
        number, *passed = map(self.uc.reg_read, ASKED)
        own = KERNEL + services().get(number, ("",))[0]
        name = own
        if not any(site.name == own for site in self.setting.sites):
            name, passed = SERVICE, [number, *passed]
        call = self._call(name, Passed(tuple(passed[:6]), (), tuple(passed[6:])))
        self._note(call)
        if own in NEVER or len(self.calls) == self.last:
            self._stop(STAYS)

    def _ask(self, question: str) -> None:
        """The code asks the processor for something. That is a call too, but what comes back is
        for the instruction, and not where a function would give it back."""
        call = self._call(question, Passed((), (), ()))
        for answer in self._made_up(call).values():
            self.beside["answer"] = answer
        if question in NEVER:
            self._stop(STAYS)

    def _called(self, call: Call) -> None:
        self._note(call)
        if self._goes_on(call):
            self._return()

    def _key(self, call: Call) -> str:
        """What tells a call from others: two codes that make the same get the same back."""
        sites = self.setting.sites_of(call.plain)
        return f"{self.start.seed} {self.setting.shown(call, shared(sites))}"

    def _note(self, call: Call) -> None:
        """Keep a call, and give back what is made up for it."""
        for kind, value in self._made_up(call).items():
            self._give(value, kind)

    def _made_up(self, call: Call) -> dict[Kind, int]:
        """Keep a call, and make up what it gives back."""
        key = self._key(call)
        self.calls.append(call)
        if len(self.calls) == CALLS:
            self._stop(f"makes {CALLS:,} calls")
        self.met[key] += 1
        found = {}
        for kind in self._gives(call):
            dice = random.Random(f"{key} {self.met[key]} {kind.real}")
            value = made_up(dice, kind, self.start.hints)
            if kind.leads and self.start.seed % 2 and dice.random() < NOWHERE:
                value = 0
            if call.who in QUESTIONS:
                # The C may take it to be wider, and there is nothing more.
                value = kind.cut(value)
            elif call.who in self.setting.short and not kind.real:
                value = Kind(32).cut(value)
            found[kind] = value
        return found

    def _gives(self, call: Call) -> Sequence[Kind]:
        """What a call gives back."""
        if call.who in self.setting.silent:
            return ()
        answer = QUESTIONS.get(str(call.who))
        if answer is None:
            return given_back(self.setting.sites_of(call.plain))
        return [answer] if answer.bits else ()

    def _goes_on(self, call: Call) -> bool:
        """Whether something comes after a call. What follows one that never returns is no
        code of the function."""
        back = self._word(self.uc.reg_read(RSP))
        inside = back == RETURN or self.code.has(back)
        if self.setting.program.never_returns(call.who) or len(self.calls) == self.last:
            inside = False
        if not inside:
            self._stop(STAYS)
        return inside

    def _give(self, value: int, kind: Kind = WORD) -> None:
        """Put what is given back where who called looks for it."""
        self.uc.reg_write(REAL[0] if kind.real else x86.UC_X86_REG_RAX, value & (1 << 64) - 1)
        if kind.bits == 128:
            self.uc.reg_write(x86.UC_X86_REG_RDX, value >> 64)

    def _return(self) -> None:
        """Go back to who called."""
        top = self.uc.reg_read(RSP)
        self.uc.reg_write(RSP, top + 8)
        self._go_to(self._word(top))

    def _go_to(self, address: int) -> None:
        self.uc.reg_write(x86.UC_X86_REG_RIP, address)

    def _do(self, name: str) -> None:
        """Do what the function of a name would do."""
        first, second, third, fourth = map(self.uc.reg_read, INTEGER[:4])
        if name in DIVISIONS:
            by = third | fourth << 64
            if not by:
                self._stop("stops: it divides by zero")
                return
            self._give(DIVISIONS[name](first | second << 64, by), Kind(128))
            self._return()
            return
        if name in CHECKED and third > fourth:
            self._called(self._call("__chk_fail", Passed((), (), ())))
            return
        if third > MOST:
            self._stop(f"copies more than {MOST:,} bytes")
            return
        data = bytes([second & 0xFF]) * third if "memset" in name else self._get(second, third)
        if goes_over(second, data) or goes_over(first, self._get(first, third)):
            self._stop("stops: it copies over the end of a frame")
            return
        self._put(first, data)
        self._give(first)
        self._return()

    def result(self, kind: Kind) -> int:
        """What is given back at the end."""
        return same_number(kind.cut(self.left_real), kind) if kind.real else kind.cut(self.left)


def choose(program: Program) -> None:
    """Fill the slots that the program fills itself when it starts, such as the one for the best
    `strlen` for the processor. Here that is one that can do nothing special."""
    for slot, whom in program.choosers():
        run = Run(Setting(program, ()), Code.of(program, whom), Start.of(0, ()))
        if run.end == RETURNS and not run.calls:
            program.slots[slot] = WORD.cut(run.left)


class Careful(Run):
    """A run that also looks whether something is read on the stack that nobody has written.
    What is on the stack above the lowest address that is passed on may be written by others."""

    def __init__(self, setting: Setting, code: Code, start: Start) -> None:
        self.blind = False
        # What the code has written, and the last two places where it has read something.
        self.written: set[int] = set()
        self.looked = deque[int](maxlen=2)
        self.passed = TOP
        # What it looked for just before the last call, by its place. That was up to the function
        # that the code is a piece of. Where the code itself has put something, it does so again.
        self.missing: dict[int, int] = {}
        # The guard of the stack, where the code has put it, and whether it found something else
        # there later.
        self.guard = 0
        self.guarded: set[int] = set()
        self.overrun = False
        super().__init__(setting, code, start)

    def _watch(self) -> None:
        super()._watch()
        self.uc.hook_add(unicorn.UC_HOOK_MEM_WRITE, self._writes, begin=STACK, end=TOP - 1)
        self.uc.hook_add(unicorn.UC_HOOK_MEM_READ, self._reads)

    def _lay_out(self) -> None:
        super()._lay_out()
        # That was who called.
        self.written.clear()
        self.guard = self._word(GUARD)

    def _writes(
        self, _uc: Any, _access: int, address: int, size: int, value: int, *_more: Any
    ) -> None:
        self.written.update(range(address, address + size))
        if size == 8 and WORD.cut(value) == self.guard:
            self.guarded.add(address)

    def _put(self, address: int, data: bytes) -> None:
        # The emulator does not tell of what is done here.
        self.written.update(range(address, address + len(data)))
        super()._put(address, data)

    def _held(self, place: Place) -> int:
        if not place.register:
            # It does not tell of this either.
            self._reads(self.uc, 0, self._address(place), place.bits // 8)
        return super()._held(place)

    def _reads(self, _uc: Any, _access: int, address: int, size: int, *_more: Any) -> None:
        if STACK <= address < self.passed:
            self.blind |= not self.written.issuperset(range(address, address + size))
        self.looked.append(address)

    def _note(self, call: Call) -> None:
        handed = [one for one in call.passed.whole if STACK <= one < TOP]
        self.passed = min(self.passed, *handed, TOP)
        self.missing = self._wanted()
        if GUARD in self.looked:
            kept = self.guarded.intersection(self.looked)
            self.overrun |= any(self._word(place) != self.guard for place in kept)
        super()._note(call)

    def _wanted(self) -> dict[int, int]:
        """What the code counts on where it has just looked in a frame, by its place: where to
        go back to, or the guard of the stack."""
        top, frame, here = map(self.uc.reg_read, (RSP, x86.UC_X86_REG_RBP, x86.UC_X86_REG_RIP))
        last = (top - 8) % ALL_THERE_IS
        if self._word(last) == here:
            return {last: RETURN}
        if GUARD not in self.looked:
            return {}
        near = (one for one in self.looked if min(_apart(one, top), _apart(one, frame)) < FARTHEST)
        return dict.fromkeys(near, self._word(GUARD))


def _apart(one: int, other: int) -> int:
    """How far two addresses are from each other, for the emulator."""
    return min((one - other) % ALL_THERE_IS, (other - one) % ALL_THERE_IS)
