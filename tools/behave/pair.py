"""A function and its C, held against each other."""

from __future__ import annotations

import json
import struct
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from itertools import chain
from pathlib import Path

from ouroboros.abi.libraries import interfaces

from .follow import Follower
from .listing import (
    REGISTER,
    SITE,
    TESTED,
    UNSET,
    WORD,
    Listing,
    NotToldError,
    clang,
    numbers_in,
    understood,
)
from .program import DONE_HERE, NEW, STRIDE, Built, Program
from .run import (
    INTEGER,
    RETURNS,
    ROOM,
    SITES,
    STAYS,
    STEPS,
    Call,
    Careful,
    Code,
    Run,
    Setting,
    held_at,
    written,
)
from .start import Start, is_stack, packed

TRIES = 20
# How many starts are tried for a function that gives back 0, which may be all it gives there.
LONGER = 10 * TRIES
# How many seconds are spent at most on that, and on making a start smaller, which is only for
# who reads it.
PATIENCE = 10
# The new code may take a longer way, but no endless one.
MORE_STEPS = 10 * STEPS
# How far below its place the stack is put to see whether that place matters. Compilers count
# on 16 and on no higher power of two.
ELSEWHERE = 0x12350
TRAPPED = "stops: Invalid instruction (UC_ERR_INSN_INVALID)"
# What of a library changes nothing that somebody else could see.
HARMLESS = {"strlen", "strcmp", "strncmp", "strchr", "strrchr", "strstr", "memcmp", "memchr"}
SAME, DIFFERENT, NOT_TOLD = "same", "different", "not told"


def is_harmless(program: Program, who: str | int) -> bool:
    """Whether a function changes nothing that somebody else could see. `ouro` has to say so,
    and no run of the function may show it wrong."""
    if isinstance(who, str):
        return who in HARMLESS
    if who not in program.harmless:
        # One that calls itself is so if the rest of it is.
        program.harmless[who] = True
        program.harmless[who] = _claims_no_change(program, who) and _changes_nothing(program, who)
    return program.harmless[who]


def _claims_no_change(program: Program, who: int) -> bool:
    function = program.db.function_at(who)
    told = json.loads(function.signature) if function and function.signature else {}
    return told.get("changes") is False


def _changes_nothing(program: Program, who: int) -> bool:
    return not any(
        run.memory or not all(is_harmless(program, call.who) for call in run.calls)
        for run in _runs(program, who)
    )


def _runs(program: Program, who: int, tries: int = TRIES) -> Iterator[Run]:
    """A function of the program, run by itself from one start after the other."""
    setting = Setting(program, [WORD] * len(INTEGER))
    for seed in range(tries):
        yield Run(setting, Code.of(program, who), Start.of(seed, setting.takes))


def is_silent(program: Program, who: str | int) -> bool:
    """Whether a function gives nothing back: it always leaves alone what a result would be
    in, and who calls it may still have something there."""
    if isinstance(who, str) or not program.own(who):
        return False
    if who not in program.silent:
        ended = (run for run in _runs(program, who) if run.end == RETURNS)
        kept = next(ended, None)
        program.silent[who] = kept is not None and all(
            run.left & WORD.cut(-1) == run.first for run in chain([kept], ended)
        )
    return program.silent[who]


def is_short(program: Program, who: str | int) -> bool:
    """Whether a function always clears what is above the 32 bits of its result. Who calls it
    may use all 64 then."""
    who = program.slots.get(program.stubs.get(who, 0), who) if isinstance(who, int) else who
    if isinstance(who, str) or not program.own(who):
        return False
    if who not in program.short:
        program.short[who] = 0 < _largest(program, who) < 1 << 32
    return program.short[who]


def _largest(program: Program, who: int) -> int:
    """The largest number that a function leaves as its result, from one start after the other."""
    largest, end = 0, time.process_time() + PATIENCE
    for seed, run in enumerate(_runs(program, who, LONGER)):
        largest = max(largest, WORD.cut(run.left) if run.end == RETURNS else 0)
        if (largest and seed >= TRIES) or time.process_time() > end:
            break
    return largest


def _last(run: Run) -> tuple[int, str | int | None]:
    """How many calls a run made, and of whom the last one was."""
    return len(run.calls), run.calls[-1].who if run.calls else None


class WorthlessError(Exception):
    """A start at which the original does nothing that can be compared."""


@dataclass(frozen=True, slots=True)
class Verdict:
    said: str
    why: str = ""
    # From how many starts the two were compared.
    tries: int = 0
    # How many bytes the original's code has, and how many of them were run.
    size: int = 0
    ran: int = 0
    # Where the program has the function.
    place: int | None = None
    # Whether the C has a variable that it may read before anybody has set it.
    unset: bool = False
    # What the C hands over on the stack that is something else to who is called, if there is such.
    handed: str = ""

    @property
    def share(self) -> float:
        return self.ran / max(self.size, 1)


