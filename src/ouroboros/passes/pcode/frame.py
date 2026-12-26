"""Recovers the stack frame: which stack slots are plain variables and which are
objects in memory.

Every stack address is the stack pointer on entry plus a constant. A slot the
function only ever loads from and stores to directly becomes a variable in
SSA form, like a register. A slot whose address is used any other way, handed
to a call or indexed, stays in memory, and so does everything from it up to
the next such slot or the top of the frame, since whoever holds the address
may reach that far. What stays in memory is named by a `high.var`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence, Set

from xdsl.dialects.builtin import IntAttr
from xdsl.ir import BlockArgument, Operation, Region, SSAValue, Use

from ouroboros.abi.prototypes import WRITES
from ouroboros.analysis.session import Analysis
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    ConstOp,
    InputOp,
    LoadOp,
    ReadOp,
    StoreOp,
    VarnodeAttr,
    WriteOp,
    compute,
    constant,
    size_of,
)
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.graph.cfg_to_scf import predecessors, successor_edges
from ouroboros.passes.pcode.rules import match, name_of
from ouroboros.passes.pcode.ssa import REGISTER, STACK, Key, cover, promote, register_key
from ouroboros.sleigh.types import INT_ADD, OPCODE_NUMBERS

# An object above the return address has no known end.
FAR = 1 << 31
# How long a local array is that compilers begin at an address a register's size divides.
ARRAY = 16
# On x86-64, where the return address and an array of that length begin at such addresses.
CALLED, BOUNDARY = 8, 16
# What moves the stack pointer by a constant, and which way.
MOVES = {INT_ADD: 1, OPCODE_NUMBERS["INT_SUB"]: -1}
# How a loop asks whether its pointer is where it ends.
COMPARED = ("INT_EQUAL", "INT_NOTEQUAL", "INT_LESS", "INT_LESSEQUAL")


def _signed(value: int, size: int) -> int:
    bits = 8 * size
    return value - (1 << bits) if value >> (bits - 1) else value


def stack_addresses(region: Region, pointer: Key) -> dict[SSAValue, int]:
    """Every value that is the entry stack pointer plus a constant, with the constant."""
    found: dict[SSAValue, int] = {}
    for op in region.walk():
        if isinstance(op, InputOp) and op.varnode.key == pointer:
            found[op.result] = 0
            for use in op.result.uses:
                added = (
                    match(use.operation.results[0], "INT_ADD") if use.operation.results else None
                )
                if added is not None and added[0] is op.result:
                    step = constant(added[1])
                    if step is not None:
                        found[use.operation.results[0]] = _signed(step, pointer[2])
    return found


def _is_kept(value: SSAValue, pointer: Key) -> bool:
    """Whether a stored value is a register as the caller left it, or the stack guard."""
    owner = value.owner
    if isinstance(owner, InputOp):
        return owner.varnode.key[0] == REGISTER and owner.varnode.key != pointer
    if isinstance(owner, LoadOp):
        # ponytail: the guard is read through the thread pointer, as on x86 Linux.
        # Other systems keep it in a global, which needs its own recognition.
        sides = match(owner.address, "INT_ADD")
        base = sides[0].owner if sides is not None else None
        # What another slot of the frame holds is no guard.
        return isinstance(base, InputOp) and base.varnode.key != pointer
    return False


def terms_of(value: SSAValue) -> tuple[list[SSAValue], list[int]]:
    """What a sum is of: its terms, and the constants among them."""
    terms, numbers, waiting = [], [], [value]
    while waiting:
        term = waiting.pop()
        known, sides = constant(term), match(term, "INT_ADD")
        if known is not None:
            numbers.append(_signed(known, size_of(term)))
        elif sides is not None:
            waiting += reversed(sides)
        else:
            terms.append(term)
    return terms, numbers


def gather_constants(region: Region, analysis: Analysis) -> bool:
    """Add what is constant in a sum with the stack pointer to that first. The code of
    `rows[i][k]` may add the indices to one address of the frame, and take from that how far
    below it `rows` is. A sum with an address that is used by itself stays as it is, as
    `text + length - 1` is no sum with what lies before `text`. Whether there was one."""
    pointer = register_key(analysis.language, analysis.conventions.stack_pointer)
    assert pointer is not None
    read = [op for op in region.walk() if isinstance(op, InputOp) and op.varnode.key == pointer]
    changed = False
    for entry in (op.result for op in read):
        totals = dict.fromkeys(_sums_with(entry))
        used = [one for one in totals if one is not entry and terms_of(one)[0] == [entry]]
        apart = {total for one in used if not _keeps(one, pointer) for total in _sums_with(one)}
        for total in totals:
            changed |= total not in apart and _gathered(total, entry)
    return changed


def _keeps(address: SSAValue, pointer: Key) -> bool:
    """Whether what the caller left in a register, or the stack guard, is kept there."""
    return any(
        isinstance(use.operation, StoreOp)
        and use.index == 0
        and _is_kept(use.operation.value, pointer)
        for use in address.uses
    )


def _sums_with(value: SSAValue) -> Iterator[SSAValue]:
    """The sums `value` is a term of that something else than another sum reads."""
    readers = [use.operation for use in value.uses]
    sums = [op.results[0] for op in readers if op.results and match(op.results[0], "INT_ADD")]
    for total in dict.fromkeys(sums):
        yield from _sums_with(total)
    if len(sums) < len(readers):
        yield value


def _gathered(total: SSAValue, entry: SSAValue) -> bool:
    """Write a sum with the stack pointer at `entry` as the other terms, and that pointer and
    all the constants together; whether they were apart."""
    terms, numbers = terms_of(total)
    owner = total.owner
    if len(numbers) < 2 or len(terms) < 2 or terms.count(entry) != 1:
        return False
    assert isinstance(owner, Operation) and owner.parent is not None
    size = size_of(total)
    step = ConstOp.of(sum(numbers), size)
    made = [step, compute(INT_ADD, [entry, step.result], size)]
    for term in terms:
        if term is not entry:
            made.append(compute(INT_ADD, [made[-1].results[0], term], size))
    owner.parent.insert_ops_before(made, owner)
    total.replace_all_uses_with(made[-1].results[0])
    _forget(owner)
    return True


def _forget(op: Operation) -> None:
    """Take out a sum that nothing reads any more, and those it was made of."""
    if any(result.uses for result in op.results) or match(op.results[0], "INT_ADD") is None:
        return
    sides = [side.owner for side in op.operands]
    assert op.parent is not None
    op.parent.erase_op(op)
    for side in dict.fromkeys(sides):
        if isinstance(side, Operation) and side.parent is not None:
            _forget(side)


def steps_from(value: SSAValue) -> set[int]:
    """How many bytes one more of each index is that is added to an address, and how far
    a loop moves on what began as that address."""
    found: set[int] = set()
    reached = [value]
    for one in reached:
        totals = [total for total in _sums_with(one) if total is not one]
        steps = [weights(total, one) for total in totals]
        found.update(each[index] for each in steps for index in each if index is not None)
        walks = list(carried(one))
        found.update(step for argument in walks for step in _strides(argument))
        reached += [new for new in dict.fromkeys(totals + walks) if new not in reached]
    return found


def carried(value: SSAValue) -> Iterator[SSAValue]:
    """The arguments of blocks that `value` is handed on as."""
    for block in {use.operation.parent for use in value.uses if use.operation.successors}:
        assert block is not None
        for edge in successor_edges(block):
            pairs = zip(edge.successor.args, edge.operands, strict=True)
            yield from (argument for argument, handed in pairs if handed is value)


def _strides(argument: SSAValue) -> Iterator[int]:
    """What is added to an argument of a block where it is handed on as itself."""
    assert isinstance(argument, BlockArgument)
    for edge in predecessors(argument.block):
        terms, numbers = terms_of(edge.operands[argument.index])
        if terms == [argument] and numbers:
            yield sum(numbers)


def begun(address: SSAValue) -> int:
    """How many bytes from an address on an object goes at the least that is indexed from it:
    `line[i + 80]` is past the first 80 of `line`."""
    totals = [total for total in _sums_with(address) if total is not address]
    return max((weights(total, address).get(None, -1) + 1 for total in totals), default=0)


def weights(value: SSAValue, base: SSAValue, depth: int = 12) -> dict[SSAValue | None, int]:
    """By how much `value` grows with each thing it is worked out from, `base` left out:
    `8 * k + k` by nine with `k`. The number it has besides is that of None."""
    # ponytail: what is deeper than this counts as one thing, which gives too small a step.
    found: dict[SSAValue | None, int] = {}
    known = constant(value)
    if known is not None:
        return {None: _signed(known, size_of(value))}
    if value is base:
        return found
    parts: list[tuple[SSAValue, int]] = []
    if (sides := match(value, "INT_ADD")) is not None:
        parts = [(side, 1) for side in sides]
    elif (sides := match(value, "INT_SUB")) is not None:
        parts = [(sides[0], 1), (sides[1], -1)]
    elif (sides := match(value, "INT_SEXT") or match(value, "INT_ZEXT")) is not None:
        parts = [(sides[0], 1)]
    elif (sides := match(value, "INT_2COMP")) is not None:
        parts = [(sides[0], -1)]
    elif (sides := match(value, "INT_MULT")) and (known := constant(sides[1])) is not None:
        parts = [(sides[0], _signed(known, size_of(value)))]
    if not parts or not depth:
        return {value: 1}
    for part, times in parts:
        for one, step in weights(part, base, depth - 1).items():
            found[one] = found.get(one, 0) + step * times
    return found


def written(address: SSAValue) -> int:
    """How many bytes from an address on the calls it is given to say they may write."""
    found = 0
    for use in address.uses:
        call = use.operation
        name = call.callee.data if isinstance(call, high.CallOp) else ""
        where, size = WRITES.get(name, (-1, 0))
        if use.index == where and size < len(call.operands):
            found = max(found, constant(call.operands[size]) or 0)
    return found


def filled(address: SSAValue) -> int:
    """How many bytes a loop fills that moves on from an address while another number counts
    down, as x86's `rep stos` does."""
    return max((_run(walk, address) for walk in carried(address)), default=0)


