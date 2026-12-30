"""A code that runs in an emulator, and what it does there."""

from __future__ import annotations

import json
import math
import random
import struct
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import unicorn  # ty: ignore[import-not-found]
from unicorn import x86_const as x86  # ty: ignore[import-not-found]

from .listing import ANOTHER, WORD, Another, Kind, Site, shared
from .program import CALLED, DIVISIONS, DONE_HERE, PAGE, STRIDE, Built, Program
from .start import Start, filled, made_up, places

STEPS = 100_000
CALLS = 1000
# Below this an address leads to nothing, as in any program.
LOWEST = 0x10000
# What belongs to the thread, and the stack.
THREAD = 0x6300_0000_0000
STACK, TOP, STACK_END = 0x7000_0000_0000, 0x7000_0080_0000, 0x7000_0081_0000
CALLED_SIZE = 0x40_0000
RETURN = CALLED + CALLED_SIZE - PAGE
# The calls in the C, by their number.
SITES = CALLED + CALLED_SIZE // 2
# How a run ends: by going back to who called, or with a call that nobody comes back from.
RETURNS, STAYS = "returns", "ends in a call"
# How many bytes are copied at most.
MOST = 1 << 20

INTEGER = [x86.UC_X86_REG_RDI, x86.UC_X86_REG_RSI, x86.UC_X86_REG_RDX,
           x86.UC_X86_REG_RCX, x86.UC_X86_REG_R8, x86.UC_X86_REG_R9]  # fmt: skip
REAL = [x86.UC_X86_REG_XMM0 + number for number in range(8)]
OTHER = [x86.UC_X86_REG_RAX, x86.UC_X86_REG_RBX, x86.UC_X86_REG_RBP, x86.UC_X86_REG_R10,
         x86.UC_X86_REG_R11, x86.UC_X86_REG_R12, x86.UC_X86_REG_R13, x86.UC_X86_REG_R14,
         x86.UC_X86_REG_R15]  # fmt: skip


@dataclass(frozen=True, slots=True)
class Passed:
    """The places where arguments are when something is called: the registers for whole
    numbers and for real ones, and the words above the address to return to."""

    whole: tuple[int, ...]
    real: tuple[int, ...]
    above: tuple[int, ...]

    def value(self, place: tuple[str, int], kind: Kind | None) -> int:
        where, at = place
        held = getattr(self, where)
        number = held[at]
        if kind is None:
            return number
        if kind.bits == 128:
            number |= held[at + 1] << 64
        return same_number(kind.cut(number), kind)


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
    # The pages that did not hold what they held at the start.
    memory: dict[int, bytes]
    # The call in the C that it is of, for the new code.
    site: Site | None = None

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
    # The memory it brings with it.
    parts: dict[int, bytearray] = field(default_factory=dict)
    # The functions of the program that may run in it, in place of a call of them.
    in_place: frozenset[int] = frozenset()

    def has(self, address: int) -> bool:
        return any(start <= address < stop for start, stop in self.own)


