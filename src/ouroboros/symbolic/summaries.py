"""What library functions do, said in Python instead of followed through their code.

A summary is looked up by the name of the import a call reaches. It reads its
arguments from the state, changes memory and gives back the result. A call
of an import with no summary gives back an unknown and is taken to leave
memory alone, which is noted on the state like every other guess.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ouroboros.solver import expr as E
from ouroboros.solver.expr import Expr
from ouroboros.symbolic.engine import PathEnds
from ouroboros.symbolic.state import IMPORT, State

# The longest run of bytes a summary reads or writes one by one.
MOST = 4096


Model = Callable[[State, Sequence[Expr]], Expr | None]


@dataclass(slots=True, frozen=True)
class Summary:
    name: str
    model: Model
    # Whether memory the caller can see may be different afterwards.
    writes_memory: bool
    returns: bool = True


SUMMARIES: dict[str, Summary] = {}


def summary(
    *names: str, writes_memory: bool = False, returns: bool = True
) -> Callable[[Model], Model]:
    def register(model: Model) -> Model:
        for name in names:
            SUMMARIES[name] = Summary(name, model, writes_memory, returns)
        return model

    return register


def _count(state: State, what: str, n: Expr) -> int | None:
    """A length as a number, when it is one and small enough to walk."""
    if n.is_const and n.const <= MOST:
        return n.const
    state.loose.append(f"{what}_length_{state.pc:x}")
    return None


@summary("strlen")
def _strlen(state: State, args: Sequence[Expr]) -> Expr | None:
    for index in range(MOST):
        byte = state.read_memory(E.add(args[0], E.const(index, args[0].width)), 1)
        if not byte.is_const:
            return None
        if byte.const == 0:
            return E.const(index, args[0].width)
    return None


@summary("memcpy", "memmove", "__memcpy_chk", writes_memory=True)
def _memcpy(state: State, args: Sequence[Expr]) -> Expr | None:
    to, source, n = args[:3]
    count = _count(state, "memcpy", n)
    if count:
        # Read everything first, so overlapping ranges come out as memmove's.
        data = [state.read_memory(E.add(source, E.const(i, source.width)), 1) for i in range(count)]
        for i, byte in enumerate(data):
            state.write_memory(E.add(to, E.const(i, to.width)), byte)
    return to


@summary("memset", "__memset_chk", writes_memory=True)
def _memset(state: State, args: Sequence[Expr]) -> Expr | None:
    to, value, n = args[:3]
    count = _count(state, "memset", n)
    byte = E.extract(value, 0, 8)
    for i in range(count or 0):
        state.write_memory(E.add(to, E.const(i, to.width)), byte)
    return to


@summary("memcmp", "bcmp")
def _memcmp(state: State, args: Sequence[Expr]) -> Expr | None:
    a, b, n = args[:3]
    count = _count(state, "memcmp", n)
    if count is None:
        return None
    # ponytail: zero or one, so which side is larger is not told. Give the
    # sign of the first differing byte if a caller ever orders by it.
    differ = E.FALSE
    for i in range(count):
        x = state.read_memory(E.add(a, E.const(i, a.width)), 1)
        y = state.read_memory(E.add(b, E.const(i, b.width)), 1)
        differ = E.or_(differ, E.ne(x, y))
    return E.zext(differ, 32)


@summary("malloc", "calloc", "operator new")
def _malloc(state: State, args: Sequence[Expr]) -> Expr | None:
    # A new unknown is a new base, so two blocks never overlap.
    return state.unknown("heap", args[0].width)


@summary("free", "operator delete")
def _free(state: State, args: Sequence[Expr]) -> Expr | None:
    return E.const(0, args[0].width)


@summary("exit", "_exit", "abort", "__stack_chk_fail", "__assert_fail", returns=False)
def _exit(state: State, args: Sequence[Expr]) -> Expr | None:
    raise PathEnds


def name_of(state: State, where: Expr) -> str | None:
    """The import a call to `where` reaches, if it reaches one."""
    if where.op == E.VAR and str(where.value).startswith(IMPORT):
        # A call through the slot the loader fills in.
        return str(where.value)[len(IMPORT) :]
    if not where.is_const:
        return None
    function = state.analysis.program.function_at(where.const)
    return None if function is None else function.thunk


class Summaries:
    """The engine's call hook: `engine.on_call = Summaries()`."""

    def __init__(self, table: dict[str, Summary] | None = None) -> None:
        self.table = SUMMARIES if table is None else table

    def __call__(self, state: State, where: Expr) -> bool:
        name = name_of(state, where)
        if name is None:
            # Code of the program itself: followed.
            return False
        convention = state.analysis.conventions.default
        args = [state.get_register(register) for register in convention.integer_arguments]
        known = self.table.get(name)
        result = known.model(state, args) if known is not None else None
        for register in convention.killed_by_call:
            varnode = state.register(register)
            state.assign(varnode, state.unknown(f"after_{name}", 8 * varnode.size))
        if convention.integer_result is not None:
            varnode = state.register(convention.integer_result)
            if result is None:
                result = state.unknown(name, 8 * varnode.size)
            elif result.width < 8 * varnode.size:
                result = E.zext(result, 8 * varnode.size)
            state.assign(varnode, result)
        if convention.extra_pop:
            # The return address the call pushed is taken off again.
            pointer = state.register(state.analysis.conventions.stack_pointer)
            width = 8 * pointer.size
            state.assign(pointer, E.add(state.value(pointer), E.const(convention.extra_pop, width)))
        return True
