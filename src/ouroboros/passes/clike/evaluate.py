"""Runs a function of the `clike` dialect on numbers, as C would run it.

The outliner asks what a function works out for inputs it makes up, so as to compare a
part of it with what another function's machine code works out in the emulator for the
same. Every value is of the type it has in the tree: where C would make another of it, as
of a sum of two bytes, the text is given a cast. For the rest a run keeps to C's rules: the
two sides of a comparison or a division are converted to one type as C's usual arithmetic
conversions say, a pointer moves in steps of what it points at, and what a `?:`, `&&` or
`||` does not need is not worked out. A value nothing gave is unknown; a test, a store or
an index that needs it ends the run. So does what a run does not follow: a computed jump, a
structure read as a value, a call through a pointer nothing gave, a step budget spent. Every
call is answered, not followed: what it gives back is the test's, and a call through a
pointer is of the function of the program it points at, or else of the address. A call may
change any memory but the run's own, and what it is handed a pointer into, unless it is
known to change nothing.

Memory is a dictionary of bytes that the emulator reads and writes too: a byte nobody
wrote is the file's where its segment is read-only, is made up from its address, the
test and the calls made so far where it is not the run's own, and is unknown where it is
the run's own, as a variable nobody set is.
"""

from __future__ import annotations

import contextlib
import json
import operator
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

from xdsl.dialects.builtin import ArrayAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.core import floating
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike, cs
from ouroboros.emulation.vm import evaluate
from ouroboros.passes.clike.idioms import tree, variable
from ouroboros.sleigh.types import OPCODES

# A C type as a run needs it: its width in bits, whether it is signed, and for a pointer
# the size of what it points at (0 for a whole number, and `REAL` for a floating-point one).
Kind = tuple[int, bool, int]
INT: Kind = (32, True, 0)
# What stands in that last place for a floating-point number.
REAL = -1
REAL_OPERATIONS = {
    "+": "FLOAT_ADD", "-": "FLOAT_SUB", "*": "FLOAT_MULT", "/": "FLOAT_DIV",
    "==": "FLOAT_EQUAL", "!=": "FLOAT_NOTEQUAL", "<": "FLOAT_LESS", "<=": "FLOAT_LESSEQUAL",
    ">": "FLOAT_LESS", ">=": "FLOAT_LESSEQUAL",
}  # fmt: skip
# Where a run keeps its variables that live in memory, and below the top of it the
# emulator's stack: a run's own memory, which a call changes only where it is handed a
# pointer into it.
OWN_START = 0x7E00_0000_0000
OWN_END = 0x8000_0000_0000
# What a run asks for an input: a key and the type it wants, and gets a number or None.
# A key is `("param", index)`, `("name", text)` or `("call", callee, calls before,
# arguments)`.
Answer = Callable[[tuple[Any, ...], Kind], int | None]
_CODES = {name: code for code, name in OPCODES.items()}
_WORD = (1 << 64) - 1
ARITHMETIC = {
    "+": operator.add, "-": operator.sub, "*": operator.mul,
    "&": operator.and_, "|": operator.or_, "^": operator.xor,
}  # fmt: skip
COMPARE = {
    "==": operator.eq, "!=": operator.ne, "<": operator.lt,
    "<=": operator.le, ">": operator.gt, ">=": operator.ge,
}  # fmt: skip
# Functions of the C library that change nothing: the C standard says what each reads,
# and none of them writes.
# ponytail: the string and memory searches and comparisons only; the prototypes of a
# header if more are needed.
UNCHANGING = frozenset(
    {"strlen", "strnlen", "strcmp", "strncmp", "memcmp", "strchr", "strrchr", "strstr", "memchr"}
)


class Stuck(Exception):
    """A run went where it does not follow."""


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class _Goto(Exception):
    def __init__(self, label: str) -> None:
        self.label = label


class _Return(Exception):
    def __init__(self, value: int | None) -> None:
        super().__init__()
        self.value = value


def fit(value: int, kind: Kind) -> int:
    """`value` converted to `kind`, as C converts a whole number."""
    bits, signed, _ = kind
    if bits == 1:
        return int(value != 0)
    value &= (1 << bits) - 1
    if signed and value >> (bits - 1):
        return value - (1 << bits)
    return value


