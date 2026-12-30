"""What stands in Python for the parts of a function that is held in Rust.

- There is one object for each operation, for as long as the function is there. So `a == b`
  asks whether two are the same operation, and one can be put into a set. `a.same_as(b)`
  asks whether they work out the same.
- An operation that makes one value stands for that value, too: what an operation reads is
  the operation that made it. Where that made several it is a `Result`, and where a block
  was handed it an `Argument`.
- An operation made here belongs to no function until it is put into one, by `replace_with`,
  `insert_before`, `insert_after` or `append`. What it reads that is new is put in with it.
- What was removed raises `RemovedError` when it is asked anything but its name.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, NamedTuple, Self, TypedDict, Unpack, overload

from ouroboros import _ouro
from ouroboros._ouro import IrError, RemovedError


class Function:
    """One function: blocks of operations."""

    __slots__ = ("_blocks", "_operations", "_values", "held", "spaces")

    def __init__(self, held: _ouro.Function, spaces: Sequence[str] = ()) -> None:
        # The function as the compiled passes have it.
        self.held = held
        # The names of the address spaces, by the numbers a `Place` has for them.
        self.spaces = tuple(spaces)
        self._operations: dict[int, Operation] = {}
        self._values: dict[int, Value] = {}
        self._blocks: dict[int, Block] = {}

    @classmethod
    def read(cls, text: str, spaces: Sequence[str] = ()) -> Self:
        """The function that is written so, in MLIR's text form."""
        return cls(_ouro.Function.read(text, spaces), spaces)

    def __str__(self) -> str:
        return self.held.text(self.spaces)

    @property
    def blocks(self) -> tuple[Block, ...]:
        """The blocks, without those that an operation holds. The first is entered first."""
        return tuple(map(self._block, self.held.blocks()))

    def walk(self) -> Iterator[Operation]:
        """Every operation, one before what it holds.

        The function may be changed meanwhile. What was there at the start is met unless it
        has been removed since, and what is new is not met.
        """
        yield from self._still_there(self.held.operations())

    @overload
    def find[T: Operation](self, what: type[T]) -> Iterator[T]: ...
    @overload
    def find(self, what: str) -> Iterator[Operation]: ...
    def find(self, what: Any) -> Iterator[Any]:
        """The operations of a class, or of a name in the text form, as `walk` meets them."""
        name = what if isinstance(what, str) else what.NAME
        if not name:
            raise TypeError(f"{what.__name__} is no single operation; ask for one by its name")
        yield from self._still_there(self.held.operations(name))

    def check(self) -> None:
        """Raises `IrError` when this is no function any more, with what is amiss and where."""
        fault = self.held.fault()
        if fault is not None:
            at, what = fault
            raise IrError(what if at is None else f"{what}, at {at:#x}")

    def _still_there(self, numbers: list[int]) -> Iterator[Operation]:
        has = self.held.has
        for number in numbers:
            if has(number):
                yield self._operation(number)

    def _operation(self, number: int) -> Operation:
        found = self._operations.get(number)
        if found is None:
            made = CLASS_OF.get(self.held.name(number), Open)
            found = made.__new__(made)
            found._function, found._number, found._new = self, number, None
            self._operations[number] = found
        return found

    def _block(self, number: int) -> Block:
        found = self._blocks.get(number)
        if found is None:
            found = Block(self, number)
            self._blocks[number] = found
        return found

    def _value(self, number: int) -> Value:
        found = self._values.get(number)
        if found is None:
            is_result, owner, index = self.held.source(number)
            if not is_result:
                found = Argument(self, number)
            else:
                maker = self._operation(owner)
                alone = len(self.held.results(owner)) == 1
                found = maker if alone else Result(maker, index, number)
            self._values[number] = found
        return found


class Block:
    """Operations that run one after the other."""

    __slots__ = ("_number", "function")

    def __init__(self, function: Function, number: int) -> None:
        self.function = function
        self._number = number

    def __repr__(self) -> str:
        return f"<block {self._number}>"

    @property
    def is_there(self) -> bool:
        """Whether it is still part of its function."""
        return self.function.held.has_block(self._number)

    @property
    def operations(self) -> tuple[Operation, ...]:
        found = self.function.held.block_operations(self._there())
        return tuple(map(self.function._operation, found))

    @property
    def arguments(self) -> tuple[Value, ...]:
        """The values it is handed by the branches that lead to it."""
        found = self.function.held.arguments(self._there())
        return tuple(map(self.function._value, found))

    def append[T: Operation](self, new: T) -> T:
        """Put a new operation at the end, before what ends the block. Gives it."""
        new._put(_Spot(self.function, "last", self._there(), None))
        return new

    def _there(self) -> int:
        if not self.is_there:
            raise RemovedError(f"{self!r} was removed from the function")
        return self._number


