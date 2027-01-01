"""The new code, run after the original, and what the two pass to others followed there."""

from __future__ import annotations

import random
import struct
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import takewhile

from ouroboros.abi.libraries import interfaces

from .handed import Frame, Handed
from .listing import ANOTHER, STACKED, WORD, Another, Kind, Site, given_back
from .program import KERNEL, SERVICE, Program, services
from .run import (
    CALLS,
    GUARD,
    INTEGER,
    OTHER,
    REAL,
    REGISTERS,
    RETURN,
    RETURNS,
    RSP,
    STAYS,
    Call,
    Code,
    Passed,
    Run,
    Setting,
    held_at,
)
from .start import STACK_END, Start, made_up, places

# What a call gives back if nobody says which: a whole number, or a real one.
EITHER = (WORD, Kind(64, real=True))
# Where a function can find something when it starts, whatever it takes.
WORDS_ABOVE = 8
ALL = (*(WORD for _ in INTEGER), *(EITHER[1] for _ in REAL), *(WORD for _ in range(WORDS_ABOVE)))
# The places of all these, and what is put there to see whether somebody looks at it.
PLACES = [*places(ALL)]
NOTHING = 0x2B2B_2B2B_2B2B_2B2B
# How many calls deep what is passed is followed, and how often it has to turn out that who
# is called does not look at something before that is believed.
DEEPEST, CONVINCED = 6, 20
# How many of the calls that are still to come one of the C may be.
NEAR = 8
# Where a function may leave something else than it found, by the rules for calls and beside its
# result. How many runs show where it does, and how many functions that it leads to are run.
WHOLE = [*INTEGER, REGISTERS["R10"], REGISTERS["R11"]]
FREE = [*WHOLE, *(REGISTERS[f"XMM{number}"] for number in range(16))]
SHOWS, FAR = 3, 20
# How much `futex` takes for what it can do, by its manual page: to wait, to wake, to tell a
# file, and to take, leave and try a lock that lends its priority. The rest takes more, and a
# start can ask for it with a number that no caller would give, so nothing is said of that.
FUTEX = {0: 4, 1: 3, 2: 3, 6: 4, 7: 2, 8: 2, 13: 4}


class UnknownError(Exception):
    """Something else is passed to somebody, and nobody says whether that matters."""


class EndlessError(UnknownError):
    """What the C leaves out makes a difference, but only to somebody who comes to no end."""


def asked(call: Call) -> tuple[str, int | None, tuple[int, ...]]:
    """The service that the system is asked for: its name, how much it takes, if that is known,
    and what is where that would be."""
    words = *call.passed.whole, *call.passed.above
    if call.who == SERVICE:
        name, count = services().get(words[0], (str(words[0]), None))
        words = words[1:]
    else:
        name = str(call.who).removeprefix(KERNEL)
        count = dict(services().values()).get(name)
    if name == "futex":
        # What this one takes depends on what is to be done.
        count = FUTEX.get(words[1] & 0x7F)
    return name, count, words[: len(INTEGER) if count is None else count]


class Leaving(Run):
    """A run that also notes in which registers it leaves something else."""

    def _go(self) -> None:
        held = [*map(self.uc.reg_read, FREE)]
        super()._go()
        left = map(self.uc.reg_read, FREE)
        self.spoiled = {one for one, was, now in zip(FREE, held, left, strict=True) if was != now}


def _spoils(program: Program, who: str | int) -> tuple[set[int], list[str | int]]:
    """In which registers a function was seen to leave something else, and whom it called."""
    if isinstance(who, str) or not program.own(who):
        # Of who is in a library, or at an address that is worked out, a compiler knows nothing.
        asks = who == SERVICE or str(who).startswith(KERNEL)
        return set() if asks else {*FREE}, []
    if who not in program.spoils:
        setting, code = Setting(program, ALL), Code.of(program, who)
        runs = [Leaving(setting, code, Start.of(seed, ALL)) for seed in range(SHOWS)]
        called = dict.fromkeys(call.who for run in runs for call in run.calls)
        program.spoils[who] = set().union(*(run.spoiled for run in runs)), [*called]
    return program.spoils[who]