@dataclass(slots=True)
class Setting:
    """What is known around a code: the program, what is given to it, and the calls in the C."""

    program: Program
    takes: Sequence[Kind]
    sites: Sequence[Site] = ()
    built: Built | None = None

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
        if STACK <= number < STACK_END:
            return "the stack"
        text = self.built.text(number) if self.built else None
        text = self.program.text(number) if text is None else text
        return number if text is None else text

    def arguments(self, call: Call, takes: Sequence[Kind | None]) -> list[object]:
        """What is passed to the plain function that is called, or that this one stands for."""
        another = ANOTHER.get(call.who, Another(""))
        kinds = list(takes[: len(takes) - len(another.fixed)])
        for at in another.more:
            kinds.insert(at, WORD)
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

    def __init__(self, setting: Setting, code: Code, start: Start, old: Run | None = None) -> None:
        self.setting, self.code, self.start = setting, code, start
        self.calls: list[Call] = []
        # The calls as they are written down, those that the original makes and this code has
        # yet to make, and those it makes beside them, which run in place.
        self.met = Counter[str]()
        self.awaited = Counter(old.met) if old else None
        self.inside: list[Call] = []
        # After how many calls nothing comes any more.
        self.last = len(old.calls) if old and old.end == STAYS else CALLS
        # Where the stack was when the code of a function was entered.
        self.entered = {code.start: TOP}
        # What each page of memory held at first.
        self.pages: dict[int, bytes] = {}
        # Where the calls of an address in the C go, by the number of the call.
        self.targets: dict[int, int] = {}
        # The code that was run, by the pieces the emulator takes it in.
        self.seen: set[tuple[int, int]] = set()
        self.end = ""
        # What went wrong while memory was asked for. The emulator does not pass it on.
        self.wrong: Exception | None = None
        self.uc = unicorn.Uc(unicorn.UC_ARCH_X86, unicorn.UC_MODE_64)
        self._watch()
        self._lay_out()
        self._go()
        self.memory = self._changed()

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
        dice = random.Random(f"registers {self.start.seed}")
        for register in (*OTHER, *INTEGER, *REAL):
            self.uc.reg_write(register, dice.getrandbits(64))
        self.uc.reg_write(x86.UC_X86_REG_FS_BASE, THREAD)
        self.uc.reg_write(x86.UC_X86_REG_GS_BASE, THREAD)
        self.uc.reg_write(x86.UC_X86_REG_RSP, TOP)
        self._put(TOP, RETURN.to_bytes(8, "little"))
        takes = self.setting.takes
        for place, kind, number in zip(places(takes), takes, self.start.given, strict=True):
            self._give_argument(place, kind, number)

    def _give_argument(self, place: tuple[str, int], kind: Kind, number: int) -> None:
        where, at = place
        words = [number & (1 << 64) - 1, number >> 64][: 2 if kind.bits == 128 else 1]
        for more, one in enumerate(words):
            if where == "above":
                self._put(TOP + 8 + 8 * (at + more), one.to_bytes(8, "little"))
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
        for start in (self.code.start, *self.code.in_place):
            self.uc.hook_add(unicorn.UC_HOOK_CODE, self._enters, begin=start, end=start)
        # The first piece is no way from one to another, and is told of in this way alone.
        first = self.code.start
        self.uc.hook_add(unicorn.UC_HOOK_BLOCK, self._begins, begin=first, end=first)

    def _begins(self, _uc: Any, address: int, size: int, *_more: Any) -> None:
        self.seen.add((address, size))

    def _sees(self, _uc: Any, block: Any, *_more: Any) -> None:
        self.seen.add((block.pc, block.size))

    def _stop(self, why: str) -> None:
        self.end = self.end or why
        self.uc.emu_stop()

    # Memory

    def _missing(self, _uc: Any, _access: int, address: int, size: int, *_more: Any) -> bool:
        """Give an address memory at the moment it is needed. The lowest ones get none."""
        last = address + size - 1
        if address < LOWEST or last >= (1 << 64) - PAGE:
            return False
        try:
            for page in {address & -PAGE, last & -PAGE}:
                self._bring(page)
        except Exception as wrong:
            self.wrong = wrong
            raise
        return True

    def _bring(self, page: int) -> None:
        if page in self.pages:
            return
        seed = self.start.seed
        if STACK <= page < STACK_END:
            # One byte everywhere: where a compiler puts things on the stack is its own
            # affair, and what nobody has written has to be the same for both.
            data = bytes([random.Random(f"stack {seed}").randrange(256)]) * PAGE
        else:
            other = filled(seed, page, self.start.hints)
            data = self.setting.program.page(page, other if seed % 2 else bytes(PAGE)) or other
        if page == THREAD:
            # The first word of what a thread has of its own is where that is.
            data = THREAD.to_bytes(8, "little") + data[8:]
        self.uc.mem_map(page, PAGE)
        self.uc.mem_write(page, data)
        self.pages[page] = data

    def _get(self, address: int, size: int) -> bytes:
        """What is in memory, or nothing if there is none: then the run is over."""
        if not self._missing(None, 0, address, size):
            self._stop("stops: it copies from where no memory is")
            return b""
        for page in range(address & -PAGE, address + size, PAGE):
            self._bring(page)
        return bytes(self.uc.mem_read(address, size))

    def _put(self, address: int, data: bytes) -> None:
        if self._get(address, len(data)) or not data:
            self.uc.mem_write(address, data)

    def _changed(self) -> dict[int, bytes]:
        """The pages that do not hold what they held at first, but for the stack."""
        others = [page for page in self.pages if not STACK <= page < STACK_END]
        now = {page: bytes(self.uc.mem_read(page, PAGE)) for page in others}
        return {page: data for page, data in now.items() if data != self.pages[page]}

    # Calls

    def _enters(self, uc: Any, address: int, *more: Any) -> None:
        """The code has come to the start of a function that is part of it. That is a call if
        the stack is not where it was when that was entered."""
        if self.entered.get(address) != self.uc.reg_read(x86.UC_X86_REG_RSP):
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
            self._return(address + STRIDE // 2)
            return
        else:
            who = program.who(self.targets[address - STRIDE // 2])
        name = program.name_of(who)
        if name in DONE_HERE:
            self._do(name)
        else:
            self._called(Call(who, self._passed(), self._changed(), site))

    def _passed(self) -> Passed:
        read = self.uc.reg_read
        above = self._get(read(x86.UC_X86_REG_RSP) + 8, 256)
        real = tuple(read(one) & (1 << 64) - 1 for one in REAL)
        return Passed(tuple(map(read, INTEGER)), real, struct.unpack("<32Q", above))

    def _called(self, call: Call) -> None:
        sites = self.setting.sites_of(call.plain)
        site = call.site or (sites[0] if sites else None)
        key = f"{self.start.seed} {self.setting.shown(call, shared(sites))}"
        if self.awaited is not None:
            if not self.awaited[key] and call.who in self.code.in_place:
                self.inside.append(call)
                self.entered[int(call.who)] = self.uc.reg_read(x86.UC_X86_REG_RSP)
                self.uc.reg_write(x86.UC_X86_REG_RIP, call.who)
                return
            self.awaited[key] -= 1
        self.calls.append(call)
        self.met[key] += 1
        gives = site.gives if site else WORD
        value = made_up(random.Random(f"{key} {self.met[key]}"), gives, self.start.hints)
        if self._goes_on(call):
            self._return(value, gives)

    def _goes_on(self, call: Call) -> bool:
        """Whether something comes after a call. What follows one that never returns is no
        code of the function."""
        back = int.from_bytes(self._get(self.uc.reg_read(x86.UC_X86_REG_RSP), 8), "little")
        inside = back == RETURN or self.code.has(back)
        if len(self.calls) == CALLS:
            self._stop(f"makes {CALLS:,} calls")
        if self.setting.program.never_returns(call.who) or len(self.calls) == self.last:
            inside = False
        if not inside:
            self._stop(STAYS)
        return inside

    def _return(self, value: int, kind: Kind = WORD) -> None:
        """Go back to who called, with what is given back."""
        if kind.real:
            self.uc.reg_write(REAL[0], value)
        elif kind.bits:
            self.uc.reg_write(x86.UC_X86_REG_RAX, value & (1 << 64) - 1)
        if kind.bits == 128:
            self.uc.reg_write(x86.UC_X86_REG_RDX, value >> 64)
        top = self.uc.reg_read(x86.UC_X86_REG_RSP)
        self.uc.reg_write(x86.UC_X86_REG_RSP, top + 8)
        self.uc.reg_write(x86.UC_X86_REG_RIP, int.from_bytes(self._get(top, 8), "little"))

    def _do(self, name: str) -> None:
        """Do what the function of a name would do."""
        first, second, third, fourth = map(self.uc.reg_read, INTEGER[:4])
        if name in DIVISIONS:
            by = third | fourth << 64
            if not by:
                self._stop("stops: it divides by zero")
                return
            self._return(DIVISIONS[name](first | second << 64, by), Kind(128))
            return
        if third > MOST:
            self._stop(f"copies more than {MOST:,} bytes")
            return
        self._put(
            first, bytes([second & 0xFF]) * third if name == "memset" else self._get(second, third)
        )
        self._return(first)

    def result(self, kind: Kind) -> int:
        """What is given back at the end."""
        if kind.real:
            return same_number(kind.cut(self.uc.reg_read(REAL[0])), kind)
        whole = self.uc.reg_read(x86.UC_X86_REG_RAX)
        return kind.cut(whole | self.uc.reg_read(x86.UC_X86_REG_RDX) << 64)


class Careful(Run):
    """A run that also looks whether something is read on the stack that nobody has written.
    What is on the stack above the lowest address that is passed on may be written by others."""

    def __init__(self, setting: Setting, code: Code, start: Start) -> None:
        self.blind = False
        self.written = bytearray(TOP - STACK)
        self.passed = TOP
        super().__init__(setting, code, start)

    def _watch(self) -> None:
        super()._watch()
        self.uc.hook_add(unicorn.UC_HOOK_MEM_WRITE, self._writes, begin=STACK, end=TOP - 1)
        self.uc.hook_add(unicorn.UC_HOOK_MEM_READ, self._reads, begin=STACK, end=TOP - 1)

    def _writes(self, _uc: Any, _access: int, address: int, size: int, *_more: Any) -> None:
        self.written[address - STACK : address - STACK + size] = b"\1" * size

    def _reads(self, _uc: Any, _access: int, address: int, size: int, *_more: Any) -> None:
        if address < self.passed:
            self.blind |= 0 in self.written[address - STACK : address - STACK + size]

    def _called(self, call: Call) -> None:
        handed = [one for one in call.passed.whole if STACK <= one < TOP]
        self.passed = min(self.passed, *handed, TOP)
        super()._called(call)
