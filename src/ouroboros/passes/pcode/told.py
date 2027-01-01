"""What the compiled steps are told of a program's processor and its calling convention.

`ouro source` needs this and no pass, so nothing here imports xDSL.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import partial
from typing import NamedTuple

from ouroboros.abi import prototypes
from ouroboros.analysis.session import Analysis
from ouroboros.sleigh.language import Language

# A place as the compiled steps are told it: its space, by the space's place among the
# language's, its offset and its size.
Place = tuple[int, int, int]
# Functions the compiler calls when its stack guard was overwritten.
GUARD_FAILURES = frozenset(
    {"__stack_chk_fail", "__stack_chk_fail_local", "__security_check_cookie"}
)


class Told(NamedTuple):
    """What the compiled steps are told of the language and the convention."""

    # The names of the language's address spaces, in their order.
    spaces: tuple[str, ...]
    bigendian: bool
    # The spaces whose places are variables, where the language has them.
    register: int | None
    unique: int | None
    # Where each space's name stands among all of them put in order. Places are sorted
    # by the name of their space.
    ranks: tuple[int, ...]
    # The registers a call reads, those it sets, the second of a wide result last, and
    # those it keeps.
    arguments: list[Place]
    results: list[Place]
    unaffected: list[Place]
    # The stack pointer, and how far a callee moves it as it returns.
    pointer: Place
    extra_pop: int
    # The registers whole numbers and addresses are passed in, in their order, and the
    # one such a result comes back in.
    integers: list[Place]
    integer_result: Place | None
    # The registers floating-point numbers are passed in, and whether an argument's place
    # decides its register.
    reals: list[Place]
    by_place: bool
    # Where a call is passed what its registers do not hold: how far past the stack pointer
    # the first word is, how many bytes one has, and whether a `long` has 32 bits.
    stack: tuple[int, int, bool] | None
    # `GUARD_FAILURES`.
    guards: list[str]
    # `WRITES` of `abi/prototypes.py`: the name of each function and its two numbers.
    writes: list[tuple[str, int, int]]
    # Whether memory holds the highest byte of a number first.
    memory_bigendian: bool
    # The registers known to hold a number when a function starts, each with the number.
    entered: list[tuple[Place, int]]


def places_of(language: Language, registers: Iterable[str | None]) -> list[Place]:
    """The places of the registers of these names, but for those the language has none of."""
    found = [language.register(name) for name in registers if name]
    return [place for place in found if place is not None]


def told_of(analysis: Analysis) -> Told:
    """What the compiled steps are told of a program's language and convention."""
    language, conventions = analysis.language, analysis.conventions
    places = partial(places_of, language)
    names = tuple(space.name for space in language.spaces)
    prototype = conventions.default
    pointer = places([conventions.stack_pointer])
    if not pointer:
        raise ValueError("the processor has no stack pointer to find a stack frame by")
    windows = analysis.program.meta("os") == "windows"
    reals = places(prototype.float_arguments)
    # The upper half of a result that takes two registers. It is known by coming after both
    # kinds of result, so there is none where the convention has no register for one of them.
    second = places(
        [prototype.integer_result and prototype.float_result and prototype.second_result]
    )
    arguments = places(prototype.integer_arguments) + reals
    arguments += pointer if prototype.stack_arguments is not None else []
    arguments += [place for place in second if place not in arguments]
    return Told(
        names,
        language.register_space.bigendian,
        names.index("register") if "register" in names else None,
        names.index("unique") if "unique" in names else None,
        tuple(sorted(names).index(name) for name in names),
        arguments,
        places((prototype.integer_result, prototype.float_result)) + second,
        places(sorted(conventions.kept)),
        pointer[0],
        prototype.extra_pop or 0,
        places(prototype.integer_arguments),
        next(iter(places([prototype.integer_result])), None),
        reals,
        windows and len(reals) == len(prototype.integer_arguments) == 4,
        None
        if prototype.stack_arguments is None
        else (prototype.stack_arguments, analysis.pointer_size, windows),
        sorted(GUARD_FAILURES),
        [(name, *at) for at, names in prototypes.WRITES.items() for name in names.split()],
        language.default_space.bigendian,
        [(places([name])[0], held) for name, held in conventions.entered.items()],
    )
