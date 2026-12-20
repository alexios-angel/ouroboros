"""Work a compiler wrote out in place, written as the call it was.

A compiler that inlines a function leaves its work in the caller, mixed with the
caller's own. This pass finds that work by testing, not by proof. The function is run on
made-up inputs (`c_eval`), and for a value one of its expressions works out, a function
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
alone, and so is a function with a `goto`.
"""

from __future__ import annotations

import math
import random
import zlib
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import product
from typing import Any

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Operation, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_pass
from ouroboros.db.program import Function, ProgramDB
from ouroboros.dialects import c
from ouroboros.emulation.threads import STACK_TOP
from ouroboros.emulation.vm import RETURNED, VM
from ouroboros.passes.c_eval import Answer, Kind, Machine, Memory, Ran, fit
from ouroboros.passes.c_idioms import LOOPS, drop, jumps
from ouroboros.passes.c_variables import Copies, effects, emptied, variable
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.lift import spans_of
from ouroboros.sleigh.language import DecodeError
from ouroboros.sleigh.types import OPCODES, Varnode

# How many made-up inputs a function is run on, and in how many a value must be known.
TESTS = 32
ENOUGH = 12
# How many operations a call must save, at the least.
GAIN = 4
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
    c.ExprOp, c.ReturnOp, c.IfOp, c.WhileOp, c.DoOp, c.SwitchOp, c.BreakOp, c.ContinueOp,
    c.CommentOp,
)  # fmt: skip
_TRIVIAL = (c.ConstOp, c.NameOp, c.StringOp, c.AddrOp, c.UndefinedOp, c.CallOp)
# What work must hold to be worth a call: a branch, a loop or a read of memory. A call
# of a function that only adds or multiplies reads no better than the sum or product.
_WORTH = (
    c.IfOp, c.WhileOp, c.DoOp, c.SwitchOp, c.SelectOp, c.DerefOp, c.SubscriptOp, c.MemberOp,
)  # fmt: skip


class _Impure(Exception):
    """A run stored outside its own stack."""


# What a function's code is like


def instructions(analysis: Analysis, entry: int) -> Iterable[tuple[int, list[Any]]]:
    """The address and p-code of each instruction of the function at `entry`."""
    for start, stop in spans_of(analysis.program, entry):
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
        if isinstance(op, c.BinaryOp) and op.op.data in _C_WORDS:
            words[_C_WORDS[op.op.data]] += 1
        elif isinstance(op, c.ReadOp) and not variable(op.place):
            words["load"] += not isinstance(c.held(op.place), c.ArrayType)
        elif isinstance(op, c.AssignOp | c.StepOp) and not variable(op.place):
            words["store"] += 1
        elif isinstance(op, LOOPS):
            words.update(("loop", "branch"))
        elif isinstance(op, c.IfOp | c.SwitchOp | c.SelectOp | c.CallOp):
            words["call" if isinstance(op, c.CallOp) else "branch"] += 1
    return words


def size_of(analysis: Analysis, entry: int) -> int:
    return sum(stop - start for start, stop in spans_of(analysis.program, entry))


def takeable(function: Function, size: int, words: Counter[str]) -> bool:
    """Whether a function could stand for work: one that comes back, is small, calls
    nothing, works on whole numbers only, and branches or reads memory. A call of a
    function that only does arithmetic on its arguments reads no better than the
    arithmetic, and the value of one that works on floating point is not in the register
    a run reads."""
    if function.thunk or function.noreturn or not 0 < size <= LARGEST:
        return False
    return not words["call"] and not words["float"] and bool(words["branch"] or words["load"])


