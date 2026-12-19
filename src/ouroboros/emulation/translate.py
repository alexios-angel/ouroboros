"""An instruction written out as a Python function.

The interpreter (`VM.operations`) reads an instruction's operations one at a
time and asks of each what kind it is and where its values are kept. For an
instruction that runs again the answers are the same every time. `translate`
asks once and writes the answers down as straight-line Python, which then does
what the interpreter would: the same registers and memory written in the same
order, the same steps counted, the same calls made to the processor's memory,
the same result given.

Only the common case is written down: values that are known, a budget that
lasts, registers kept in the processor's buffer, one operation after another.
An operation that is none of these ends the written part: the function hands
the rest of the instruction to the interpreter, first putting the temporaries
it had in variables where the interpreter looks for them. It does the same
while it runs, when a register or a value read from memory turns out to be
unknown.

A temporary belongs to its instruction: one that is written down lives in a
variable, and is not left behind for a later instruction to read.

An operand that is memory at a fixed address (`inc qword ptr [0x4010]`) is read
and written by the same calls the interpreter makes for it. Where what is read
there is unknown, or a register is lost while it is read, the interpreter does
that operation over (`_again`). It reads the operand a second time, of which
whoever watches memory is not told again; and so that it reads everything else
as it would have, an operation is written down only if the operand is the first
thing it reads of all that a watcher could have changed.

Compiling text is slow, so instructions of one shape share one compiled text.
What tells two of them apart (which registers, which constants, where a branch
goes) is handed in as arguments, `r0` or `c1`, and is no part of the text.
Nothing is ever put into the text but whole numbers this module worked out, so
nothing a program holds can reach it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from ouroboros.emulation import floating
from ouroboros.emulation.vm import CALLS, JUMPED, LEFT
from ouroboros.sleigh.types import (
    BRANCH,
    BRANCHIND,
    CALL,
    CALLIND,
    CALLOTHER,
    CBRANCH,
    CONST_SPACE,
    LOAD,
    OPCODE_NUMBERS,
    RETURN,
    STORE,
    RawPcodeOp,
    Varnode,
)

if TYPE_CHECKING:
    from ouroboros.emulation.cpu import Processor

Step = Callable[[], int]
Place = tuple[int, int]  # a register or a temporary: its offset and its size

# ponytail: every shape met is kept, and all are dropped at once at this many. An order
# of use would keep the common ones.
SHAPES = 4096
_makers: dict[str, Callable[..., Step]] = {}

# What the maker of every function is handed before the instruction's own arguments.
_FIXED = "cpu, ops, following, operations, again, assign, read, write, get, put, B, H, I, Q, U"
# The buffer of registers seen as words of each size.
_VIEWS = {1: "B", 2: "H", 4: "I", 8: "Q"}


def _cut(first: int, second: int, out: int) -> bool:
    """The text cuts its own result to size, or gives a truth."""
    return True


def _widest(first: int, second: int, out: int) -> bool:
    return max(first, second) <= out


def _narrowest(first: int, second: int, out: int) -> bool:
    return min(first, second) <= out


def _first(first: int, second: int, out: int) -> bool:
    return first <= out


def _no_wider(first: int, second: int, out: int) -> bool:
    return second <= first


def _both(first: int, second: int, out: int) -> bool:
    return first + second <= out


def _bits(first: int, second: int, out: int) -> bool:
    return 8 * first < 1 << (8 * out)


def _never(first: int, second: int, out: int) -> bool:
    return False


# What each operation gives, as `vm._binary` and `VM.execute` work it out: the text, how
# many inputs it reads, and when its result needs no cutting to the size of the output
# (asked with the sizes of the two inputs and of the output). In the text `a` and `b`
# are the inputs, M the mask of the output, BITS and HALF the bits and the top bit of the
# first input, HALF3 three times that, TOP its highest bit's number and LOW the bits of
# the second input.
_FORMS: dict[int, tuple[str, int, Callable[[int, int, int], bool]]] = {
    OPCODE_NUMBERS[name]: form
    for name, form in {
        "INT_ADD": ("({a} + {b}) & {M}", 2, _cut),
        "INT_SUB": ("({a} - {b}) & {M}", 2, _cut),
        "INT_MULT": ("({a} * {b}) & {M}", 2, _cut),
        "INT_XOR": ("{a} ^ {b}", 2, _widest),
        "INT_AND": ("{a} & {b}", 2, _narrowest),
        "INT_OR": ("{a} | {b}", 2, _widest),
        "INT_EQUAL": ("+({a} == {b})", 2, _cut),
        "INT_NOTEQUAL": ("+({a} != {b})", 2, _cut),
        "INT_LESS": ("+({a} < {b})", 2, _cut),
        "INT_LESSEQUAL": ("+({a} <= {b})", 2, _cut),
        "INT_SLESS": ("+(({a} ^ {HALF}) < ({b} ^ {HALF}))", 2, _cut),
        "INT_SLESSEQUAL": ("+(({a} ^ {HALF}) <= ({b} ^ {HALF}))", 2, _cut),
        "INT_CARRY": ("({a} + {b}) >> {BITS}", 2, _no_wider),
        "INT_SCARRY": ("+(not {HALF} <= ({a} ^ {HALF}) + ({b} ^ {HALF}) < {HALF3})", 2, _cut),
        "INT_SBORROW": ("+(not -{HALF} <= ({a} ^ {HALF}) - ({b} ^ {HALF}) < {HALF})", 2, _cut),
        "INT_LEFT": ("(({a} << {b}) & {M} if {b} < {BITS} else 0)", 2, _cut),
        "INT_RIGHT": ("({a} >> {b} if {b} < {BITS} else 0)", 2, _first),
        "INT_SRIGHT": (
            "((({a} ^ {HALF}) - {HALF}) >> ({b} if {b} < {TOP} else {TOP})) & {M}",
            2,
            _cut,
        ),
        "BOOL_XOR": ("({a} ^ {b}) & 1", 2, _cut),
        "BOOL_AND": ("{a} & {b} & 1", 2, _cut),
        "BOOL_OR": ("({a} | {b}) & 1", 2, _cut),
        "PIECE": ("({a} << {LOW}) | {b}", 2, _both),
        "COPY": ("{a}", 1, _first),
        "INT_ZEXT": ("{a}", 1, _first),
        "INT_SEXT": ("({a} ^ {HALF}) - {HALF}", 1, _never),
        "INT_2COMP": ("-{a}", 1, _never),
        "INT_NEGATE": ("~{a}", 1, _never),
        "BOOL_NEGATE": ("{a} ^ 1", 1, _first),
        "POPCOUNT": ("{a}.bit_count()", 1, _bits),
        "LZCOUNT": ("{BITS} - {a}.bit_length()", 1, _bits),
    }.items()
}
# These read the second input as a signed number of the first one's size, which the text
# above gets right only when the second is no wider than the first.
_SIGNED = frozenset(
    OPCODE_NUMBERS[name] for name in ("INT_SLESS", "INT_SLESSEQUAL", "INT_SCARRY", "INT_SBORROW")
)
_SAME_IS_ZERO = frozenset({OPCODE_NUMBERS["INT_XOR"], OPCODE_NUMBERS["INT_SUB"]})
_SUBPIECE = OPCODE_NUMBERS["SUBPIECE"]
_UNWRITTEN = frozenset({CALLOTHER, *(OPCODE_NUMBERS[name] for name in floating.NAMES)})


class _Punt(Exception):
    """An operation that is not written down: the interpreter runs it and what follows."""


def _overlap(one: Place, other: Place) -> bool:
    return one[0] < other[0] + other[1] and other[0] < one[0] + one[1]


class _Writer:
    """Writes the body of one instruction's function, an operation at a time."""

    def __init__(self, cpu: Processor, ops: Sequence[RawPcodeOp]) -> None:
        language = cpu.analysis.language
        self.ops = ops
        self.registers, self.reach = cpu.registers.space, len(cpu.registers.bytes)
        self.unique, self.ram = language.unique_space.index, language.default_space.index
        self.lines: list[str] = []
        self.names: list[str] = []
        self.values: list[int] = []
        # Registers: the argument that says where each is, the variable that holds what
        # each holds now, and the last operation that reads each.
        self.where: dict[Place, str] = {}
        self.held: dict[Place, str] = {}
        self.last_read: dict[Place, int] = {
            (varnode.offset, varnode.size): at
            for at, op in enumerate(ops)
            for varnode in op.inputs
            if varnode.space == self.registers
        }
        # Temporaries: the variable each is in, and the operation that made it.
        self.temps: dict[Place, tuple[str, int]] = {}
        self.variables = 0
        # The operation being written, and whether it has read a register or memory yet.
        self.at = 0
        self.has_read = False

    def argument(self, letter: str, value: int) -> str:
        name = f"{letter}{len(self.names)}"
        self.names.append(name)
        self.values.append(value)
        return name

    def variable(self) -> str:
        self.variables += 1
        return f"x{self.variables}"

    def word(self, place: Place) -> str | None:
        """A register as one word of the buffer, when it is one."""
        offset, size = place
        if size not in _VIEWS or offset % size:
            return None
        name = self.where.get(place)
        if name is None:
            name = self.argument("r", offset // size)
            self.where[place] = name
        return f"{_VIEWS[size]}[{name}]"

    def read(self, varnode: Varnode) -> str:
        """What stands for the value `varnode` holds: a variable or an argument."""
        space, offset, size = varnode
        place = (offset, size)
        if space == CONST_SPACE and not offset >> (8 * size):
            return self.argument("c", offset)
        if space == self.unique and place in self.temps:
            return self.temps[place][0]
        if space == self.registers and offset + size <= self.reach:
            self.has_read = True
            name = self.held.get(place)
            if name is None:
                word = self.word(place) or f"get({self.argument('r', offset)}, {size})"
                name = self.variable()
                self.held[place] = name
                self.lines.append(f"{name} = {word}")
            return name
        if space == self.ram and not self.has_read:
            self.has_read = True
            name, where = self.variable(), self.argument("c", offset)
            self.lines += [
                f"cpu.steps = S + {self.at + 1}",
                f"{name} = read({where}, {size})",
                # Whoever watches memory was told, and may have changed a register.
                f"if {name} is None or U:",
                f"    cpu.steps = S + {self.at}",
                *(f"    {line}" for line in self.settled()),
                f"    return again(cpu, ops, {self.at}, following, {where}, {size})",
            ]
            self.held.clear()
            return name
        raise _Punt

    def write(self, at: int, out: Varnode, text: str, fits: bool) -> None:
        """Have `out` hold what `text` gives, cut to its size unless that already `fits`.

        Memory is handed a result as it is, by the interpreter too: one that may not
        fit is left to it.
        """
        space, offset, size = out
        place = (offset, size)
        if not fits:
            text = f"({text}) & {(1 << (8 * size)) - 1}"
        if space == self.unique:
            if place not in self.temps and any(_overlap(place, other) for other in self.temps):
                raise _Punt
            name = self.temps[place][0] if place in self.temps else self.variable()
            self.temps[place] = (name, at)
            self.lines.append(f"{name} = {text}")
        elif space == self.registers and offset + size <= self.reach:
            for other in [other for other in self.held if _overlap(place, other)]:
                del self.held[other]
            if self.last_read.get(place, -1) > at:
                name = self.variable()
                self.held[place] = name
                self.lines.append(f"{name} = {text}")
                text = name
            word = self.word(place)
            self.lines.append(
                f"{word} = {text}" if word else f"put({self.argument('r', offset)}, {size}, {text})"
            )
        elif space == self.ram and fits:
            self.store(at, self.argument("c", offset), size, text)
        else:
            raise _Punt

    def store(self, at: int, address: str, size: int, value: str) -> None:
        """Write `value` to memory, and go on in the interpreter if a register is lost."""
        self.lines += [
            f"cpu.steps = S + {at + 1}",
            f"write({address}, {size}, {value})",
            # Whoever watches memory was told, and may have changed a register.
            "if U:",
            *(f"    {line}" for line in self.settled()),
            f"    return operations(ops, {at + 1}, following)",
        ]
        self.held.clear()

    def settled(self) -> list[str]:
        """Lines that put every temporary where the interpreter looks for it."""
        return [f"assign(ops[{made}].output, {name})" for name, made in self.temps.values()]

    def leave(self, at: int, result: str) -> None:
        self.lines += [f"cpu.steps = S + {at + 1}", f"return {result}"]

    def operation(self, at: int, op: RawPcodeOp) -> bool:
        """Write operation number `at` down; whether the instruction always ends with it."""
        code, out, inputs = op
        if code == CBRANCH:
            if inputs[0].space == CONST_SPACE:
                raise _Punt  # a jump inside the instruction
            condition = self.read(inputs[1])
            goes = self.argument("c", inputs[0].offset)
            self.lines += [
                f"if {condition} & 1:",
                f"    cpu.steps = S + {at + 1}",
                f"    return {goes}",
            ]
            return False
        if code == BRANCH:
            if inputs[0].space == CONST_SPACE:
                raise _Punt
            self.leave(at, self.argument("c", inputs[0].offset))
            return True
        if code in (BRANCHIND, RETURN):
            self.lines.append(f"cpu.target = {self.read(inputs[0])}")
            self.leave(at, str(JUMPED if code == BRANCHIND else LEFT))
            return True
        if code in (CALL, CALLIND):
            if code == CALLIND:
                callee = self.read(inputs[0])
            elif inputs[0].space == self.ram:
                callee = self.argument("c", inputs[0].offset)
            else:
                callee = "None"
            self.lines.append(f"cpu.target = {callee}")
            self.leave(at, str(CALLS))
            return True
        if code == STORE:
            address, value = self.read(inputs[1]), self.read(inputs[2])
            self.store(at, address, inputs[2].size, value)
            return False
        if code in _UNWRITTEN:
            raise _Punt
        if out is None:
            return False  # the interpreter does nothing either
        if code == LOAD:
            address, got = self.read(inputs[1]), self.variable()
            self.lines += [
                f"cpu.steps = S + {at + 1}",
                f"{got} = read({address}, {out.size})",
                f"if {got} is None or U:",
                *(f"    {line}" for line in self.settled()),
                f"    assign(ops[{at}].output, {got})",
                f"    return operations(ops, {at + 1}, following)",
            ]
            self.held.clear()
            self.write(at, out, got, True)
            return False
        if code in _SAME_IS_ZERO and inputs[0] == inputs[1]:
            self.write(at, out, "0", True)  # `xor eax, eax`, whatever the register held
            return False
        first = inputs[0]
        bits = 8 * first.size
        if code == _SUBPIECE:
            cut = inputs[1].offset
            text = f"{self.read(first)} >> {self.argument('c', 8 * cut)}"
            self.write(at, out, text, first.size - cut <= out.size)
            return False
        form = _FORMS.get(code)
        if form is None or (code in _SIGNED and inputs[1].size > first.size):
            raise _Punt
        template, reads, fits = form
        second = inputs[1].size if reads == 2 else 0
        text = template.format(
            a=self.read(first),
            b=self.read(inputs[1]) if reads == 2 else "",
            M=(1 << (8 * out.size)) - 1,
            BITS=bits,
            HALF=(1 << bits) >> 1,
            HALF3=3 * ((1 << bits) >> 1),
            TOP=bits - 1,
            LOW=8 * second,
        )
        self.write(at, out, text, fits(first.size, second, out.size))
        return False

    def written(self) -> tuple[str, list[int]]:
        """The text that makes the function, and this instruction's arguments for it."""
        for at, op in enumerate(self.ops):
            lines, names = len(self.lines), len(self.names)
            self.at, self.has_read = at, False
            try:
                if self.operation(at, op):
                    break
            except _Punt:
                del self.lines[lines:], self.names[names:], self.values[names:]
                self.lines += [
                    f"cpu.steps = S + {at}",
                    *self.settled(),
                    f"return operations(ops, {at}, following)",
                ]
                break
        else:
            self.leave(len(self.ops) - 1, "following")
        body = "".join(f"        {line}\n" for line in self.lines)
        text = (
            f"def make({_FIXED}{''.join(', ' + name for name in self.names)}):\n"
            "    def step():\n"
            "        S = cpu.steps\n"
            f"        if U or S + {len(self.ops)} > cpu.budget:\n"
            "            return operations(ops, 0, following)\n"
            f"{body}"
            "    return step\n"
        )
        return text, self.values


def _again(
    cpu: Processor, ops: Sequence[RawPcodeOp], at: int, following: int, where: int, size: int
) -> int:
    """Have the interpreter do operation `at` over, and all that follows it.

    The function read `size` bytes at `where` for it and could not go on. The
    interpreter reads them a second time before it reads anything else that could
    have changed since, and whoever watches memory is not told of the same read twice.
    """
    watcher = cpu.on_access

    def told_before(address: int, wide: int, wrote: bool) -> None:
        assert (address, wide, wrote) == (where, size, False), "not the read done over"
        cpu.on_access = watcher

    cpu.on_access = told_before
    return cpu.operations(ops, at, following)


def _maker(text: str) -> Callable[..., Step]:
    found = _makers.get(text)
    if found is None:
        if len(_makers) >= SHAPES:
            _makers.clear()
        scope: dict[str, Any] = {}
        exec(compile(text, "<an instruction>", "exec"), scope)
        found = scope["make"]
        _makers[text] = found
    return found


def translate(cpu: Processor, ops: Sequence[RawPcodeOp], following: int) -> Step:
    """A function that does what `cpu.operations(ops, 0, following)` does."""
    if not ops:
        return lambda: following
    text, values = _Writer(cpu, ops).written()
    held = cpu.registers
    return _maker(text)(
        cpu, ops, following, cpu.operations, _again, cpu.assign, cpu.read_memory, cpu.write_memory,
        held.get, held.put, held.bytes, held.w2, held.w4, held.w8, held.unknown, *values,
    )  # fmt: skip
