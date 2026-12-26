"""Finds the types of the variables of a Java method, and of what its blocks hand one another.

A class file has the type of each field, parameter and result, and none of a local variable's.
Its instructions are the same for all whole numbers up to an `int`, so that a `boolean` or a
`char` is told by what a variable is given and, where that is only numbers, by what it is used
for: a 0 or 1 that is returned from a method giving a `boolean` is one.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterator, Sequence

from xdsl.ir import BlockArgument, Operation, Region, SSAValue

from ouroboros.dialects.bytecode import JvmAskOp, StackInstruction, ValueType
from ouroboros.passes.bytecode.jvm_locals import Locals, local_of, plain, stores
from ouroboros.passes.bytecode.jvm_types import member
from ouroboros.passes.bytecode.stack_values import OBJECT, of_class, parameters
from ouroboros.passes.graph.edges import handed_on
from ouroboros.passes.graph.joined import Joined

# The types that are whole numbers of 32 bits while a method works with them, each with the
# numbers it holds.
SMALL = {
    "Z": range(2),
    "B": range(-0x80, 0x80),
    "C": range(0x10000),
    "S": range(-0x8000, 0x8000),
    "I": range(-0x80000000, 0x80000000),
}
NARROWED = {"i2b": "B", "i2c": "C", "i2s": "S", "instanceof": "Z"}

# What may have a text for its argument, which is no member of a class.
LOADED = ("ldc", "ldc_w", "ldc2_w")
# What takes two truths, or two numbers, and no truth beside a number.
LOGIC = ("iand", "ior", "ixor")
ALIKE = ("if_icmpeq", "if_icmpne")


def small(value: SSAValue) -> int | None:
    """The number a value is, where an instruction gives a small one."""
    if not isinstance(value.owner, StackInstruction):
        return None
    name, argument = plain(value.owner)
    return int(argument.replace("m", "-")) if name in ("iconst", "bipush", "sipush") else None


def array_of(name: str) -> str:
    """The type of the array that an instruction such as `iaload` takes, by its first letter:
    that of a `boolean` one is a `byte`'s."""
    return f"[{ {'a': OBJECT, 'l': 'J'}.get(name[0], name[0].upper()) }"


def is_nothing(value: SSAValue) -> bool:
    """Whether a value is `null`."""
    op = value.owner
    return isinstance(op, StackInstruction) and op.mnemonic.data == "aconst_null"


def written(value: SSAValue) -> str:
    """The type of a value as its instruction has it."""
    return value.type.descriptor.data if isinstance(value.type, ValueType) else OBJECT