def _run(walk: SSAValue, address: SSAValue) -> int:
    """How far `walk`, an argument of a block, moves on from `address` until an argument
    beside it that is counted down is 0."""
    assert isinstance(walk, BlockArgument)
    counts = [one for one in walk.block.args if set(_strides(one)) == {-1}]
    begun = [edge.operands for edge in predecessors(walk.block)]
    begun = [handed for handed in begun if handed[walk.index] is address]
    times = [constant(handed[one.index]) or 0 for handed in begun for one in counts]
    return max([*_strides(walk), 0]) * max(times, default=0)


def whole_objects(
    stops: dict[int, int],
    steps: dict[int, set[int]],
    word: int,
    goes_on: Set[int] = frozenset(),
    boundary: int = 1,
) -> list[tuple[int, int]]:
    """The objects whose addresses are used, by where each starts and may reach to, as
    (start, extent), those that are parts of one object reaching into each other.

    One that is no beginning of an array is the inside of the one before it: `line + 1` is
    of `line`, which begins where its first byte is set. So is one that is counted down from.
    One that an index is added to is two steps of the index long at the least, and goes on to
    where another array can begin: what is before that is a later row of the same table. One
    that the inside of an object follows is of that object, and as long as it. What is known
    to go on with the object before it is in `goes_on`.

    Nor does a long array begin beside a `boundary`, counted from before the return address.
    What an index is added to there is an array, and one of two boundaries is a long one: a
    shorter one may be followed by what fills it up."""
    ends = set(stops.values())
    found, within = [], {}
    for start in sorted(stops, reverse=True):
        stop, taken = within.get(stops[start], stops[start]), steps.get(start, set())
        while stop in stops and taken and (stop % word or stop - start < 2 * max(taken)):
            stop = stops[stop]
        inside = min(taken, default=0) < 0 or (stop - start >= ARRAY and start % word != 0)
        beside = bool(taken) and (start + CALLED) % boundary != 0
        inside |= start in goes_on or (beside and stop - start >= 2 * boundary)
        first = start
        if inside and start in ends:
            first, within[start] = start - 1, stop
        found.append((first, max(stop - first, 1)))
    return found[::-1]


