"""The search of `sat.py` and the blaster of `blast.py`, run as compiled code.

`native/solver.rs` repeats those two files step for step, and
`tools/build_native.py` builds it into `build/native/`. `search` hands a
question to that library and gives back what the Python gives: the same
answer, the same values and the same count of steps.

The library is optional. It is used only while the `sat.py`, `blast.py` and
`solver.rs` it was built from are unchanged (the build writes their digests
beside it), so a stale build never answers in place of edited code. With
`OURO_PURE` set, with nothing built, and in the zipapp, `search` gives `None`
and the Python answers.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
from array import array
from collections.abc import Sequence
from functools import cache
from pathlib import Path
from typing import Final

from ouroboros.solver.expr import Expr

# The layout of a question. The library says which one it was built for.
LAYOUT: Final = 1
# Operations by number, as `native/solver.rs` numbers them.
OPS: Final = {
    name: number
    for number, name in enumerate(
        (
            "const",
            "var",
            "not",
            "and",
            "or",
            "xor",
            "add",
            "sub",
            "mul",
            "shl",
            "lshr",
            "ashr",
            "udiv",
            "urem",
            "eq",
            "ult",
            "slt",
            "ite",
            "extract",
            "concat",
            "zext",
            "sext",
        )
    )
}
NO: Final = 0
YES: Final = 1
SPENT: Final = 2
# What fills the operand places a node does not use, by how many it uses.
_UNUSED: Final = ((-1, -1, -1), (-1, -1), (-1,), ())

_HERE: Final = Path(__file__).resolve()
# The checkout this package runs from. An installed package and the zipapp have none.
ROOT: Final = _HERE.parents[3] if len(_HERE.parents) > 3 else _HERE.parent
BUILT: Final = ROOT / "build" / "native"
# What the library repeats and what it is made from.
SOURCES: Final = {
    "sat.py": _HERE.with_name("sat.py"),
    "blast.py": _HERE.with_name("blast.py"),
    "solver.rs": ROOT / "native" / "solver.rs",
}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@cache
def library() -> ctypes.CDLL | None:
    """The compiled search, when one is built from the sources that are here now."""
    if os.environ.get("OURO_PURE"):
        return None
    try:
        manifest = json.loads((BUILT / "manifest.json").read_text())
        if any(digest(path) != manifest["sources"][name] for name, path in SOURCES.items()):
            return None
        loaded = ctypes.CDLL(str(BUILT / manifest["library"]))
        loaded.ouro_solver_version.restype = ctypes.c_uint32
        if loaded.ouro_solver_version() != LAYOUT:
            return None
        search = loaded.ouro_solver_search
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    place, size = ctypes.c_void_p, ctypes.c_size_t
    search.restype = ctypes.c_int32
    # The nodes and their four arrays, the constants, the roots, the budget, then what comes back.
    search.argtypes = [
        *(size, place, place, place, place, place, size, place, size),
        *(ctypes.c_uint64, place, size, ctypes.POINTER(ctypes.c_uint64)),
    ]
    return loaded


def search(conditions: Sequence[Expr], budget: int) -> tuple[int, dict[str, int], int] | None:
    """Whether `conditions` can hold together, the values that make them, and the steps taken.

    The first is `NO`, `YES` or `SPENT`. `None` means the Python must answer:
    there is no library, or the question is one the Python refuses.
    """
    solver = library()
    if solver is None or not 0 <= budget < 1 << 63:
        return None
    # Nodes go over in the order `Blaster.bits` builds them, each after its operands.
    position: dict[int, int] = {}
    ops, widths, operands = array("B"), array("I"), array("i")
    values, constants, roots = array("q"), array("B"), array("I")
    unknowns: dict[str, tuple[int, int]] = {}
    size = 0
    try:
        for condition in conditions:
            stack = [(condition, False)]
            while stack:
                node, entered = stack.pop()
                number = node.number
                if not entered:
                    # A node met before is built already, and so is all under it.
                    if number not in position:
                        position[number] = -1
                        stack.append((node, True))
                        stack += [(arg, False) for arg in node.args]
                    continue
                op, width, value = node.op, node.width, node.value
                position[number] = len(ops)
                ops.append(OPS[op])
                widths.append(width)
                operands.extend([position[arg.number] for arg in node.args])
                operands.extend(_UNUSED[len(node.args)])
                if op == "const":
                    assert isinstance(value, int)
                    values.append(len(constants))
                    constants.frombytes(value.to_bytes((width + 7) // 8, "little"))
                elif op == "var":
                    assert isinstance(value, str)
                    values.append(0)
                    unknowns[value] = (size, (width + 7) // 8)
                    size += (width + 7) // 8
                elif op == "extract":
                    assert isinstance(value, int)
                    if value < 0:
                        return None
                    values.append(value)
                else:
                    values.append(0)
            roots.extend((len(ops), position[condition.number]))
    except (KeyError, IndexError, OverflowError, AssertionError):
        return None
    found = ctypes.create_string_buffer(size)
    steps = ctypes.c_uint64()
    status: int = solver.ouro_solver_search(
        len(ops),
        ops.buffer_info()[0],
        widths.buffer_info()[0],
        operands.buffer_info()[0],
        values.buffer_info()[0],
        constants.buffer_info()[0],
        len(constants),
        roots.buffer_info()[0],
        len(roots) // 2,
        budget,
        found,
        size,
        ctypes.byref(steps),
    )
    if status not in (NO, YES, SPENT):
        return None
    model: dict[str, int] = {}
    if status == YES:
        raw = found.raw
        model = {
            name: int.from_bytes(raw[at : at + wide], "little")
            for name, (at, wide) in unknowns.items()
        }
    return status, model, steps.value
