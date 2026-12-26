"""Work a compiler wrote out in place, written as the call it was.

A compiler that inlines a function leaves its work in the caller, mixed with the
caller's own. This pass finds that work by testing, not by proof. The function is run on
made-up inputs (`evaluate.py`), and for a value one of its expressions works out, a function
of the program and arguments from the caller's variables and constants are looked for
that, run in the emulator, give the same value in every test. The expression then
becomes the call, and the statements that only it needed are taken away.

Three cheap things keep the search small. Only the few functions most like the work are
run. A function's number of arguments is read from its code. Arguments are tried likeliest
first: the variables the work reads, and the constants it uses. A match must also read
every byte of the caller's memory the work read, so that a function that reads less of an
array cannot stand in for one that reads all of it.

Only a function that calls nothing and stores nothing outside its own stack is taken, so
that the call can stand where the value was worked out. Work inside a loop is left
alone, and so is a function with a `goto` that goes back.

Where the output asks for abstractions, work no function of the program gives is tried
against the algorithms of `ALGORITHMS` too, worked out in Python on the same inputs, and
becomes the abstraction: `gcd(n * 12, 18)` in a program whose `gcd` the compiler wrote out
in place and left out. One that reads memory, as `strlen` reads a string, reads it as the
test left it, and must read every byte the work read.

A function that acts, calling others or storing, may stand for a run of statements that
act (`spans.py`). The run of statements then becomes one call, or one assignment of what
the call gives back.

What the parts of the search are is in the modules beside this one: which functions the
work is like (`likeness.py`), the arguments a call could be given (`arguments.py`), what
the tests showed of the work (`seen.py`) and what a function gives for them (`probe.py`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from functools import partial
from itertools import chain, product
from typing import Any

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Block, Operation, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.db.program import Function
from ouroboros.dialects import clike, cs
from ouroboros.emulation.vm import RETURNED
from ouroboros.passes.clike.copies import Copies
from ouroboros.passes.clike.effects import effects
from ouroboros.passes.clike.expressions import drop
from ouroboros.passes.clike.needs import (
    Needs,
    Work,
    in_a_loop,
    own_ops,
    statements_of,
    subtree,
)
from ouroboros.passes.clike.numbers import Kind, fit
from ouroboros.passes.clike.statements import onward
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.machine.arguments import Atoms, built
from ouroboros.passes.machine.evaluate import Answer, Machine, Memory, Ran
from ouroboros.passes.machine.likeness import (
    c_words,
    indexes_of,
    instructions,
    size_of,
)
from ouroboros.passes.machine.probe import (
    Impure,
    Probe,
    first_reads,
    stored,
)
from ouroboros.passes.machine.seen import (
    ENOUGH,
    Atom,
    Inputs,
    Seen,
    read_in,
    settled,
    works_out,
)
from ouroboros.passes.machine.spans import (
    Replayed,
    Span,
    call_statement,
    span_seen,
    spans,
    stand_in,
    swept,
)
from ouroboros.sleigh.types import Varnode

# The abstractions of `cs` that work is found to be by testing, where the output asks for
# abstractions: those a loop can be written for in many ways, more than patterns find.
ALGORITHMS = ("gcd", "strlen", "fnv1a32", "popcount")
# How many made-up inputs a function is run on, and how many at the most, where something
# came out one way in every one of them.
TESTS = 32
MANY = 256
# How many operations a call must save, at the least.
GAIN = 4
# How many functions are run for one piece of work, how many combinations of arguments are
# tried for each, and the most arguments a call is given.
NEAREST = 4
TRIES = 200
# ponytail: three; a fourth argument is 24 times the combinations to sort.
ARITY = 3
# How many pieces of work one function gives up at most.
ROUNDS = 8
# How many steps the interpreter takes for one test of the caller; a test that needs more
# knows no value. How many steps of the emulator a function followed in a run may take.
RUN = 5_000
MOST = 50_000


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
_WORTH = (clike.Nest, clike.SelectOp, clike.DerefOp, clike.SubscriptOp, clike.MemberOp)


# A piece of work and what would go with it


def candidates(function: clike.FuncOp) -> list[Operation]:
    """Each value of a whole number or an address that an expression outside a loop
    works out and that something reads."""
    return [
        op
        for holder in function.walk()
        if isinstance(holder, clike.Statement)
        and not in_a_loop(holder)
        and not isinstance(holder, clike.Loop)
        for op in own_ops(holder)
        if not isinstance(op, (*_TRIVIAL, clike.YieldOp))
        and len(op.results) == 1
        and isinstance(op.results[0].type, clike.IntType | clike.PointerType | clike.NamedType)
    ]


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
    left = [op for op in statements_of(function.body.block.ops) if op not in dead]
    return len(left) == 1 and isinstance(left[0], clike.ReturnOp) and left[0].is_ancestor(top)


def spares(span: Span, given: tuple[Atom, ...]) -> bool:
    """Whether a call saves enough operations over the statements it stands for."""
    made = 2 + (span.live is not None) + sum(atom.size() for atom in given)
    return span.size - made >= GAIN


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
        statements = [inner for op in work.dead for inner in statements_of(op.walk())]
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
        atoms = Atoms(work, seen, machine, needs).made()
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
                seen.memo[key] = self.called(function, list(arguments), memory, seen.budget(index))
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
        vm.begin(arguments, memory, budget)
        vm.on_store = stored
        try:
            why = vm.run(function.entry)
        except Impure:
            why = None
        result = self.analysis.conventions.default.integer_result
        return (vm.get_register(result) if why == RETURNED and result else None), vm.read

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
        atoms = Atoms(work, seen, machine, needs).made()
        replayed = Replayed(self.analysis, span, seen, machine)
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