class Index:
    """Functions that could have been written out in place, each with its size and its
    kinds of work weighted by how rare each is among them (TF-IDF)."""

    def __init__(
        self, functions: list[Function], sizes: list[int], counts: list[Counter[str]]
    ) -> None:
        self.functions = functions
        self.sizes = sizes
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

    def nearest(self, words: Counter[str], count: int, below: int) -> list[Function]:
        """The `count` functions likest to work of these kinds, of those smaller than
        `below` bytes. A function written out in place makes its caller bigger than it:
        one as big as the caller or bigger is a copy of it, written another way."""
        query = self.vector(words)
        scored = sorted(
            (-sum(query.get(word, 0.0) * value for word, value in vector.items()), index)
            for index, vector in enumerate(self.vectors)
            if self.sizes[index] < below
        )
        return [self.functions[index] for _, index in scored[:count]]


def indexed(analysis: Analysis) -> Index:
    """The index of a program's functions."""
    functions: list[Function] = []
    sizes: list[int] = []
    counts: list[Counter[str]] = []
    for function in analysis.program.functions():
        size = size_of(analysis, function.entry)
        words = pcode_words(analysis, function.entry) if 0 < size <= LARGEST else Counter()
        if takeable(function, size, words):
            functions.append(function)
            sizes.append(size)
            counts.append(words)
    return Index(functions, sizes, counts)


# ponytail: one program's index is kept, the last one asked for; a cache per program if
# one process ever outlines in two programs by turns.
_KEPT: list[tuple[Analysis, tuple[bytes, int], Index]] = []


def index_of(analysis: Analysis) -> Index:
    """The program's index, made again where a function or a byte has changed since."""
    program = analysis.program
    state = (program.functions_digest(), program.memory_changes)
    if not _KEPT or _KEPT[0][0] is not analysis or _KEPT[0][1] != state:
        _KEPT[:] = [(analysis, state, indexed(analysis))]
    return _KEPT[0][2]


# Which statements are needed


def statement(op: Operation) -> bool:
    return isinstance(op, _STATEMENTS)


def own_ops(op: Operation) -> list[Operation]:
    """The operations of a statement's own expressions: its test, its value."""
    return [
        inner
        for region in op.regions
        if region.blocks and isinstance(region.block.last_op, c.YieldOp)
        for inner in region.block.ops
    ]


def set_places(op: Operation) -> list[SSAValue]:
    """The variables a statement's own expressions set."""
    return [
        inner.place
        for inner in own_ops(op)
        if isinstance(inner, c.AssignOp | c.StepOp) and variable(inner.place)
    ]


def read_places(op: Operation) -> list[SSAValue]:
    if isinstance(op, c.ReadOp) or (isinstance(op, c.AssignOp) and op.op.data):
        return [op.operands[0]]
    return [op.place] if isinstance(op, c.StepOp) else []


class Needs:
    """Which statements of a function are needed: a `return`, one that changes what a
    caller could see, one that sets a variable a needed statement reads, one a needed
    statement is inside, and a `break` or `continue` of a needed loop or `switch`. Where
    a variable is set and read is not looked at, so a statement may be kept that is not
    needed, never the other way round."""

    def __init__(self, function: c.FuncOp) -> None:
        self.function = function
        self.statements = [op for op in function.walk() if statement(op)]
        self.setters: dict[SSAValue, list[Operation]] = {}
        for op in self.statements:
            for place in set_places(op):
                self.setters.setdefault(place, []).append(op)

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
        if isinstance(op, c.ReturnOp | c.CommentOp):
            return True
        return any(
            (isinstance(inner, c.CallOp) and inner.pure is None)
            or (isinstance(inner, c.AssignOp | c.StepOp) and not variable(inner.place))
            for inner in own_ops(op)
        )

    def reasons(self, op: Operation, gone: set[Operation]) -> list[Operation]:
        """The statements a needed statement makes needed."""
        holder = op.parent_op()
        found = [holder] if holder is not None and statement(holder) else []
        for inner in own_ops(op):
            if inner not in gone:
                found += [s for place in read_places(inner) for s in self.setters.get(place, [])]
        if isinstance(op, (*LOOPS, c.SwitchOp)):
            found += jumps(op, c.BreakOp) + jumps(op, c.ContinueOp)
        return found

    def sweep(self, among: Iterable[Operation]) -> None:
        """Take away the statements of `among` that are not needed, none inside another,
        and every variable left unread."""
        found = self.needed(set())
        holders = []
        for op in among:
            if op not in found:
                holders.append(op.parent_op())
                Rewriter.erase_op(op)
        for holder in dict.fromkeys(holders):
            if isinstance(holder, c.IfOp) and holder.parent is not None:
                emptied(holder.then.block)
        for op in list(self.function.body.block.ops):
            if isinstance(op, c.LocalOp) and not op.result.uses:
                Rewriter.erase_op(op)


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


