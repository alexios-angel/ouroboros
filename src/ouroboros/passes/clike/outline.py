"""Work a compiler wrote out in place, written as the call it was.

A compiler that inlines a function leaves its work in the caller, mixed with the
caller's own. This pass finds that work by testing, not by proof. The function is run on
made-up inputs (`evaluate.py`), and for a value one of its expressions works out, a function
of the program and arguments from the caller's variables and constants are looked for
that, run in the emulator, give the same value in every test. The expression then
becomes the call, and the statements that only it needed are taken away.

Three cheap things keep the search small. How like the work a function is, is the cosine
of their counts of kinds of operation, each weighted by how rare it is among the
program's functions (TF-IDF): only the nearest few are run, and making the weights is
one pass over the program. A function's number of arguments is read from which argument
registers its code reads before it writes them. Arguments are tried likeliest first: the
variables the work reads, and the constants it uses. A match must also read every byte
of the caller's memory the work read, so that a function that reads less of an array
cannot stand in for one that reads all of it.

Only a function that calls nothing and stores nothing outside its own stack is taken, so
that the call can stand where the value was worked out. Work inside a loop is left
alone, and so is a function with a `goto` that goes back.

Where the output asks for abstractions, work no function of the program gives is tried
against the algorithms of `ALGORITHMS` too, worked out in Python on the same inputs, and
becomes the abstraction: `gcd(n * 12, 18)` in a program whose `gcd` the compiler wrote out
in place and left out. One that reads memory, as `strlen` reads a string, reads it as the
test left it, and must read every byte the work read.

A function that acts, calling others or storing, may stand for a run of statements that
act, where the run leaves only at its end and sets at most one variable read after it.
The function is run in the emulator from where the run of statements started, and each
call it makes is answered as theirs was: it must make the same calls, handed the same
values, and the same stores outside the caller's own memory, in the same order; leave
the caller's own memory as they did; and give back what they set the variable to. The
run of statements then becomes one call, or one assignment of what the call gives back.
"""

from __future__ import annotations

import math
import random
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import partial
from itertools import chain, combinations, product
from typing import Any, cast

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.analysis.session import Analysis
from ouroboros.core import floating
from ouroboros.core.registry import register_pass
from ouroboros.db.program import Function, ProgramDB
from ouroboros.dialects import clike, cs
from ouroboros.emulation.threads import STACK_TOP
from ouroboros.emulation.vm import INDIRECT, RETURNED, VM
from ouroboros.passes.clike.effects import effects, emptied
from ouroboros.passes.clike.evaluate import Answer, Machine, Memory, Ran, clobber, own
from ouroboros.passes.clike.expressions import drop
from ouroboros.passes.clike.liveness import unset_at
from ouroboros.passes.clike.numbers import REAL, Kind, fit
from ouroboros.passes.clike.signatures import callee_named
from ouroboros.passes.clike.statements import LOOPS, assignment, jumps, onward, target
from ouroboros.passes.clike.variables import Copies, variable
from ouroboros.passes.context import FunctionContext
from ouroboros.sleigh.language import DecodeError
from ouroboros.sleigh.types import OPCODES, Varnode

# The abstractions of `cs` that work is found to be by testing, where the output asks for
# abstractions: those a loop can be written for in many ways, more than patterns find.
ALGORITHMS = ("gcd", "strlen", "fnv1a32", "popcount")
# How many made-up inputs a function is run on, and in how many a value must be known;
# and how many at the most, where something came out one way in every one of them.
TESTS = 32
ENOUGH = 12
MANY = 256
# How many operations a call must save, at the least.
GAIN = 4
# The most statements a run of statements that acts holds.
SPAN = 8
# How many functions are run for one piece of work, how many arguments are tried for
# each, and how many of their combinations; and the most arguments a call is given.
NEAREST = 4
ATOMS = 24
TRIES = 200
# ponytail: three; a fourth argument is 24 times the combinations to sort.
ARITY = 3
# How many pieces of work one function gives up at most.
ROUNDS = 8
# The largest function that is looked for, in bytes of machine code.
LARGEST = 2048
# How many steps the interpreter takes for one test of the caller; a test that needs more
# knows no value. How many steps of the emulator a function may take for one test: some
# for each statement of the work that ran in it. A function followed in a run is given
# the most.
RUN = 5_000
FLOOR = 500
PER_STATEMENT = 64
MOST = 50_000
# Where a run of a function may store: its own stack.
STACK_FLOOR = STACK_TOP - 0x10_0000
STACK_CEILING = STACK_TOP + 0x1000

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

_STATEMENTS = (
    clike.ExprOp, clike.ReturnOp, clike.IfOp, clike.WhileOp, clike.DoOp, clike.SwitchOp,
    clike.BreakOp, clike.ContinueOp, clike.GotoOp, clike.LabelOp, clike.CommentOp,
)  # fmt: skip
_TRIVIAL = (
    clike.ConstOp,
    clike.NameOp,
    clike.StringOp,
    clike.AddrOp,
    clike.UndefinedOp,
    clike.CallOp,
)
# What work must hold to be worth a call: a branch, a loop or a read of memory. A call
# of a function that only adds or multiplies reads no better than the sum or product.
_WORTH = (
    clike.IfOp, clike.WhileOp, clike.DoOp, clike.SwitchOp, clike.SelectOp, clike.DerefOp,
    clike.SubscriptOp, clike.MemberOp,
)  # fmt: skip


class _Impure(Exception):
    """A run stored outside its own stack."""


# What a function's code is like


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
        elif isinstance(op, clike.AssignOp | clike.StepOp) and not variable(op.place):
            words["store"] += 1
        elif isinstance(op, LOOPS):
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


# Which statements are needed


def statement(op: Operation) -> bool:
    return isinstance(op, _STATEMENTS)


def holder(op: Operation) -> Operation:
    """The statement an operation is part of, or itself if it is one."""
    while not statement(op):
        op = cast(Operation, op.parent_op())
    return op


def own_ops(op: Operation) -> list[Operation]:
    """The operations of a statement's own expressions: its test, its value."""
    return [
        inner
        for region in op.regions
        if region.blocks and isinstance(region.block.last_op, clike.YieldOp)
        for inner in region.block.ops
    ]


def set_places(op: Operation) -> list[SSAValue]:
    """The variables a statement's own expressions set."""
    return [
        inner.place
        for inner in own_ops(op)
        if isinstance(inner, clike.AssignOp | clike.StepOp) and variable(inner.place)
    ]


def read_places(op: Operation) -> list[SSAValue]:
    if isinstance(op, clike.ReadOp) or (isinstance(op, clike.AssignOp) and op.op.data):
        return [op.operands[0]]
    return [op.place] if isinstance(op, clike.StepOp) else []