def converted(value: int, given: Kind, wanted: Kind) -> int | None:
    """`value` of type `given` converted to `wanted`, as C converts one kind of number to
    another. A floating-point number is held as the bits it is kept in."""
    if given[2] != REAL and wanted[2] != REAL:
        return fit(value, wanted)
    if wanted[0] == 1:
        # Any number but zero is true, and so is one that is nothing when cut to a whole one.
        return real_operated("!=", value, given, 0, INT)
    name = "INT2FLOAT" if given[2] != REAL else "FLOAT2FLOAT" if wanted[2] == REAL else "TRUNC"
    if name == "INT2FLOAT":
        # A bit more, so that the top bit of an unsigned number is not taken for a sign.
        given = (given[0] + 8, True, 0)
    raw = value & ((1 << given[0]) - 1)
    made = floating.operate(name, [raw], [given[0] // 8], max(1, wanted[0] // 8))
    return None if made is None else fit(made, wanted)


def real_operated(symbol: str, a: int, ka: Kind, b: int, kb: Kind) -> int | None:
    """`a symbol b` where either side is a floating-point number: the other is made one,
    and both the wider of the two."""
    kind = max((k for k in (ka, kb) if k[2] == REAL), key=lambda k: k[0])
    sides = [converted(a, ka, kind), converted(b, kb, kind)]
    name = REAL_OPERATIONS.get(symbol)
    if name is None or None in sides:
        return None
    swapped = symbol in (">", ">=")
    given = [side for side in (reversed(sides) if swapped else sides) if side is not None]
    size = kind[0] // 8
    return floating.operate(name, given, [size, size], size)


def promoted(kind: Kind) -> Kind:
    return INT if not kind[2] and kind[0] < 32 else kind


def common(a: Kind, b: Kind) -> Kind:
    """The type C works an operator out in, for sides of types `a` and `b`. Addresses are
    compared as unsigned numbers."""
    a, b = promoted(a), promoted(b)
    if REAL in (a[2], b[2]):
        return max((kind for kind in (a, b) if kind[2] == REAL), key=lambda kind: kind[0])
    if a[2] or b[2]:
        return (max(a[0], b[0]), False, 0)
    if a[1] == b[1]:
        return a if a[0] >= b[0] else b
    unsigned, signed = (b, a) if a[1] else (a, b)
    return unsigned if unsigned[0] >= signed[0] else signed


def divided(a: int, b: int, symbol: str) -> int | None:
    """`a / b` or `a % b` as C works them out, rounding towards zero."""
    if not b:
        return None
    quotient = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        quotient = -quotient
    return quotient if symbol == "/" else a - b * quotient


def joined(symbol: str, a: int | None, b: int | None) -> int | None:
    """`a && b` or `a || b`, known where the side that is known decides it."""
    if symbol == "&&":
        if a == 0 or b == 0:
            return 0
        return None if a is None or b is None else 1
    if (a is not None and a != 0) or (b is not None and b != 0):
        return 1
    return None if a is None or b is None else 0


def made(address: int, seed: int, epoch: int) -> int:
    """A byte nobody wrote, made up from where it is, the test, and the calls before."""
    x = (address * 0x9E3779B97F4A7C15 + seed * 0xD1B54A32D192ED03) & _WORD
    x = (x + epoch * 0xBF58476D1CE4E5B9) & _WORD
    x ^= x >> 31
    x = (x * 0x94D049BB133111EB) & _WORD
    return (x ^ (x >> 29)) & 0xFF


def own(address: int) -> bool:
    return OWN_START <= address < OWN_END


def callee_named(program: ProgramDB, target: int) -> str | int:
    """What a call to `target` is of: the function of the program it reaches past any
    trampolines, by the name its C is written under (a stub's is not what it stands for
    where that is a mangled name), or else the address."""
    function = program.function_at(target)
    if function is None or function.entry != target:
        return target
    final = program.function_at(program.call_target(target))
    return (final or function).name


def stored(program: ProgramDB, name: str | int) -> dict[str, Any] | None:
    """The signature stored for a function of the program that is no trampoline."""
    function = program.function_named(name) if isinstance(name, str) else None
    if function is None or function.thunk is not None or not function.signature:
        return None
    return json.loads(function.signature)


def takes(program: ProgramDB, name: str | int) -> int | None:
    """How many values a function of the program takes, by the signature stored for it."""
    found = stored(program, name)
    return None if found is None else int(found["params"])


def typed(program: ProgramDB, name: str | int) -> clike.FunctionType | None:
    """A function's type by the signature stored for it, where that gives the size of each
    value it takes and of the one it gives back: numbers of those sizes, the whole ones
    unsigned but for a value given back that was found signed."""
    found = stored(program, name)
    if found is None or "return_size" not in found:
        return None
    sizes = found.get("param_sizes", {})
    if set(sizes) != {str(index) for index in range(found["params"])}:
        return None
    # ponytail: sizes alone; a parameter's own C type (signed, a pointer) is not stored.
    reals = found.get("reals", ())
    params: list[Attribute] = [
        (clike.FloatType if index in reals else clike.IntType).of(8 * sizes[str(index)])
        for index in range(found["params"])
    ]
    returned: Attribute = clike.IntType.of(
        8 * found["return_size"], bool(found.get("return_signed"))
    )
    if found.get("returns_real"):
        returned = clike.FloatType.of(8 * found["return_size"])
    return clike.FunctionType(returned, ArrayAttr(params))


def clobber(memory: Memory, homes: Iterable[tuple[int, int]], values: Iterable[int | None]) -> None:
    """What a call is handed a pointer into of a run's own memory, made unknown."""
    hit = [
        home
        for value in values
        if value is not None and own(value)
        for home in homes
        if home[0] <= value < home[0] + home[1]
    ]
    # No byte of a run's own memory is known that it did not write.
    for address in [at for at in memory if any(at in range(n, n + size) for n, size in hit)]:
        del memory[address]


class Memory(dict[int, int | None]):
    """The bytes a run or the emulator wrote, over those nobody wrote. The emulator takes
    it as its memory: a byte it finds here is never the file's."""

    __slots__ = ("bigendian", "epoch", "program", "seed")

    def __init__(self, program: ProgramDB, bigendian: bool, seed: int) -> None:
        super().__init__()
        self.program = program
        self.bigendian = bigendian
        self.seed = seed
        self.epoch = 0

    def fixed(self, address: int) -> bool:
        """Whether a byte is the file's, in a segment nothing may write."""
        segment = self.program.segment_at(address)
        return segment is not None and not segment.writable

    def __contains__(self, address: object) -> bool:
        if dict.__contains__(self, address):
            return True
        return isinstance(address, int) and not own(address) and not self.fixed(address)

    def __missing__(self, address: int) -> int:
        return made(address, self.seed, self.epoch)

    def byte(self, address: int) -> int | None:
        if dict.__contains__(self, address):
            return dict.__getitem__(self, address)
        if own(address):
            return None
        if self.fixed(address):
            found = self.program.read(address, 1)
            return found[0] if found else None
        return made(address, self.seed, self.epoch)

    def load(self, address: int, size: int) -> int | None:
        data = bytearray(size)
        for index in range(size):
            byte = self.byte(address + index)
            if byte is None:
                return None
            data[index] = byte
        return int.from_bytes(data, "big" if self.bigendian else "little")

    def store(self, address: int, size: int, value: int | None) -> None:
        if value is None:
            self.update(dict.fromkeys(range(address, address + size)))
            return
        order = "big" if self.bigendian else "little"
        data = (value & ((1 << (8 * size)) - 1)).to_bytes(size, order)
        self.update(zip(range(address, address + size), data, strict=True))

    def forget(self) -> None:
        """What a call may have changed: every byte written that is not the run's own is
        made up again, and differently."""
        for address in [address for address in self if not own(address)]:
            del self[address]
        self.epoch += 1

    def copied(self) -> Memory:
        found = Memory(self.program, self.bigendian, self.seed)
        found.epoch = self.epoch
        found.update(self)
        return found


@dataclass(slots=True)
class Ran:
    """What one run did: whether it reached its end, or why it stopped; what it gave
    back; how many times each statement ran; the calls it made and what it stored outside
    its own memory, in order; each read of memory, by the operation that made it; what
    each watched operation worked out, with the variables and the memory then; and which
    ways each comparison, and each value asked for its truth, came out.

    An event is `("store", address, size, value)` or `("call", callee, arguments, given,
    changes)`: an argument is its value, its type and the text of a string literal it
    is, `given` what the call gave back, and `changes` whether the run took the call to
    change memory."""

    finished: bool = False
    why: str = ""
    value: int | None = None
    counts: dict[Operation, int] = field(default_factory=dict)
    events: list[tuple[Any, ...]] = field(default_factory=list)
    reads: list[tuple[Operation, int, int]] = field(default_factory=list)
    seen: dict[Operation, tuple[int | None, dict[Any, int | None], Memory]] = field(
        default_factory=dict
    )
    marks: dict[Operation | Block, Mark] = field(default_factory=dict)
    ways: dict[SSAValue, set[bool]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Mark:
    """Where a run was when it came to a watched statement, or to the end of a watched
    block: how many events and calls it had made, and its variables and memory."""

    events: int
    calls: int
    variables: dict[Any, int | None]
    memory: Memory


class Machine:
    """Runs one function of the `clike` dialect, as many times as it is asked."""

    def __init__(
        self,
        function: clike.FuncOp,
        program: ProgramDB,
        pointer_size: int,
        layouts: dict[str, list[tuple[int, int]]],
    ) -> None:
        self.function = function
        self.program = program
        self.word = 8 * pointer_size
        self.layouts = layouts
        self.kinds: dict[Attribute, Kind] = {}
        self.addresses: dict[str, int | None] = {}
        # Where each variable that lives in memory starts, and how big it is.
        self.homes: dict[SSAValue, tuple[int, int]] = {}
        start = OWN_START + 0x1000
        for op in function.walk():
            if isinstance(op, clike.LocalOp | clike.ParamOp) and self.in_memory(op.results[0]):
                size = self.size(clike.held(op.results[0]))
                self.homes[op.results[0]] = (start, size)
                start += (size + 15) & ~15
        self.start_run(lambda key, kind: None, Memory(program, False, 0), 0, frozenset())

    @staticmethod
    def in_memory(place: SSAValue) -> bool:
        return not variable(place) or isinstance(clike.held(place), clike.StructType)

    def start_run(
        self, answer: Answer, memory: Memory, budget: int, watched: frozenset[Operation | Block]
    ) -> None:
        self.answer = answer
        self.memory = memory
        self.left = budget
        self.watched = watched
        self.ran = Ran()
        self.at: dict[SSAValue, Any] = {}
        self.env: dict[Any, int | None] = {}
        self.calls = 0

    def run(
        self,
        answer: Answer,
        memory: Memory,
        budget: int = 20_000,
        watched: frozenset[Operation | Block] = frozenset(),
    ) -> Ran:
        """Run the function once: its inputs and what each call gives back are
        `answer`'s, and its memory is `memory`, which the run changes. Where each of
        `watched` is first come to, what it works out or where the run is is noted."""
        self.start_run(answer, memory, budget, watched)
        try:
            self.enter()
            self.block(self.function.body.block)
            self.ran.finished = True
        except _Return as returned:
            self.ran.finished = True
            self.ran.value = returned.value
        except Stuck as stuck:
            self.ran.why = str(stuck)
        except (_Break, _Continue, _Goto):
            self.ran.why = "a jump that is not followed"
        return self.ran

    def again(
        self, ops: Iterable[Operation], variables: dict[Any, int | None], memory: Memory
    ) -> tuple[int | None, set[int]]:
        """What the operations of an expression that changes nothing come to where a run of
        this machine noted `variables` and `memory`, and the bytes they read; no number
        where one of them does what a run does not follow."""
        self.answer = lambda key, kind: None
        self.env, self.memory, self.ran, self.watched = variables, memory, Ran(), frozenset()
        try:
            value = self.last_of(ops)
        except Stuck:
            value = None
        return value, {byte for _, at, size in self.ran.reads for byte in range(at, at + size)}

    # Types

    def kind(self, kind: Attribute) -> Kind:
        found = self.kinds.get(kind)
        if found is None:
            found = self.kind_of_type(kind)
            self.kinds[kind] = found
        return found

    def kind_of_type(self, kind: Attribute) -> Kind:
        if isinstance(kind, clike.LValueType):
            return self.kind(kind.of)
        if isinstance(kind, clike.NamedType):
            return self.kind(kind.canonical)
        if isinstance(kind, clike.IntType):
            return (kind.bits.data, bool(kind.signed.data), 0)
        if isinstance(kind, clike.FloatType):
            return (kind.width.data, False, REAL)
        if isinstance(kind, clike.PointerType):
            return (self.word, False, max(1, self.size(kind.pointee)))
        if isinstance(kind, clike.ArrayType):
            return (self.word, False, max(1, self.size(kind.element)))
        raise Stuck(f"a value of type {kind.name}")

    def size(self, kind: Attribute) -> int:
        """How many bytes a value of a type takes, as `sizeof` says."""
        if isinstance(kind, clike.NamedType):
            return self.size(kind.canonical)
        if isinstance(kind, clike.IntType):
            return max(1, (kind.bits.data + 7) // 8)
        if isinstance(kind, clike.FloatType):
            return kind.width.data // 8
        if isinstance(kind, clike.PointerType):
            return self.word // 8
        if isinstance(kind, clike.ArrayType):
            return kind.count.data * self.size(kind.element)
        if isinstance(kind, clike.StructType):
            fields = self.layouts.get(kind.tag.data, [])
            return max((offset + size for offset, size in fields), default=1)
        return 1

    def kind_of(self, value: SSAValue) -> Kind:
        """The type a value has in the tree, but that a truth is an `int`, as in C."""
        kind = self.kind(value.type)
        return INT if kind[0] == 1 else kind

    def operated(
        self, symbol: str, a: int | None, ka: Kind, b: int | None, kb: Kind, kind: Kind
    ) -> int | None:
        """`a symbol b` for sides of types `ka` and `kb`, as a value of type `kind`."""
        if a is None or b is None:
            return None
        shared = common(ka, kb)
        if shared[2] == REAL:
            found = real_operated(symbol, a, ka, b, kb)
            return found if found is None or symbol in COMPARE else converted(found, shared, kind)
        if symbol in COMPARE:
            return int(COMPARE[symbol](fit(a, shared), fit(b, shared)))
        if symbol in ("<<", ">>"):
            if not 0 <= b < promoted(kind)[0]:
                return None
            return fit(a << b if symbol == "<<" else a >> b, kind)
        if kind[2]:
            # A pointer and a number: the number counts what the pointer points at.
            start, count = (b, a) if kb[2] else (a, b)
            return fit(ARITHMETIC[symbol](start, count * kind[2]), kind)
        if ka[2] and kb[2] and symbol == "-":
            return fit((a - b) // ka[2], kind)
        if symbol in ("/", "%"):
            found = divided(fit(a, shared), fit(b, shared), symbol)
            return None if found is None else fit(found, kind)
        return fit(ARITHMETIC[symbol](a, b), kind)

    # Statements

    def block(self, block: Block) -> None:
        op = block.first_op
        while op is not None:
            op = self.done(op, block).next_op
        if block in self.watched and block not in self.ran.marks:
            self.ran.marks[block] = self.marked()

    def done(self, op: Operation, block: Block) -> Operation:
        """Run a statement of a block. Gives it, or the label there that it jumps to."""
        try:
            self.statement(op)
        except _Goto as jump:
            label = label_in(block, jump.label)
            if label is None:
                raise  # it is further out
            return label
        return op

    def marked(self) -> Mark:
        return Mark(len(self.ran.events), self.calls, dict(self.env), self.memory.copied())

    def statement(self, op: Operation) -> None:
        if op in self.watched and op not in self.ran.marks:
            self.ran.marks[op] = self.marked()
        self.left -= 1
        if self.left < 0:
            raise Stuck("its step budget is spent")
        counts = self.ran.counts
        counts[op] = counts.get(op, 0) + 1
        match op:
            case clike.ExprOp():
                self.worked(op.regions[0])
            case clike.IfOp():
                self.branch(op)
            case clike.WhileOp() | clike.DoOp() | clike.ForOp():
                self.loop(op)
            case clike.SwitchOp():
                self.switch(op)
            case clike.ReturnOp():
                region = op.regions[0]
                raise _Return(None if clike.expression_of(region) is None else self.worked(region))
            case clike.BreakOp():
                raise _Break
            case clike.ContinueOp():
                raise _Continue
            case clike.GotoOp():
                raise _Goto(op.label.data)
            case clike.LocalOp() if op.init.blocks:
                self.started(op)
            case clike.LocalOp() | clike.ParamOp() | clike.CommentOp() | clike.LabelOp():
                pass
            case _:
                raise Stuck(f"a {op.name} statement")

    def started(self, op: clike.LocalOp) -> None:
        """A variable declared with a value, which it takes in its own type."""
        given, held = clike.expression_of(op.init), clike.held(op.result)
        if given is None or isinstance(clike.bare(held), clike.ArrayType | clike.StructType):
            self.filled(op)
            return
        value = self.worked(op.init)
        if value is not None:
            value = converted(value, self.kind_of(given), self.kind(held))
        self.put(self.at[op.result], held, value)

    def filled(self, op: clike.LocalOp) -> None:
        """An array declared with text or a list of values: its bytes, or its elements, then
        zeros to its end."""
        given = clike.expression_of(op.init)
        literal = None if given is None else given.owner
        held = clike.held(op.result)
        home = self.homes.get(op.result)
        if not isinstance(literal, clike.StringOp | clike.ListOp) or home is None:
            raise Stuck("a declaration that gives a value")
        if not isinstance(held, clike.ArrayType):
            raise Stuck("a declaration of a value that is no array")
        start, size = home
        self.memory.update(dict.fromkeys(range(start, start + size), 0))
        if isinstance(literal, clike.StringOp):
            data = literal.text.data.encode("latin-1")
            self.memory.update(zip(range(start, start + size), data, strict=False))
            return
        self.worked(op.init)
        width = self.size(held.element)
        for index, value in enumerate(literal.elements):
            self.put((start + index * width, held.element), held.element, self.at[value])

    def branch(self, op: clike.IfOp) -> None:
        if self.truth(op.cond):
            self.block(op.then.block)
        elif op.otherwise.blocks:
            self.block(op.otherwise.block)

    def loop(self, op: clike.WhileOp | clike.DoOp | clike.ForOp) -> None:
        """The body for as long as the test holds, or for ever where a `for` has none: a
        `do`'s once before the first test, and a `for`'s after its start."""
        first = isinstance(op, clike.DoOp)
        if isinstance(op, clike.ForOp):
            if clike.expression_of(op.init) is not None:
                self.worked(op.init)
            elif op.init.blocks:
                self.block(op.init.block)  # the declaration of what it counts with
        with contextlib.suppress(_Break):
            while first or self.holds(op.cond):
                first = False
                self.iteration(op)

    def holds(self, test: Region) -> bool:
        """Whether a loop's test holds: always where it has none, which spends the step a
        test of a number would."""
        if clike.expression_of(test) is not None:
            return self.truth(test)
        self.left -= 1
        return True

    def iteration(self, op: clike.WhileOp | clike.DoOp | clike.ForOp) -> None:
        """A loop's body once, as far as a `continue`, then a `for`'s step. The budget is
        asked after each time round, so that a loop with no statement in it spends it
        too."""
        with contextlib.suppress(_Continue):
            self.block(op.body.block)
        if isinstance(op, clike.ForOp) and clike.expression_of(op.step) is not None:
            self.worked(op.step)
        if self.left < 0:
            raise Stuck("its step budget is spent")

    def switch(self, op: clike.SwitchOp) -> None:
        """The case whose number the value is, and those after it, then the default, as
        far as the first `break`; the default alone where no case is the value's."""
        value = self.worked(op.value)
        if value is None:
            raise Stuck("a switch on an unknown value")
        tested = clike.expression_of(op.value)
        assert tested is not None
        kind = promoted(self.kind_of(tested))
        numbers = [fit(number.data, kind) for number in op.values.data]
        start = numbers.index(fit(value, kind)) if fit(value, kind) in numbers else len(numbers)
        arms = [*op.cases, *([op.default] if op.default.blocks else [])]
        try:
            for region in arms[start:]:
                self.block(region.block)
        except _Break:
            pass

    def truth(self, region: Region) -> bool:
        value = self.worked(region)
        test = clike.expression_of(region)
        assert test is not None
        if self.asked(test, value) is None:
            raise Stuck("a test of an unknown value")
        return value != 0

    def asked(self, test: SSAValue, value: int | None) -> int | None:
        """The value of `test`, with which way it came out noted where it is known."""
        if value is not None:
            self.ran.ways.setdefault(test, set()).add(value != 0)
        return value

    def worked(self, region: Region) -> int | None:
        """What an expression region works out."""
        *ops, last = region.block.ops
        self.last_of(ops)
        return self.at[last.operands[0]]

    def last_of(self, ops: Iterable[Operation]) -> int | None:
        """What the last of some operations comes to, all worked out in order but those that C
        leaves out: the side a choice does not take, and what a `&&` or `||` is settled
        without."""
        at, value = self.at, None
        idle: set[Operation] = set()
        for op in ops:
            if op in idle:
                continue
            self.left -= 1
            handler = self.OPS.get(type(op))
            if handler is None:
                raise Stuck(f"the operation {op.name}")
            value = handler(self, op)
            at[op.results[0]] = value
            if op in self.watched and op not in self.ran.seen:
                self.ran.seen[op] = (value, dict(self.env), self.memory.copied())
            if value is not None:
                idle.update(left_out(op.results[0], value != 0))
        return value

    # Places

    def enter(self) -> None:
        """Each variable made a place, and each parameter given its input."""
        index = 0
        for op in self.function.walk():
            if not isinstance(op, clike.LocalOp | clike.ParamOp):
                continue
            place = op.results[0]
            home = self.homes.get(place)
            self.at[place] = place if home is None else (home[0], clike.held(place))
            if isinstance(op, clike.ParamOp):
                kind = self.kind(clike.held(place))
                given = self.answer(("param", index), kind)
                self.put(
                    self.at[place], clike.held(place), None if given is None else fit(given, kind)
                )
                index += 1

    def address(self, text: str) -> int | None:
        """Where the global or function a name names is."""
        if text not in self.addresses:
            symbol = self.program.symbol_named(text)
            function = None if symbol is not None else self.program.function_named(text)
            found = symbol.address if symbol is not None else None
            if function is not None:
                found = function.entry
            elif found is None and text.startswith(("DAT_", "FUN_")):
                found = int(text[4:], 16)
            self.addresses[text] = found
        return self.addresses[text]

    def load(self, place: Any, held: Attribute, op: Operation) -> int | None:
        if type(place) is not tuple:
            if place not in self.env and isinstance(place, str):
                self.env[place] = self.answer(("name", place), self.kind(held))
            return self.env.get(place)
        address = place[0]
        if isinstance(held, clike.ArrayType):
            # An array, read, is where it starts.
            return address
        kind = self.kind(held)
        if address is None:
            return None
        size = self.size(held)
        self.ran.reads.append((op, address, size))
        raw = self.memory.load(address, size)
        return None if raw is None else fit(raw, kind)

    def put(self, place: Any, held: Attribute, value: int | None) -> None:
        if type(place) is not tuple:
            self.env[place] = value
            return
        address = place[0]
        if address is None:
            raise Stuck("a store to an unknown address")
        size = self.size(held)
        self.memory.store(address, size, value)
        if not own(address):
            self.ran.events.append(("store", address, size, value))

    # Operations

    def const(self, op: clike.ConstOp) -> int:
        return fit(op.value.data, self.kind(op.result.type))

    def unknown(self, op: Operation) -> None:
        return None

    def name(self, op: clike.NameOp) -> Any:
        text = op.text.data
        kind = op.result.type
        if isinstance(kind, clike.LValueType):
            if op.address is not None:
                return (op.address.data, kind.of)
            if text.startswith(("stack_", "uninit_")):
                # The caller's stack, or one the function reads before it writes: an input.
                return text
            return (self.address(text), kind.of)
        if text.startswith("in_"):
            given = self.answer(("name", text), self.kind(kind))
            return None if given is None else fit(given, self.kind(kind))
        return self.address(text) if isinstance(kind, clike.PointerType) else None

    def read(self, op: clike.ReadOp) -> int | None:
        return self.load(self.at[op.place], clike.held(op.place), op)

    def addr(self, op: clike.AddrOp) -> int | None:
        place = self.at[op.place]
        if type(place) is not tuple:
            raise Stuck("the address of a variable kept in no memory")
        return place[0]

    def deref(self, op: clike.DerefOp) -> tuple[int | None, Attribute]:
        return (self.at[op.pointer], clike.held(op.result))

    def member(self, op: clike.MemberOp) -> tuple[int | None, Attribute]:
        place = self.at[op.base]
        name = op.field.data.removeprefix("field_")
        if type(place) is not tuple or not name.isalnum():
            raise Stuck(f"the field {op.field.data}")
        # A field is named by its offset in hexadecimal.
        address = place[0]
        return (None if address is None else address + int(name, 16), clike.held(op.result))

    def subscript(self, op: clike.SubscriptOp) -> tuple[int | None, Attribute]:
        base, index = self.at[op.base], self.at[op.index]
        held = clike.held(op.result)
        if base is None or index is None:
            return (None, held)
        return (fit(base + index * self.size(held), (self.word, False, 0)), held)

    def assign(self, op: clike.AssignOp) -> int | None:
        place, held = self.at[op.place], clike.held(op.place)
        kind = self.kind(held)
        value, given = self.at[op.value], self.kind_of(op.value)
        if op.op.data:
            value = self.operated(op.op.data, self.load(place, held, op), kind, value, given, kind)
        elif value is not None:
            value = converted(value, given, kind)
        self.put(place, held, value)
        return value

    def step(self, op: clike.StepOp) -> int | None:
        place, held = self.at[op.place], clike.held(op.place)
        kind = self.kind(held)
        old = self.load(place, held, op)
        new = self.operated(op.op.data, old, kind, 1, INT, kind)
        self.put(place, held, new)
        return old if op.post.data else new

    def binary(self, op: clike.BinaryOp) -> int | None:
        a, symbol = self.at[op.lhs], op.op.data
        if symbol in ("&&", "||"):
            settled = joined(symbol, self.asked(op.lhs, a), None)
            if settled is not None:
                return settled
            return joined(symbol, a, self.asked(op.rhs, self.at[op.rhs]))
        b = self.at[op.rhs]
        ka, kb = self.kind_of(op.lhs), self.kind_of(op.rhs)
        value = self.operated(symbol, a, ka, b, kb, self.kind_of(op.result))
        return self.asked(op.result, value) if symbol in COMPARE else value

    def unary(self, op: clike.UnaryOp) -> int | None:
        a = self.at[op.operand]
        if a is None:
            return None
        if op.op.data == "!":
            return int(self.asked(op.operand, a) == 0)
        kind = self.kind_of(op.result)
        if kind[2] == REAL:
            return a ^ 1 << (kind[0] - 1)  # Its sign is its top bit.
        return fit(-a if op.op.data == "-" else ~a, kind)

    def cast(self, op: clike.CastOp) -> int | None:
        a = self.at[op.operand]
        kind = self.kind(op.result.type)
        return None if a is None else converted(a, self.kind_of(op.operand), kind)

    def select(self, op: clike.SelectOp) -> int | None:
        test = self.asked(op.cond, self.at[op.cond])
        kind = self.kind_of(op.result)
        sides = (op.then, op.otherwise) if test is None else (op.then if test else op.otherwise,)
        # Where the test is not known, the sides may still come to the same.
        found = {
            None if self.at[side] is None else converted(self.at[side], self.kind_of(side), kind)
            for side in sides
        }
        return found.pop() if len(found) == 1 else None

    def call(self, op: clike.CallOp) -> int | None:
        callee, values = self.callee(op)
        # Through a pointer, a function the program knows is handed values of the types it
        # takes and gives back one of the type it gives, as a call of it by name is. Given
        # fewer values than it takes, it reads the others from where they happen to be.
        kind = typed(self.program, callee) if op.callee is None else None
        params = [None] * len(values) if kind is None else list(kind.params)
        arguments = [
            self.handed(value, param) for value, param in zip(values, params, strict=False)
        ]
        given = self.given_back(op, callee, kind, arguments)
        changes = op.pure is None and callee not in UNCHANGING
        self.ran.events.append(("call", callee, arguments, given, changes))
        self.calls += 1
        if changes:
            clobber(self.memory, self.homes.values(), [value for value, _, _ in arguments])
            self.memory.forget()
        return None if given is None else fit(given, self.kind(op.result.type))

    def handed(
        self, value: SSAValue, param: Attribute | None
    ) -> tuple[int | None, Kind, str | None]:
        """An argument as a call hands it on: converted to `param`, where that is known."""
        given = self.at[value]
        if param is None:
            return given, self.kind_of(value), text_of(value)
        kind = self.kind(param)
        made = None if given is None else converted(given, self.kind_of(value), kind)
        return made, kind, text_of(value)

    def given_back(
        self,
        op: clike.CallOp,
        callee: str | int,
        kind: clike.FunctionType | None,
        arguments: list[Any],
    ) -> int | None:
        """What a call's function gives back: of the type it gives, where that is known,
        and else of the call's own, which `call` converts it to."""
        returned = op.result.type
        if isinstance(returned, clike.VoidType):
            return None
        asked = self.kind(returned if kind is None else kind.returns)
        numbers = tuple(value for value, _, _ in arguments)
        given = self.answer(("call", callee, self.calls, numbers), asked)
        return None if given is None else fit(given, asked)

    def callee(self, op: clike.CallOp) -> tuple[str | int, Sequence[SSAValue]]:
        """What a call is of, and the values it is given: through a pointer, as many as
        the function it reaches takes, where the program knows, since it reads no more."""
        if op.callee is not None:
            return op.callee.data, op.arguments
        target = self.at[op.arguments[0]]
        if target is None:
            raise Stuck("a call through a pointer nothing gave")
        callee = callee_named(self.program, target)
        return callee, op.arguments[1:][: takes(self.program, callee)]

    def intrinsic(self, op: clike.IntrinsicOp) -> int | None:
        """An operation of p-code C has no operator for, worked out as the emulator does."""
        if op.callee.data in ("FROM_BITS", "TO_BITS"):
            bits = self.at[op.arguments[0]]
            return None if bits is None else fit(bits, self.kind(op.result.type))
        code = _CODES.get(op.callee.data)
        if code is None:
            raise Stuck(f"the operation {op.callee.data}")
        values = [self.at[value] for value in op.arguments]
        sizes = [max(1, self.kind_of(value)[0] // 8) for value in op.arguments]
        kind = self.kind(op.result.type)
        if any(value is None for value in values):
            return None
        raw = [value % (1 << (8 * size)) for value, size in zip(values, sizes, strict=True)]
        found = evaluate(code, raw, sizes, max(1, kind[0] // 8))
        return None if found is None else fit(found, kind)

    def compound(self, op: Operation) -> None:
        raise Stuck("a compound literal")

    def apply(self, op: cs.ApplyOp) -> int | None:
        values = [self.at[value] for value in op.arguments]
        if None in values:
            return None
        bits = self.kind_of(op.arguments[0])[0]
        found = op.row.work(values, bits, lambda address: self.byte(op, address))
        return None if found is None else fit(found, self.kind(op.result.type))

    def byte(self, op: cs.ApplyOp, address: int) -> int | None:
        """A byte of memory an abstraction reads, noted as what C reads is."""
        self.ran.reads.append((op, address, 1))
        return self.memory.byte(address)

    def swap(self, op: cs.SwapOp) -> None:
        held = clike.held(op.first)
        first, second = self.at[op.first], self.at[op.second]
        a, b = self.load(first, held, op), self.load(second, held, op)
        self.put(first, held, b)
        self.put(second, held, a)

    OPS: ClassVar[dict[type[Operation], Callable[[Any, Any], Any]]] = {
        clike.ConstOp: const, clike.StringOp: unknown, clike.ListOp: unknown,
        clike.UndefinedOp: unknown, clike.NameOp: name, clike.ReadOp: read, clike.AddrOp: addr,
        clike.DerefOp: deref, clike.MemberOp: member, clike.SubscriptOp: subscript,
        clike.AssignOp: assign, clike.StepOp: step, clike.BinaryOp: binary, clike.UnaryOp: unary,
        clike.CastOp: cast, clike.SelectOp: select, clike.CallOp: call,
        clike.IntrinsicOp: intrinsic, clike.CompoundOp: compound, cs.ApplyOp: apply,
        cs.SwapOp: swap,
    }  # fmt: skip


def left_out(value: SSAValue, holds: bool) -> list[Operation]:
    """The operations C does not work out where a value holds, or where it does not."""
    for use in value.uses:
        reader = use.operation
        if isinstance(reader, clike.SelectOp) and reader.cond is value:
            return tree(reader.otherwise if holds else reader.then)
        settles = isinstance(reader, clike.BinaryOp) and reader.op.data == ("||" if holds else "&&")
        if settles:
            return tree(reader.rhs)
    return []


def label_in(block: Block, name: str) -> Operation | None:
    """The label of that name among the statements of a block."""
    labels = (op for op in block.ops if isinstance(op, clike.LabelOp))
    return next((op for op in labels if op.label.data == name), None)


def text_of(value: SSAValue) -> str | None:
    """The text of a string literal an argument is."""
    owner = value.owner
    return owner.text.data if isinstance(owner, clike.StringOp) else None