def candidates(function: c.FuncOp) -> list[Operation]:
    """Each value of a whole number or an address that an expression outside a loop
    works out and that something reads."""
    return [
        op
        for holder in function.walk()
        if statement(holder) and not in_a_loop(holder) and not isinstance(holder, LOOPS)
        for op in own_ops(holder)
        if not isinstance(op, (*_TRIVIAL, c.YieldOp))
        and len(op.results) == 1
        and isinstance(op.results[0].type, c.IntType | c.PointerType | c.NamedType)
    ]


@dataclass(slots=True)
class Work:
    """An expression, what works it out, and the statements only it needs."""

    top: Operation
    gone: list[Operation]
    dead: list[Operation]
    size: int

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
    work = Work(top, gone, outer, size)
    # A call of one argument at the least takes two operations.
    if size - 2 < GAIN or not worth(work.ops()) or copied(top, dead, needs.function):
        return None
    return work


def worth(ops: Iterable[Operation]) -> bool:
    return any(
        isinstance(op, _WORTH)
        or (isinstance(op, c.BinaryOp) and op.op.data in ("&&", "||"))
        or (isinstance(op, c.ReadOp) and isinstance(op.operands[0].owner, c.NameOp))
        for op in ops
    )


def copied(top: Operation, dead: set[Operation], function: c.FuncOp) -> bool:
    """Whether the work is all a function does, so that the call would be all that is
    left of it: the function is then a copy of the other, not a caller."""
    left = [op for op in function.body.block.ops if statement(op) and op not in dead]
    return len(left) == 1 and isinstance(left[0], c.ReturnOp) and left[0].is_ancestor(top)


# Arguments


@dataclass(slots=True)
class Atom:
    """An argument a call could be given: how it is written, its value in each test, and
    how likely it is, 0 the likeliest."""

    recipe: tuple[Any, ...]
    values: tuple[int, ...]
    rank: int


@dataclass(slots=True)
class Seen:
    """The tests in which a piece of work was known: its value, the variables and memory
    as they were, the bytes it read, and how many times its statements ran, in each; and
    what a function gave back in one of them, by its arguments."""

    tests: list[int]
    values: list[int]
    variables: list[dict[Any, int | None]]
    memories: list[Memory]
    reads: list[set[int]]
    spent: list[int]
    memo: dict[tuple[int, int, tuple[int, ...]], tuple[int | None, set[int]]] = field(
        default_factory=dict
    )


