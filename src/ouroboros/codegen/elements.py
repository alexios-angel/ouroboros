"""Gives the arrays of printed C the type of element the code reads and writes in them.

The printer knows how many bytes an array has and not what they hold, so it writes a cast
at every use: `((uint32_t *)frame_58)[2]`. Once all the uses are printed the casts say what
the elements are. The type most of them name becomes the array's, and those casts go:
`frame_58[2]`. A use at another type keeps its cast.

A global that is one number has the type of all its uses, if there is one: `*(double *)&ratio`
is `ratio` where nothing takes it for anything else. An array that is only ever handed to a
library as a lock is that lock.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Container, Iterable, Mapping
from typing import NamedTuple

from ouroboros.codegen.names import tokens

# How many bytes wide the types are that a cast may name.
WIDTH_OF = {
    "char": 1, "unsigned char": 1, "bool": 1, "int8_t": 1, "uint8_t": 1, "int16_t": 2,
    "uint16_t": 2, "int": 4, "unsigned int": 4, "int32_t": 4, "uint32_t": 4, "float": 4,
    "int64_t": 8, "uint64_t": 8, "double": 8, "int128_t": 16, "uint128_t": 16, "long double": 16,
}  # fmt: skip
# Types of the C library that its functions take one of and never several in a row. How long
# one is does not matter then.
SINGLE = {
    "pthread_mutex_t", "pthread_cond_t", "pthread_rwlock_t", "pthread_attr_t", "sem_t", "sigset_t",
}  # fmt: skip

# The signs that change what they come after.
CHANGES = ("++", "--", "<<=", ">>=", "+=", "-=", "*=", "/=", "%=", "&=", "^=", "|=", "=")

Piece = tuple[str, str]


class Use(NamedTuple):
    """A place a name is written, with the cast to a pointer before it if there is one."""

    name: str
    # The type the cast makes it a pointer to, "" without one.
    kind: str
    # `at`: what is there is read or written; `element`: it is counted from; `address`:
    # the pointer itself is handed on; `plain`: the name stands alone.
    form: str
    # Whether it is the address of what has the name, as it is for one number. An array's
    # name is its address by itself.
    addressed: bool
    # Which pieces of the text it is, from the first to past the last.
    start: int
    stop: int


def uses(pieces: list[Piece], names: Container[str]) -> list[Use]:
    """Every use of one of `names` in a text, in the order they are written."""
    return [
        _use(pieces, at)
        for at, (kind, piece) in enumerate(pieces)
        if kind == "IDENT" and piece in names
    ]


def _use(pieces: list[Piece], at: int) -> Use:
    """How the name at one place of a text is used."""
    name = pieces[at][1]
    addressed = _text(pieces, at - 1) == "&"
    cast = _cast_before(pieces, at - addressed)
    if cast is None:
        return Use(name, "", "plain", addressed, at - addressed, at + 1)
    begin, named = cast
    before, after = _text(pieces, begin - 1), _text(pieces, at + 1)
    if before == "*":
        # It reads: nothing multiplies a pointer.
        return Use(name, named, "at", addressed, begin - 1, at + 1)
    if before == "(" and after == ")" and _text(pieces, at + 2) == "[":
        return Use(name, named, "element", addressed, begin - 1, at + 2)
    return Use(name, named, "address", addressed, begin, at + 1)


def _text(pieces: list[Piece], at: int) -> str:
    return pieces[at][1] if 0 <= at < len(pieces) else ""


def _cast_before(pieces: list[Piece], at: int) -> tuple[int, str] | None:
    """The cast to a pointer that ends right before a piece: where it begins, and the type
    pointed at."""
    if _text(pieces, at - 1) != ")" or _text(pieces, at - 2) != "*":
        return None
    begin = at - 3
    while begin >= 0 and (pieces[begin][0] in ("IDENT", "SPACE") or pieces[begin][1] == "*"):
        begin -= 1
    if _text(pieces, begin) != "(":
        return None
    return begin, "".join(text for _, text in pieces[begin + 1 : at - 2]).strip()


def settle(
    texts: Iterable[list[Piece]], sizes: Mapping[str, int], numbers: Collection[str] = ()
) -> dict[str, tuple[str, int]]:
    """The type of what each name holds, and how many of them there are: 0 for one that is no
    array, as those among `numbers` are. `sizes` says how many bytes each has."""
    seen: dict[str, list[Use]] = {}
    for pieces in texts:
        for use in uses(pieces, sizes):
            seen.setdefault(use.name, []).append(use)
    return {
        name: (_number if name in numbers else _array)(seen.get(name, []), size)
        for name, size in sizes.items()
    }


def _number(found: list[Use], size: int) -> tuple[str, int]:
    # What the number itself is cast to says where it points, and nothing of what it is.
    kinds = {use.kind if use.addressed else "" for use in found}
    kind = kinds.pop() if len(kinds) == 1 else ""
    if kind in ("", "void") or WIDTH_OF.get(kind, size) != size:
        kind = f"uint{8 * size}_t"
    return kind, 0


def _array(found: list[Use], size: int) -> tuple[str, int]:
    kinds = {use.kind for use in found}
    if len(kinds) == 1 and kinds <= SINGLE:
        return kinds.pop(), 0
    # What is read and written says more than what a pointer is handed on as.
    weights = Counter[str]()
    for use in found:
        if size % WIDTH_OF.get(use.kind, size + 1) == 0:
            weights[use.kind] += 1 if use.form == "address" else 1000
    kind = weights.most_common(1)[0][0] if weights else "uint8_t"
    return kind, size // WIDTH_OF[kind]


def rewritten(pieces: list[Piece], kinds: Mapping[str, tuple[str, int]]) -> str:
    """The text with each cast to the type a name was settled on taken off."""
    out = [piece for _, piece in pieces]
    for use in uses(pieces, kinds):
        kind, count = kinds[use.name]
        # What was printed as an array goes by its name, and a number by its address.
        if use.kind != kind or use.addressed != (not count and kind not in SINGLE):
            continue
        if count:
            text = f"{use.name}[0]" if use.form == "at" else use.name
        elif use.form == "element":
            continue
        else:
            text = use.name if use.form == "at" else f"&{use.name}"
        out[use.start : use.stop] = [text, *[""] * (use.stop - use.start - 1)]
    return "".join(out)


def borrowed(pieces: list[Piece], kinds: Mapping[str, tuple[str, int]]) -> str:
    """The text with the variables of a library used as its header declares them. `kinds` has
    the type of each and how many bytes it is. The code around one takes it for a number of
    that width without a sign, so a read says so with a cast. Assigning to a number leaves the
    same bits whatever its sign, and a pointer is assigned to by its address."""
    out = [piece for _, piece in pieces]
    for use in uses(pieces, kinds):
        if text := _as_declared(pieces, use, *kinds[use.name]):
            out[use.start : use.stop] = [text, *[""] * (use.stop - use.start - 1)]
    return "".join(out)


def _as_declared(pieces: list[Piece], use: Use, kind: str, size: int) -> str:
    """What one use of a variable declared as a `kind` becomes; "" where it can stay."""
    if use.form == "address" and f"{use.kind}*".replace(" ", "") == kind.replace(" ", ""):
        return use.name
    if use.addressed or use.kind or _is_cut(pieces, use, size):
        return ""
    sign = _changed_by(pieces, use)
    if not sign:
        return f"(uint{8 * size}_t){use.name}"
    if "*" in kind or sign in ("/=", "%=", ">>="):
        return f"(*(uint{8 * size}_t *)&{use.name})"
    return ""


def _is_cut(pieces: list[Piece], use: Use, size: int) -> bool:
    """Whether a name is right after a cast to a whole number no wider than it is: the sign
    it is declared with then makes no difference."""
    kind = _text(pieces, use.start - 2) if _text(pieces, use.start - 1) == ")" else ""
    return "int" in kind and WIDTH_OF.get(kind, size + 1) <= size


def _changed_by(pieces: list[Piece], use: Use) -> str:
    """The sign that assigns to a name that stands alone or steps it; "" where it is read."""
    before = "".join(text for _, text in pieces[max(0, use.start - 2) : use.start])
    if before in ("++", "--"):
        return before
    after = "".join(text for _, text in pieces[use.stop : use.stop + 4]).lstrip()
    if after.startswith("=="):
        return ""
    return next((sign for sign in CHANGES if after.startswith(sign)), "")


def settled(text: str, sizes: Mapping[str, int]) -> tuple[str, dict[str, tuple[str, int]]]:
    """One text with the arrays of `sizes` given a type, and those types."""
    pieces = tokens(text)
    kinds = settle([pieces], sizes)
    return rewritten(pieces, kinds), kinds
