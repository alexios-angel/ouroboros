"""The arguments a call standing for a piece of work could be given, likeliest first.

They come from where the work is written: the variables it reads, the constants it uses,
and what it starts from. Each is a recipe that `built` writes out as operations.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, cast

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Attribute, Operation, SSAValue

from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import effects
from ouroboros.passes.clike.expressions import variable
from ouroboros.passes.clike.liveness import unset_at
from ouroboros.passes.clike.needs import Needs, Work, holder, read_places, subtree
from ouroboros.passes.clike.numbers import REAL, fit
from ouroboros.passes.clike.statements import assignment
from ouroboros.passes.machine.evaluate import Machine
from ouroboros.passes.machine.seen import Atom, Inputs, Seen, places_of

# How many arguments are tried for one piece of work.
ATOMS = 24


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

    def __init__(self, work: Work, seen: Seen, machine: Machine, needs: Needs) -> None:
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
        places = [op.results[0] for op in function.body.block.ops if isinstance(op, clike.Variable)]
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