class Value:
    """Something that an operation may read."""

    __slots__ = ()

    @property
    def function(self) -> Function:
        raise NotImplementedError

    def _value(self) -> int:
        """Its number, which it has while it is part of its function."""
        raise NotImplementedError

    def _value_in(self, function: Function) -> int:
        """Its number, when it is a value of this function."""
        number = self._value()
        if self.function is not function:
            raise ValueError(f"{self!r} is of another function")
        return number

    @property
    def bits(self) -> int:
        """How many bits it has; 0 for an `index`, which has no width of its own."""
        return self.function.held.bits(self._value()) or 0

    @property
    def readers(self) -> tuple[Operation, ...]:
        """The operations that read it, newest first: twice, when one reads it twice."""
        found = self.function.held.readers(self._value())
        return tuple(self.function._operation(reader) for reader, _index in found)

    def same_as(self, other: Value) -> bool:
        """Whether it is `other`, or is worked out in the same way from the same values.

        A read of memory is the same as itself only: between two of them something may
        have been stored.
        """
        if self is other:
            return True
        ours, theirs = self._value(), other._value()
        return self.function is other.function and self.function.held.say_the_same(ours, theirs)


class Argument(Value):
    """A value that a block is handed by the branches that lead to it."""

    __slots__ = ("_function", "_number")

    def __init__(self, function: Function, number: int) -> None:
        self._function = function
        self._number = number

    def __repr__(self) -> str:
        return f"<value {self._number}, an argument>"

    @property
    def function(self) -> Function:
        return self._function

    @property
    def block(self) -> Block:
        """The block that is handed it."""
        return self._function._block(self._function.held.source(self._value())[1])

    @property
    def index(self) -> int:
        """Which of the block's arguments it is."""
        return self._function.held.source(self._value())[2]

    def _value(self) -> int:
        if not self._function.held.has_value(self._number):
            raise RemovedError(f"{self!r} was removed from the function")
        return self._number


class Result(Value):
    """One of the several values that an operation makes."""

    __slots__ = ("_number", "index", "maker")

    def __init__(self, maker: Operation, index: int, number: int) -> None:
        self.maker = maker
        self.index = index
        self._number = number

    def __repr__(self) -> str:
        return f"<result {self.index} of {self.maker!r}>"

    @property
    def function(self) -> Function:
        return self.maker.function

    def _value(self) -> int:
        self.maker._there()
        return self._number


class Told(TypedDict, total=False):
    """What a new operation may be told, of whatever kind it is."""

    # How wide its result is, or each of them. Left out, it follows from what is read.
    bits: int | Sequence[int] | None
    # The address of the instruction it stands for. Left out, it is that of the operation
    # it is put beside.
    at: int | None
    # The blocks it leads to.
    to: Sequence[Block]


class _Spot(NamedTuple):
    """Where an operation is put: "before", "after" or "instead" of the operation `beside`,
    or "last" in the block `beside`. One that has no address of its own gets `at`."""

    function: Function
    where: str
    beside: int
    at: int | None


@dataclass(slots=True)
class _New:
    """What an operation is made of, until it is put into a function."""

    name: str
    operands: tuple[Value, ...]
    properties: dict[str, Any]
    bits: tuple[int, ...] = ()
    to: tuple[Block, ...] = ()
    at: int | None = None