class Inputs:
    """Made-up inputs, test by test: numbers at the edges and the function's own
    constants first, then small numbers drawn from a seeded generator. An address points
    at memory nobody wrote."""

    def __init__(self, function: c.FuncOp) -> None:
        constants = sorted(
            {op.value.data for op in function.walk() if isinstance(op, c.ConstOp)} - {0, 1, 2}
        )
        constants = [n for n in constants if abs(n) < 1 << 16][:16]
        self.edges = [0, 1, 2, 3, 4, 7, 8, 10, 16, 100, -1, -2, *constants]

    def answer(self, test: int) -> Answer:
        def given(key: tuple[Any, ...], kind: Kind) -> int:
            tag = zlib.crc32(repr(key).encode())
            if kind[2]:
                return 0x10_0000_0000 + test * 0x100_0000 + (tag & 0xFFFF0)
            if test < len(self.edges):
                return fit(self.edges[(test + tag) % len(self.edges)], kind)
            drawn = random.Random(f"{test}:{tag}")
            bits = drawn.choice((6, 12, 20))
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

    def __init__(self, function: c.FuncOp, context: FunctionContext) -> None:
        analysis = context.analysis
        self.function = function
        self.context = context
        self.analysis = analysis
        self.index = index_of(analysis)
        self.size = size_of(analysis, context.entry)
        self.arguments = analysis.conventions.default.integer_arguments
        self.layouts = context.notes.get("structures", {})
        self.arities: dict[int, int] = {}
        # What a call made here gave back where it read nothing a test makes up.
        self.kept: dict[tuple[int, tuple[int, ...]], int | None] = {}

    def once(self) -> bool:
        """Outline one piece of work, the largest that has a match; whether one had."""
        needs = Needs(self.function)
        before = needs.needed(set())
        works = [work for op in candidates(self.function) if (work := work_of(op, needs, before))]
        if not works:
            return False
        works.sort(key=lambda work: -work.size)
        program = self.analysis.program
        machine = Machine(self.function, program, self.analysis.pointer_size, self.layouts)
        runs = self.tested(machine, frozenset(work.top for work in works))
        return any(self.outlined(work, runs, machine, needs) for work in works)

    def tested(self, machine: Machine, watched: frozenset[Operation]) -> list[Ran]:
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
            for test in range(TESTS)
        ]

    def answer(self, machine: Machine, made: Answer) -> Answer:
        """`made`, but for a call that changes nothing of a function that could be written
        out in place: that is run in the emulator, so that work around it can be matched."""
        followed = {
            op.callee.data: self.index.named[op.callee.data]
            for op in self.function.walk()
            if isinstance(op, c.CallOp)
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
            found.reads.append(self.read_by(run, ops))
            found.spent.append(1 + sum(run.counts.get(op, 0) for op in statements))
        return found if len(found.tests) >= ENOUGH else None

    def read_by(self, run: Ran, ops: set[Operation]) -> set[int]:
        """The bytes the operations `ops` read in a run, but those the file fixes."""
        program = self.analysis.program
        found: set[int] = set()
        for op, address, size in run.reads:
            if op in ops and unfixed(program, address):
                found.update(range(address, address + size))
        return found

    def outlined(self, work: Work, runs: Sequence[Ran], machine: Machine, needs: Needs) -> bool:
        seen = self.seen(work, runs)
        if seen is None or (len(set(seen.values)) < 2 and not any(seen.reads)):
            return False
        kind = machine.kind_of(work.top.results[0])
        atoms = Atoms(self, work, seen, machine, needs).made()
        words = c_words(work.ops())
        for function in self.index.nearest(words, NEAREST, self.size):
            chosen = self.search(function, atoms, seen, kind)
            if chosen is not None and self.saves(work, chosen, needs):
                self.replace(work, function, chosen)
                Needs(self.function).sweep(work.dead)
                return True
        return False

    def search(
        self, function: Function, atoms: list[Atom], seen: Seen, kind: Kind
    ) -> tuple[Atom, ...] | None:
        """The likeliest arguments for which `function` gives the value seen in every
        test, if it is given any."""
        arity = self.arity(function)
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
            if self.agrees(function, given, seen, kind):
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
            if not seen.reads[index] <= touched:
                return False
        return True

    def called(
        self, function: Function, arguments: list[int], memory: Memory, budget: int
    ) -> tuple[int | None, set[int]]:
        """What `function` gives back for `arguments` over `memory`, None if it calls,
        stores outside its stack or does not return within `budget` steps; and the bytes
        it read outside its stack that the file does not fix."""
        conventions = self.analysis.conventions
        vm = Probe(self.analysis)
        vm.read = set()
        vm._memory = memory.copied()
        vm.budget = budget
        vm.on_store = stored
        vm.set_register(conventions.stack_pointer, STACK_TOP - self.analysis.pointer_size)
        for name, value in zip(self.arguments, arguments, strict=False):
            vm.set_register(name, value)
        try:
            why = vm.run(function.entry)
        except _Impure:
            why = None
        result = conventions.default.integer_result
        return (vm.get_register(result) if why == RETURNED and result else None), vm.read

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
        read = [atom.recipe[1] for atom in given if atom.recipe[0] in ("read", "op")]
        after = needs.needed(set(work.gone), read)
        kept = [op for op in work.dead if op in after or any(o in after for o in op.walk())]
        saved = work.size - sum(1 for op in kept for _ in op.walk())
        made = 1 + sum(1 if atom.recipe[0] in ("read", "const") else 3 for atom in given)
        return saved - made >= GAIN

    def replace(self, work: Work, function: Function, given: tuple[Atom, ...]) -> None:
        top = work.top
        arguments = [self.written(atom, top) for atom in given]
        properties = {"callee": StringAttr(function.name), "pure": IntAttr(1)}
        call = c.CallOp(
            operands=[arguments], properties=properties, result_types=[top.results[0].type]
        )
        Rewriter.insert_op(call, InsertPoint.before(top))
        top.results[0].replace_all_uses_with(call.results[0])
        drop(top.results[0])

    def written(self, atom: Atom, before: Operation) -> SSAValue:
        """The operations that write an argument, put before `before`."""
        made = list(built(atom.recipe))
        for op in made:
            Rewriter.insert_op(op, InsertPoint.before(before))
        return made[-1].results[0]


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
        return [c.ConstOp(properties={"value": IntAttr(recipe[1])}, result_types=[recipe[2]])]
    if recipe[0] == "addr":
        name = c.NameOp(
            properties={"text": StringAttr(recipe[1])}, result_types=[c.LValueType(recipe[2])]
        )
        return [name, c.AddrOp(operands=[name.result], result_types=[c.PointerType(recipe[2])])]
    place = recipe[1]
    held = c.held(place)
    kind = c.PointerType(held.element) if isinstance(held, c.ArrayType) else held
    read = c.ReadOp(operands=[place], result_types=[kind])
    if recipe[0] == "read":
        return [read]
    number = c.ConstOp(properties={"value": IntAttr(recipe[3])}, result_types=[int_type(recipe[3])])
    properties = {"op": StringAttr(recipe[2])}
    worked = c.BinaryOp(
        operands=[read.result, number.result], properties=properties, result_types=[kind]
    )
    return [read, number, worked]


class Atoms:
    """The arguments a call standing for a piece of work could be given: the variables
    and arrays of the function, the addresses of the globals it names, its constants and
    small numbers, and a variable the work reads with an operation and a constant the
    work uses. Two that are equal in every test are tried as one."""

    def __init__(
        self, outliner: Outliner, work: Work, seen: Seen, machine: Machine, needs: Needs
    ) -> None:
        self.work = work
        self.seen = seen
        self.machine = machine
        self.needs = needs
        ops = work.ops()
        read = dict.fromkeys(place for op in ops for place in read_places(op))
        # What the work reads that is set outside it, or is a parameter.
        self.inputs = [place for place in read if self.outside(place)]
        self.constants = {op.value.data for op in ops if isinstance(op, c.ConstOp)}
        self.pairs = pairs(ops)
        # A compiler may keep part of what an argument was worked out from alive for
        # other uses, as `n % 8` is kept for the test of a switch written out in place.
        self.other_pairs = pairs(machine.function.walk()) - self.pairs

    def outside(self, place: SSAValue) -> bool:
        setters = self.needs.setters.get(place, [])
        within = [s for s in setters if any(d is s or d.is_ancestor(s) for d in self.work.dead)]
        return not setters or len(within) < len(setters)

    def made(self) -> list[Atom]:
        found: dict[tuple[int, ...], Atom] = {}
        for recipe, rank in sorted(self.recipes(), key=lambda pair: pair[1]):
            known = [self.value(recipe, index) for index in range(len(self.seen.tests))]
            values = tuple(value for value in known if value is not None)
            if len(values) == len(known) and values not in found:
                found[values] = Atom(recipe, values, rank)
        return list(found.values())[:ATOMS]

    def recipes(self) -> list[tuple[tuple[Any, ...], int]]:
        function = self.machine.function
        places = [
            op.results[0] for op in function.body.block.ops if isinstance(op, c.LocalOp | c.ParamOp)
        ]
        found: list[tuple[tuple[Any, ...], int]] = [
            (("op", place, symbol, number), 1 if (symbol, number) in self.pairs else 2)
            for place in self.inputs
            if variable(place)
            for symbol, number in sorted(self.pairs | self.other_pairs)
        ]
        found += [(("read", place), 0 if place in self.inputs else 2) for place in places]
        numbers = sorted(self.constants | set(range(9)) | self.all_constants(function))
        found += [(("const", n, int_type(n)), 0 if n in self.constants else 2) for n in numbers]
        names = dict.fromkeys(
            (op.text.data, op.results[0].type.of)
            for op in function.walk()
            if isinstance(op, c.NameOp)
            and isinstance(op.results[0].type, c.LValueType)
            and not op.text.data.startswith(("stack_", "uninit_"))
        )
        return found + [(("addr", text, held), 2) for text, held in names]

    @staticmethod
    def all_constants(function: c.FuncOp) -> set[int]:
        return {
            op.value.data
            for op in function.walk()
            if isinstance(op, c.ConstOp) and abs(op.value.data) < 1 << 16
        }

    def value(self, recipe: tuple[Any, ...], index: int) -> int | None:
        machine = self.machine
        if recipe[0] == "const":
            return recipe[1]
        if recipe[0] == "addr":
            return machine.address(recipe[1])
        number = self.read(recipe[1], index)
        if recipe[0] == "read":
            return number
        kind = machine.kind(c.held(recipe[1]))
        return machine.operated(
            recipe[2], number, kind, recipe[3], machine.kind(int_type(recipe[3]))
        )

    def read(self, place: SSAValue, index: int) -> int | None:
        """A variable's value, or an array's address, where the work was worked out."""
        home = self.machine.homes.get(place)
        if home is None:
            return self.seen.variables[index].get(place)
        held = c.held(place)
        if isinstance(held, c.ArrayType):
            return home[0]
        loaded = self.seen.memories[index].load(home[0], home[1])
        return None if loaded is None else fit(loaded, self.machine.kind(held))


def pairs(ops: Iterable[Operation]) -> set[tuple[str, int]]:
    """Each operation of `ops` with a constant on its right, as its symbol and constant."""
    return {
        (op.op.data, op.rhs.owner.value.data)
        for op in ops
        if isinstance(op, c.BinaryOp)
        and isinstance(op.rhs.owner, c.ConstOp)
        and op.op.data in ("+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>")
    }


def int_type(number: int) -> Attribute:
    return c.IntType.of(32, True) if -(1 << 31) <= number < 1 << 31 else c.IntType.of(64, True)


@register_pass
class Outline:
    """Writes work a compiler wrote out in place as a call of the function it came from,
    where testing finds a function and arguments that give the same value."""

    name = "c_outline"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next((op for op in module.ops if isinstance(op, c.FuncOp)), None)
        if function is None or any(isinstance(op, c.GotoOp | c.LabelOp) for op in function.walk()):
            return
        outliner = Outliner(function, context)
        rounds = 0
        while rounds < ROUNDS and outliner.once():
            rounds += 1
        if rounds:
            # What the work read more than once the call may read once: it is written where
            # it is read, as `c_copies` writes every other value.
            Copies().apply(module, context)
