"""The solver's search, its blaster and its cheap layers, run as compiled code.

`native/solver.rs` repeats `sat.py` and `blast.py` step for step, and with
them the guesses and `known_bits` of `solve.py` and `evaluate` of `expr.py`.
`tools/build_native.py` builds it into `build/native/`. A `Question` here
gives what the Python gives: the same answer, the same values and the same
count of steps.

The library keeps the expression nodes it is handed, so a node goes over once
and a question names its conditions by their places.

The library is optional. It is used only while the files it repeats and its
own source are unchanged (the build writes their digests beside it), so a
stale build never answers in place of edited code. With `OURO_PURE` set, with
nothing built, and in the zipapp, there is no `Question` and the Python
answers.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
from array import array
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import Final

from ouroboros.solver.expr import Expr

# The layout of what goes over. The library says which one it was built for.
LAYOUT: Final = 2
# Operations by number, as `native/solver.rs` numbers them.
OPS: Final = {
    name: number
    for number, name in enumerate(
        (
            "const",
            "var",
            "not",
            "and",
            "or",
            "xor",
            "add",
            "sub",
            "mul",
            "shl",
            "lshr",
            "ashr",
            "udiv",
            "urem",
            "eq",
            "ult",
            "slt",
            "ite",
            "extract",
            "concat",
            "zext",
            "sext",
        )
    )
}
# What a search gives.
NO: Final = 0
YES: Final = 1
SPENT: Final = 2
# What the cheap layers give: nothing, the guess that fits (1 to 4), or `BITS`
# when single bits rule the question out.
NOTHING: Final = 0
BITS: Final = 5
# The library lost what it kept, and must be handed every node again.
_LOST: Final = -2
# Nodes the library holds before it is emptied. A node asked about again goes over again.
LIMIT = 1 << 18
# What fills the operand places a node does not use, by how many it uses.
_UNUSED: Final = ((-1, -1, -1), (-1, -1), (-1,), ())

_HERE: Final = Path(__file__).resolve()
# The checkout this package runs from. An installed package and the zipapp have none.
ROOT: Final = _HERE.parents[3] if len(_HERE.parents) > 3 else _HERE.parent
BUILT: Final = ROOT / "build" / "native"
# What the library repeats and what it is made from.
SOURCES: Final = {
    "sat.py": _HERE.with_name("sat.py"),
    "blast.py": _HERE.with_name("blast.py"),
    "solve.py": _HERE.with_name("solve.py"),
    "expr.py": _HERE.with_name("expr.py"),
    "solver.rs": ROOT / "native" / "solver.rs",
}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@cache
def library() -> ctypes.PyDLL | None:
    """The compiled solver, when one is built from the sources that are here now."""
    if os.environ.get("OURO_PURE"):
        return None
    try:
        manifest = json.loads((BUILT / "manifest.json").read_text())
        if any(digest(path) != manifest["sources"][name] for name, path in SOURCES.items()):
            return None
        # The library keeps nodes between calls, and so is called one call at a time.
        loaded = ctypes.PyDLL(str(BUILT / manifest["library"]))
        loaded.ouro_solver_version.restype = ctypes.c_uint32
        if loaded.ouro_solver_version() != LAYOUT:
            return None
        place, size, long = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint64
        # Where the new nodes start and how many they are, their four arrays, the constants.
        loaded.ouro_solver_extend.argtypes = [size, size, place, place, place, place, place, size]
        # The conditions and the unknowns under them; then what each call adds.
        loaded.ouro_solver_cheap.argtypes = [place, size, place, size]
        loaded.ouro_solver_fits.argtypes = [place, size, place, size, ctypes.c_char_p, size]
        loaded.ouro_solver_search.argtypes = [
            *(place, size, place, size),
            *(long, place, size, ctypes.POINTER(long)),
        ]
        for name in ("extend", "empty", "cheap", "fits", "search"):
            getattr(loaded, f"ouro_solver_{name}").restype = ctypes.c_int32
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return loaded


class _Kept:
    """What the library holds, as the Python knows it."""

    __slots__ = ("age", "last", "place", "unknown")

    def __init__(self) -> None:
        # Where each expression lies, by its number.
        self.place: dict[int, int] = {}
        # Each unknown's place and width, by its name.
        self.unknown: dict[str, tuple[int, int]] = {}
        # How often the library was emptied. A question from before the last time is stale.
        self.age = 0
        self.last: Question | None = None

    def forget(self) -> None:
        self.place.clear()
        self.unknown.clear()
        self.age += 1
        self.last = None


_KEPT: Final = _Kept()


def _empty(solver: ctypes.PyDLL) -> None:
    solver.ouro_solver_empty()
    _KEPT.forget()


class Question:
    """Conditions as the library knows them: where they lie, and their unknowns in name order."""

    __slots__ = ("_age", "_arrays", "_size", "_solver", "_spans", "_where", "key", "names")

    def __init__(
        self,
        solver: ctypes.PyDLL,
        key: tuple[int, ...],
        roots: array[int],
        named: array[int],
        names: dict[str, int],
    ) -> None:
        self._solver = solver
        self._age = _KEPT.age
        # The numbers of the conditions, which say whether another question is this one.
        self.key = key
        # The width of each unknown under the conditions, in name order.
        self.names = names
        # The arrays are kept so that their addresses stay good.
        self._arrays = (roots, named)
        self._where = (roots.buffer_info()[0], len(roots), named.buffer_info()[0], len(named))
        # Where each unknown's value lies among the bytes that hold them all.
        spans: list[tuple[str, int, int]] = []
        at = 0
        for name, width in names.items():
            spans.append((name, at, at + (width + 7) // 8))
            at = spans[-1][2]
        self._spans = spans
        self._size = at

    def _heard(self, answer: int) -> int | None:
        """What the library answered, or None when the Python must work it out."""
        if answer == _LOST:
            _KEPT.forget()
        return None if answer < 0 else answer

    def cheap(self) -> int | None:
        """The cheap layers of `check`: `NOTHING`, the number of the guess that fits, or `BITS`."""
        if self._age != _KEPT.age:
            return None
        return self._heard(self._solver.ouro_solver_cheap(*self._where))

    def fits(self, model: Mapping[str, int]) -> bool | None:
        """Whether every condition holds when the unknowns have the values in `model`."""
        if self._age != _KEPT.age:
            return None
        try:
            told = b"".join(
                model[name].to_bytes(stop - start, "little") for name, start, stop in self._spans
            )
        except (KeyError, OverflowError):
            return None
        answer = self._heard(self._solver.ouro_solver_fits(*self._where, told, len(told)))
        return None if answer is None else bool(answer)

    def search(self, budget: int) -> tuple[int, dict[str, int], int] | None:
        """Whether the conditions can hold together, the values that make them, and the steps taken.

        The first is `NO`, `YES` or `SPENT`.
        """
        if self._age != _KEPT.age or not 0 <= budget < 1 << 63:
            return None
        found = ctypes.create_string_buffer(self._size)
        steps = ctypes.c_uint64()
        status = self._heard(
            self._solver.ouro_solver_search(
                *self._where, budget, found, self._size, ctypes.byref(steps)
            )
        )
        if status not in (NO, YES, SPENT):
            return None
        model: dict[str, int] = {}
        if status == YES:
            raw = found.raw
            model = {
                name: int.from_bytes(raw[start:stop], "little") for name, start, stop in self._spans
            }
        return status, model, steps.value


def question(conditions: Sequence[Expr]) -> Question | None:
    """`conditions` as the library can be asked about them.

    `None` means the Python must answer: there is no library, or it does not take these.
    """
    solver = library()
    if solver is None:
        return None
    key = tuple(condition.number for condition in conditions)
    last = _KEPT.last
    if last is not None and last.key == key:
        return last
    if len(_KEPT.place) > LIMIT:
        _empty(solver)
    place, unknown = _KEPT.place, _KEPT.unknown
    base = len(place)
    ops, widths, operands = array("B"), array("I"), array("i")
    values, constants = array("q"), array("B")
    try:
        for condition in conditions:
            stack = [(condition, False)]
            while stack:
                node, entered = stack.pop()
                number = node.number
                if not entered:
                    # A node the library has, it has with all that is under it.
                    if number not in place:
                        place[number] = -1
                        stack.append((node, True))
                        stack += [(arg, False) for arg in node.args]
                    continue
                op, width, value = node.op, node.width, node.value
                place[number] = at = base + len(ops)
                ops.append(OPS[op])
                widths.append(width)
                operands.extend([place[arg.number] for arg in node.args])
                operands.extend(_UNUSED[len(node.args)])
                if op == "const":
                    assert isinstance(value, int)
                    values.append(len(constants))
                    constants.frombytes(value.to_bytes((width + 7) // 8, "little"))
                elif op == "var":
                    assert isinstance(value, str)
                    values.append(0)
                    unknown[value] = (at, width)
                elif op == "extract":
                    assert isinstance(value, int)
                    values.append(value)
                else:
                    values.append(0)
        if ops and solver.ouro_solver_extend(
            *(base, len(ops), ops.buffer_info()[0], widths.buffer_info()[0]),
            *(operands.buffer_info()[0], values.buffer_info()[0]),
            *(constants.buffer_info()[0], len(constants)),
        ):
            raise ValueError("the library did not take the nodes")
        named = sorted(frozenset[str]().union(*[condition.names for condition in conditions]))
        made = Question(
            solver,
            key,
            array("I", [place[number] for number in key]),
            array("I", [unknown[name][0] for name in named]),
            {name: unknown[name][1] for name in named},
        )
    except (KeyError, IndexError, OverflowError, ValueError, AssertionError):
        # What was half handed over is of no use; the next question starts anew.
        _empty(solver)
        return None
    _KEPT.last = made
    return made


def search(conditions: Sequence[Expr], budget: int) -> tuple[int, dict[str, int], int] | None:
    """`Question.search` for `conditions`, or `None` when the Python must answer."""
    asked = question(conditions)
    return None if asked is None else asked.search(budget)