def spoiled(program: Program, who: str | int) -> set[int]:
    """The registers that no compiler counts on behind a call of a function, as that leaves
    something else there, or somebody does whom it leads to. On the others one may count that
    knows the function."""
    found, led = set[int](), [who]
    for one in led:
        registers, called = _spoils(program, one)
        found |= registers
        led += [other for other in called if other not in led][: FAR - len(led)]
    return found


class Spoiling(Run):
    """A run in which each call leaves something else where who is called does so."""

    def _note(self, call: Call) -> None:
        for register in sorted(spoiled(self.setting.program, call.who)):
            dice = random.Random(f"{self._key(call)} {len(self.calls)} {register}")
            self.uc.reg_write(register, made_up(dice, EITHER[register not in WHOLE]))
        super()._note(call)


class Follower(Run):
    """The new code, running from where the original did. Where it makes the same call, it gets
    the same back."""

    def __init__(self, setting: Setting, code: Code, start: Start, old: Run) -> None:
        self.old = old
        # The calls of the original that no call of this code was found to be.
        self.apart = [*old.calls]
        # What cannot be known of what it passes, if there is something.
        self.doubt = ""
        # What a call of it would have to pass to be one of the original.
        self.needs: Callable[[], Sequence[Kind | None]] | None = None
        # What somebody makes something else of that it hands over on the stack, if there is such.
        self.handed = ""
        super().__init__(setting, code, start, len(old.calls) if old.end == STAYS else CALLS)

    def _called(self, call: Call) -> None:
        self.needs = None
        twin = self._twin(call)
        call = replace(call, needs=self.needs if twin is None else None)
        if twin is not None:
            self.apart = [one for one in self.apart if one is not twin]
            self.handed = self.handed or self._hands_over(twin, call)
            call = replace(call, passed=twin.passed)
        elif call.who in self.code.holds and not self._awaited(self._key(call)):
            self.inside.append(call)
            self.entered[int(call.who)] = self.uc.reg_read(RSP)
            self._go_to(int(call.who))
            return
        super()._called(call)

    def _hands_over(self, one: Call, call: Call) -> str:
        """What is behind an address on the stack that both pass and that who is called makes
        something else of with the C. Nothing is said of who goes by what nobody has written."""
        handed = self._handed(one, call)
        if not handed.differences:
            return ""
        gives = given_back([call.site] if call.site else [], EITHER)
        both = Followed(self.setting, self.start, one, one, self.old.code.start, gives, there=True)
        # Who reads on over what nobody has written comes to what is not meant for it. With zeros
        # in its place it comes to an end.
        emptied = handed.one.replaced(handed.one.blank, b"\0")
        if not all(both.minds(each, handed.differences) for each in (handed.one, emptied)):
            return ""
        alone = (word for word in handed.words() if both.minds(handed.one, word))
        found = handed.told(next(alone, handed.differences))
        return f"call {len(self.calls) + 1}: {self.setting.program.name_of(one.who)} finds {found}"

    def _handed(self, one: Call, call: Call) -> Handed:
        """What is behind the addresses on the stack that both pass."""
        takes = call.site.takes if call.site else ()
        passed = {
            at: (one.passed.value(place, WORD), call.passed.value(place, WORD))
            for at, place in enumerate(places(takes), 1)
        }
        blank = self._unwritten(STACKED)
        mine, its = (Frame(each.stack, blank) for each in (one, call))
        for number in self._own():
            mine = mine.replaced(number, blank * 8)
        return Handed(mine, its, passed, self.setting.plain)

    def _own(self) -> Iterator[bytes]:
        """What a code puts on the stack for itself alone: the guard, where to go back to, and
        what registers held in which nobody passes anything. The C does that in its own way."""
        yield RETURN.to_bytes(8, "little")
        yield self._get(GUARD, 8)
        names = [name for name, register in REGISTERS.items() if register in OTHER]
        for place in filter(None, map(held_at, names)):
            yield bytes(self.uc.mem_read(place, 8))

    def _awaited(self, key: str) -> bool:
        """Whether the original makes a call that this code has yet to make."""
        return self.old.met[key] > self.met[key]

    def _twin(self, call: Call) -> Call | None:
        """The call of the original that this one comes to the same as, though it passes
        something else, or None if there is none. If that is nowhere sure, it is the one most
        like it."""
        doubts: list[tuple[int, str, Call]] = []
        for one in self._likely(call):
            doubt = self._doubt(one, call)
            if doubt == "":
                return one
            if doubt:
                doubts.append((self._unlike(one, call), doubt, one))
        _, self.doubt, one = min(doubts, key=lambda each: each[0], default=(0, self.doubt, None))
        return one

    def _likely(self, call: Call) -> list[Call]:
        """The calls of the original that one of the C may be: the next ones of the same
        function, and the one most like it. Where C says of every function what it takes, only
        the very same will do, and that needs no search."""
        others = [one for one in self.apart if one.who == call.who]
        if not self.setting.bare:
            others = [one for one in others if not self._unlike(one, call)]
        return [*others[:NEAR], *sorted(others, key=lambda one: self._unlike(one, call))[:1]]

    def _unlike(self, one: Call, call: Call) -> int:
        """In how many of its arguments a call of the original is another one than this."""
        takes = call.site.takes if call.site else ()
        mine, its = (self.setting.arguments(each, takes) for each in (one, call))
        return sum(here != there for here, there in zip(mine, its, strict=True))

    def _doubt(self, one: Call, call: Call) -> str | None:
        """What cannot be known if a call of the C is taken for one of the original: nothing if
        nobody can tell the two apart, and None if somebody can."""
        gives = given_back([call.site] if call.site else [], EITHER)
        both = Followed(self.setting, self.start, one, one, self.old.code.start, gives)
        try:
            if not replace(both, other=replace(one, passed=self._given(one, call))).same():
                return None
            needs = self._needs(both, call.site) if call.site else None
        except UnknownError as reason:
            return f"{reason}"
        self.needs = self.needs or needs
        return None if needs else ""

    def _given(self, one: Call, call: Call) -> Passed:
        """What the original passes, but for what the C is known to pass something else for."""
        if call.site is None:
            return call.passed
        held = {name: [*getattr(one.passed, name)] for name in ("whole", "real", "above")}
        takes = call.site.takes
        for (where, at), kind in zip(places(takes), takes, strict=True):
            mine, its = (
                self.setting.plain(each.passed.value((where, at), kind)) for each in (one, call)
            )
            if kind is not None and mine != its:
                size = 2 if kind.bits == 128 else 1
                held[where][at : at + size] = getattr(call.passed, where)[at : at + size]
        return Passed(**{name: tuple(words) for name, words in held.items()})

    def _needs(self, both: Followed, site: Site) -> Callable[[], Sequence[Kind | None]] | None:
        """Says what a call would have to pass, if the C leaves something out or does not know
        it though who is called makes something of it. None if there is no such."""
        takes = ANOTHER.get(site.name or "", Another("")).own(site.takes)
        said = [place for place, kind in zip(places(takes), takes, strict=True) if kind]
        top, shown = both.one.top + 8, self._shown(both.one, said)
        left = [
            (where, at)
            for where, at in PLACES
            if (where, at) not in said and (where != "above" or top + 8 * at + 8 <= shown)
        ]
        return partial(both.first_missed, takes, left) if both.misses(left) else None

    def _shown(self, one: Call, said: Sequence[tuple[str, int]]) -> int:
        """From where on others may have been told of what is on the stack at a call of the
        original, for which C says what is passed. Who reads there may not have been passed
        it."""
        calls = [*takewhile(lambda call: call is not one, self.old.calls), one]
        words = [word for call in calls for word in call.passed.whole]
        words += [one.passed.value(place, WORD) for place in said if place[0] == "above"]
        # What is passed may lead to memory that leads there. Nothing leads to what is only
        # passed on the stack.
        pages = [*one.stack.values(), *one.memory.values()]
        words += [word for page in pages for (word,) in struct.iter_unpack("<Q", page)]
        return min((word for word in words if one.top < word < STACK_END), default=STACK_END)


