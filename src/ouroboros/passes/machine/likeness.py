"""Which functions of a program some work is like, and could be.

How like the work a function is, is the cosine of their counts of kinds of operation, each
weighted by how rare it is among the program's functions (TF-IDF). Making the weights is
one pass over the program. The kinds are counted alike in machine code, as p-code, and in
the syntax tree.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from functools import partial
from typing import Any

from xdsl.ir import Operation

from ouroboros.analysis.session import Analysis
from ouroboros.db.program import Function, ProgramDB
from ouroboros.dialects import clike
from ouroboros.passes.clike.expressions import variable
from ouroboros.passes.clike.signatures import callee_named
from ouroboros.sleigh.language import DecodeError
from ouroboros.sleigh.types import OPCODES, Varnode

# The largest function that is looked for, in bytes of machine code.
LARGEST = 2048


# Kinds of work, as p-code and as C count them.
_PCODE_WORDS = {
    "INT_ADD": "add", "INT_SUB": "add", "INT_2COMP": "add", "INT_MULT": "mul",
    "INT_DIV": "div", "INT_SDIV": "div", "INT_REM": "div", "INT_SREM": "div",
    "INT_AND": "and", "INT_OR": "or", "INT_XOR": "xor", "INT_LEFT": "shift",
    "INT_RIGHT": "shift", "INT_SRIGHT": "shift", "INT_EQUAL": "test",
    "INT_NOTEQUAL": "test", "INT_LESS": "test", "INT_SLESS": "test",
    "INT_LESSEQUAL": "test", "INT_SLESSEQUAL": "test", "LOAD": "load", "STORE": "store",
    "CBRANCH": "branch", "CALL": "call", "CALLIND": "call", "INT2FLOAT": "float",
    "FLOAT2FLOAT": "float", "TRUNC": "float",
}  # fmt: skip
_C_WORDS = {
    "+": "add", "-": "add", "*": "mul", "/": "div", "%": "div", "&": "and", "|": "or",
    "^": "xor", "<<": "shift", ">>": "shift", "==": "test", "!=": "test", "<": "test",
    "<=": "test", ">": "test", ">=": "test",
}  # fmt: skip
_BRANCHES = {code for code, name in OPCODES.items() if name in ("BRANCH", "CBRANCH")}


def instructions(analysis: Analysis, entry: int) -> Iterable[tuple[int, list[Any]]]:
    """The address and p-code of each instruction of the function at `entry`."""
    for start, stop in analysis.program.spans(entry):
        yield from span(analysis, start, stop)


def span(analysis: Analysis, address: int, stop: int) -> Iterable[tuple[int, list[Any]]]:
    while address < stop:
        try:
            length, ops = analysis.pcode(address)
        except DecodeError:
            return
        yield address, ops
        address += max(1, length)


def pcode_words(analysis: Analysis, entry: int) -> Counter[str]:
    """The kinds of work the machine code of a function does."""
    found = analysis.language.register(analysis.conventions.stack_pointer)
    stack = Varnode(*found) if found is not None else None
    return words_of(instructions(analysis, entry), stack)


def words_of(code: Iterable[tuple[int, list[Any]]], stack: Varnode | None) -> Counter[str]:
    """The kinds of work instructions do, each given with its address. A branch back is a
    loop, and a load or store at the stack pointer itself (a push, a pop, a return) is no
    work."""
    # ponytail: at the stack pointer itself, not at an offset from it.
    words: Counter[str] = Counter()
    for address, ops in code:
        names = [OPCODES[op.opcode] for op in ops if not stacked(op, stack)]
        words.update(_PCODE_WORDS[name] for name in names if name in _PCODE_WORDS)
        words["float"] += sum(1 for name in names if name.startswith("FLOAT_"))
        words["loop"] += sum(1 for op in ops if backwards(op, address))
    return words


def stacked(op: Any, stack: Varnode | None) -> bool:
    return OPCODES[op.opcode] in ("LOAD", "STORE") and op.inputs[1] == stack


def backwards(op: Any, address: int) -> bool:
    if op.opcode not in _BRANCHES:
        return False
    target = op.inputs[0]
    return target.space != 0 and target.offset <= address


def c_words(ops: Iterable[Operation]) -> Counter[str]:
    """The kinds of work operations of C do, counted as `pcode_words` counts them."""
    words: Counter[str] = Counter()
    for op in ops:
        if isinstance(op, clike.BinaryOp) and op.op.data in _C_WORDS:
            words[_C_WORDS[op.op.data]] += 1
        elif isinstance(op, clike.ReadOp) and not variable(op.place):
            words["load"] += not isinstance(clike.held(op.place), clike.ArrayType)
        elif isinstance(op, clike.Store) and not variable(op.place):
            words["store"] += 1
        elif isinstance(op, clike.Loop):
            words.update(("loop", "branch"))
        elif isinstance(op, clike.IfOp | clike.SwitchOp | clike.SelectOp | clike.CallOp):
            words["call" if isinstance(op, clike.CallOp) else "branch"] += 1
    return words


def size_of(analysis: Analysis, entry: int) -> int:
    return sum(stop - start for start, stop in analysis.program.spans(entry))


def takeable(function: Function, size: int, words: Counter[str]) -> bool:
    """Whether a function could stand for work: one that comes back, is small, calls
    nothing, works on whole numbers only, and branches or reads memory. A call of a
    function that only does arithmetic on its arguments reads no better than the
    arithmetic, and the value of one that works on floating point is not in the register
    a run reads."""
    if function.thunk or function.noreturn or not 0 < size <= LARGEST:
        return False
    return not words["call"] and not words["float"] and bool(words["branch"] or words["load"])


def acting(function: Function, size: int, words: Counter[str]) -> bool:
    """Whether a function could stand for statements that act: one that comes back, is
    small, works on whole numbers only, and calls another or stores."""
    if function.thunk or function.noreturn or not 0 < size <= LARGEST:
        return False
    return not words["float"] and bool(words["call"] or words["store"])


def calls_of(analysis: Analysis, entry: int) -> frozenset[str | int]:
    """What the calls of a function's code are of, as lifting makes them: a function by
    the name a call of it in C has, and `*` for each call through a pointer. A jump out of
    the function is a call, and so is a computed jump to none of its own code."""
    program = analysis.program
    inside = partial(within, program.spans(entry))
    return frozenset(
        called
        for address, ops in instructions(analysis, entry)
        for op in ops
        if (called := call_in(program, address, op, inside)) is not None
    )


def within(spans: Sequence[tuple[int, int]], address: int) -> bool:
    return any(start <= address < stop for start, stop in spans)


def call_in(
    program: ProgramDB, address: int, op: Any, inside: Callable[[int], bool]
) -> str | int | None:
    """What the p-code `op` of the instruction at `address` calls, or None."""
    # ponytail: a call of a stub that jumps through a register is named for the stub,
    # where its C calls through a pointer; the two then never match.
    name = OPCODES[op.opcode]
    if name == "CALLIND":
        return "*"
    if name == "BRANCHIND":
        jumps = [found.target for found in program.xrefs_from(address) if found.kind == "jump"]
        return None if any(inside(target) for target in jumps) else "*"
    target = op.inputs[0]
    leaves = name in ("BRANCH", "CBRANCH") and target.space and not inside(target.offset)
    return callee_named(program, target.offset) if name == "CALL" or leaves else None


def calls_in(ops: Iterable[Operation]) -> frozenset[str | int]:
    """What the calls among operations of C are of, as `calls_of` names them."""
    return frozenset(
        "*" if op.callee is None else op.callee.data for op in ops if isinstance(op, clike.CallOp)
    )


class Index:
    """Functions that could have been written out in place, each with its size, its
    kinds of work weighted by how rare each is among them (TF-IDF), and what it calls."""

    def __init__(
        self,
        functions: list[Function],
        sizes: list[int],
        counts: list[Counter[str]],
        calls: list[frozenset[str | int]] | None = None,
    ) -> None:
        self.functions = functions
        self.sizes = sizes
        self.calls = calls or [frozenset()] * len(functions)
        self.callsets = frozenset(self.calls)
        self.named = {function.name: function for function in self.functions}
        seen = Counter(word for words in counts for word in words)
        total = len(counts)
        self.weights = {word: math.log((1 + total) / (1 + n)) + 1 for word, n in seen.items()}
        self.vectors = [self.vector(words) for words in counts]

    def vector(self, words: Counter[str]) -> dict[str, float]:
        made = {
            word: (1 + math.log(n)) * self.weights.get(word, 1.0)
            for word, n in words.items()
            if n > 0
        }
        length = math.sqrt(sum(value * value for value in made.values())) or 1.0
        return {word: value / length for word, value in made.items()}

    def nearest(
        self,
        words: Counter[str],
        count: int,
        below: int,
        calls: frozenset[str | int] | None = None,
    ) -> list[Function]:
        """The `count` functions likest to work of these kinds, of those smaller than
        `below` bytes that make the calls `calls`, where it is given. A function written
        out in place makes its caller bigger than it: one as big as the caller or bigger
        is a copy of it, written another way."""
        query = self.vector(words)
        scored = sorted(
            (-sum(query.get(word, 0.0) * value for word, value in vector.items()), index)
            for index, vector in enumerate(self.vectors)
            if self.sizes[index] < below and (calls is None or self.calls[index] == calls)
        )
        return [self.functions[index] for _, index in scored[:count]]


Row = tuple[Function, int, Counter[str]]


def indexed(analysis: Analysis) -> tuple[Index, Index]:
    """The indexes of a program's functions: of those that could stand for work that only
    works out a value, and of those that could stand for statements that act."""
    rows: list[Row] = []
    for function in analysis.program.functions():
        size = size_of(analysis, function.entry)
        words = pcode_words(analysis, function.entry) if 0 < size <= LARGEST else Counter()
        rows.append((function, size, words))
    return index_from(rows, takeable), index_from(rows, acting, partial(calls_of, analysis))


def index_from(
    rows: list[Row], chosen: Callable[..., bool], calls: Callable[[int], frozenset] | None = None
) -> Index:
    taken = [row for row in rows if chosen(*row)]
    return Index(
        [function for function, _, _ in taken],
        [size for _, size, _ in taken],
        [words for _, _, words in taken],
        None if calls is None else [calls(function.entry) for function, _, _ in taken],
    )


# ponytail: one program's indexes are kept, the last ones asked for; a cache per program
# if one process ever outlines in two programs by turns.
_KEPT: list[tuple[Analysis, tuple[bytes, int], tuple[Index, Index]]] = []


def indexes_of(analysis: Analysis) -> tuple[Index, Index]:
    """The program's indexes, made again where a function or a byte has changed since."""
    program = analysis.program
    state = (program.functions_digest(), program.memory_changes)
    if not _KEPT or _KEPT[0][0] is not analysis or _KEPT[0][1] != state:
        _KEPT[:] = [(analysis, state, indexed(analysis))]
    return _KEPT[0][2]


def index_of(analysis: Analysis) -> Index:
    """The program's index of functions that could stand for work that only works out a
    value."""
    return indexes_of(analysis)[0]
