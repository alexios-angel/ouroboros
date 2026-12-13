"""One symbolic machine state: registers and memory holding expressions.

A state made from another shares everything with it and holds only what it
changes, so a fork costs what the fork writes. Memory is addressed by a base
and an offset: a number, or an unknown (the stack pointer at entry, a
pointer argument) plus a number. Two different bases are taken not to
overlap, which is the usual assumption of a static tool.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ouroboros.sleigh.types import CONST_SPACE, Varnode
from ouroboros.solver import expr as E
from ouroboros.solver.expr import Expr
from ouroboros.solver.solve import SAT, UNSAT, check

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis

# How the unknown held by an import's slot is named.
IMPORT = "import:"

# The most places a read through a computed address is followed to, and the
# solver budget for finding each.
PLACES = 64
PLACES_BUDGET = 200_000

# A memory cell: the base it is measured from (None for a plain address) and the byte offset.
Cell = tuple[Expr | None, int]

# One byte a state holds: whether it is memory, then the base number (None for
# a plain address) or the register space, then the offset.
Place = tuple[bool, int | None, int]


def split(address: Expr) -> Cell:
    """An address as a base and an offset from it."""
    if address.is_const:
        return None, address.const
    if address.op == "add" and address.args[1].is_const:
        return address.args[0], E.signed(address.args[1].const, address.width)
    return address, 0


class State:
    __slots__ = (
        "_cells", "_memory", "analysis", "at", "doubt", "history", "loose", "parent", "path",
        "pc", "steps", "trust_writable",
    )  # fmt: skip

    def __init__(self, analysis: Analysis, parent: State | None = None) -> None:
        self.analysis = analysis
        self.parent = parent
        # One eight-bit expression per byte, registers by (space, offset).
        self._cells: dict[tuple[int, int], Expr] = {}
        self._memory: dict[tuple[int | None, int], Expr] = {}
        # The conditions that held on the way here.
        self.path: list[Expr] = list(parent.path) if parent else []
        self.pc = parent.pc if parent else 0
        # Where in the instruction at `pc` to go on, for a branch inside one instruction.
        self.at = parent.at if parent else 0
        self.history: list[int] = list(parent.history) if parent else []
        self.steps = parent.steps if parent else 0
        # Set when the solver could not say whether this state can be reached.
        self.doubt = parent.doubt if parent else False
        # Things read that nothing modelled: each got an unknown of its own.
        self.loose: list[str] = list(parent.loose) if parent else []
        self.trust_writable: bool = parent.trust_writable if parent else False

    def fork(self) -> State:
        """A state that starts as this one and leaves this one untouched."""
        return State(self.analysis, self)

    # Bytes

    def _cell(self, key: tuple[int, int]) -> Expr | None:
        state: State | None = self
        while state is not None:
            found = state._cells.get(key)
            if found is not None:
                return found
            state = state.parent
        return None

    def _stored(self, key: tuple[int | None, int]) -> Expr | None:
        state: State | None = self
        while state is not None:
            found = state._memory.get(key)
            if found is not None:
                return found
            state = state.parent
        return None

    def _join(self, parts: list[Expr], bigendian: bool) -> Expr:
        """One value from its bytes, given in address order."""
        if not bigendian:
            parts = parts[::-1]
        value = parts[0]
        for part in parts[1:]:
            value = E.concat(value, part)
        return value

    def _bytes(self, value: Expr, bigendian: bool) -> list[Expr]:
        """The bytes of a value, in address order."""
        parts = [E.extract(value, 8 * index, 8) for index in range(value.width // 8)]
        return parts[::-1] if bigendian else parts

    # Memory

    def _table(self, address: Expr, size: int) -> Expr | None:
        """A read through a computed address that can only land in memory the
        program cannot write: each place it can be, with what the file holds there."""
        program = self.analysis.program
        order = "big" if self.analysis.language.bigendian else "little"
        places: list[tuple[int, int]] = []
        conditions = list(self.path)
        while True:
            answer = check(conditions, PLACES_BUDGET)
            if answer.status == UNSAT:
                break
            if answer.status != SAT or len(places) == PLACES:
                return None
            place = E.evaluate([address], answer.model)[0]
            segment = program.segment_at(place)
            data = program.read(place, size) if segment and not segment.writable else b""
            if len(data) != size:
                return None
            places.append((place, int.from_bytes(data, order)))
            conditions.append(E.ne(address, E.const(place, address.width)))
        if not places:
            return None
        found = E.const(places[-1][1], 8 * size)
        for place, stored in reversed(places[:-1]):
            found = E.ite(
                E.eq(address, E.const(place, address.width)), E.const(stored, 8 * size), found
            )
        return found

    def read_memory(self, address: Expr, size: int) -> Expr:
        base, offset = split(address)
        if base is not None and base.op != E.VAR:
            segment = self.analysis.program.segment_at(offset)
            if segment is not None and not segment.writable:
                table = self._table(address, size)
                if table is not None:
                    return table
        key = None if base is None else base.number
        bigendian = self.analysis.language.bigendian
        parts = [self._stored((key, offset + index)) for index in range(size)]
        if any(part is None for part in parts):
            fresh = self._initial(base, offset, size)
            for index, byte in enumerate(self._bytes(fresh, bigendian)):
                if parts[index] is None:
                    parts[index] = self._memory[(key, offset + index)] = byte
        return self._join([part for part in parts if part is not None], bigendian)

    def _initial(self, base: Expr | None, offset: int, size: int) -> Expr:
        """What unwritten memory holds: the file's bytes if they cannot change, else an unknown."""
        if base is None:
            program = self.analysis.program
            # Only an address inside the program can be a slot.
            inside = program.segment_at(offset) is not None
            imported = program.import_at(offset) if inside else None
            if imported is not None:
                # The loader puts the function's address here; its name stands for it.
                return E.var(IMPORT + imported, 8 * size)
            segment = program.segment_at(offset)
            if segment is not None and (self.trust_writable or not segment.writable):
                data = program.read(offset, size)
                if len(data) == size:
                    order = "big" if self.analysis.language.bigendian else "little"
                    return E.const(int.from_bytes(data, order), 8 * size)
            return E.var(f"mem_{offset:x}_{size}", 8 * size)
        return E.var(f"mem_{base.number}_{offset & E.mask(64):x}_{size}", 8 * size)

    def write_memory(self, address: Expr, value: Expr) -> None:
        base, offset = split(address)
        key = None if base is None else base.number
        for index, byte in enumerate(self._bytes(value, self.analysis.language.bigendian)):
            self._memory[(key, offset + index)] = byte

    def held(self) -> dict[Place, Expr]:
        """Every byte this state holds, with what the states it was made from hold."""
        chain: list[State] = []
        state: State | None = self
        while state is not None:
            chain.append(state)
            state = state.parent
        found: dict[Place, Expr] = {}
        for state in reversed(chain):
            found.update(
                ((False, space, offset), byte) for (space, offset), byte in state._cells.items()
            )
            found.update(
                ((True, base, offset), byte) for (base, offset), byte in state._memory.items()
            )
        return found

    def put(self, place: Place, byte: Expr) -> None:
        """Set one byte, named as `held` names it."""
        memory, where, offset = place
        if memory:
            self._memory[(where, offset)] = byte
        else:
            assert where is not None
            self._cells[(where, offset)] = byte

    # Registers and temporaries

    def value(self, varnode: Varnode) -> Expr:
        space, offset, size = varnode
        if space == CONST_SPACE:
            return E.const(offset, 8 * size)
        language = self.analysis.language
        if space == language.default_space.index:
            return self.read_memory(E.const(offset, 8 * language.default_space.size), size)
        bigendian = language.spaces[space].bigendian
        parts = [self._cell((space, offset + index)) for index in range(size)]
        if any(part is None for part in parts):
            name = language.register_name(space, offset, size) or f"v{space}_{offset:x}_{size}"
            fresh = E.var(name, 8 * size)
            for index, byte in enumerate(self._bytes(fresh, bigendian)):
                if parts[index] is None:
                    parts[index] = self._cells[(space, offset + index)] = byte
        return self._join([part for part in parts if part is not None], bigendian)

    def assign(self, varnode: Varnode, value: Expr) -> None:
        space, offset, size = varnode
        assert value.width == 8 * size, (varnode, value)
        language = self.analysis.language
        if space == language.default_space.index:
            self.write_memory(E.const(offset, 8 * language.default_space.size), value)
            return
        for index, byte in enumerate(self._bytes(value, language.spaces[space].bigendian)):
            self._cells[(space, offset + index)] = byte

    def register(self, name: str) -> Varnode:
        found = self.analysis.language.register(name)
        if found is None:
            raise KeyError(name)
        return Varnode(*found)

    def get_register(self, name: str) -> Expr:
        return self.value(self.register(name))

    def set_register(self, name: str, value: Expr | int) -> None:
        varnode = self.register(name)
        self.assign(varnode, E.const(value, 8 * varnode.size) if isinstance(value, int) else value)

    def unknown(self, what: str, width: int) -> Expr:
        """A new unknown for something nothing models, noted in `loose`."""
        name = f"{what}_{self.pc:x}_{len(self.loose)}"
        self.loose.append(name)
        return E.var(name, width)