def passed(jump: clike.GotoOp) -> Iterator[Operation]:
    """What a `goto` to a label further down passes: each statement on the way to the label,
    and each loop or `switch` it leaves; then the label."""
    at: Operation | None = jump
    while at is not None and not (isinstance(at, clike.LabelOp) and at.label == jump.label):
        later = at.next_op
        at = later or at.parent_op()
        if at is not None and (at is later or isinstance(at, (*LOOPS, clike.SwitchOp))):
            yield at


class Needs:
    """Which statements of a function are needed: a `return`, one that changes what a
    caller could see, one that sets a variable a needed statement reads, one a needed
    statement is inside, a `break` or `continue` of a needed loop or `switch`, and a `goto`
    that passes a needed statement, with its label. Where a variable is set and read is not
    looked at, so a statement may be kept that is not needed, never the other way round."""

    def __init__(self, function: clike.FuncOp) -> None:
        self.function = function
        self.statements = [op for op in function.walk() if statement(op)]
        self.setters: dict[SSAValue, list[Operation]] = {}
        # The `goto`s that pass each statement, and the label each goes to.
        self.passing: dict[Operation, list[Operation]] = {}
        self.labels: dict[Operation, Operation] = {}
        for op in self.statements:
            for place in set_places(op):
                self.setters.setdefault(place, []).append(op)
        for jump in (op for op in self.statements if isinstance(op, clike.GotoOp)):
            *between, self.labels[jump] = passed(jump)
            for op in between:
                self.passing.setdefault(op, []).append(jump)

    def needed(self, gone: set[Operation], read: Iterable[SSAValue] = ()) -> set[Operation]:
        """The needed statements, were the operations `gone` taken away and the
        variables `read` read."""
        found: set[Operation] = set()
        work = [op for op in self.statements if self.root(op)]
        work += [setter for place in read for setter in self.setters.get(place, [])]
        while work:
            op = work.pop()
            if op not in found:
                found.add(op)
                work += self.reasons(op, gone)
        return found

    @staticmethod
    def root(op: Operation) -> bool:
        return isinstance(op, clike.ReturnOp | clike.CommentOp) or acts(own_ops(op))

    def reasons(self, op: Operation, gone: set[Operation]) -> list[Operation]:
        """The statements a needed statement makes needed."""
        holder = op.parent_op()
        found = [holder] if holder is not None and statement(holder) else []
        for inner in own_ops(op):
            if inner not in gone:
                found += [s for place in read_places(inner) for s in self.setters.get(place, [])]
        if isinstance(op, (*LOOPS, clike.SwitchOp)):
            found += jumps(op, clike.BreakOp) + jumps(op, clike.ContinueOp)
        if op in self.labels:
            found.append(self.labels[op])
        return found + self.passing.get(op, [])

    def sweep(self, among: Iterable[Operation], every: bool = False) -> None:
        """Take away the statements of `among` that are not needed, or `every` one of them,
        none inside another, and every variable left unread."""
        found = set() if every else self.needed(set())
        holders = []
        for op in among:
            if op not in found:
                holders.append(op.parent_op())
                Rewriter.erase_op(op)
        for holder in dict.fromkeys(holders):
            if isinstance(holder, clike.IfOp) and holder.parent is not None:
                emptied(holder.then.block)
        for op in list(self.function.body.block.ops):
            if isinstance(op, clike.LocalOp) and not op.result.uses:
                Rewriter.erase_op(op)


def acts(ops: Iterable[Operation]) -> bool:
    """Whether any of `ops` changes what a caller could see: a call that is not pure, or
    a store to a place that is not a variable."""
    return any(
        (isinstance(op, clike.CallOp) and op.pure is None)
        or (isinstance(op, clike.AssignOp | clike.StepOp) and not variable(op.place))
        for op in ops
    )


# A piece of work and what would go with it


def subtree(top: Operation) -> list[Operation]:
    """What works out `top`'s value and nothing else, `top` first."""
    found = [top]
    inside = {top}
    for op in found:
        for owner in owned(op, inside):
            inside.add(owner)
            found.append(owner)
    return found


def owned(op: Operation, inside: set[Operation]) -> Iterable[Operation]:
    """What works out an operand of `op` in its block and is read by nothing outside
    `inside`, as it is reached."""
    for operand in op.operands:
        owner = operand.owner
        if (
            isinstance(owner, Operation)
            and owner not in inside
            and owner.parent_block() is op.parent_block()
            and all(use.operation in inside for use in operand.uses)
        ):
            yield owner


def in_a_loop(op: Operation) -> bool:
    holder = op.parent_op()
    while holder is not None:
        if isinstance(holder, LOOPS):
            return True
        holder = holder.parent_op()
    return False


def candidates(function: clike.FuncOp) -> list[Operation]:
    """Each value of a whole number or an address that an expression outside a loop
    works out and that something reads."""
    return [
        op
        for holder in function.walk()
        if statement(holder) and not in_a_loop(holder) and not isinstance(holder, LOOPS)
        for op in own_ops(holder)
        if not isinstance(op, (*_TRIVIAL, clike.YieldOp))
        and len(op.results) == 1
        and isinstance(op.results[0].type, clike.IntType | clike.PointerType | clike.NamedType)
    ]


@dataclass(slots=True)
class Work:
    """An expression, what works it out, and the statements only it needs; and whether
    that is all the function does, which only an algorithm may then stand for."""

    top: Operation
    gone: list[Operation]
    dead: list[Operation]
    size: int
    whole: bool = False

    def ops(self) -> list[Operation]:
        return self.gone + [inner for op in self.dead for inner in op.walk()]


def work_of(top: Operation, needs: Needs, before: set[Operation]) -> Work | None:
    gone = subtree(top)
    if effects(gone):
        return None
    after = needs.needed(set(gone))
    dead = {op for op in needs.statements if op in before and op not in after}
    outer = [op for op in needs.statements if op in dead and op.parent_op() not in dead]
    size = len(gone) + sum(1 for op in outer for _ in op.walk())
    work = Work(top, gone, outer, size, copied(top, dead, needs.function))
    # A call of one argument at the least takes two operations.
    if size - 2 < GAIN or not worth(work.ops()):
        return None
    return work


def worth(ops: Iterable[Operation]) -> bool:
    return any(
        isinstance(op, _WORTH)
        or (isinstance(op, clike.BinaryOp) and op.op.data in ("&&", "||"))
        or (isinstance(op, clike.ReadOp) and isinstance(op.operands[0].owner, clike.NameOp))
        for op in ops
    )


def copied(top: Operation, dead: set[Operation], function: clike.FuncOp) -> bool:
    """Whether the work is all a function does, so that the call would be all that is
    left of it: the function is then a copy of the other, not a caller."""
    left = [op for op in function.body.block.ops if statement(op) and op not in dead]
    return len(left) == 1 and isinstance(left[0], clike.ReturnOp) and left[0].is_ancestor(top)


# Arguments


