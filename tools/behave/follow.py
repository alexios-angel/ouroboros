"""The new code, run after the original, and what the two pass to others followed there."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import cache

from ouroboros.abi.libraries import interfaces
from ouroboros.abi.syscalls import ARITY, LINUX_X86_64, sysv

from .listing import WORD, Kind, given_back
from .program import SERVICE
from .run import CALLS, INTEGER, REAL, RETURNS, RSP, STAYS, Call, Code, Passed, Run, Setting
from .start import Start, places

# What a call gives back if nobody says which: a whole number, or a real one.
EITHER = (WORD, Kind(64, real=True))
# Where a function can find something when it starts, whatever it takes.
WORDS_ABOVE = 8
ALL = (*(WORD for _ in INTEGER), *(EITHER[1] for _ in REAL), *(WORD for _ in range(WORDS_ABOVE)))
# How many calls deep what is passed is followed, and how often it has to turn out that who
# is called does not look at something before that is believed.
DEEPEST, CONVINCED = 6, 20
# How many of the calls that are still to come one of the C may be.
NEAR = 8
# How much `futex` takes for each thing it can do, where that is not all: to wait, to wake.
FUTEX = {0: 4, 1: 3}


class UnknownError(Exception):
    """Something else is passed to somebody, and nobody says whether that matters."""


@cache
def services() -> dict[int, tuple[str, int]]:
    """The services of the system by their numbers: what each is called, and how much it takes.
    Where `ouro` does not know that, the library's function of the same name says it. One that
    neither knows is left out."""
    found = {number: (name, ARITY[name]) for number, name in LINUX_X86_64.items()}
    for name, numbers in sysv()["calls"].items():
        header = interfaces().functions.get(name)
        if header and not header.variadic and "linux" in numbers:
            found.setdefault(numbers["linux"], (name, len(header.takes)))
    return found


class Follower(Run):
    """The new code, running from where the original did. Where it makes the same call, it gets
    the same back."""

    def __init__(self, setting: Setting, code: Code, start: Start, old: Run) -> None:
        self.old = old
        # The calls of the original that no call of this code was found to be.
        self.apart = [*old.calls]
        # The calls that it makes beside those of the original, which run in place.
        self.inside: list[Call] = []
        # What cannot be known of what it passes, if there is something.
        self.doubt = ""
        super().__init__(setting, code, start, len(old.calls) if old.end == STAYS else CALLS)

    def _called(self, call: Call) -> None:
        twin = self._twin(call)
        if twin is not None:
            self.apart = [one for one in self.apart if one is not twin]
            call = replace(call, passed=twin.passed)
        elif call.who in self.code.holds and not self._awaited(self._key(call)):
            self.inside.append(call)
            self.entered[int(call.who)] = self.uc.reg_read(RSP)
            self._go_to(int(call.who))
            return
        super()._called(call)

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
        others = [one for one in self.apart if one.who == call.who] if self.setting.bare else []
        return [*others[:NEAR], *sorted(others, key=lambda one: self._unlike(one, call))[:1]]

    def _unlike(self, one: Call, call: Call) -> int:
        """In how many of its arguments a call of the original is another one than this."""
        takes = call.site.takes if call.site else ()
        mine, its = (self.setting.arguments(each, takes) for each in (one, call))
        return sum(here != there for here, there in zip(mine, its, strict=True))

    def _doubt(self, one: Call, call: Call) -> str | None:
        """What cannot be known if a call of the C is taken for one of the original: nothing if
        nobody can tell the two apart, and None if somebody can."""
        other = replace(one, passed=self._given(one, call))
        gives = given_back([call.site] if call.site else [], EITHER)
        try:
            return "" if Followed(self.setting, self.start, one, other, gives).same() else None
        except UnknownError as reason:
            return f"{reason}"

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
    # What of the result somebody may look at.
    gives: Sequence[Kind] = EITHER
    # How many calls were followed to come to these.
    deep: int = 0

    def same(self) -> bool:
        """Whether nobody can tell the two apart."""
        one, other = self.one, self.other
        if (one.who, one.memory) != (other.who, other.memory):
            return False
        if (one.passed, one.stack) == (other.passed, other.stack):
            return True
        if one.who == SERVICE:
            return self._asks_the_same()
        if isinstance(one.who, str):
            return self._is_given_the_same(one.who)
        code = Code.of(self.setting.program, one.who)
        if not code.own or self.deep == DEEPEST:
            raise UnknownError(self._unknown())
        places = zip(one.passed.words, other.passed.words, strict=True)
        asked = one.who, tuple(at for at, (mine, its) in enumerate(places) if mine != its)
        ignored = self.setting.program.ignored
        if ignored[asked] < CONVINCED:
            runs = self._run(code, one), self._run(code, other)
            if not self._alike(*runs):
                return False
            if runs[0].end not in (RETURNS, STAYS):
                raise UnknownError(self._unknown())
            ignored[asked] += 1
        return True

    def _unknown(self) -> str:
        who, program = self.one.who, self.setting.program
        # Another address at each start would be another reason at each.
        named = isinstance(who, str) or program.own(who)
        name = program.name_of(who) if named else "an address"
        return f"calls {name}, the C passes something else, and nobody can say if that matters"

    def _asks_the_same(self) -> bool:
        """Whether two services are the same: in the registers that one does not take there
        may be anything."""
        one, other = ((*call.passed.whole, *call.passed.above) for call in (self.one, self.other))
        name, count = services().get(one[0], ("", None))
        if name == "futex":
            # What this one takes depends on what is to be done.
            count = FUTEX.get(one[2] & 0x7F, count)
        most = 1 + (len(INTEGER) if count is None else count)
        if one[:most] == other[:most]:
            return True
        if count is None and one[0] == other[0]:
            raise UnknownError(self._unknown())
        return False

    def _is_given_the_same(self, who: str) -> bool:
        """Whether a library's function is given the same, by what its header says it takes."""
        known = interfaces().functions.get(who)
        if known is None or known.variadic or not {kind[:1] for kind in known.takes} <= {*"iupf"}:
            raise UnknownError(self._unknown())
        takes = [Kind(8 * int(kind[1:]), real=kind[0] == "f") for kind in known.takes]
        one, other = (
            [
                call.passed.value(place, kind)
                for place, kind in zip(places(takes), takes, strict=True)
            ]
            for call in (self.one, self.other)
        )
        return one == other

    def _run(self, code: Code, call: Call) -> Run:
        """The code of who is called, run from how things are at a call."""
        passed = call.passed
        given = (*passed.whole, *passed.real, *passed.above[:WORDS_ABOVE])
        memory = call.memory | call.stack
        start = replace(self.start, given=given, memory=memory, top=call.top)
        return Run(Setting(self.setting.program, ALL), code, start)

    def _alike(self, one: Run, other: Run) -> bool:
        """Whether two runs of who is called did the same, as far as others can tell."""
        if (one.end, one.memory, len(one.calls)) != (other.end, other.memory, len(other.calls)):
            return False
        if any(one.result(kind) != other.result(kind) for kind in self.gives):
            return False
        deeper = replace(self, gives=EITHER, deep=self.deep + 1)
        both = zip(one.calls, other.calls, strict=True)
        return all(replace(deeper, one=mine, other=its).same() for mine, its in both)
