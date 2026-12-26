"""Finds which registers of a function carry floating-point numbers in and out.

A calling convention passes whole numbers in one set of registers and
floating-point numbers in another, and hands each kind back in a register of
its own. Nothing in the code of a function says which of them its caller
looks at, so it is read off how their values are used: a parameter's low bytes
are read as a number, and a result is made for the return while the other
result register holds what is left of earlier work.

ponytail: rules of thumb. A function that hands its only parameter straight
back is taken to return nothing, one that stores a number and also returns it
is taken to only store it, and a whole vector passed or returned in a register
is not seen at all. Types read from debug information would settle all three.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import NamedTuple

from xdsl.dialects import cf
from xdsl.dialects.builtin import ArrayAttr, IntAttr, UnitAttr
from xdsl.ir import BlockArgument, Operation, Region, SSAValue

from ouroboros.analysis.session import Analysis
from ouroboros.core import floating
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    CallIndOp,
    CallOp,
    ConstOp,
    InputOp,
    LoadOp,
    ReturnOp,
    StoreOp,
    UndefOp,
    VarnodeAttr,
    compute,
    constant,
    int_type,
    size_of,
)
from ouroboros.passes.graph.cfg_to_scf import predecessors, successor_edges
from ouroboros.passes.pcode.rules import match, name_of
from ouroboros.passes.pcode.ssa import Key, register_key
from ouroboros.sleigh.types import OPCODE_NUMBERS

ANY_CALL = (CallOp, CallIndOp, high.CallOp)
BRANCHES = (cf.BranchOp, cf.ConditionalBranchOp, cf.SwitchOp)
# The widths a floating-point number has: a float, a double and the x87's own.
WIDTHS = (4, 8, 10)
# Operations whose result is a floating-point number.
MAKES_REAL = frozenset({
    "FLOAT_ADD", "FLOAT_SUB", "FLOAT_MULT", "FLOAT_DIV", "FLOAT_NEG", "FLOAT_ABS",
    "FLOAT_SQRT", "INT2FLOAT", "FLOAT2FLOAT", "CEIL", "FLOOR", "ROUND",
})  # fmt: skip
# Operations that widen or cut a value, or put it beside another.
CARRIES = frozenset({"INT_ZEXT", "SUBPIECE", "COPY", "PIECE"})
# Operations on a number's bits that a sign is changed or taken away with.
ON_BITS = frozenset({"INT_AND", "INT_OR", "INT_XOR"})


class Reals(NamedTuple):
    """How a convention passes floating-point numbers: the registers of the parameters in
    their order, the one of the result, the stack pointer, and whether a parameter's
    place decides its register, as on 64-bit Windows, where the second parameter is in
    the second register of either kind."""

    arguments: list[Key]
    result: Key | None
    pointer: Key | None
    by_place: bool


# A convention that passes no such numbers.
NO_REALS = Reals([], None, None, False)


def reals_of(analysis: Analysis) -> Reals:
    """How the program's convention passes floating-point numbers."""
    language, convention = analysis.language, analysis.conventions.default
    names = convention.float_arguments
    arguments = [key for name in names if (key := register_key(language, name)) is not None]
    result = register_key(language, convention.float_result) if convention.float_result else None
    pointer = register_key(language, analysis.conventions.stack_pointer)
    windows = analysis.program.meta("os") == "windows"
    by_place = windows and len(arguments) == len(convention.integer_arguments) == 4
    return Reals(arguments, result, pointer, by_place)


def low_part(value: SSAValue) -> SSAValue | None:
    """The value `value` has the low bytes of, where an operation only widened or cut it."""
    for name, index in (("INT_ZEXT", 0), ("INT_SEXT", 0), ("COPY", 0), ("PIECE", 1)):
        if (inputs := match(value, name)) is not None:
            return inputs[index]
    cut = match(value, "SUBPIECE")
    return cut[0] if cut is not None and constant(cut[1]) == 0 else None


