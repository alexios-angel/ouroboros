"""Statements that act, which a call of a function that acts may stand for.

A run of statements that calls or stores can be written as one call where it leaves only
at its end and sets at most one variable read after it. The function is run in the emulator
from where the run of statements started, and each call it makes is answered as theirs was:
it must make the same calls, handed the same values, and the same stores outside the
caller's own memory, in the same order; leave the caller's own memory as they did; and give
back what they set the variable to.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Any, cast

from xdsl.dialects.builtin import StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.analysis.session import Analysis
from ouroboros.db.program import Function, ProgramDB
from ouroboros.dialects import clike
from ouroboros.emulation.vm import INDIRECT, RETURNED, VM
from ouroboros.passes.clike.needs import (
    Needs,
    acts,
    in_a_loop,
    read_places,
    set_places,
    statements_of,
)
from ouroboros.passes.clike.numbers import Kind, fit
from ouroboros.passes.clike.signatures import callee_named
from ouroboros.passes.clike.statements import target
from ouroboros.passes.machine.arguments import built
from ouroboros.passes.machine.evaluate import Machine, Memory, Ran, clobber, own
from ouroboros.passes.machine.likeness import calls_in, within
from ouroboros.passes.machine.probe import STACK_CEILING, STACK_FLOOR, Impure, Probe
from ouroboros.passes.machine.seen import ENOUGH, Atom, Seen, read_in

# The most statements a run of statements that acts holds.
SPAN = 8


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
    whole = statements_of(function.body.block.ops)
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
        if not isinstance(op, clike.Loop) and not in_a_loop(op)
        for region in op.regions
        if region.blocks
    ]


def runs_of(block: Block) -> Iterable[list[Operation]]:
    """Each run of at most `SPAN` statements of a block."""
    statements = statements_of(block.ops)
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
    set_here = dict.fromkeys(place for op in statements_of(ops) for place in set_places(op))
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
    statements = statements_of(ops)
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


def own_bytes(memory: Memory) -> dict[int, int | None]:
    """The written bytes of a run's own memory, but the emulator's stack."""
    return {
        address: value
        for address, value in memory.items()
        if own(address) and not STACK_FLOOR <= address < STACK_CEILING
    }


class Replay(Probe):
    """The emulator, running a function in place of statements that act: each call or
    store it makes outside the run's own memory must be their next event, and a call is
    answered as theirs was."""

    __slots__ = ("at", "events", "homes", "memory")

    def next_event(self) -> tuple[Any, ...]:
        if self.at >= len(self.events):
            raise Impure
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
        raise Impure
    handed = [vm.get_register(name) for name in registers[: len(event[2])]]
    if callee_named(vm.analysis.program, callee) != event[1] or not all(
        got is not None and value is not None and fit(got, kind) == fit(value, kind)
        for got, (value, kind, _) in zip(handed, event[2], strict=True)
    ):
        raise Impure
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
        raise Impure


def alike(a: int | None, b: int | None, bits: int) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return (a - b) % (1 << bits) == 0


class Replayed:
    """What a run of statements that acts did in the tests, held against a function."""

    def __init__(self, analysis: Analysis, span: Span, seen: Seen, machine: Machine) -> None:
        self.analysis = analysis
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
        vm = Replay(self.analysis)
        vm.events, vm.at, vm.homes = seen.events[index], 0, self.homes
        arguments = [atom.values[index] for atom in given]
        vm.memory = vm.begin(arguments, seen.memories[index], seen.budget(index))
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
        except Impure:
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