@dataclass(slots=True)
class Atom:
    """An argument a call could be given: how it is written, its value in each test, how
    likely it is, 0 the likeliest, and the bytes it reads itself in each test, where it
    may read any."""

    recipe: tuple[Any, ...]
    values: tuple[int, ...]
    rank: int
    reads: tuple[set[int], ...] = ()

    def places(self) -> list[SSAValue]:
        """The variables it reads."""
        return places_of(self.recipe)

    def size(self) -> int:
        """How many operations a call pays for it."""
        if self.recipe[0] == "start":
            return len(self.recipe) - 1
        return 1 if self.recipe[0] in ("read", "const") else 3


def places_of(recipe: tuple[Any, ...]) -> list[SSAValue]:
    """The variables an argument written so reads."""
    if recipe[0] == "start":
        return [place for op in recipe[1:] for place in read_places(op)]
    return [recipe[1]] if recipe[0] in ("read", "op", "cast") else []


@dataclass(slots=True)
class Seen:
    """The tests in which a piece of work was known: its value, the variables and memory
    as they were, the bytes it read, and how many times its statements ran, in each; and
    what a function gave back in one of them, by its arguments. For statements that act,
    their events and the run's own memory after them, in each."""

    tests: list[int]
    values: list[int]
    variables: list[dict[Any, int | None]]
    memories: list[Memory]
    reads: list[set[int]]
    spent: list[int]
    memo: dict[tuple[int, int, tuple[int, ...]], tuple[int | None, set[int]]] = field(
        default_factory=dict
    )
    events: list[list[tuple[Any, ...]]] = field(default_factory=list)
    after: list[dict[int, int | None]] = field(default_factory=list)

    def unread(self, given: tuple[Atom, ...], index: int) -> set[int]:
        """The bytes the work read in one of the tests but those its arguments read."""
        return self.reads[index].difference(*(atom.reads[index] for atom in given if atom.reads))