class Web:
    """Where some values come from: every value they are the low bytes of or arrive as,
    and the leaves, which some other operation made."""

    def __init__(self, values: Iterable[SSAValue], pointer: Key | None) -> None:
        self.pointer = pointer
        self.members: set[SSAValue] = set()
        self.leaves: list[SSAValue] = []
        pending = list(values)
        while pending:
            value = pending.pop()
            if value in self.members:
                continue
            self.members.add(value)
            if isinstance(value, BlockArgument):
                pending += [edge.operands[value.index] for edge in predecessors(value.block)]
            elif (inner := low_part(value)) is not None:
                pending.append(inner)
            else:
                self.leaves.append(value)

    def readers(self, framed: bool = False) -> list[Operation]:
        """What reads a value of the web for itself: not to hand it on, widened or cut,
        nor to leave it in a register for a call or a return. Keeping it in the function's
        own frame counts only with `framed`."""
        found: list[Operation] = []
        pending = [value for value in self.members if constant(value) is None]
        seen = set(pending)
        while pending:
            users = [use.operation for use in pending.pop().uses if not hands_on(use.operation)]
            carried = [op for op in users if name_of_result(op) in CARRIES]
            found += [op for op in users if op not in carried and (framed or not self.in_frame(op))]
            fresh = {op.results[0]: None for op in carried if op.results[0] not in seen}
            seen.update(fresh)
            pending += fresh
        return found

    def in_frame(self, op: Operation) -> bool:
        """Whether `op` only keeps a value in the function's own frame."""
        if not isinstance(op, StoreOp):
            return False
        address = op.address
        while (sides := match(address, "INT_ADD")) is not None:
            address = sides[0]
        return isinstance(address.owner, InputOp) and address.owner.varnode.key == self.pointer

    def used(self) -> bool:
        """Whether something reads a value of the web for itself, or a constant of it, or
        is handed one by a branch."""
        constants = (leaf for leaf in self.leaves if constant(leaf) is not None)
        uses = (use.operation for leaf in constants for use in leaf.uses)
        if self.readers() or not all(map(hands_on, uses)):
            return True
        branches = [
            (use.operation, value)
            for value in self.members
            for use in value.uses
            if isinstance(use.operation, BRANCHES)
        ]
        return any(not self.members.issuperset(taken_from(*each)) for each in branches)

    def only_handed_on(self) -> bool:
        """Whether the function makes every value of the web and reads it for nothing but to
        make another and to hand it on. A compiler leaves out what nobody reads, so
        somebody after the function does."""
        made = all(
            constant(leaf) is not None or (shows_real(leaf) and not gives_real(leaf))
            for leaf in self.leaves
        )
        readers = self.readers(framed=True)
        return made and all(op.results and op.results[0] in self.members for op in readers)

    def width(self) -> int:
        """How wide the floating-point number is that the web shows: 0 when it shows none."""
        return max((size_of(leaf) for leaf in self.leaves if shows_real(leaf)), default=0)

    def stored(self) -> bool:
        """Whether a value of the web is stored outside the frame. A constant is, when
        anything stores the same number: one zero serves all who need it."""
        if any(isinstance(op, StoreOp) for op in self.readers()):
            return True
        return any(
            isinstance(use.operation, StoreOp) and use.index == 1
            for leaf in self.leaves
            if constant(leaf) is not None
            for use in leaf.uses
        )


def hands_on(op: Operation) -> bool:
    """Whether `op` only hands on what it reads: a branch, a return, or a call that is yet
    to be told which registers it reads."""
    if isinstance(op, CallOp | CallIndOp):
        return op.inputs is not None
    return isinstance(op, (ReturnOp, *BRANCHES))


def name_of_result(op: Operation) -> str | None:
    return name_of(op.results[0]) if op.results else None


def gives_real(value: SSAValue) -> bool:
    """Whether a value is the floating-point result of a call."""
    owner = value.owner
    return isinstance(owner, ANY_CALL) and owner.returns_real is not None


def shows_real(value: SSAValue) -> bool:
    """Whether a value, found in a floating-point register, is a number made to be there."""
    if size_of(value) not in WIDTHS:
        return False
    name = name_of(value)
    return (
        name in MAKES_REAL
        or name in ON_BITS
        or isinstance(value.owner, LoadOp)
        or gives_real(value)
    )