def objects_of(
    stops: dict[int, int],
    addresses: dict[SSAValue, int],
    held: dict[int, int],
    word: int,
    boundary: int = 1,
) -> list[tuple[int, int]]:
    """The objects of the frame: those whose addresses are used, by where each may reach to,
    and with them what is `held` in their memory. A loop that fills memory from right after
    zeros that were stored there goes on with clearing the rest of one array."""
    steps: dict[int, set[int]] = {}
    for value, offset in addresses.items():
        steps[offset] = steps.get(offset, set()) | steps_from(value)
    cleared = {at + held[at] for value, at in addresses.items() if at in held and _cleared(value)}
    goes_on = {at for value, at in addresses.items() if at in cleared and filled(value)}
    return joined([*whole_objects(stops, steps, word, goes_on, boundary), *held.items()])


def _cleared(address: SSAValue) -> bool:
    """Whether a zero is stored at an address."""
    stores = [use.operation for use in address.uses if use.index == 0]
    return any(isinstance(op, StoreOp) and constant(op.value) == 0 for op in stores)


def joined(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Spans of the frame, as (start, extent), made one object where they overlap: an
    object is then as wide as what reaches into it, as an array set by wide stores or
    walked by a pointer is."""
    frame: list[tuple[int, int]] = []
    for start, extent in sorted(spans):
        if frame and start < frame[-1][0] + frame[-1][1]:
            first, size = frame[-1]
            frame[-1] = (first, max(size, start + extent - first))
        else:
            frame.append((start, extent))
    return frame


def added(base: high.VarOp, delta: int, value: SSAValue) -> SSAValue:
    """The address `delta` bytes into an object, worked out where `value`, which it
    takes the place of, was."""
    size = size_of(value)
    offset = ConstOp.of(delta, size)
    total = compute(INT_ADD, [base.result, offset.result], size)
    owner = value.owner
    assert isinstance(owner, Operation) and owner.parent is not None
    owner.parent.insert_ops_before([offset, total], owner)
    return total.result


def end_at(
    made: high.VarOp, addresses: dict[SSAValue, int], ends: Iterable[tuple[Use, int]]
) -> None:
    """Write where the loops end that began in an object as how far that is into it."""
    start = made.offset.data
    for use, began in ends:
        if start <= began < start + made.size.data:
            past = use.operation.operands[use.index]
            use.operation.operands[use.index] = added(made, addresses[past] - start, past)


def name_frame(
    region: Region,
    addresses: dict[SSAValue, int],
    frame: list[tuple[int, int]],
    ends: Sequence[tuple[Use, int]] = (),
) -> None:
    """A `high.var` for each object of the frame, the last first, which every address
    into it is then made from, and where a loop over it ends."""
    entry = region.first_block
    assert entry is not None and entry.first_op is not None
    named = []
    for start, extent in frame:
        properties = {"offset": IntAttr(start), "size": IntAttr(extent)}
        made = high.VarOp.build(properties=properties, result_types=[next(iter(addresses)).type])
        entry.insert_op_before(made, entry.first_op)
        named.append(made)
    # An address that is counted from one object may lie in another.
    for made in named:
        end_at(made, addresses, ends)
    for (start, extent), made in zip(frame, named, strict=True):
        inside = [
            (value, offset - start)
            for value, offset in addresses.items()
            if offset == start or (start < offset < start + extent and value.uses)
        ]
        for value, delta in inside:
            value.replace_all_uses_with(added(made, delta, value) if delta else made.result)


def walked_from(value: SSAValue, addresses: dict[SSAValue, int]) -> int | None:
    """Where in the frame a pointer began that a loop moves on by constants. None when it
    may have begun in more than one place, or outside the frame."""
    began: set[int | None] = set()
    reached = [value]
    for one in reached:
        terms, _ = terms_of(one)
        if one in addresses:
            began.add(addresses[one])
        elif isinstance(one, BlockArgument):
            coming = [edge.operands[one.index] for edge in predecessors(one.block)]
            reached += [new for new in dict.fromkeys(coming) if new not in reached]
        elif len(terms) == 1 and terms[0] is not one:
            reached += [new for new in terms if new not in reached]
        else:
            return None
    return began.pop() if len(began) == 1 else None


def is_walked_down(address: SSAValue) -> bool:
    """Whether a loop begins at an address and only ever moves back from there: `*--p`."""
    walks = [set(_strides(argument)) for argument in carried(address)]
    return any(walk and max(walk) < 0 for walk in walks)


def depth(analysis: Analysis, entry: int) -> int:
    """How far below where it was on entry a function first puts the stack pointer: what its
    first block takes from it."""
    program = analysis.program
    (stop,) = program.execute("SELECT max(stop) FROM blocks WHERE start = ?", (entry,)).fetchone()
    pointer = analysis.language.register(analysis.conventions.stack_pointer)
    return sum(
        MOVES[number] * _signed(inputs[1].offset, inputs[1].size)
        for row in program.instructions(entry, stop or entry)
        for number, output, inputs in analysis.pcode(row.address)[1]
        if number in MOVES and output == inputs[0] == pointer and not inputs[1].space
    )


class Slots:
    """What a function does with the slots of its stack frame."""

    def __init__(
        self, region: Region, pointer: Key, kept: set[int], used: Set[int] = frozenset()
    ) -> None:
        self.addresses = stack_addresses(region, pointer)
        # Offsets loaded from or stored to directly, with the widest access of each.
        self.direct: dict[int, int] = {}
        self.escaped: set[int] = set()
        # The uses of an address that only say where a loop over an object before it ends,
        # with where that loop began.
        self.ends: list[tuple[Use, int]] = []
        loaded: dict[int, int] = {}
        taken: list[tuple[Use, int]] = []
        for use, offset in self.uses():
            op = use.operation
            if isinstance(op, LoadOp) and use.index == 0:
                self.direct[offset] = max(self.direct.get(offset, 0), size_of(op.result))
                loaded[offset] = max(loaded.get(offset, 0), size_of(op.result))
            elif isinstance(op, StoreOp) and use.index == 0:
                self.direct[offset] = max(self.direct.get(offset, 0), size_of(op.value))
            elif (began := self.ended(use, offset)) is not None:
                self.ends.append((use, began))
            elif not (op.results and op.results[0] in self.addresses):
                taken.append((use, offset))
        # Where each slot ends that is loaded from or stored to directly, or was.
        self.used = used | {at + size for at, size in self.direct.items()}
        # Where the caller's registers and the stack guard are kept, no object of
        # the function's own reaches: the compiler puts them above the locals.
        self.kept = kept | {at for value, at in self.addresses.items() if _keeps(value, pointer)}
        # How far the loops go that begin at an address.
        self.walked: dict[int, int] = {}
        for use, began in self.ends:
            end = self.addresses[use.operation.operands[use.index]]
            self.walked[began] = max(self.walked.get(began, end), end)
        self.escaped, before = self.before_objects(taken, loaded)
        self.ends += before
        self.ordered = sorted(self.escaped | self.kept | set(self.walked.values()))

    def before_objects(
        self, taken: list[tuple[Use, int]], loaded: dict[int, int]
    ) -> tuple[set[int], list[tuple[Use, int]]]:
        """Where the objects are whose addresses are taken, and the uses of the address one
        byte before one, with where that is: `p = line - 1`. It is of that object and not of
        the one it lies in, where that is a number, which is read whole."""
        places = {at for _, at in taken}
        before = {
            at
            for at in places - self.direct.keys()
            if at + 1 in places and any(start < at < start + size for start, size in loaded.items())
        }
        return places - before, [(use, at + 1) for use, at in taken if at in before]

    def ended(self, use: Use, offset: int) -> int | None:
        """Where a loop began that goes on until its pointer is the address of a use: what
        is past the end of an array is the address of nothing."""
        op = use.operation
        if not op.results or name_of(op.results[0]) not in COMPARED:
            return None
        began = walked_from(op.operands[1 - use.index], self.addresses)
        return began if began is not None and began < offset else None

    def uses(self) -> list[tuple[Use, int]]:
        """Each use of an address in the frame, with where that is."""
        return [(use, at) for value, at in self.addresses.items() for use in value.uses]

    def reach(self, offset: int) -> int:
        """Where the object whose address escaped at `offset` may extend to."""
        return self.next_of(self.ordered, offset)

    def next_of(self, offsets: list[int], offset: int) -> int:
        """The first of `offsets`, which are in order, after `offset`, or where the frame's own
        part of the stack ends."""
        later = [other for other in offsets if other > offset]
        return later[0] if later else (0 if offset < 0 else FAR)

    def in_memory(self, offset: int, size: int) -> bool:
        return any(
            start < offset + size and offset < self.reach(start) for start in sorted(self.escaped)
        )

    def objects(self, word: int, boundary: int = 1) -> list[tuple[int, int]]:
        """What is left in memory, once `into_variables` is done."""
        held = {at: size for at, size in self.direct.items() if self.in_memory(at, size)}
        stops = {at: self.reach(at) for at in self.escaped}
        # What a call or a loop may write, or an index begins past, is of one object, as far
        # as to what is kept for the caller.
        kept = sorted(self.kept)
        for value, at in self.addresses.items():
            if at in stops:
                size = max(written(value), filled(value), begun(value))
                end = max(at + size, self.walked.get(at, at))
                stops[at] = max(stops[at], min(end, self.next_of(kept, at)))
        return objects_of(stops, self.addresses, held, word, boundary)

    def from_their_starts(
        self, frame: list[tuple[int, int]], lowest: Callable[[], int]
    ) -> list[tuple[int, int]]:
        """The objects of the frame, with one that a loop fills from its end made as long as
        there is room for before that: nothing else says where `text` begins in
        `p = text + 80`. The frame goes down to `lowest`."""
        down = {at for value, at in self.addresses.items() if is_walked_down(value)}
        found = []
        for start, extent in frame:
            first = start
            if start in down:
                below = [end for end in self.used if end <= start]
                first = max(below) if below else min(lowest(), start)
            found.append((first, extent + start - first))
        return found


def into_variables(region: Region, slots: Slots, bigendian: bool) -> None:
    """Make variables of the slots nothing else can reach."""
    for use, offset in slots.uses():
        op = use.operation
        if not isinstance(op, LoadOp | StoreOp) or use.index != 0:
            continue
        size = size_of(op.result if isinstance(op, LoadOp) else op.value)
        if slots.in_memory(offset, size):
            continue
        where = {"varnode": VarnodeAttr.of(STACK, offset, size)}
        block = op.parent
        assert block is not None
        if isinstance(op, LoadOp):
            made: Operation = ReadOp.build(properties=where, result_types=[op.result.type])
            op.result.replace_all_uses_with(made.results[0])
        else:
            made = WriteOp.build(operands=[op.value], properties=where)
        block.insert_op_before(made, op)
        block.erase_op(op)
    promote(region, cover(region, lambda space: space == STACK, bigendian))


def recover_frame(
    region: Region, context: FunctionContext, simplify: Callable[[Region], object]
) -> None:
    analysis = context.analysis
    pointer = register_key(analysis.language, analysis.conventions.stack_pointer)
    assert pointer is not None
    if gather_constants(region, analysis):
        simplify(region)
    slots = Slots(region, pointer, set())
    into_variables(region, slots, analysis.language.default_space.bigendian)
    # An address may have been kept in such a slot before the last was added to it.
    if gather_constants(region, analysis):
        simplify(region)
        slots = Slots(region, pointer, slots.kept, slots.used)
        into_variables(region, slots, analysis.language.default_space.bigendian)
    called = analysis.conventions.default.extra_pop == CALLED == pointer[2]
    frame = slots.objects(pointer[2], BOUNDARY if called else 1)
    frame = slots.from_their_starts(frame, lambda: depth(analysis, context.entry))
    name_frame(region, slots.addresses, frame, slots.ends)
    context.notes["frame"] = frame
