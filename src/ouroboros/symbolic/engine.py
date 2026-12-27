"""Steps p-code over a symbolic state.

One step runs a state to the end of its basic block and gives the states
that follow, sorted by what the solver says of each: it can be reached, it
cannot, or where it goes next is itself an unknown.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final

from ouroboros.core.bits import as_signed
from ouroboros.sleigh.decoder import DecodeError
from ouroboros.sleigh.types import (
    BRANCH,
    BRANCHIND,
    CALL,
    CALLIND,
    CALLOTHER,
    CBRANCH,
    CONST_SPACE,
    LOAD,
    RETURN,
    STORE,
    RawPcodeOp,
)
from ouroboros.solver import expr as E
from ouroboros.solver.expr import Expr
from ouroboros.solver.solve import SAT, UNKNOWN, UNSAT, check
from ouroboros.symbolic.cost import WEIGHT, Profile
from ouroboros.symbolic.semantics import compute
from ouroboros.symbolic.state import State

# How many values of a computed jump target are asked of the solver.
TARGETS: Final = 16
QUERY_BUDGET: Final = 200_000


@dataclass(slots=True)
class Successors:
    # States the path condition allows, each at the start of its next block.
    sat: list[State] = field(default_factory=list)
    # States the solver proved cannot be reached.
    unsat: list[State] = field(default_factory=list)
    # States whose next address depends on an unknown; `target` holds the expression.
    unconstrained: list[tuple[State, Expr]] = field(default_factory=list)
    # States that returned to a caller nobody knows: the function under study is done.
    returned: list[State] = field(default_factory=list)
    # States that ended on bad bytes or on the step budget.
    ended: list[tuple[State, str]] = field(default_factory=list)


def execute(state: State, op: RawPcodeOp) -> None:
    """Run one operation that is not a branch, call or return."""
    code, out, inputs = op.opcode, op.output, op.inputs
    if code == STORE:
        state.write_memory(state.value(inputs[1]), state.value(inputs[2]))
        return
    if out is None:
        return
    width = 8 * out.size
    if code == LOAD:
        state.assign(out, state.read_memory(state.value(inputs[1]), out.size))
        return
    found = None
    if code != CALLOTHER:
        found = compute(code, [state.value(varnode) for varnode in inputs], width)
    state.assign(out, state.unknown("op", width) if found is None else found)


def values_of(target: Expr, path: list[Expr], limit: int = TARGETS) -> tuple[list[int], bool]:
    """The values `target` can take under `path`, and whether that is all of them."""
    found: list[int] = []
    conditions = list(path)
    while len(found) < limit:
        answer = check(conditions, QUERY_BUDGET)
        if answer.status == UNSAT:
            return found, True
        if answer.status == UNKNOWN:
            return found, False
        value = E.evaluate([target], answer.model)[0]
        found.append(value)
        conditions.append(E.ne(target, E.const(value, target.width)))
    return found, False


class PathEnds(Exception):
    """Raised by a call hook: the function called never comes back."""


class Engine:
    """Steps states. `on_call` may deal with a call; it gets the state and the callee."""

    def __init__(self, budget: int = 50_000) -> None:
        self.budget = budget
        # Returning True means the call was dealt with and the state goes on after it.
        self.on_call: Callable[[State, Expr], bool] | None = None
        self.queries = 0
        # When set, what each block cost is added up here.
        self.profile: Profile | None = None

    def _asked(self, state: State, count: int = 1) -> None:
        self.queries += count
        if self.profile is not None and state.history:
            self.profile.at(state.history[-1]).queries += count

    def _feasible(self, state: State, found: Successors) -> None:
        self._asked(state)
        answer = check(state.path, QUERY_BUDGET)
        if answer.status == UNSAT:
            found.unsat.append(state)
            return
        state.doubt = state.doubt or answer.status != SAT
        found.sat.append(state)

    def step(self, state: State) -> Successors:
        """Run `state` to the end of its block. `state` itself is used up."""
        found = Successors()
        analysis = state.analysis
        ram = analysis.language.default_space.index
        state.history.append(state.pc)
        spent = None if self.profile is None else self.profile.at(state.pc)
        if spent is not None:
            spent.entered += 1
        while True:
            try:
                length, ops = analysis.pcode(state.pc)
            except DecodeError:
                found.ended.append((state, "bad"))
                return found
            if not ops and length == 0:
                found.ended.append((state, "bad"))
                return found
            following = state.pc + length
            at = state.at
            state.at = 0
            leave = False
            while at < len(ops):
                state.steps += 1
                if state.steps > self.budget:
                    found.ended.append((state, "budget"))
                    return found
                op = ops[at]
                code = op.opcode
                if spent is not None:
                    spent.operations += 1
                    spent.weight += WEIGHT.get(code, 1)
                if code == CBRANCH:
                    test = E.extract(state.value(op.inputs[1]), 0, 1)
                    target = op.inputs[0]
                    inside = target.space == CONST_SPACE
                    jump = at + as_signed(target.offset, 8 * target.size) if inside else 0
                    if test.is_const:
                        if not test.const:
                            at += 1
                            continue
                        if inside:
                            at = jump
                            continue
                        following = target.offset
                        leave = True
                        break
                    # Both ways are followed; each state learns which way it went.
                    taken, other = state.fork(), state.fork()
                    taken.path.append(test)
                    other.path.append(E.not_(test))
                    if inside:
                        taken.at = jump
                    else:
                        taken.pc = target.offset
                    if at + 1 < len(ops):
                        other.at = at + 1
                    else:
                        other.pc = following
                    self._feasible(taken, found)
                    self._feasible(other, found)
                    return found
                if code == BRANCH:
                    target = op.inputs[0]
                    if target.space == CONST_SPACE:
                        at += as_signed(target.offset, 8 * target.size)
                        continue
                    following = target.offset
                    leave = True
                    break
                if code in (BRANCHIND, RETURN, CALLIND) or code == CALL:
                    direct = code == CALL and op.inputs[0].space == ram
                    where = (
                        E.const(op.inputs[0].offset, 8 * analysis.language.default_space.size)
                        if direct
                        else state.value(op.inputs[0])
                    )
                    if code in (CALL, CALLIND) and self.on_call:
                        try:
                            dealt = self.on_call(state, where)
                        except PathEnds:
                            found.ended.append((state, "exit"))
                            return found
                        if dealt:
                            at += 1
                            continue
                    if where.is_const:
                        state.pc = where.const
                        found.sat.append(state)
                        return found
                    if code == RETURN:
                        found.returned.append(state)
                        return found
                    targets, complete = values_of(where, state.path)
                    self._asked(state, len(targets) + 1)
                    if not complete or not targets:
                        found.unconstrained.append((state, where))
                        return found
                    for value in targets:
                        going = state.fork()
                        going.path.append(E.eq(where, E.const(value, where.width)))
                        going.pc = value
                        found.sat.append(going)
                    return found
                execute(state, op)
                at += 1
            state.pc = following
            if leave or analysis.program.block_starting(following):
                found.sat.append(state)
                return found
