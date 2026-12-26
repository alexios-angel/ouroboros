"""What every way of making the syntax tree has in common.

A front end has operations of its own, such as p-code's or those of Java's stack machine, in
blocks that branch to one another. To have a function made into a tree it says how one of
its values is written as an expression, and one of its operations as a statement. The rest
is here and the same for all: which variable a value lives in, the copies made where control
goes on, and a choice written so that its first side is not the empty one. Around that,
`structure.py` writes blocks and branches as statements, and `nested.py` does it for the
structured control flow of MLIR.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass
from functools import partial

from xdsl.dialects import cf, scf, ub
from xdsl.dialects.builtin import StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.dialects import clike
from ouroboros.passes.clike.build import TreeBuilder
from ouroboros.passes.graph.edges import handed_on, numbered


def mentions(block: Block, place: SSAValue) -> bool:
    """Whether an expression reads, writes or takes the address of a variable."""
    return any(place in op.operands for op in block.walk())


@dataclass(eq=False, slots=True)
class Copy:
    """A variable to be set, what it is set to, made in a block of its own, and the
    variables that take what it then holds."""

    place: SSAValue
    block: Block
    value: SSAValue
    onward: set[SSAValue]


def unread(pending: Sequence[Copy]) -> Copy | None:
    """A copy that sets a variable no other copy reads. One comes first where none reads
    what takes its value next either, as the two can then be one variable."""

    def read(copy: Copy, places: Iterable[SSAValue]) -> bool:
        others = (other.block for other in pending if other is not copy)
        return any(mentions(block, place) for block in others for place in places)

    free = [copy for copy in pending if not read(copy, [copy.place])]
    return min(free, key=lambda copy: read(copy, copy.onward), default=None)


def moved(source: Block, into: Block) -> None:
    """Move every operation of `source` to the end of `into`."""
    for op in list(source.ops):
        op.detach()
        into.add_op(op)


def prepend(block: Block, op: Operation) -> None:
    first = block.first_op
    if first is None:
        block.add_op(op)
    else:
        block.insert_op_before(op, first)


def spare_kind(value: SSAValue) -> Attribute:
    """The type of a variable that keeps `value` for a while: numbers lose their sign."""
    kind = clike.held(value)
    return clike.IntType.of(kind.bits.data) if isinstance(kind, clike.IntType) else kind


class Raiser(TreeBuilder, ABC):
    """Makes the tree of one function out of a front end's operations."""

    def __init__(self) -> None:
        super().__init__()
        # The values that are written where they are read. Every other lives in a variable.
        self.inline: set[SSAValue] = set()
        # The variable of each value that has one: a `clike.local` or a `clike.param`.
        self.places: dict[SSAValue, SSAValue] = {}
        self.declared: list[clike.LocalOp] = []
        self.params: list[clike.ParamOp] = []
        self.labels: dict[Hashable, str] = {}
        self.counter = 0

    # What each front end says of its own operations

    @abstractmethod
    def kind_of(self, value: SSAValue) -> Attribute:
        """The type of the variable that a value lives in."""

    @abstractmethod
    def written(self, op: Operation) -> SSAValue:
        """The expression that works out what an operation gives."""

    @abstractmethod
    def statement(self, op: Operation) -> None:
        """Write one operation. `kept` does it for those that only work something out."""

    @abstractmethod
    def is_statement(self, op: Operation) -> bool:
        """Whether an operation does more than work something out."""

    # What some say, where there is more to it than is said here

    def value(self, value: SSAValue) -> SSAValue:
        """The expression of a value."""
        return self.plain(value)

    def condition(self, value: SSAValue, negate: bool = False) -> SSAValue:
        """A value as a truth, the other way round when `negate` is set."""
        truth = self.value(value)
        return self.unary("!", truth) if negate else truth

    def signed(self, value: SSAValue) -> SSAValue:
        """The expression of a value read as a signed number."""
        return self.value(value)

    def fitted(self, made: SSAValue, wanted: Attribute) -> SSAValue:
        """An expression as a variable of the type `wanted` takes it."""
        return made

    def copied(self, target: SSAValue, source: SSAValue) -> SSAValue:
        """The expression of `source` as the variable of `target` takes it."""
        return self.value(source)

    def unset(self, value: SSAValue) -> bool:
        """Whether a value is one that nothing gave."""
        return isinstance(value.owner, ub.PoisonOp)

    def remarks(self, asked: SSAValue) -> tuple[str, ...]:
        """What there is to say of each side of a test on a value: nothing, or two texts."""
        return ()

    # Variables

    def declare(self, name: str, kind: Attribute) -> SSAValue:
        local = clike.LocalOp(
            properties={"sym_name": StringAttr(name)},
            regions=[Region()],
            result_types=[clike.LValueType(kind)],
        )
        self.declared.append(local)
        return local.result

    def fresh(self, kind: Attribute) -> SSAValue:
        self.counter += 1
        return self.declare(f"local_{self.counter}", kind)

    def variable(self, value: SSAValue) -> SSAValue:
        """The variable a value lives in, made on first asking."""
        if value not in self.places:
            self.places[value] = self.fresh(self.kind_of(value))
        return self.places[value]

    def plain(self, value: SSAValue) -> SSAValue:
        """What reads a value: its variable, or what works it out, written in place."""
        place = self.places.get(value)
        if place is None and value not in self.inline:
            place = self.variable(value)
        if place is not None:
            return self.read(place)
        owner = value.owner
        assert isinstance(owner, Operation)
        return self.written(owner)

    # Statements

    def stands(self, op: Operation) -> bool:
        """Whether an operation is written as a statement of its own."""
        kept = (result.uses and result not in self.inline for result in op.results)
        return self.is_statement(op) or any(kept)

    def assigned(self, place: SSAValue, block: Block, value: SSAValue) -> None:
        """A statement that puts `value`, made in `block`, in the variable `place`."""
        outer = self.expressions
        self.expressions = block
        assignment = self.assignment(place, value)
        self.expressions = outer
        self.emit(clike.ExprOp(regions=[self.region(block, assignment)]))

    def kept(self, op: Operation) -> None:
        """Assign what `op` works out to its variable, when it has one of its own."""
        result = op.results[0] if op.results else None
        if result is not None and result not in self.inline and result.uses:
            place = self.variable(result)
            block, value = self.built(lambda: self.fitted(self.written(op), clike.held(place)))
            self.assigned(place, block, value)

    def onward(self, target: SSAValue) -> set[SSAValue]:
        """The variables that take what `target` holds, as it is, where control goes on."""
        handed = [pair for use in target.uses for pair in handed_on(use.operation)]
        return {self.places[to] for to, source in handed if source is target and to in self.places}

    def pending(self, pairs: Sequence[tuple[SSAValue, SSAValue]]) -> list[Copy]:
        """The copies worth making: each target's variable, its source made in a block of
        its own. A copy of a variable to itself is left out."""
        pending = []
        for target, source in pairs:
            if self.unset(source):
                continue
            place = self.variable(target)
            block, value = self.built(partial(self.copied, target, source))
            owner = value.owner
            if isinstance(owner, clike.ReadOp) and owner.place is place:
                block.erase()  # Its read would still count as a use of the variable.
            else:
                pending.append(Copy(place, block, value, self.onward(target)))
        return pending

    def copies(self, pairs: Sequence[tuple[SSAValue, SSAValue]]) -> None:
        """Assign each target its source, all at once as far as anyone can tell."""
        pending = self.pending(pairs)
        parked: list[tuple[SSAValue, SSAValue]] = []
        while pending:
            copy = unread(pending)
            if copy is not None:
                pending.remove(copy)
                self.assigned(copy.place, copy.block, copy.value)
                continue
            # Every target is still read by another copy: park one source.
            copy = pending.pop(0)
            spare = self.fresh(spare_kind(copy.value))
            self.assigned(spare, copy.block, copy.value)
            parked.append((copy.place, spare))
        for place, spare in parked:
            self.assigned(place, *self.built(partial(self.read, spare)))

    def either(
        self,
        test: Callable[[bool], SSAValue],
        asked: SSAValue | None,
        then: Block,
        otherwise: Block,
    ) -> None:
        """An `if` on what `test` makes, the other way round when it is told so. `asked` is
        the one value it asks, if it asks no more."""
        if then.first_op is None and otherwise.first_op is None:
            return
        said = () if asked is None else self.remarks(asked)
        for block, text in zip((then, otherwise), said, strict=False):
            prepend(block, clike.CommentOp(properties={"text": StringAttr(text)}))
        negate = then.first_op is None
        if negate:
            then, otherwise = otherwise, Block()
        made = self.expressed(partial(test, negate))
        self.emit(clike.IfOp(regions=[made, Region(then), Region(otherwise)]))

    def choice(self, op: cf.SwitchOp | scf.IndexSwitchOp) -> Region:
        """What a `switch` goes by."""
        flag, signed, _ = numbered(op)
        return self.expressed(partial(self.signed if signed else self.value, flag))

    def label(self, to: Hashable) -> str:
        """The name of where a jump goes: a block, or what else stands for a place."""
        return self.labels.setdefault(to, f"L{len(self.labels) + 1}")

    # The whole function

    def finished(self, statements: Block, name: StringAttr, returns: Attribute) -> clike.FuncOp:
        """The function with these statements, its variables declared before them."""
        body = Block([*self.params, *self.declared])
        moved(statements, body)
        return clike.FuncOp(
            properties={"sym_name": name, "returns": returns}, regions=[Region(body)]
        )