class Operation(Value):
    """An operation. Each kind there is has a class of its own, all but those of a name
    that no table has: they are `Open`."""

    __slots__ = ("_function", "_new", "_number")

    # Its name in the text form.
    NAME: ClassVar[str] = ""
    # What it reads and makes, by name. A last name with `*` is any number of them.
    OPERANDS: ClassVar[tuple[str, ...]] = ()
    RESULTS: ClassVar[tuple[str, ...]] = ()
    # What it may go without, of all it carries.
    OPTIONAL: ClassVar[frozenset[str]] = frozenset()
    # How wide its result is where nobody says: as its `first` input, as `all` of them side
    # by side, a `flag` or a `bit`. Else it has to be said.
    WIDTH: ClassVar[str] = ""
    __match_args__ = ()

    _function: Function | None
    _number: int
    _new: _New | None

    def __init__(self, *given: Any, **named: Any) -> None:
        """A new operation, in no function yet.

        What it reads and carries is given in the order of the class, or by name, and what
        is in `Told` by name. `operations.pyi` has it in full for each class.
        """
        told: Any = {name: named.pop(name) for name in Told.__optional_keys__ & named.keys()}
        held = self._by_name(given, named)
        operands: list[Value] = []
        for name in self.OPERANDS:
            if name.startswith("*"):
                operands += held.pop(name[1:], ())
            elif name in held:
                operands.append(held.pop(name))
            else:
                raise TypeError(f"{type(self).__name__} is not given its `{name}`")
        for name in type(self).__match_args__[len(self.OPERANDS) :]:
            if name not in held and name not in self.OPTIONAL:
                raise TypeError(f"{type(self).__name__} is not given its `{name}`")
        self._begin(_New(self.NAME, tuple(operands), held), told)

    def _by_name(self, given: Sequence[Any], named: dict[str, Any]) -> dict[str, Any]:
        """What the class is given, by the names it has for it."""
        kind, names = type(self), type(self).__match_args__
        if not kind.NAME:
            raise TypeError(f"{kind.__name__} is no single operation")
        if len(given) > len(names):
            raise TypeError(f"{kind.__name__} takes {len(names)} things and is given {len(given)}")
        held: dict[str, Any] = dict(zip(names, given, strict=False))
        for name, thing in named.items():
            if name in held:
                raise TypeError(f"{kind.__name__} is given its `{name}` twice")
            if name not in names:
                raise TypeError(f"{kind.__name__} has no `{name}`")
            held[name] = thing
        return held

    def _begin(self, new: _New, told: Told) -> None:
        new.to, new.at, bits = tuple(told.get("to", ())), told.get("at"), told.get("bits")
        for operand in new.operands:
            if not isinstance(operand, Value):
                raise TypeError(f"{new.name} reads values, and {operand!r} is none")
        if bits is None:
            new.bits = self._width_of(new)
        else:
            new.bits = (bits,) if isinstance(bits, int) else tuple(bits)
        value = new.properties.get("value")
        if isinstance(value, int) and new.bits and -(1 << new.bits[0] - 1) <= value < 0:
            new.properties["value"] = value + (1 << new.bits[0])
        self._function, self._number, self._new = None, -1, new

    def _width_of(self, new: _New) -> tuple[int, ...]:
        """How wide each result is, where that follows from what is read."""
        if not self.RESULTS or self.RESULTS[0].startswith("*"):
            return ()
        match self.WIDTH:
            case "first":
                return (new.operands[0].bits,)
            case "all":
                return (sum(operand.bits for operand in new.operands),)
            case "flag":
                return (8,)
            case "bit":
                return (1,)
        raise TypeError(f"{type(self).__name__} has to be told how many `bits` it makes")

    def __repr__(self) -> str:
        if self._new is not None:
            return f"<new {self._new.name}>"
        assert self._function is not None
        told = self._function.held.told(self._number)
        return f"<{told}>" if self.is_there else f"<{told}, removed>"

    # What it is

    @property
    def function(self) -> Function:
        if self._function is None:
            raise ValueError(f"{self!r} is in no function yet")
        return self._function

    @property
    def is_there(self) -> bool:
        """Whether it is part of a function: not new, and not removed."""
        return self._function is not None and self._function.held.has(self._number)

    @property
    def name(self) -> str:
        """Its name in the text form."""
        return self._new.name if self._new else self.function.held.name(self._number)

    @property
    def at(self) -> int | None:
        """The address of the instruction it came from."""
        return self._new.at if self._new else self.function.held.at(self._number)

    @property
    def block(self) -> Block:
        """The block it is in."""
        return self.function._block(self.function.held.block_of(self._number))

    @property
    def operands(self) -> tuple[Value, ...]:
        """The values it reads."""
        if self._new:
            return self._new.operands
        return tuple(map(self.function._value, self.function.held.operands(self._number)))

    @property
    def results(self) -> tuple[Value, ...]:
        """The values it makes: itself, when that is one."""
        return tuple(map(self.function._value, self.function.held.results(self._number)))

    @property
    def properties(self) -> dict[str, Any]:
        """What it carries, by the names of the text form. What it goes without is left out."""
        if self._new:
            return dict(self._new.properties)
        return dict(self.function.held.properties(self._number))

    @property
    def successors(self) -> tuple[Block, ...]:
        """The blocks it leads to."""
        if self._new:
            return self._new.to
        return tuple(map(self.function._block, self.function.held.successors(self._number)))

    @property
    def regions(self) -> tuple[tuple[Block, ...], ...]:
        """The blocks of each region it holds."""
        if self._new:
            return ()
        block = self.function._block
        return tuple(tuple(map(block, held)) for held in self.function.held.regions(self._number))

    @property
    def bits(self) -> int:
        if self._new is None:
            return super().bits
        if len(self._new.bits) != 1:
            raise TypeError(f"{self!r} makes {len(self._new.bits)} values, and not one")
        return self._new.bits[0]

    # Changing the function

    def replace_with[T: Value](self, new: T) -> T:
        """Have `new` take its place: what read this reads that, and this is removed.

        `new` is a new operation, which is put here, or a value that is there. Gives it.
        """
        number = self._there()
        if isinstance(new, Operation) and new._new:
            new._put(_Spot(self.function, "instead", number, self.at))
        else:
            self.function.held.give_way(number, [new._value_in(self.function)])
        return new

    def remove(self) -> None:
        """Take it out of the function, with all it holds. Nothing may read it any more."""
        self.function.held.remove(self._there())

    def insert_before[T: Operation](self, new: T) -> T:
        """Put a new operation right before this one. Gives it."""
        new._put(_Spot(self.function, "before", self._there(), self.at))
        return new

    def insert_after[T: Operation](self, new: T) -> T:
        """Put a new operation right after this one. Gives it."""
        new._put(_Spot(self.function, "after", self._there(), self.at))
        return new

    def set_operand(self, index: int, value: Value) -> None:
        """Have it read `value` as its operand `index`. A new one is put right before it."""
        number = self._there()
        if isinstance(value, Operation) and value._new:
            self.insert_before(value)
        self.function.held.have_read(number, index, value._value_in(self.function))

    def _there(self) -> int:
        """Its number, which it has while it is part of its function."""
        held = self.function.held
        if not held.has(self._number):
            raise RemovedError(f"{held.told(self._number)} was removed from the function")
        return self._number

    def _value(self) -> int:
        made = self.function.held.results(self._number)
        if len(made) != 1:
            raise TypeError(f"{self!r} makes {len(made)} values, and not one")
        return made[0]

    def _put(self, spot: _Spot) -> None:
        """Put it there, after what it reads that is new. All of them, or none."""
        done: list[tuple[Operation, _New]] = []
        try:
            self._put_all(spot, done)
        except BaseException:
            for operation, new in reversed(done):
                spot.function.held.remove(operation._number)
                del spot.function._operations[operation._number]
                operation._function, operation._number, operation._new = None, -1, new
            raise

    def _put_all(self, spot: _Spot, done: list[tuple[Operation, _New]]) -> int:
        """Put it there, and note it in `done`. Gives its number."""
        new, function = self._new, spot.function
        if new is None:
            raise ValueError(f"{self!r} is in a function already")
        for operand in new.operands:
            if isinstance(operand, Operation) and operand._new:
                first = "before" if spot.where == "instead" else spot.where
                last = operand._put_all(spot._replace(where=first), done)
                spot = spot._replace(beside=last) if spot.where == "after" else spot
        reads = [operand._value_in(function) for operand in new.operands]
        held = [(name, thing) for name, thing in new.properties.items() if thing is not None]
        to = [block._there() for block in new.to]
        if any(block.function is not function for block in new.to):
            raise ValueError(f"{self!r} leads to a block of another function")
        at = spot.at if new.at is None else new.at
        number = function.held.put(
            new.name, reads, list(new.bits), held, to, at, spot.where, spot.beside
        )
        self._function, self._number, self._new = function, number, None
        function._operations[number] = self
        done.append((self, new))
        return number


class Open(Operation):
    """An operation of a name that no table has. A compiled pass takes it that it may do
    anything, unless its property `does` is "computes"."""

    __slots__ = ()
    __match_args__ = ("name", "operands")

    def __init__(
        self,
        name: str,
        operands: Sequence[Value] = (),
        properties: Mapping[str, Any] | None = None,
        **told: Unpack[Told],
    ) -> None:
        if name in CLASS_OF:
            raise TypeError(f"{name} has a class of its own: {CLASS_OF[name].__name__}")
        self._begin(_New(name, tuple(operands), dict(properties or {})), told)


# The class of each name in the text form. `operations.py` makes them.
CLASS_OF: dict[str, type[Operation]] = {}