def result_width(region: Region, result: Key | None, how: Reals) -> int:
    """How wide the floating-point number is that the function hands back: 0 when it hands
    back a whole number, or nothing."""
    exits = [op for op in region.walk() if isinstance(op, ReturnOp) and len(op.values) > 1]
    if not exits:
        return 0
    real = Web((op.values[1] for op in exits), how.pointer)
    whole = Web((op.values[0] for op in exits), how.pointer)
    made = [leaf for leaf in whole.leaves if not untouched(leaf, result)]
    width = real.width()
    if not width:
        # Only a constant: it is the result when nothing else can be.
        alone = not made and any(constant(leaf) is not None for leaf in real.leaves)
        small = all(size_of(leaf) in WIDTHS or not constant(leaf) for leaf in real.leaves)
        return 8 if alone and small and not real.stored() else 0
    if not made:
        return 0 if real.stored() else width
    # The register for whole numbers may only have been the way to the other one.
    own = [leaf for leaf in made if constant(leaf) is not None or leaf not in real.leaves]
    if not own or any(name_of(leaf) in MAKES_REAL for leaf in own):
        return width
    if whole.used() and real.only_handed_on():
        return width
    if all(isinstance(leaf.owner, ANY_CALL) for leaf in own):
        return 0 if real.readers() else width
    return width if whole.readers() and not real.readers() else 0


def untouched(value: SSAValue, result: Key | None) -> bool:
    """Whether a value is what a result register held when the function was entered."""
    owner = value.owner
    return isinstance(owner, UndefOp) or (
        isinstance(owner, InputOp) and owner.varnode.key == result
    )


def cut(value: SSAValue, width: int, op: Operation) -> SSAValue:
    """The low `width` bytes of a value, worked out before `op`."""
    while size_of(value) != width:
        inner = low_part(value)
        if inner is None or size_of(inner) < width:
            break
        value = inner
    if size_of(value) <= width:
        return value
    zero = ConstOp.of(0, 4)
    made = compute(OPCODE_NUMBERS["SUBPIECE"], [value, zero.result], width)
    block = op.parent
    assert block is not None
    block.insert_ops_before([zero, made], op)
    return made.result


def return_reals(region: Region, width: int) -> None:
    """Have every return hand back the low `width` bytes of the floating-point register."""
    for op in tuple(region.walk()):
        if isinstance(op, ReturnOp) and len(op.values) > 1:
            block = op.parent
            assert block is not None
            value = cut(op.values[1], width, op)
            made = ReturnOp.build(
                operands=[[value]],
                properties={"returns_real": UnitAttr()},
                attributes=dict(op.attributes),
            )
            block.insert_op_before(made, op)
            block.erase_op(op)


def taken_from(branch: Operation, value: SSAValue) -> list[SSAValue]:
    """The arguments of blocks that a branch hands `value` to."""
    assert branch.parent is not None
    return [
        argument
        for edge in successor_edges(branch.parent)
        for argument, given in zip(edge.successor.args, edge.operands, strict=True)
        if given is value
    ]


def read_width(value: SSAValue, seen: set[SSAValue]) -> int:
    """How many of a value's low bytes are read as a number by themselves: 0 when none are,
    or when more are than a floating-point number has."""
    seen.add(value)
    widths = [0]
    for use in value.uses:
        user = use.operation
        if isinstance(user, BRANCHES):
            widths += [read_width(arg, seen) for arg in taken_from(user, value) if arg not in seen]
        elif isinstance(user, ReturnOp):
            continue
        elif name_of_result(user) == "SUBPIECE":
            low = use.index == 0 and constant(user.operands[1]) == 0
            widths.append(size_of(user.results[0]) if low else 0)
        else:
            widths.append(size_of(value))
    return max((width for width in widths if width in WIDTHS), default=0)


def holds_reals(region: Region, how: Reals) -> bool:
    """Whether the function reads a number out of a register such numbers are passed in."""
    places = {key[:2] for key in how.arguments}
    return any(
        isinstance(op, InputOp)
        and op.varnode.key[:2] in places
        and read_width(op.result, set()) > 0
        for op in region.walk()
    )


def place_in(key: Key, registers: Sequence[Key]) -> int | None:
    """Which of `registers` the place `key` is the start of."""
    space, offset, size = key
    for index, (home, start, length) in enumerate(registers):
        # The register's own name may be for its low half: `XMM0_Qa`.
        if (space, offset) == (home, start) and size <= max(length, 16):
            return index
    return None