class Pair:
    """A function of the program and the C that was written for it."""

    def __init__(self, program: Program, listing: Listing, name: str, scratch: Path) -> None:
        self.program = program
        entry = program.place_of(name)
        if entry is None or not program.own(entry):
            raise NotToldError("the program has no function of this name")
        self.unset, self.handed = False, ""
        alone = listing.alone(name)
        tested = understood(alone, scratch)
        self.source = scratch / "tested.c"
        self.source.write_bytes(tested.rewritten())
        for site in tested.sites:
            if site.name and not program.knows(site.name):
                raise NotToldError(f"uses `{site.name}`, and nobody says what that does")
        self.options = alone.options
        built = self._built()
        self.names, self.gives = tuple(tested.takes), tested.gives
        takes = tuple(tested.takes.values())
        self.setting = Setting(program, takes, tested.sites, built, alone.bare)
        self.old = Code.of(program, entry)
        called = {program.who_is(site.name) for site in tested.sites if site.name}
        known = frozenset(who for who in called if isinstance(who, int) and program.db.spans(who))
        own = sorted([(NEW, built.stop), *(one for who in known for one in program.own(who))])
        self.new = Code(built.start, own, MORE_STEPS, 2 * ROOM, built.parts, known)
        self.guarded: Code | None = None
        self.hints = tuple(sorted(numbers_in(listing.functions[name])))
        # The bytes of the original that were run at some start, and who it called there.
        self.seen: set[int] = set()
        self.called: set[str | int] = set()

    def _built(self, *options: str) -> Built:
        made = self.source.with_suffix(".o")
        clang(*self.options, *options, "-c", "-o", str(made), str(self.source))
        return Built(made, self._place)

    def _steps_out(self, setting: Setting, start: Start, old: Run) -> bool:
        """Whether the C reaches beyond an array of its own from this start. It is compiled
        once more to know, so that it stops where it does."""
        if self.guarded is None:
            built = self._built("-fsanitize=bounds", "-fsanitize-trap=bounds")
            own = [(NEW, built.stop), *(one for one in self.new.own if one[0] < NEW)]
            self.guarded = replace(self.new, start=built.start, own=sorted(own), parts=built.parts)
        return Follower(setting, self.guarded, start, old).end == TRAPPED

    def _place(self, name: str) -> int | None:
        """The address of what the new code names, None for what is its own."""
        if name.startswith(SITE):
            return SITES + STRIDE * int(name.removeprefix(SITE))
        if name.startswith(REGISTER):
            held = name.removeprefix(REGISTER)
            # The compiler left this in, so there is a way on which it is read.
            self.unset |= held == UNSET
            place = held_at(held)
            if place is None:
                raise NotToldError(f"asks for the register `{held}`")
            return place
        if name in DONE_HERE:
            return self.program.done_here(name)
        return None if name == TESTED else self.program.place_of(name)

    # What is the same

    def compare(self, start: Start) -> str | None:
        """What the C does otherwise from a start, or None if nothing."""
        why = self._compared(self.setting, start)
        silent = frozenset(who for who in self.called if why and is_silent(self.program, who))
        short = frozenset(who for who in self.called if why and self._is_short(who))
        if silent or short:
            # The original can go by what these leave alone, or clear.
            why = self._compared(replace(self.setting, silent=silent, short=short), start)
        return why

    def _is_short(self, who: str | int) -> bool:
        """Whether a function gives back no more than 32 bits. The C or a header has to say so,
        and no run of the function may show it wrong."""
        sites = [site for site in self.setting.sites_of(who) if site.name]
        headers = [interfaces().functions.get(site.name or "") for site in sites]
        says = [site.gives.bits <= 32 for site in sites]
        says += [header.gives[1:] == "4" for header in headers if header]
        return any(says) and is_short(self.program, who)

    def _begun(self, setting: Setting, start: Start) -> tuple[Start, Run]:
        """A run of the original, and what it started from. A compiler splits pieces off from a
        function, such as what cleans up after an exception, and these work in its frame. What
        such a piece looks for there is there: the guard of the stack, and where to go back to."""
        old = Run(setting, self.old, start)
        # A frame has one of each.
        for _ in range(2):
            missing = Careful(setting, self.old, start).missing if old.end == STAYS else {}
            there = replace(start, frame={**start.frame, **missing})
            other = Run(setting, self.old, there) if missing else old
            if (other.end, _last(other)) == (old.end, _last(old)):
                # It was not for this that the code came to its end.
                break
            start, old = there, other
        return start, old

    def _compared(self, setting: Setting, start: Start) -> str | None:
        start, old = self._begun(setting, start)
        if old.end not in (RETURNS, STAYS):
            raise WorthlessError(old.end)
        for place, size in old.seen:
            self.seen.update(range(place, place + size))
        self.called |= {call.who for call in old.calls}
        new = Follower(setting, self.new, start, old)
        why = self._differs(old, new)
        if doubt := self._doubt(setting, start, old, new) if why else new.doubt:
            raise WorthlessError(doubt)
        if new.handed and not self.handed:
            self.handed = f"{self._start(start)}: {new.handed}"
        return why

    def _doubt(self, setting: Setting, start: Start, old: Run, new: Run) -> str:
        """Why a difference from a start says nothing of the C, or an empty text if it does."""
        careful = Careful(setting, self.old, start)
        if careful.blind:
            return "reads from the stack what nobody has written"
        if careful.overrun and Together(setting, old, new).same_but_for_the_last():
            return "writes over the guard of its stack"
        if self._is_tied(setting, start, old):
            return "does something else when its stack is elsewhere"
        if self._steps_out(setting, start, old):
            return "ends well, but the C steps out of an array of its own"
        return ""

    def _is_tied(self, setting: Setting, start: Start, old: Run) -> bool:
        """Whether the original differs from itself where only its stack is elsewhere. Then it
        makes a number from an address there, and the C has its variables at other addresses. To
        come to other memory is enough: what it writes there may be what was there before."""
        _, other = self._begun(setting, replace(start, top=start.top - ELSEWHERE))
        mine, its = ({page for page in run.pages if not is_stack(page)} for run in (old, other))
        return mine != its or bool(self._differs(old, other))

    def _differs(self, old: Run, new: Run) -> str | None:
        together = Together(self.setting, old, new)
        if why := together.calls_differ():
            return why
        if new.end != old.end:
            return f"the original {old.end}, and the C {new.end}"
        if old.end == STAYS:
            return None
        if why := together.memory_differs(old.memory, new.memory):
            return f"at the end {why}"
        mine, its = (self.setting.plain(run.result(self.gives)) for run in (old, new))
        if self.gives.bits and mine != its:
            return f"gives back {written(mine)}, and the C {written(its)}"
        return None

    def told(self, said: str, tries: int, why: str = "") -> Verdict:
        """The verdict, with how much of the original's code was run at some start."""
        spans = self.program.db.spans(self.old.start)
        every = {at for start, stop in spans for at in range(start, stop)}
        ran = len(every & self.seen)
        return Verdict(said, why, tries, len(every), ran, unset=self.unset, handed=self.handed)

    # The search

    def judge(self, tries: int) -> Verdict:
        """Start both from one seed after the other, until they do not do the same."""
        told, reasons = 0, Counter[str]()
        for seed in range(tries):
            start = Start.of(seed, self.setting.takes, self.hints)
            try:
                why = self.compare(start)
            except WorthlessError as reason:
                reasons[str(reason)] += 1
                continue
            told += 1
            if why:
                start, why = self._smallest(start, why)
                return self.told(DIFFERENT, told, f"{self._start(start)}: {why}")
        if not told:
            ((reason, _),) = reasons.most_common(1)
            why = f"no start is worth anything: mostly the original {reason}"
            return Verdict(NOT_TOLD, why, unset=self.unset)
        return self.told(SAME, told)

    def _smallest(self, start: Start, why: str) -> tuple[Start, str]:
        """Make each number that is given as small as it can be while the two still differ."""
        end = time.process_time() + PATIENCE
        for at in range(len(start.given)):
            if time.process_time() < end:
                start, why = self._smaller(start, at) or (start, why)
        return start, why

    def _smaller(self, start: Start, at: int) -> tuple[Start, str] | None:
        kind = self.setting.takes[at]
        for number in range(17):
            small = packed(number, kind) if kind.real else number
            tried = replace(start, given=(*start.given[:at], small, *start.given[at + 1 :]))
            if why := self._still_differs(tried):
                return tried, why
        return None

    def _still_differs(self, start: Start) -> str | None:
        try:
            return self.compare(start)
        except WorthlessError:
            return None

    def _start(self, start: Start) -> str:
        takes = zip(self.names, self.setting.takes, start.given, strict=True)
        given = [f"{name} = {written(kind.cut(number))}" for name, kind, number in takes]
        return ", ".join([f"seed {start.seed}", *given])