class Kinds:
    """The type of each value of a method that gives back `returns`."""

    def __init__(self, body: Region, variables: Locals, returns: str) -> None:
        self.variables = variables
        self.returns = returns
        self.types = {variables.key(slot): kind for slot, kind in variables.given.items()}
        self.fixed = frozenset(self.types)
        # Variables and arguments of blocks that hand one another whole numbers have one type.
        self.joined = Joined()
        ops = list(body.walk())
        puts = [put for op in ops for put in self._puts(op)]
        for into, value in puts:
            holder = self.holder(value)
            if holder is not None and written(value) == "I" and not {into, holder} & self.fixed:
                self.joined.join(into, holder)
        # What each is given by others, and where each is read.
        self.given: dict[Hashable, list[SSAValue]] = {}
        for into, value in puts:
            if self._read_from(value) != self.joined.find(into):
                self.given.setdefault(self.joined.find(into), []).append(value)
        self.uses: dict[Hashable, list[tuple[Operation, int]]] = {}
        for op in ops:
            for holder, index in self._reads(op):
                self.uses.setdefault(self.joined.find(holder), []).append((op, index))
        keys = [key for key in self.given if key not in self.fixed]
        self._tell_truths(keys)
        self._settle([key for key in keys if key not in self.types])

    def _tell_truths(self, keys: Sequence[Hashable]) -> None:
        """Find the variables that are a `boolean`: each is taken for one until something it is
        given, or is used for, is a number."""
        self.types.update(dict.fromkeys(keys, "Z"))
        while wrong := [key for key in keys if key in self.types and not self._is_truth(key)]:
            for key in wrong:
                del self.types[key]

    def _is_truth(self, key: Hashable) -> bool:
        wants = {self.wanted(op, index) for op, index in self.uses.get(key, ())} - {None}
        given = self.given[key]
        return bool(wants) and wants <= {"", "Z"} and all(self.is_truth(value) for value in given)

    def is_truth(self, value: SSAValue) -> bool:
        """Whether a value may be a `boolean`."""
        return small(value) in (0, 1) or self.described(value) == "Z"

    def _settle(self, keys: Sequence[Hashable]) -> None:
        """Find the type of each of `keys` from what is known of the others, until no more is."""
        for _ in range(len(keys) + 1):
            found = {key: self._found(key) for key in keys}
            if all(self.types.get(key) == kind for key, kind in found.items()):
                return
            self.types.update(found)

    def _puts(self, op: Operation) -> Iterator[tuple[Hashable, SSAValue]]:
        """What an operation puts in which variable, or in which argument of a block."""
        if isinstance(op, StackInstruction) and stores(op):
            yield self.variables.key(op), op.args[0]
        yield from handed_on(op)

    def _reads(self, op: Operation) -> Iterator[tuple[Hashable, int]]:
        """The variables an operation reads, each with the operand it does as."""
        for index, value in enumerate(op.operands):
            if (holder := self.holder(value)) is not None:
                yield holder, index
        if isinstance(op, StackInstruction) and op.mnemonic.data == "iinc":
            yield self.variables.key(op), 0

    def holder(self, value: SSAValue) -> Hashable | None:
        """The variable a value is read from, or itself where it is a block's argument."""
        if isinstance(value, BlockArgument):
            return value
        loaded = isinstance(value.owner, StackInstruction) and local_of(value.owner) is not None
        return self.variables.key(value.owner) if loaded else None

    def _read_from(self, value: SSAValue) -> Hashable | None:
        """The same, by the one name that joined variables have."""
        holder = self.holder(value)
        return None if holder is None else self.joined.find(holder)

    def described(self, value: SSAValue) -> str:
        """The type of a value, as a class file writes types."""
        holder, kind = self._read_from(value), written(value)
        if holder is not None:
            return self.types.get(holder) or kind
        op = value.owner
        assert isinstance(op, StackInstruction)
        name = plain(op)[0]
        if name[1:] == "aload":
            return self.element(op.args[0]) or kind
        if name in LOGIC:
            sides = [self.described(side) for side in op.args if small(side) not in (0, 1)]
            return "Z" if set(sides) == {"Z"} else kind
        return NARROWED.get(name, kind)

    def element(self, array: SSAValue) -> str:
        """The type of what an array holds, empty where that is not known."""
        kind = self.described(array)
        return kind[1:] if kind.startswith("[") else ""

    def wanted(self, op: Operation, index: int) -> str | None:
        """The type an instruction takes its operand `index` for: empty where it only asks
        whether that is 0, and None where it says nothing of it."""
        if isinstance(op, JvmAskOp):
            if op.mnemonic.data in ALIKE:
                return "Z" if all(map(self.is_truth, op.args)) else "I"
            return "" if op.mnemonic.data in ("ifeq", "ifne") else "I"
        if not isinstance(op, StackInstruction):
            return None
        name, argument = plain(op)
        if name in LOGIC:
            # What gives a number takes two, and what a number is wanted of gives one.
            uses = {self.wanted(use.operation, use.index) for use in op.outs[0].uses}
            truths = self.described(op.outs[0]) == "Z" and uses <= {"", "Z", None}
            return "Z" if truths else "I"
        if stores(op):
            key = self.variables.key(op)
            return self.types[key] if key in self.fixed else None
        if name.endswith("return"):
            return self.returns
        if name[1:] == "astore" and index == 2:
            return self.element(op.args[0]) or array_of(name)[1:]
        if index == 0 and (name == "arraylength" or name[1:] in ("aload", "astore")):
            return array_of(name)
        if ":" in argument and name not in LOADED:
            owner, _, kind = member(argument)
            kinds = parameters(kind) if kind.startswith("(") else [kind] * name.startswith("put")
            at = index - len(op.args) + len(kinds)
            return kinds[at] if at >= 0 else of_class(owner)
        return "I"

    def _found(self, key: Hashable) -> str:
        """The type of a variable, by what is known now of what it is given, and where that
        does not tell by what it is used for."""
        values = self.given[key]
        numbers = [number for value in values if (number := small(value)) is not None]
        kinds = {
            self.described(value)
            for value in values
            if small(value) is None and not is_nothing(value)
        }
        if not kinds:
            return self._by_use(key, "I" if numbers else OBJECT)
        kind = kinds.pop()
        if kind in SMALL:
            fits = not kinds and all(number in SMALL[kind] for number in numbers)
            return kind if fits else "I"
        # What objects of several classes have in common is told in files of their own.
        return self._by_use(key, OBJECT) if kinds else kind

    def _by_use(self, key: Hashable, otherwise: str) -> str:
        """The one type that a variable is used as; a `char` is a number where one is asked
        for, and any object is an `Object`."""
        uses = self.uses.get(key, ())
        wants = {kind for op, index in uses if (kind := self.wanted(op, index))}
        wants -= {"Z", "I", OBJECT}
        return wants.pop() if len(wants) == 1 else otherwise
