"""Z3 as a second solver, used when the `z3-solver` package is installed.

It is asked what Zorn gives up on, and asked alone when it is named. This is
the one module that imports Z3, and only when a question is asked of it.
Without the package everything works on Zorn. Z3 is held to a resource limit,
not a time limit, and a fixed seed, so an answer repeats on any machine.
"""

from __future__ import annotations

import builtins
import importlib.util
import sys
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

from ouroboros.core.registry import register_solver
from ouroboros.solver import expr as E
from ouroboros.solver.expr import Expr
from ouroboros.solver.solve import SAT, UNKNOWN, UNSAT, Answer

# How many of Z3's resource units one step of the budget buys.
UNITS_PER_STEP = 10


def _translate(z3: Any, context: Any, roots: Sequence[Expr]) -> list[Any]:
    built: dict[int, Any] = {}
    two = {
        "add": lambda a, b: a + b,
        "sub": lambda a, b: a - b,
        "mul": lambda a, b: a * b,
        "and": lambda a, b: a & b,
        "or": lambda a, b: a | b,
        "xor": lambda a, b: a ^ b,
        "shl": lambda a, b: a << b,
        "lshr": z3.LShR,
        "ashr": lambda a, b: a >> b,
        "udiv": z3.UDiv,
        "urem": z3.URem,
    }
    tests = {"eq": lambda a, b: a == b, "ult": z3.ULT, "slt": lambda a, b: a < b}
    one, zero = z3.BitVecVal(1, 1, context), z3.BitVecVal(0, 1, context)
    for node in E.post_order(list(roots)):
        got = [built[arg.number] for arg in node.args]
        op = node.op
        if op == E.CONST:
            made = z3.BitVecVal(node.const, node.width, context)
        elif op == E.VAR:
            made = z3.BitVec(str(node.value), node.width, context)
        elif op in two:
            made = two[op](got[0], got[1])
        elif op in tests:
            made = z3.If(tests[op](got[0], got[1]), one, zero)
        elif op == "not":
            made = ~got[0]
        elif op == "ite":
            made = z3.If(got[0] == one, got[1], got[2])
        elif op == "extract":
            assert isinstance(node.value, int)
            made = z3.Extract(node.value + node.width - 1, node.value, got[0])
        elif op == "concat":
            made = z3.Concat(got[0], got[1])
        elif op == "zext":
            made = z3.ZeroExt(node.width - node.args[0].width, got[0])
        elif op == "sext":
            made = z3.SignExt(node.width - node.args[0].width, got[0])
        else:
            raise ValueError(op)
        built[node.number] = made
    return [built[root.number] for root in roots]


@lru_cache(maxsize=1)
def _installed() -> bool:
    """Whether Z3 can be imported. Looked for once: every question asks, and the search is slow."""
    return importlib.util.find_spec("z3") is not None


def _imported() -> Any:
    """Z3's Python. On its own it would look for its library in the current folder first, and
    what lies there may have come with the program. Who uses this package may have told it."""
    folders = [*(f"{one}/z3/lib" for one in sys.path), f"{sys.prefix}/lib"]
    told = vars(builtins).setdefault("Z3_LIB_DIRS", folders)
    try:
        return importlib.import_module("z3")
    finally:
        if told is folders:
            del vars(builtins)["Z3_LIB_DIRS"]


@register_solver
class Z3Solver:
    name = "z3"

    def available(self) -> bool:
        return _installed()

    def search(self, conditions: Sequence[Expr], budget: int) -> Answer:
        z3 = _imported()
        # A context of its own, so an earlier question cannot change this one's answer.
        context = z3.Context()
        solver = z3.SolverFor("QF_BV", ctx=context)
        solver.set("rlimit", budget * UNITS_PER_STEP)
        solver.set("random_seed", 0)
        one = z3.BitVecVal(1, 1, context)
        for condition in _translate(z3, context, conditions):
            solver.add(condition == one)
        found = solver.check()
        if found == z3.unsat:
            return Answer(UNSAT, by=self.name)
        if found != z3.sat:
            return Answer(UNKNOWN, by=self.name)
        model = solver.model()
        values = {str(name): model[name].as_long() for name in model.decls()}
        return Answer(SAT, values, self.name)