def real_parameters(region: Region, how: Reals) -> dict[int, int]:
    """Which registers of `how.arguments` the function reads a parameter from, and how
    many bytes wide each is. The reads are cut to that width."""
    found: dict[int, int] = {}
    for op in [op for op in region.walk() if isinstance(op, InputOp)]:
        index = place_in(op.varnode.key, how.arguments)
        width = 0 if index is None else read_width(op.result, set())
        if index is not None and width:
            found[index] = max(width, found.get(index, 0))
            narrow_input(op, width)
    return found


def narrow_input(op: InputOp, width: int) -> None:
    """Read only the low `width` bytes of a register; the rest is taken to be zero."""
    space, offset, size = op.varnode.key
    if size <= width:
        return
    made = InputOp.build(
        properties={"varnode": VarnodeAttr.of(space, offset, width)},
        result_types=[int_type(width)],
    )
    wide = compute(OPCODE_NUMBERS["INT_ZEXT"], [made.result], size)
    block = op.parent
    assert block is not None
    block.insert_ops_before([made, wide], op)
    op.result.replace_all_uses_with(wide.result)
    block.erase_op(op)


def passed_width(value: SSAValue, pointer: Key | None, call: Operation) -> int:
    """How wide the floating-point number is that a caller put in a register for `call`,
    whose callee nothing is known of: 0 when what is there is left from other work."""
    web = Web([value], pointer)
    if web.readers(framed=True) or web.stored():
        return 0
    if any(gives_real(leaf) and used_beside(leaf, call) for leaf in web.leaves):
        return 0  # What an earlier call handed back, kept for later.
    return web.width() or (size_of(value) if any(map(plain_number, web.leaves)) else 0)


def plain_number(value: SSAValue) -> bool:
    """Whether a constant's bits are those of a floating-point number somebody would write.
    An address moved through the register is not: its bits are of one next to nothing."""
    known, size = constant(value), size_of(value)
    if known is None or size not in WIDTHS:
        return False
    number = floating.decode(known, size)
    return number is not None and math.isfinite(number) and abs(number) > 1e-37


def used_beside(value: SSAValue, call: Operation) -> bool:
    """Whether anything but `call`, and what only widens or cuts for it, uses a value."""
    return any(
        used_beside(use.operation.results[0], call)
        if name_of_result(use.operation) in ("INT_ZEXT", "SUBPIECE", "COPY")
        else use.operation is not call
        for use in value.uses
    )


def with_real_result(op: Operation, width: int) -> None:
    """Make a call hand back only its floating-point result, `width` bytes wide."""
    assert isinstance(op, ANY_CALL)
    real = op.results[1]
    made = type(op).build(
        operands=[*([op.callee] if isinstance(op, CallIndOp) else []), list(op.arguments)],
        properties={**op.properties, "returns_real": UnitAttr()},
        attributes=dict(op.attributes),
        result_types=[[int_type(width)]],
    )
    block = op.parent
    assert block is not None
    block.insert_op_before(made, op)
    wide = made.results[0]
    if width < size_of(real):
        zext = compute(OPCODE_NUMBERS["INT_ZEXT"], [wide], size_of(real))
        block.insert_op_before(zext, op)
        wide = zext.result
    real.replace_all_uses_with(wide)
    for other in op.results:
        if other.uses:
            lost = UndefOp.build(result_types=[other.type])
            block.insert_op_before(lost, op)
            other.replace_all_uses_with(lost.results[0])
    block.erase_op(op)


def find_real_results(region: Region) -> None:
    """Take a call whose floating-point result alone is read to return one."""
    for op in [op for op in region.walk() if isinstance(op, ANY_CALL)]:
        if len(op.results) < 2 or op.results[0].uses:
            continue
        width = read_width(op.results[1], set())
        if width:
            with_real_result(op, width)


def marked(reals: Sequence[int]) -> dict[str, ArrayAttr[IntAttr]]:
    """The property that says which arguments of a call are floating-point numbers."""
    return {"reals": ArrayAttr([IntAttr(index) for index in reals])} if reals else {}