@dataclass(frozen=True, slots=True)
class Followed:
    """Two calls that differ in what is passed to a function, or in what is on the stack there.

    What is in a register at a call is often only left there, and C may have lost sight of it.
    So the code of who is called is run once as the one leaves things and once as the other
    does.
    """

    setting: Setting
    start: Start
    one: Call
    other: Call
    # Whose call it is. What a function looks at can hang on what it is told besides, and one
    # caller mostly tells it the same.
    caller: int
    # What of the result somebody may look at.
    gives: Sequence[Kind] = EITHER
    # How many calls were followed to come to these.
    deep: int = 0
    # Whether the other is the one without something that the C does not pass.
    leaves_out: bool = False
    # The runs from calls of the original, which many others are held against.
    runs: dict[int, Run] = field(default_factory=dict)
    # Whether they differ in what is handed over on the stack.
    there: bool = False

    def same(self) -> bool:
        """Whether nobody can tell the two apart."""
        one, other = self.one, self.other
        if (one.who, one.memory) != (other.who, other.memory):
            return False
        if (one.passed, one.stack) == (other.passed, other.stack):
            return True
        if isinstance(one.who, str):
            asks = one.who == SERVICE or one.who.startswith(KERNEL)
            return self._asks_the_same() if asks else self._is_given_the_same(one.who)
        code = Code.of(self.setting.program, one.who)
        if not code.own or self.deep == DEEPEST:
            raise UnknownError(self._unknown())
        places = zip(
            [*one.passed.words, one.stack], [*other.passed.words, other.stack], strict=True
        )
        apart = [(self.caller, one.who, at) for at, (mine, its) in enumerate(places) if mine != its]
        # Who did not look at one object is not believed to look at no other.
        ignored = Counter() if self.there else self.setting.program.ignored
        if all(ignored[asked] >= CONVINCED for asked in apart):
            return True
        if id(one) not in self.runs:
            self.runs[id(one)] = self._run(code, one)
        mine = self.runs[id(one)]
        if not self._alike(mine, self._run(code, other)) and not self._alike(
            self._run(code, one, Spoiling), self._run(code, other, Spoiling)
        ):
            if (self.leaves_out or self.there) and mine.end not in (RETURNS, STAYS):
                # From a made-up number it can run on through memory that is not its own, and
                # then it makes something of every word there.
                raise EndlessError(self._unknown())
            for asked in apart:
                del ignored[asked]
            return False
        if mine.end not in (RETURNS, STAYS):
            raise UnknownError(self._unknown())
        ignored.update(apart)
        return True

    def minds(self, frame: Frame, places: Mapping[int, int]) -> bool:
        """Whether it makes a difference to who is called if other bytes are in some places of
        the stack."""
        one, other = map(self._with, (frame, frame.changed(places)))
        try:
            return not replace(self, one=one, other=other, runs={}).same()
        except UnknownError:
            return False

    def _with(self, frame: Frame) -> Call:
        """The call of the original, with this on the stack."""
        above = struct.unpack("<32Q", frame.at(self.one.top + 8, 256))
        passed = replace(self.one.passed, above=above)
        return replace(self.one, stack=dict(frame.pages), passed=passed)

    def misses(self, places: Sequence[tuple[str, int]]) -> bool:
        """Whether who is called makes something of what is in one of some places. If nobody
        knows, C that passes nothing there may be right."""
        held = {
            name: tuple(
                NOTHING if (name, at) in places else word
                for at, word in enumerate(getattr(self.one.passed, name))
            )
            for name in ("whole", "real", "above")
        }
        other = replace(self.one, passed=Passed(**held))
        try:
            return not replace(self, other=other, leaves_out=True).same()
        except EndlessError:
            raise
        except UnknownError:
            return False

    def first_missed(
        self, takes: Sequence[Kind | None], left: Sequence[tuple[str, int]]
    ) -> Sequence[Kind | None]:
        """What a call passes, with the first of the places left out that is missed."""

        def missed(at: int) -> bool:
            try:
                return self.misses(left[: at + 1])
            except EndlessError:
                return False

        # The more is left out the more is missed, so this is found by halves.
        last = left[bisect_left(range(len(left) - 1), True, key=missed)]
        more = EITHER[1] if last[0] == "real" else WORD
        whole = [*takes, *(more for _ in ALL)]
        at = [*places(whole)].index(last)
        return *whole[:at], more, *takes[at + 1 :]

    def _unknown(self) -> str:
        who, program = self.one.who, self.setting.program
        # Another address at each start would be another reason at each.
        named = isinstance(who, str) or program.own(who)
        name = program.name_of(who) if named else "an address"
        return f"calls {name}, the C passes something else, and nobody can say if that matters"

    def _asks_the_same(self) -> bool:
        """Whether two services are the same: in the registers that one does not take there
        may be anything."""
        (name, count, mine), (other, _count, its) = asked(self.one), asked(self.other)
        if count is None and name == other and mine != its:
            raise UnknownError(self._unknown())
        return (name, mine) == (other, its)

    def _is_given_the_same(self, who: str) -> bool:
        """Whether a library's function is given the same, by what its header says it takes."""
        known = interfaces().functions.get(who)
        if known is None or not {kind[:1] for kind in known.takes} <= {*"iupf"}:
            raise UnknownError(self._unknown())
        takes = [Kind(8 * int(kind[1:]), real=kind[0] == "f") for kind in known.takes]
        one, other = (
            [
                call.passed.value(place, kind)
                for place, kind in zip(places(takes), takes, strict=True)
            ]
            for call in (self.one, self.other)
        )
        if known.variadic and one == other:
            raise UnknownError(self._unknown())
        return one == other

    def _run(self, code: Code, call: Call, kind: type[Run] = Run) -> Run:
        """The code of who is called, run from how things are at a call."""
        passed = call.passed
        given = (*passed.whole, *passed.real, *passed.above[:WORDS_ABOVE])
        memory = call.memory | call.stack
        start = replace(self.start, given=given, memory=memory, top=call.top, frame={})
        return kind(Setting(self.setting.program, ALL), code, start)

    def _given_back(self, run: Run, call: Call) -> Iterator[tuple[int, int | None]]:
        """The parts of what a run of who is called gives back, each with what was there before.
        If a part is only that, it is no result: the upper half of a wide number, or a real one
        that nobody says is given back."""
        for kind in self.gives if run.end == RETURNS else ():
            number = run.result(kind)
            if kind.real:
                said = len(self.gives) == 1
                yield number, None if said else call.passed.value(("real", 0), kind)
            else:
                yield WORD.cut(number), None
                yield number >> 64, call.passed.whole[2]

    def _alike(self, one: Run, other: Run) -> bool:
        """Whether two runs of who is called did the same, as far as others can tell."""
        if (one.end, one.memory, len(one.calls)) != (other.end, other.memory, len(other.calls)):
            return False
        back = self._given_back(one, self.one), self._given_back(other, self.other)
        for (mine, was), (its, had) in zip(*back, strict=True):
            if mine != its and (mine, its) != (was, had):
                return False
        deeper = replace(self, caller=self.one.who, gives=EITHER, deep=self.deep + 1)
        both = zip(one.calls, other.calls, strict=True)
        return all(replace(deeper, one=mine, other=its).same() for mine, its in both)