@dataclass(frozen=True, slots=True)
class Together:
    """A run of the original and another one, mostly of the new code, from the same start."""

    setting: Setting
    old: Run
    new: Run

    def calls_differ(self) -> str | None:
        """The first call that the two do not both make. Where they make the same in another
        order, this is None if the order cannot matter."""
        why = self._in_order(self.old.calls, self.new.calls)
        if why is None:
            return None
        old, free = self._apart(self.old.calls)
        new, its = self._apart(self.new.calls)
        if not free or len(free) != len(its):
            return why
        return self._in_order(old, new) or self._in_any_order(free, its)

    def same_but_for_the_last(self) -> bool:
        """Whether the two make the same calls up to the last one of the original."""
        last = len(self.old.calls) - 1
        return self._in_order(self.old.calls[:last], self.new.calls[:last]) is None

    def _apart(self, calls: list[Call]) -> tuple[list[Call], list[tuple[int, Call]]]:
        """The calls that change something, and those that do not, each of these with how many
        of the others come before it."""
        bound: list[Call] = []
        free: list[tuple[int, Call]] = []
        for call in calls:
            if is_harmless(self.setting.program, call.who):
                free.append((len(bound), call))
            else:
                bound.append(call)
        return bound, free

    def _in_order(self, old: list[Call], new: list[Call]) -> str | None:
        for at, one in enumerate(old):
            why = self._call_differs(one, new[at]) if at < len(new) else ""
            if why is not None:
                why = self._meant(one) or why
            if why:
                return f"call {at + 1}: {why}"
        for calls, more, whose in ((old, new, "original"), (new, old, "C")):
            if len(calls) > len(more):
                return f"only the {whose} goes on to call {self.setting.shown(calls[len(more)])}"
        return None

    def _meant(self, one: Call) -> str | None:
        """How a call that the original makes differs from one of the same function that ran in
        place, because the C passes something else."""
        same = (other for other in self.new.inside if other.plain == one.plain)
        return next(filter(None, (self._call_differs(one, other) for other in same)), None)

    def _in_any_order(self, old: list[tuple[int, Call]], new: list[tuple[int, Call]]) -> str | None:
        """What only the original calls between two calls that change something."""
        for before, one in old:
            near = (held for held in new if held[0] == before)
            same = next((held for held in near if not self._call_differs(one, held[1])), None)
            if same is None:
                return f"only the original calls {self.setting.shown(one)}"
            new.remove(same)
        return None

    def _call_differs(self, one: Call, other: Call) -> str | None:
        takes = other.site.takes if other.site and one.plain == other.plain else None
        mine = self.setting.shown(one, other.needs() if other.needs else takes)
        its = self.setting.shown(other)
        if mine != its:
            return f"the original has {mine}, and the C {its}"
        why = self.memory_differs(one.memory, other.memory)
        return f"at {mine} {why}" if why else None

    def memory_differs(self, one: dict[int, bytes], other: dict[int, bytes]) -> str | None:
        """The first place where memory does not hold the same."""
        for page in sorted(one.keys() | other.keys()):
            first = self.old.pages.get(page) or self.new.pages[page]
            why = self._page_differs(page, one.get(page, first), other.get(page, first))
            if why:
                return why
        return None

    def _page_differs(self, page: int, mine: bytes, its: bytes) -> str | None:
        plain = self.setting.plain
        words = zip(struct.iter_unpack("<Q", mine), struct.iter_unpack("<Q", its), strict=True)
        for at, ((this,), (that,)) in enumerate(words):
            if this != that and plain(this) != plain(that) and not self._leads_there(mine, its, at):
                return f"{page + 8 * at:#x} holds {this:#x}, and with the C {that:#x}"
        return None

    def _leads_there(self, mine: bytes, its: bytes, word: int) -> bool:
        """Whether a word differs only by the address of the same text, or of something on the
        stack, that starts in the word but not where that does, or in the one before."""
        at = next(at for at in range(8 * word, 8 * word + 8) if mine[at] != its[at])
        for start in range(max(at - 7, 0), at + 1):
            this, that = (int.from_bytes(held[start : start + 8], "little") for held in (mine, its))
            if self.setting.plain(this) == self.setting.plain(that):
                return mine[start + 8 : 8 * word + 8] == its[start + 8 : 8 * word + 8]
        return False


def verdict_on(program: Program, listing: Listing, name: str, tries: int = TRIES) -> Verdict:
    """What can be said of one function."""
    with tempfile.TemporaryDirectory() as scratch:
        try:
            verdict = Pair(program, listing, name, Path(scratch)).judge(tries)
        except NotToldError as reason:
            verdict = Verdict(NOT_TOLD, str(reason))
    return replace(verdict, place=program.place_of(name))