class Inputs:
    """Made-up inputs, test by test: numbers at the edges and the function's own
    constants first, then those again and small numbers, the smallest the most, drawn from
    a seeded generator. An address points at memory nobody wrote."""

    def __init__(self, function: clike.FuncOp) -> None:
        constants = sorted(
            {op.value.data for op in function.walk() if isinstance(op, clike.ConstOp)} - {0, 1, 2}
        )
        constants = [n for n in constants if abs(n) < 1 << 16][:16]
        self.edges = [0, 1, 2, 3, 4, 7, 8, 10, 16, 100, -1, -2, *constants]

    def answer(self, test: int) -> Answer:
        def given(key: tuple[Any, ...], kind: Kind) -> int:
            tag = zlib.crc32(repr(key).encode())
            if kind[2] == REAL:
                number = self.edges[(test + tag) % len(self.edges)] + test % 4 / 4
                return floating.encode(number, kind[0] // 8) or 0
            if kind[2]:
                return 0x10_0000_0000 + test * 0x100_0000 + (tag & 0xFFFF0)
            if test < len(self.edges):
                return fit(self.edges[(test + tag) % len(self.edges)], kind)
            drawn = random.Random(f"{test}:{tag}")
            bits = drawn.choice((0, 1, 6, 12, 20, None))
            if bits is None:
                return fit(drawn.choice(self.edges), kind)
            return fit(drawn.randrange(-(1 << bits), 1 << bits), kind)

        return given


class Probe(VM):
    """The emulator, noting each byte a run reads outside its stack that the file does not
    fix."""

    __slots__ = ("read",)

    def read_memory(self, address: int, size: int) -> int | None:
        # ponytail: whether the file fixes a read is asked of its first byte only.
        if not STACK_FLOOR <= address < STACK_CEILING and unfixed(self.analysis.program, address):
            self.read.update(range(address, address + size))
        return super().read_memory(address, size)


def stored(vm: VM, address: int, size: int) -> None:
    if not STACK_FLOOR <= address < STACK_CEILING:
        raise _Impure


class Outliner:
    """Gives one function's inlined work back to the functions it came from."""

    def __init__(self, function: clike.FuncOp, context: FunctionContext) -> None:
        analysis = context.analysis
        self.function = function
        self.context = context
        self.analysis = analysis
        self.index, self.acting = indexes_of(analysis)
        self.size = size_of(analysis, context.entry)
        self.arguments = analysis.conventions.default.integer_arguments
        self.layouts = context.notes.get("structures", {})
        self.arities: dict[int, int] = {}
        # The algorithms work may be written as. A function never gives itself as one, which
        # would read as a call of itself.
        asked = context.options.get("outline", {}).get("abstractions")
        own = function.sym_name.data
        self.algorithms = [name for name in ALGORITHMS if name != own] if asked else []
        # What the runs note the value of, and where.
        self.watched: frozenset[Operation | Block] = frozenset()
        # What a call made here gave back where it read nothing a test makes up.
        self.kept: dict[tuple[int, tuple[int, ...]], int | None] = {}
        # The functions whose work was found here, by where they start.
        self.inlined: list[int] = context.notes.setdefault("inlined", [])

    def once(self) -> bool:
        """Outline one piece of work, the largest that has a match, or else the largest
        run of statements that acts that has one; whether one had."""
        needs = Needs(self.function)
        before = needs.needed(set())
        works = [
            work
            for op in candidates(self.function)
            if (work := work_of(op, needs, before)) and (self.algorithms or not work.whole)
        ]
        works.sort(key=lambda work: -work.size)
        acted = [span for span in spans(self.function) if span.calls in self.acting.callsets]
        acted.sort(key=lambda span: -span.size)
        if not works and not acted:
            return False
        program = self.analysis.program
        machine = Machine(self.function, program, self.analysis.pointer_size, self.layouts)
        watched = {work.top for work in works} | {span.statements[0] for span in acted}
        self.watched = frozenset(watched | {span.end for span in acted})
        runs = self.tested(machine, self.watched)
        return any(self.outlined(work, runs, machine, needs) for work in works) or any(
            self.stood_for(span, runs, machine, needs, before) for span in acted
        )

    def further(self, machine: Machine, runs: list[Ran]) -> bool:
        """Twice the runs, for a match in which something came out one way in them all;
        whether there were fewer than `MANY`."""
        if len(runs) >= MANY:
            return False
        runs += self.tested(machine, self.watched, range(len(runs), 2 * len(runs)))
        return True

    def tested(
        self, machine: Machine, watched: frozenset[Operation | Block], tests: range = range(TESTS)
    ) -> list[Ran]:
        inputs = Inputs(self.function)
        program = self.analysis.program
        bigendian = self.analysis.language.bigendian
        return [
            machine.run(
                self.answer(machine, inputs.answer(test)),
                Memory(program, bigendian, test),
                RUN,
                watched,
            )
            for test in tests
        ]

    def answer(self, machine: Machine, made: Answer) -> Answer:
        """`made`, but for a call that changes nothing of a function that could be written
        out in place: that is run in the emulator, so that work around it can be matched."""
        followed = {
            op.callee.data: self.index.named[op.callee.data]
            for op in self.function.walk()
            if isinstance(op, clike.CallOp)
            and op.pure is not None
            and op.callee is not None
            and op.callee.data in self.index.named
        }

        def given(key: tuple[Any, ...], kind: Kind) -> int | None:
            function = followed.get(key[1]) if key[0] == "call" else None
            if function is None or None in key[3]:
                return made(key, kind)
            value = self.follow(function, key[3], machine.memory)
            return made(key, kind) if value is None else value

        return given

    def follow(self, function: Function, arguments: tuple[int, ...], memory: Memory) -> int | None:
        """What a call made here gives back in a run of the caller."""
        key = (function.entry, arguments)
        if key in self.kept:
            return self.kept[key]
        value, touched = self.called(function, list(arguments), memory, MOST)
        if not touched:
            self.kept[key] = value
        return value

    def seen(self, work: Work, runs: Sequence[Ran]) -> Seen | None:
        """What the tests saw of a piece of work, if enough of them knew its value."""
        ops = set(work.ops())
        statements = [inner for op in work.dead for inner in op.walk() if statement(inner)]
        found = Seen([], [], [], [], [], [])
        for test, run in enumerate(runs):
            value, variables, memory = run.seen.get(work.top, (None, {}, None))
            if value is None or memory is None:
                continue
            found.tests.append(test)
            found.values.append(value)
            found.variables.append(variables)
            found.memories.append(memory)
            found.reads.append(read_in(run, ops, self.analysis.program))
            found.spent.append(1 + sum(run.counts.get(op, 0) for op in statements))
        return found if len(found.tests) >= ENOUGH else None

    def outlined(self, work: Work, runs: list[Ran], machine: Machine, needs: Needs) -> bool:
        seen = self.seen(work, runs)
        if seen is None or (len(set(seen.values)) < 2 and not any(seen.reads)):
            return False
        kind = machine.kind_of(work.top.results[0])
        atoms = Atoms(self, work, seen, machine, needs).made()
        # A function whose work is all another does is a copy of it, not its caller.
        nearest = [] if work.whole else self.index.nearest(c_words(work.ops()), NEAREST, self.size)
        found = ((function, self.search(function, atoms, seen, kind)) for function in nearest)
        rows = (cs.ABSTRACTIONS[name] for name in self.algorithms)
        tried = (
            (row.name, self.tried(row.arity, atoms, partial(works_out, row, seen, kind)))
            for row in rows
        )
        matches = (
            (callee, chosen)
            for callee, chosen in chain(found, tried)
            if chosen is not None and self.saves(work, chosen, needs)
        )
        callee, chosen = next(matches, (None, ()))
        if callee is None:
            return False
        if not settled(work.ops(), seen, runs):
            if self.further(machine, runs):
                return self.outlined(work, runs, machine, needs)
            # A function of the program is like the work in its code as well, and may ask
            # what never comes out another way; an algorithm has the tests alone.
            if isinstance(callee, str):
                return False
        self.replace(work, callee, chosen)
        # All a function does goes, though the call reads what it set: the call is of the
        # parameters as they were given.
        Needs(self.function).sweep(work.dead, work.whole)
        return True

    def search(
        self, function: Function, atoms: list[Atom], seen: Seen, kind: Kind
    ) -> tuple[Atom, ...] | None:
        """The likeliest arguments for which `function` gives the value seen in every
        test, if it is given any."""
        return self.tried(
            self.arity(function), atoms, lambda given: self.agrees(function, given, seen, kind)
        )

    def tried(
        self,
        arity: int,
        atoms: list[Atom],
        agrees: Callable[[tuple[Atom, ...]], bool],
    ) -> tuple[Atom, ...] | None:
        """The likeliest `arity` arguments that `agrees` takes, if it takes any."""
        if arity > min(ARITY, len(self.arguments)):
            return None
        # Likeliest first; of two as likely, the one with its constants last.
        tuples = sorted(
            product(range(len(atoms)), repeat=arity),
            key=lambda chosen: (
                sum(atoms[index].rank for index in chosen),
                [atoms[index].recipe[0] == "const" for index in chosen],
                chosen,
            ),
        )
        for chosen in tuples[:TRIES]:
            given = tuple(atoms[index] for index in chosen)
            if agrees(given):
                return given
        return None

    def agrees(self, function: Function, given: tuple[Atom, ...], seen: Seen, kind: Kind) -> bool:
        for index, memory in enumerate(seen.memories):
            arguments = tuple(atom.values[index] for atom in given)
            key = (function.entry, index, arguments)
            if key not in seen.memo:
                budget = FLOOR + PER_STATEMENT * seen.spent[index]
                seen.memo[key] = self.called(function, list(arguments), memory, budget)
            value, touched = seen.memo[key]
            if value is None or fit(value, kind) != seen.values[index]:
                return False
            if not seen.unread(given, index) <= touched:
                return False
        return True

    def called(
        self, function: Function, arguments: list[int], memory: Memory, budget: int
    ) -> tuple[int | None, set[int]]:
        """What `function` gives back for `arguments` over `memory`, None if it calls,
        stores outside its stack or does not return within `budget` steps; and the bytes
        it read outside its stack that the file does not fix."""
        vm = Probe(self.analysis)
        self.started(vm, arguments, memory, budget)
        vm.on_store = stored
        try:
            why = vm.run(function.entry)
        except _Impure:
            why = None
        result = self.analysis.conventions.default.integer_result
        return (vm.get_register(result) if why == RETURNED and result else None), vm.read

    def started(self, vm: Probe, arguments: Sequence[int], memory: Memory, budget: int) -> Memory:
        """`vm` made ready to run a function on `arguments` over a copy of `memory`, which
        it gives."""
        copy = memory.copied()
        vm.read = set()
        vm._memory = copy
        vm.budget = budget
        top = STACK_TOP - self.analysis.pointer_size
        vm.set_register(self.analysis.conventions.stack_pointer, top)
        for name, value in zip(self.arguments, arguments, strict=False):
            vm.set_register(name, value)
        return copy

    def stood_for(
        self,
        span: Span,
        runs: list[Ran],
        machine: Machine,
        needs: Needs,
        before: set[Operation],
    ) -> bool:
        """Write a run of statements that acts as a call, where a function given arguments
        does what it did in every test."""
        seen = span_seen(span, runs, self.analysis.program)
        if seen is None:
            return False
        work = Work(span.statements[0], [], span.statements, span.size)
        atoms = Atoms(self, work, seen, machine, needs).made()
        replayed = Replayed(self, span, seen, machine)
        for function in self.acting.nearest(c_words(span.ops()), NEAREST, self.size, span.calls):
            chosen = self.tried(self.arity(function), atoms, partial(replayed.agrees, function))
            if chosen is None or not spares(span, chosen):
                continue
            if not settled(span.ops(), seen, runs) and self.further(machine, runs):
                return self.stood_for(span, runs, machine, needs, before)
            self.inlined.append(function.entry)
            stand_in(span, call_statement(function, chosen, span.live))
            swept(self.function, before)
            return True
        return False

    def arity(self, function: Function) -> int:
        """How many argument registers a function reads before it writes them, taken in
        the order of its addresses."""
        # ponytail: the order of addresses, not of the paths a run can take; a register
        # written on one path and read on another is taken as not an argument.
        if function.entry not in self.arities:
            found = [self.analysis.language.register(name) for name in self.arguments]
            registers = [Varnode(*place) for place in found if place is not None]
            self.arities[function.entry] = first_reads(
                registers, instructions(self.analysis, function.entry)
            )
        return self.arities[function.entry]

    def saves(self, work: Work, given: tuple[Atom, ...], needs: Needs) -> bool:
        """Whether the call saves enough, with the variables its arguments read kept."""
        read = [place for atom in given for place in atom.places()]
        # Where the work is all the function does, its arguments read the parameters as
        # given, and keep nothing that sets them.
        after = needs.needed(set(work.gone), [] if work.whole else read)
        kept = [op for op in work.dead if op in after or any(o in after for o in op.walk())]
        saved = work.size - sum(1 for op in kept for _ in op.walk())
        return saved - 1 - sum(atom.size() for atom in given) >= GAIN

    def replace(self, work: Work, function: Function | str, given: tuple[Atom, ...]) -> None:
        """Write `work` as a call of `function`, or as the abstraction it names."""
        top = work.top
        arguments = [self.written(atom, top) for atom in given]
        kind = top.results[0].type
        if isinstance(function, str):
            made = cs.applied(function, arguments, kind)
        else:
            self.inlined.append(function.entry)
            properties = {"callee": StringAttr(function.name), "pure": IntAttr(1)}
            made = clike.CallOp(operands=[arguments], properties=properties, result_types=[kind])
        Rewriter.insert_op(made, InsertPoint.before(top))
        top.results[0].replace_all_uses_with(made.results[0])
        drop(top.results[0])

    def written(self, atom: Atom, before: Operation) -> SSAValue:
        """The operations that write an argument, put before `before`."""
        made = list(built(atom.recipe))
        for op in made:
            Rewriter.insert_op(op, InsertPoint.before(before))
        return made[-1].results[0]


def works_out(row: cs.Abstraction, seen: Seen, kind: Kind, given: tuple[Atom, ...]) -> bool:
    """Whether the abstraction `row` of `given` gives the value seen in every test, where
    the work read memory a test made up only if `row` reads memory. One that only gives
    back what it is given makes an abstraction of a copy (`gcd(x, x)` and `gcd(x, 0)` are
    `x`, and the count of the ones of a truth is the truth), and is refused."""
    tests = range(len(seen.values))
    if any(seen.unread(given, index) for index in tests) != row.reads:
        return False
    if any([fit(value, kind) for value in atom.values] == seen.values for atom in given):
        return False
    return all(worked(row, given, seen, index, kind) for index in tests)


def worked(
    row: cs.Abstraction, given: tuple[Atom, ...], seen: Seen, index: int, kind: Kind
) -> bool:
    """Whether `row` of `given` gives the value seen in the test `index`, reading memory
    as the test left it, and every byte the work read there."""
    touched: set[int] = set()

    def load(address: int) -> int | None:
        touched.add(address)
        return seen.memories[index].byte(address)

    # ponytail: the first value is taken to be 64 bits wide, as a pointer is on a 64-bit
    # target; only an algorithm that reads memory asks, to wrap an address. On a 32-bit
    # target a test whose string runs past the top of memory refuses the match; give each
    # argument its width if one needs it.
    found = row.work([atom.values[index] for atom in given], 64, load)
    if found is None or fit(found, kind) != seen.values[index]:
        return False
    return seen.unread(given, index) <= touched


def unfixed(program: ProgramDB, address: int) -> bool:
    """Whether a byte may be other than the file has it: writable, or in no segment."""
    segment = program.segment_at(address)
    return segment is None or segment.writable


def first_reads(registers: list[Varnode], code: Iterable[tuple[int, list[Any]]]) -> int:
    """One more than the last of `registers` read before it is written, in `code`."""
    written: set[int] = set()
    read: set[int] = set()
    for _, ops in code:
        for op in ops:
            read |= {i for i in overlapped(registers, inputs(op)) if i not in written}
            written |= set(overlapped(registers, [op.output] if op.output else []))
    return max(read) + 1 if read else 0


def inputs(op: Any) -> Sequence[Varnode]:
    """What an operation reads: nothing for a register taken from itself or exclusive-ored
    with itself, which is how a compiler writes zero."""
    zeroing = OPCODES[op.opcode] in ("INT_XOR", "INT_SUB")
    return () if zeroing and len(op.inputs) == 2 and op.inputs[0] == op.inputs[1] else op.inputs


def overlapped(registers: list[Varnode], varnodes: Sequence[Varnode]) -> list[int]:
    """Which of `registers` share a byte with one of `varnodes`."""
    return [
        index
        for index, register in enumerate(registers)
        if any(
            varnode.space == register.space
            and varnode.offset < register.offset + register.size
            and register.offset < varnode.offset + varnode.size
            for varnode in varnodes
        )
    ]


def built(recipe: tuple[Any, ...]) -> list[Operation]:
    """The operations that write an argument, the last giving its value."""
    if recipe[0] == "const":
        return [clike.ConstOp(properties={"value": IntAttr(recipe[1])}, result_types=[recipe[2]])]
    if recipe[0] == "addr":
        name = recipe[1].clone()
        kind = clike.held(name.result)
        if not isinstance(kind, clike.ArrayType):
            return [
                name,
                clike.AddrOp(operands=[name.result], result_types=[clike.PointerType(kind)]),
            ]
        start = clike.PointerType(kind.element)
        return [name, clike.ReadOp(operands=[name.result], result_types=[start])]
    if recipe[0] == "start":
        copies: dict[SSAValue, SSAValue] = {}
        return [op.clone(copies) for op in recipe[1:]]
    place = recipe[1]
    held = clike.held(place)
    kind = clike.PointerType(held.element) if isinstance(held, clike.ArrayType) else held
    read = clike.ReadOp(operands=[place], result_types=[kind])
    if recipe[0] == "read":
        return [read]
    if recipe[0] == "cast":
        return [read, clike.CastOp(operands=[read.result], result_types=[recipe[2]])]
    number = clike.ConstOp(
        properties={"value": IntAttr(recipe[3])}, result_types=[int_type(recipe[3])]
    )
    properties = {"op": StringAttr(recipe[2])}
    worked = clike.BinaryOp(
        operands=[read.result, number.result], properties=properties, result_types=[kind]
    )
    return [read, number, worked]


class Atoms:
    """The arguments a call standing for a piece of work could be given: the variables
    and arrays of the function, the addresses of the globals it names, its constants and
    small numbers, a variable the work reads with an operation and a constant the work
    uses, one it reads cast to a narrower whole number, and what the work first sets a
    variable to. Two that are equal in every test are tried as one."""

    def __init__(
        self, outliner: Outliner, work: Work, seen: Seen, machine: Machine, needs: Needs
    ) -> None:
        self.work = work
        self.seen = seen
        self.machine = machine
        self.needs = needs
        ops = work.ops()
        read = dict.fromkeys(place for op in ops for place in read_places(op))
        # Where the work is all the function does, nothing of it is left to set a variable:
        # a parameter holds what the test gave it, and a local nothing.
        params = [op.results[0] for op in machine.function.walk() if isinstance(op, clike.ParamOp)]
        self.given: dict[SSAValue, int] = (
            {place: index for index, place in enumerate(params)} if work.whole else {}
        )
        self.made_up = Inputs(machine.function)
        # What the work reads that is set outside it, or is a parameter.
        self.inputs = [place for place in read if self.outside(place) or place in self.given]
        self.constants = {op.value.data for op in ops if isinstance(op, clike.ConstOp)}
        self.pairs = pairs(ops)
        # A variable may be wider than the work uses of it, until `narrow`, as a compiler
        # leaves a number of 32 bits in a register of 64.
        self.casts = dict.fromkeys(kind for op in ops if (kind := cut(op)) is not None)
        # A compiler may keep part of what an argument was worked out from alive for
        # other uses, as `n % 8` is kept for the test of a switch written out in place.
        self.other_pairs = pairs(machine.function.walk()) - self.pairs

    def outside(self, place: SSAValue) -> bool:
        setters = self.needs.setters.get(place, [])
        within = [s for s in setters if any(d is s or d.is_ancestor(s) for d in self.work.dead)]
        return not setters or len(within) < len(setters)

    def made(self) -> list[Atom]:
        found: dict[tuple[int, ...], Atom] = {}
        # The tests may take no way on which a variable is not set.
        unset = unset_at(self.machine.function, holder(self.work.top))
        for recipe, rank in sorted(self.recipes(), key=lambda pair: pair[1]):
            if not unset.isdisjoint(places_of(recipe)):
                continue
            known = [self.value(recipe, index) for index in range(len(self.seen.tests))]
            values = tuple(value for value in known if value is not None)
            if len(values) == len(known) and values not in found:
                found[values] = Atom(recipe, values, rank, self.read_by(recipe))
        return list(found.values())[:ATOMS]

    def recipes(self) -> list[tuple[tuple[Any, ...], int]]:
        function = self.machine.function
        places = [
            op.results[0]
            for op in function.body.block.ops
            if isinstance(op, clike.LocalOp | clike.ParamOp)
        ]
        found: list[tuple[tuple[Any, ...], int]] = [
            (("op", place, symbol, number), 1 if (symbol, number) in self.pairs else 2)
            for place in self.inputs
            if variable(place)
            for symbol, number in sorted(self.pairs | self.other_pairs)
            if self.allows(place, symbol)
        ]
        found += [(("read", place), 0 if place in self.inputs else 2) for place in places]
        found += [(("start", *ops), 1) for ops in self.starts()]
        found += [
            (("cast", place, kind), 1)
            for place in self.inputs
            for kind in self.casts
            if narrower(kind, clike.held(place))
        ]
        numbers = sorted(self.constants | set(range(9)) | self.all_constants(function))
        found += [(("const", n, int_type(n)), 0 if n in self.constants else 2) for n in numbers]
        names = {
            (op.text, op.result.type): op
            for op in function.walk()
            if isinstance(op, clike.NameOp)
            and isinstance(op.result.type, clike.LValueType)
            and not op.text.data.startswith(("stack_", "uninit_"))
        }
        return found + [(("addr", op), 2) for op in names.values()]

    def allows(self, place: SSAValue, symbol: str) -> bool:
        """Whether C has the operation for what a variable holds: a pointer can only be moved."""
        step = self.machine.kind(clike.held(place))[2]
        return not step or symbol in ("+", "-") or (step == REAL and symbol in ("*", "/"))

    def starts(self) -> list[list[Operation]]:
        """What works out each value the work sets a variable to outside a loop: a walk
        along a string starts at what its function was given, and moves the variable on."""
        made = [assignment(op) for op in self.work.dead]
        found = [subtree(cast(Operation, op.value.owner))[::-1] for op in made if op is not None]
        return [ops for ops in found if not effects(ops)]

    @staticmethod
    def all_constants(function: clike.FuncOp) -> set[int]:
        return {
            op.value.data
            for op in function.walk()
            if isinstance(op, clike.ConstOp) and abs(op.value.data) < 1 << 16
        }

    def value(self, recipe: tuple[Any, ...], index: int) -> int | None:
        machine = self.machine
        if recipe[0] == "const":
            return recipe[1]
        if recipe[0] == "addr":
            return machine.name(recipe[1])[0]
        if recipe[0] == "start":
            return self.again(recipe, index)[0]
        number = self.read(recipe[1], index)
        if recipe[0] == "read":
            return number
        if recipe[0] == "cast":
            return None if number is None else fit(number, machine.kind(recipe[2]))
        kind = machine.kind(clike.held(recipe[1]))
        return machine.operated(
            recipe[2], number, kind, recipe[3], machine.kind(int_type(recipe[3])), kind
        )

    def read_by(self, recipe: tuple[Any, ...]) -> tuple[set[int], ...]:
        """The bytes an argument reads in each test, where it is more than a variable."""
        if recipe[0] != "start":
            return ()
        return tuple(self.again(recipe, index)[1] for index in range(len(self.seen.tests)))

    def again(self, recipe: tuple[Any, ...], index: int) -> tuple[int | None, set[int]]:
        """What the operations of a `start` come to where the call is written, and the bytes
        they read."""
        variables = self.seen.variables[index]
        if self.work.whole:
            variables = {place: self.entry(place, index) for place in self.given}
        return self.machine.again(recipe[1:], variables, self.seen.memories[index])

    def read(self, place: SSAValue, index: int) -> int | None:
        """A variable's value, or an array's address, where the work was worked out."""
        if self.work.whole:
            return self.entry(place, index)
        home = self.machine.homes.get(place)
        if home is None:
            return self.seen.variables[index].get(place)
        held = clike.held(place)
        if isinstance(held, clike.ArrayType):
            return home[0]
        loaded = self.seen.memories[index].load(home[0], home[1])
        return None if loaded is None else fit(loaded, self.machine.kind(held))

    def entry(self, place: SSAValue, index: int) -> int | None:
        """What a test gave a parameter as the function began; nothing, for a local."""
        if place not in self.given:
            return None
        kind = self.machine.kind(clike.held(place))
        given = self.made_up.answer(self.seen.tests[index])(("param", self.given[place]), kind)
        return None if given is None else fit(given, kind)


def pairs(ops: Iterable[Operation]) -> set[tuple[str, int]]:
    """Each operation of `ops` with a constant on its right, as its symbol and constant."""
    return {
        (op.op.data, op.rhs.owner.value.data)
        for op in ops
        if isinstance(op, clike.BinaryOp)
        and isinstance(op.rhs.owner, clike.ConstOp)
        and op.op.data in ("+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>")
    }


def cut(op: Operation) -> Attribute | None:
    """The whole number a variable read is cast to at once, where it is narrower."""
    read = op.operands[0].owner if isinstance(op, clike.CastOp) else None
    if not isinstance(read, clike.ReadOp) or not narrower(
        op.results[0].type, clike.held(read.place)
    ):
        return None
    return op.results[0].type


def narrower(kind: Attribute, held: Attribute) -> bool:
    """Whether `kind` is a whole number no wider than `held` and not it, as `narrow` has
    a narrower number."""
    if (
        not isinstance(kind, clike.IntType)
        or not isinstance(held, clike.IntType)
        or kind in (clike.BOOL, held)
    ):
        return False
    return kind.bits.data <= held.bits.data


def int_type(number: int) -> Attribute:
    return (
        clike.IntType.of(32, True) if -(1 << 31) <= number < 1 << 31 else clike.IntType.of(64, True)
    )


# Statements that act


@dataclass(slots=True)
class Span:
    """A run of statements of one block that acts: the statements, what a run of the
    function comes to when they are done (the statement after them, or the end of their
    block), the variable they set that is read after them, what they call, and how many
    operations they hold."""

    statements: list[Operation]
    end: Operation | Block
    live: SSAValue | None
    calls: frozenset[str | int]
    size: int

    def ops(self) -> list[Operation]:
        return [inner for op in self.statements for inner in op.walk()]


def spans(function: clike.FuncOp) -> list[Span]:
    """Each run of statements of a block outside a loop that a call could stand for."""
    whole = [op for op in function.body.block.ops if statement(op)]
    leaps = [op for op in function.walk() if isinstance(op, clike.GotoOp)]
    return [
        span
        for block in outside_loops(function)
        for run in runs_of(block)
        if (span := span_of(run, block, leaps)) is not None and not alone(run, whole)
    ]


def outside_loops(function: clike.FuncOp) -> list[Block]:
    """The blocks no loop holds. The block of an expression is among them, and holds no
    statement."""
    return [
        region.block
        for op in function.walk()
        if not isinstance(op, LOOPS) and not in_a_loop(op)
        for region in op.regions
        if region.blocks
    ]


def runs_of(block: Block) -> Iterable[list[Operation]]:
    """Each run of at most `SPAN` statements of a block."""
    statements = [op for op in block.ops if statement(op)]
    for start, stop in combinations(range(len(statements) + 1), 2):
        if stop - start <= SPAN:
            yield statements[start:stop]


def span_of(run: list[Operation], block: Block, leaps: Sequence[clike.GotoOp]) -> Span | None:
    """A run of statements as a span, where it acts, leaves only at its end, is come to only
    at its start by the `goto`s of the function too, and sets at most one variable read after
    it."""
    ops = [inner for op in run for inner in op.walk()]
    inside = set(ops)
    if leaves(ops, inside) or not acts(ops):
        return None
    labels = {op.label for op in ops if isinstance(op, clike.LabelOp)}
    if any((leap in inside) != (leap.label in labels) for leap in leaps):
        return None
    set_here = dict.fromkeys(place for op in ops if statement(op) for place in set_places(op))
    live = [place for place in set_here if read_outside(place, inside)]
    if len(live) > 1:
        return None
    end = run[-1].next_op
    return Span(
        run, block if end is None else end, live[0] if live else None, calls_in(ops), len(ops)
    )


def leaves(ops: Iterable[Operation], inside: set[Operation]) -> bool:
    """Whether control can leave operations other than at their end: by a `return`, or by
    a `break` or `continue` of a loop or `switch` outside them."""
    return any(
        isinstance(op, clike.ReturnOp)
        or (isinstance(op, clike.BreakOp | clike.ContinueOp) and target(op) not in inside)
        for op in ops
    )


def read_outside(place: SSAValue, inside: set[Operation]) -> bool:
    return any(
        use.operation not in inside and place in read_places(use.operation) for use in place.uses
    )


def alone(run: list[Operation], whole: list[Operation]) -> bool:
    """Whether a run of statements is all a function does but its `return`: the function
    is then a copy of the one that would stand for them, not a caller."""
    return all(op in run or isinstance(op, clike.ReturnOp) for op in whole)


def span_seen(span: Span, runs: Sequence[Ran], program: ProgramDB) -> Seen | None:
    """What the tests saw of a run of statements, if enough of them came to its end: the
    variables and memory where it started, the value of the variable read after it, what
    it did, the bytes it read, and how many times its statements ran."""
    ops = span.ops()
    inside = set(ops)
    statements = [op for op in ops if statement(op)]
    found = Seen([], [], [], [], [], [])
    for test, run in enumerate(runs):
        start, end = run.marks.get(span.statements[0]), run.marks.get(span.end)
        value = None if end is None else 0 if span.live is None else end.variables.get(span.live)
        if start is None or end is None or value is None:
            continue
        found.tests.append(test)
        found.values.append(value)
        found.variables.append(start.variables)
        found.memories.append(start.memory)
        found.reads.append(read_in(run, inside, program))
        found.spent.append(1 + sum(run.counts.get(op, 0) for op in statements))
        found.events.append(run.events[start.events : end.events])
        found.after.append(own_bytes(end.memory))
    return found if len(found.tests) >= ENOUGH else None


def settled(ops: Iterable[Operation], seen: Seen, runs: Sequence[Ran]) -> bool:
    """Whether everything the operations `ops` ask, but a constant, came out both ways in
    the tests that knew what they gave: what they do the way none took, none has shown."""
    # ponytail: a case of a `switch` that no test took is not asked about.
    ways: dict[SSAValue, set[bool]] = {}
    for test in seen.tests:
        for value, came in runs[test].ways.items():
            ways.setdefault(value, set()).update(came)
    asked = (result for op in ops for result in op.results if not isinstance(op, clike.ConstOp))
    return all(len(ways.get(value, (0, 1))) == 2 for value in asked)


def read_in(run: Ran, ops: set[Operation], program: ProgramDB) -> set[int]:
    """The bytes the operations `ops` read in a run, but those the file fixes."""
    return {
        byte
        for op, address, size in run.reads
        if op in ops and unfixed(program, address)
        for byte in range(address, address + size)
    }


def own_bytes(memory: Memory) -> dict[int, int | None]:
    """The written bytes of a run's own memory, but the emulator's stack."""
    return {
        address: value
        for address, value in memory.items()
        if own(address) and not STACK_FLOOR <= address < STACK_CEILING
    }


def spares(span: Span, given: tuple[Atom, ...]) -> bool:
    """Whether a call saves enough operations over the statements it stands for."""
    made = 2 + (span.live is not None) + sum(atom.size() for atom in given)
    return span.size - made >= GAIN


class Replay(Probe):
    """The emulator, running a function in place of statements that act: each call or
    store it makes outside the run's own memory must be their next event, and a call is
    answered as theirs was."""

    __slots__ = ("at", "events", "homes", "memory")

    def next_event(self) -> tuple[Any, ...]:
        if self.at >= len(self.events):
            raise _Impure
        self.at += 1
        return self.events[self.at - 1]

    def result(self, kind: Kind) -> int | None:
        name = self.analysis.conventions.default.integer_result
        value = self.get_register(name) if name else None
        return None if value is None else fit(value, kind)


def answered(vm: VM, callee: int | None) -> bool:
    """A call a function makes in place of statements: it must be their next event, a
    call of the same function handed the same values. It is answered as theirs was, and
    leaves unknown what a call may change."""
    replay = cast(Replay, vm)
    event = replay.next_event()
    conventions = vm.analysis.conventions
    registers = conventions.default.integer_arguments
    if event[0] != "call" or callee is None or len(event[2]) > len(registers):
        raise _Impure
    handed = [vm.get_register(name) for name in registers[: len(event[2])]]
    if callee_named(vm.analysis.program, callee) != event[1] or not all(
        got is not None and value is not None and fit(got, kind) == fit(value, kind)
        for got, (value, kind, _) in zip(handed, event[2], strict=True)
    ):
        raise _Impure
    for name in registers:
        vm.set_register(name, None)
    if conventions.default.integer_result:
        vm.set_register(conventions.default.integer_result, event[3])
    pointer = vm.get_register(conventions.stack_pointer)
    if conventions.default.extra_pop and pointer is not None:
        vm.set_register(conventions.stack_pointer, pointer + conventions.default.extra_pop)
    if event[4]:
        clobber(replay.memory, replay.homes, [value for value, _, _ in event[2]])
        replay.memory.forget()
    return True


def matched(vm: VM, address: int, size: int) -> None:
    """A store a function makes in place of statements: one to the run's own memory, the
    stack among it, is looked at when it returns, and any other must be their next
    event, to the same place, of the same value."""
    if own(address):
        return
    replay = cast(Replay, vm)
    event = replay.next_event()
    value = replay.memory.load(address, size)
    if event[:3] != ("store", address, size) or not alike(event[3], value, 8 * size):
        raise _Impure


def alike(a: int | None, b: int | None, bits: int) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return (a - b) % (1 << bits) == 0


class Replayed:
    """What a run of statements that acts did in the tests, held against a function."""

    def __init__(self, outliner: Outliner, span: Span, seen: Seen, machine: Machine) -> None:
        self.outliner = outliner
        self.seen = seen
        self.kind = None if span.live is None else machine.kind(clike.held(span.live))
        self.homes = list(machine.homes.values())

    def agrees(self, function: Function, given: tuple[Atom, ...]) -> bool:
        """Whether `function` given `given` does what the statements did in every test."""
        return all(self.does(function, given, index) for index in range(len(self.seen.tests)))

    def does(self, function: Function, given: tuple[Atom, ...], index: int) -> bool:
        """Whether `function` does what the statements did in one test: the same calls and
        stores outside the run's own memory, in order; the run's own memory as they left
        it; what they set the variable read after them to; and a read of every byte they
        read."""
        seen = self.seen
        vm = Replay(self.outliner.analysis)
        vm.events, vm.at, vm.homes = seen.events[index], 0, self.homes
        budget = FLOOR + PER_STATEMENT * seen.spent[index]
        arguments = [atom.values[index] for atom in given]
        vm.memory = self.outliner.started(vm, arguments, seen.memories[index], budget)
        vm.on_call, vm.on_store = answered, matched
        try:
            why = vm.run(function.entry)
            if why == INDIRECT and not within(
                vm.analysis.program.spans(function.entry), vm.target or 0
            ):
                # A jump through a pointer out of the function is a call that comes back
                # where the function would, as lifting makes it.
                # ponytail: a plain jump out of it runs on into the code it reaches, so a
                # function that ends by jumping to a stub is never matched; stop the run
                # there and answer the jump as a call, should a function need it.
                why = RETURNED if answered(vm, vm.target) else why
        except _Impure:
            return False
        if why != RETURNED or vm.at < len(vm.events):
            return False
        if not seen.unread(given, index) <= vm.read:
            return False
        if own_bytes(vm.memory) != seen.after[index]:
            return False
        return self.kind is None or vm.result(self.kind) == seen.values[index]


def call_statement(
    function: Function, given: tuple[Atom, ...], live: SSAValue | None
) -> clike.ExprOp:
    """A statement that calls `function` with the arguments `given`, and puts what it
    gives back in the variable `live` where one is given."""
    block = Block()
    values = []
    for atom in given:
        made = built(atom.recipe)
        block.add_ops(made)
        values.append(made[-1].results[0])
    kind = clike.VoidType() if live is None else clike.held(live)
    properties = {"callee": StringAttr(function.name)}
    call = clike.CallOp(operands=[values], properties=properties, result_types=[kind])
    block.add_op(call)
    value = call.results[0]
    if live is not None:
        properties = {"op": StringAttr("")}
        assign = clike.AssignOp(operands=[live, value], properties=properties, result_types=[kind])
        block.add_op(assign)
        value = assign.results[0]
    block.add_op(clike.YieldOp(operands=[value]))
    return clike.ExprOp(regions=[Region(block)])


def stand_in(span: Span, statement: clike.ExprOp) -> None:
    """`statement` in place of the statements of `span`."""
    Rewriter.insert_op(statement, InsertPoint.before(span.statements[0]))
    for op in span.statements:
        Rewriter.erase_op(op)


def swept(function: clike.FuncOp, before: set[Operation]) -> None:
    """Take away the statements that were needed before and are not now, and every
    variable left unread."""
    needs = Needs(function)
    after = needs.needed(set())
    dead = {op for op in needs.statements if op in before and op not in after}
    needs.sweep([op for op in dead if op.parent_op() not in dead])


@register_pass
class Outline:
    """Writes work a compiler wrote out in place as a call of the function it came from,
    where testing finds a function and arguments that give the same value."""

    name = "outline"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next((op for op in module.ops if isinstance(op, clike.FuncOp)), None)
        if function is None or not onward(function):
            return
        outliner = Outliner(function, context)
        rounds = 0
        while rounds < ROUNDS and outliner.once():
            rounds += 1
        if rounds:
            # What the work read more than once the call may read once: it is written where
            # it is read, as `copies` writes every other value.
            Copies().apply(module, context)
