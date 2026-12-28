"""Says what the addresses in a function are addresses of.

A constant that is the address of something the program names becomes a
`high.symbol`, and a string constant handed to a call carries its text. An
address worked out as a base plus a scaled index becomes a `high.array_index`,
and a base plus a constant a `high.field_access`, so that the printer can
write `p[i]` and a field where the machine did sums.

An address of data is counted from the start of the object it is in, as
`analysis/objects.py` lays them out, and what is read or written across the end
of one object is read or written in pieces, one from each: nothing is then left
that only works while the objects lie in memory as they did in the program.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Set
from dataclasses import dataclass, field
from typing import Any, cast

from xdsl.dialects import func
from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, BlockArgument, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros._ouro import evaluate
from ouroboros.abi.libraries import library_function
from ouroboros.analysis.objects import NEAR, PAGE, Object, counted_from, ended_at, object_at
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_pass
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    CallIndOp,
    CallOp,
    Compute,
    ConstOp,
    InputOp,
    LoadOp,
    ReturnOp,
    StoreOp,
    VarnodeAttr,
    compute,
    constant,
    fits,
    int_type,
    size_of,
)
from ouroboros.passes.context import FunctionContext, body_of, ops_of
from ouroboros.passes.graph.edges import predecessors, successor_edges
from ouroboros.passes.pcode.prototype import by_header, c_string
from ouroboros.passes.pcode.rules import match, name_of
from ouroboros.passes.pcode.simplify import simplify
from ouroboros.passes.pcode.structures import recover_structures, scaled
from ouroboros.sleigh.types import INT_ADD, OPCODE_NUMBERS

INT_SUB = OPCODE_NUMBERS["INT_SUB"]
PIECE, SUBPIECE = OPCODE_NUMBERS["PIECE"], OPCODE_NUMBERS["SUBPIECE"]
# A constant offset past this is not taken for a field of anything.
FARTHEST_FIELD = 1 << 16


def carried(value: SSAValue) -> Iterator[SSAValue]:
    """The arguments of blocks that `value` is handed on as."""
    for block in {use.operation.parent for use in value.uses if use.operation.successors}:
        assert block is not None
        for edge in successor_edges(block):
            pairs = zip(edge.successor.args, edge.operands, strict=True)
            yield from (argument for argument, handed in pairs if handed is value)


def readable(text: str) -> bool:
    """Whether `text` reads as text: all of it printable, but for line breaks and tabs."""
    return all(char.isprintable() or char in "\n\t" for char in text)


# Bytes that read as text of at least so many letters are no number in a table.
SURELY_TEXT = 4
# From here on a number that lies in an object the function makes an address in is one as well.
# Below it, where only the programs of small machines lie, it may be a count of something.
SURELY_PLACED = 1 << 16
# How many bytes into an object nothing but reading or writing there makes a number an address.
FAR_IN = 1 << 20


@dataclass(slots=True)
class Addresses:
    """What the addresses in one function are addresses of."""

    program: ProgramDB

    # The object of the program that holds an address.
    object_at: Callable[[int], Object | None] = lambda _: None
    # The object that begins right after an address an index is added to, if it is one of it.
    counted_from: Callable[[int, int, bool], Object | None] = lambda _, step, by_letter: None
    # The array that ends right at an address, where nothing else is.
    ended_at: Callable[[int], Object | None] = lambda _: None
    # Whether a number in the program's memory is always an address there. C source is laid
    # out where no program counts to.
    surely: bool = False
    # The addresses of data the function's instructions make or reach, and the pages an
    # instruction makes the address of for another to add to.
    made: set[int] = field(default_factory=set)
    pages: set[int] = field(default_factory=set)
    # Those made that are in the function no more, but as part of some other number.
    merged: set[int] = field(default_factory=set)

    @classmethod
    def of(cls, analysis: Analysis, entry: int) -> Addresses:
        """Those of the function at `entry`."""
        program = analysis.program
        surely = analysis.frontend == "c"
        found = cls(program, lambda address: object_at(analysis, address), surely=surely)
        if not surely:
            found.ended_at = lambda address: ended_at(analysis, address)
            found.counted_from = lambda address, step, by_letter: counted_from(
                analysis, address, step, found.made, found.merged, by_letter
            )
        moves = bool(program.meta("base")) and program.meta("format") == "elf"
        for source, target in program.execute(
            "SELECT x.source, x.target FROM blocks b JOIN xrefs x ON x.source >= b.start"
            " AND x.source < b.stop WHERE b.function = ? AND x.kind = 'data'",
            (entry,),
        ).fetchall():
            # A program that can be put anywhere works its addresses out from where it is.
            # One written in the instruction itself is a number that happens to be one, as is
            # one that would be this far into an object: `33333331` is in a long enough array.
            whole = None if moves else found.object_at(target)
            number = moves or (whole is not None and target - whole.address >= FAR_IN)
            if not number or not _is_written(program, source, target):
                found.made.add(target)
        for (source,) in program.execute(
            "SELECT i.address FROM blocks b JOIN instructions i ON i.address >= b.start"
            " AND i.address < b.stop WHERE b.function = ? AND i.text LIKE 'adrp %'",
            (entry,),
        ).fetchall():
            found.pages |= {inputs[0].offset for _, _, inputs in analysis.pcode(source)[1]}
        return found

    def is_made(self, address: int) -> bool:
        """Whether a number is an address because the function's code makes it as one. C source
        says itself which numbers are, and they are all those of something it has."""
        if self.surely:
            return self.is_inside(address)
        # The end of the program's memory is no reference: there is nothing there to refer to.
        ends = self.program.segment_at(address) is None and self.ended_at(address) is not None
        return ends or address in self.made or address & ~PAGE in self.pages

    def of_low_half(self, low: int, size: int) -> int:
        """The address of something C source has whose lowest `size` bytes are these, or else
        these: how many places apart two addresses are is often read as an `int`."""
        cut = 8 * size
        tops = {one.start >> cut for one in self.program.segments()} if self.surely else set()
        found = [whole for top in tops if self.is_inside(whole := top << cut | low)]
        return found[0] if len(found) == 1 else low

    def nearest_merged(self, address: int) -> int | None:
        """The address the code makes that a number was worked out from: `p + 4 - a` is held
        as `p` less what lies before `a`."""
        near = [one for one in self.merged if abs(one - address) <= NEAR]
        if not near and address >= SURELY_PLACED:
            # The address is used by itself as well.
            whole = self.object_at(address)
            homes = {one: self.object_at(one) for one in self.made}
            near = [
                one
                for one, home in homes.items()
                if home is not None and (home == whole or abs(one - address) <= NEAR)
            ]
        return min(near, key=lambda one: abs(one - address), default=None)

    def is_moved(self, address: int) -> bool:
        """Whether a number lies in an object after an address the function's code makes in it:
        `a[i].x` adds up the index, `a` and how far `x` is into an element."""
        whole = self.object_at(address)
        return whole is not None and any(whole.address <= one < address for one in self.made)

    def is_inside(self, address: int) -> bool:
        """Whether the program has memory at an address, or an object the address is beside."""
        if self.program.segment_at(address) is not None:
            return True
        found = self.object_at(address) if self.surely else self.ended_at(address)
        return found is not None

    def text(self, address: int, named: bool, surely: bool = False) -> str | None:
        """The string constant at `address`: what a call may be handed, or memory made to
        point at. Text that can be written over is an object like any other. `surely` is
        for where nothing but text can be."""
        segment = self.program.segment_at(address)
        if segment is None or segment.writable:
            return None
        text = self.program.string_at(address)
        if text is None and not named and not segment.executable:
            # Unnamed read-only bytes that read as text are taken for a string.
            found = c_string(self.program, address)
            whole = surely or (found and self.is_whole(address, len(found)))
            if found is not None and whole and readable(found):
                text = found
        # Where nothing but text can be, it is read as far as to the zero that ends it.
        return text if surely or text is None else self.all_of(address, text)

    def all_of(self, address: int, text: str) -> str:
        """The text at `address` and those that follow it in its object, a zero after each, up
        to the first thing something refers to: a program that has a use for a text nothing
        refers to reaches it from the one before."""
        whole = self.object_at(address)
        # Only code for x86 is sure to hold each address it refers to in one piece.
        if whole is None or not str(self.program.meta("language")).startswith("x86"):
            return text
        size = self.program.filled(address, whole.stop - address)
        held = self.program.read(address, size).rstrip(b"\0")
        first, *others = held.split(b"\0")
        if first != text.encode():
            return text
        texts, at = [text], address
        for other in others:
            at += len(texts[-1]) + 1
            letters = other.decode("latin-1")
            if not (letters.isascii() and letters and readable(letters)) or self.is_named(at):
                break
            texts.append(letters)
        return "\0".join(texts)

    def is_named(self, address: int) -> bool:
        """Whether code refers to an address, or some data may be a pointer to it."""
        # ponytail: looks through all the data for each text that follows another; keep the
        # pointers of the data in a set if a program of many such texts gets slow.
        written = (address & 0xFFFFFFFF).to_bytes(4, "little")
        return any(True for _ in self.program.xrefs_to(address)) or any(
            written in self.program.read(one.start, one.file_size)
            for one in self.program.segments()
            if not one.executable
        )

    def is_whole(self, address: int, length: int) -> bool:
        """Whether nothing but more text follows text of that length at `address`, so that it
        is not the start of a table: a small number reads as text of a letter or two."""
        whole = self.object_at(address) if length < SURELY_TEXT else None
        if whole is None:
            return True
        size = self.program.filled(address, whole.stop - address)
        rest = self.program.read(address, size)[length + 1 :]
        following = rest.partition(b"\0")[0]
        if not following:
            return not any(rest)
        return following.isascii() and readable(following.decode())

    def symbol(
        self, value: SSAValue, with_text: bool, surely: bool = False
    ) -> high.SymbolOp | None:
        """A `high.symbol` for a constant that is an address in the program. A number that is
        not known to be one is taken for it only where it is read or written through."""
        address = constant(value)
        if address is None or not self.is_inside(address):
            return None
        name = self.program.name_at(address)
        text = self.text(address, name is not None, surely) if with_text else None
        unnamed = name is None and text is None and with_text and not self.is_made(address)
        # `"text" + 1` may be worked out before it is handed over.
        if unnamed and (address < SURELY_PLACED or not self.is_moved(address)):
            return None
        if text is not None:
            given = StringAttr(name or f"s_{address:08x}")
            properties = {"symbol": given, "text": StringAttr(text)}
        else:
            properties = {"symbol": StringAttr(name or f"DAT_{address:08x}")}
            whole = self.beside(address) or self.object_at(address)
            if whole is not None and self.program.function_at(address) is None:
                properties = self.part(whole, address)
        return high.SymbolOp.build(
            properties={"address": IntAttr(address), **properties}, result_types=[value.type]
        )

    def beside(self, address: int) -> Object | None:
        """The object that ends right at an address which is in none, or begins right after it:
        `line + 80` or `line - 1`. Memory that is only read may hold a constant there that
        nothing names."""
        segment = self.program.segment_at(address)
        if not self.is_made(address):
            return None
        if (whole := self.ended_at(address)) is not None:
            return whole
        if segment is None or not segment.writable:
            return None
        whole = self.object_at(address)
        if whole is not None and self.program.name_at(whole.address) is not None:
            return None
        return self.counted_from(address, 1, False)

    @staticmethod
    def part(whole: Object, address: int) -> dict[str, Attribute]:
        """What a `high.symbol` says of an address in the object `whole`, or at its end."""
        return {
            "symbol": StringAttr(whole.name),
            "offset": IntAttr(address - whole.address),
            "size": IntAttr(whole.size),
        }

    def worked_out(self, value: SSAValue, width: int) -> Operation | None:
        """What an address that is about to be read or written through stands for."""
        if isinstance(value.owner, ConstOp):
            return self.symbol(value, False)
        sides = match(value, "INT_ADD")
        if sides is None:
            return None
        for base, other in (sides, reversed(sides)):
            found = scaled(other)
            if found is not None and found[1] == width:
                return high.ArrayIndexOp.build(
                    operands=[base, found[0]],
                    properties={"scale": IntAttr(width)},
                    result_types=[value.type],
                )
        offset = constant(sides[1])
        framed = isinstance(sides[0].owner, high.VarOp)
        if offset is None or not 0 < offset < FARTHEST_FIELD or framed:
            return None
        return high.FieldAccessOp.build(
            operands=[sides[0]], properties={"offset": IntAttr(offset)}, result_types=[value.type]
        )


def _is_written(program: ProgramDB, source: int, target: int) -> bool:
    """Whether the instruction at `source` holds the number `target` itself."""
    row = program.instruction_at(source)
    held = b"" if row is None else program.read(source, row.length)
    return (target & 0xFFFFFFFF).to_bytes(4, "little") in held


def _replace(op: Operation, index: int, made: Operation | None) -> bool:
    if made is None:
        return False
    old = op.operands[index]
    # What branches hand on stays one value, or a loop would count with two that are alike.
    place = old.owner if op.successors else op
    assert isinstance(place, Operation) and place.parent is not None
    place.parent.insert_op_before(made, place)
    op.operands[index] = made.results[0]
    if op.successors:
        old.replace_uses_with_if(made.results[0], lambda use: bool(use.operation.successors))
    return True


# The operations that read an address or are handed one.
_TAKES_AN_ADDRESS = fits(LoadOp, StoreOp, CallOp, CallIndOp, high.CallOp)


def through_pointers(region: Region, pointer: int) -> None:
    """Call an address no function was found at as the memory that is there: a program may
    write code to it before it calls it."""
    for op in ops_of(region):
        if isinstance(op, CallOp):
            target = ConstOp.of(op.target.data, pointer)
            made = CallIndOp.build(
                operands=[target.result, list(op.arguments)],
                properties={name: held for name, held in op.properties.items() if name != "target"},
                attributes=dict(op.attributes),
                result_types=[[result.type for result in op.results]],
            )
            Rewriter.replace_op(op, [target, made], list(made.results))


def is_letter(value: SSAValue, seen: Set[SSAValue] = frozenset()) -> bool:
    """Whether a value is one byte, made as wide as an address, whichever way it came."""
    if value in seen or size_of(value) == 1:
        return True
    if isinstance(value, BlockArgument):
        handed = [edge.operands[value.index] for edge in predecessors(value.block)]
        return bool(handed) and all(is_letter(one, {*seen, value}) for one in handed)
    inner = match(value, "INT_SEXT") or match(value, "INT_ZEXT")
    known = constant(value)
    return is_letter(inner[0], seen) if inner else known is not None and known >> 7 == 0


def width_reached(address: SSAValue) -> int:
    """How many bytes are read or written wherever a value is the address of that, or 0 where
    it is something else as well or the widths differ."""
    widths = set()
    for use in address.uses:
        op, width = use.operation, 0
        if isinstance(op, LoadOp):
            width = size_of(op.result)
        elif isinstance(op, StoreOp) and use.index == 0:
            width = size_of(op.value)
        widths.add(width)
    return widths.pop() if len(widths) == 1 else 0


def last_piece(op: Compute, known: Addresses, begun: Set[tuple[SSAValue, int]]) -> Object | None:
    """The object whose first `i + n` bytes end with what is reached at `i + n` past the address
    in `op`: the last 8 of `memset(a + i, 0, n)` are written at `a - 8 + i + n`. The function
    has to add `i` to the start of `a` as well, as whatever ends right before `a` is no array
    of one item that takes two indexes."""
    address = cast(int, constant(op.operands[1]))
    use = op.result.get_unique_use()
    total, indexes = op.result, [op.operands[0], *(match(op.operands[0], "INT_ADD") or ())]
    if use is not None and isinstance(use.operation, Compute):
        total = use.operation.result if match(use.operation.result, "INT_ADD") else total
    start = address + width_reached(total)
    if start == address or not any((index, start) in begun for index in indexes):
        return None
    whole = known.object_at(start)
    return whole if whole is not None and whole.address == start else None


def item_counted(offset: SSAValue) -> tuple[SSAValue, int | None]:
    """The index in how far something is into an array, and how many bytes each item takes:
    those of 2, 4, 8 or 16 are counted with a shift as well. None is for no known number."""
    if times := match(offset, "INT_MULT"):
        return times[0], constant(times[1])
    if shifted := match(offset, "INT_LEFT"):
        bits = constant(shifted[1])
        return shifted[0], None if bits is None else 1 << min(bits, 31)
    return offset, 1


def name_bases(region: Region, known: Addresses, pointer: int) -> bool:
    """Name each address an index is added to that lies right before an object it is one of."""
    changed = False
    sums = [
        op.operands
        for op in ops_of(region)
        if isinstance(op, Compute) and name_of(op.result) == "INT_ADD"
    ]
    begun = {(index, start) for index, by in sums if (start := constant(by)) is not None}
    known.merged = known.made - {
        constant(op.result) for op in ops_of(region) if isinstance(op, ConstOp)
    }
    for op in ops_of(region):
        if not isinstance(op, Compute) or name_of(op.result) != "INT_ADD":
            continue
        address = constant(op.operands[1])
        if address is None or size_of(op.result) != pointer or constant(op.operands[0]):
            continue
        count, step = item_counted(op.operands[0])
        # What is counted down from an address is before it.
        if step is None or step >> 31 or match(op.operands[0], "INT_2COMP"):
            continue
        whole = known.counted_from(address, step, is_letter(count)) or last_piece(op, known, begun)
        if whole is not None:
            named = high.SymbolOp.build(
                properties={"address": IntAttr(address), **known.part(whole, address)},
                result_types=[op.result.type],
            )
            changed |= _replace(op, 1, named)
    return changed


def recover_types(region: Region, known: Addresses) -> bool:
    changed = False
    for op in ops_of(region):
        if not _TAKES_AN_ADDRESS(type(op)):
            continue
        if isinstance(op, LoadOp):
            changed |= _replace(op, 0, known.worked_out(op.address, size_of(op.result)))
        elif isinstance(op, StoreOp):
            changed |= _replace(op, 0, known.worked_out(op.address, size_of(op.value)))
            changed |= _replace(op, 1, known.symbol(op.value, True))
        elif isinstance(op, CallOp | CallIndOp | high.CallOp):
            texts = texts_taken(op, known.program)
            for index, value in enumerate(op.operands):
                changed |= _replace(op, index, known.symbol(value, True, index in texts))
    return changed


def texts_taken(op: Operation, program: ProgramDB) -> set[int]:
    """Which arguments of a call its header says are text the callee reads."""
    named = isinstance(op, high.CallOp)
    described = library_function(program, op.callee.data) if named else None
    taken = () if described is None else described.parameters
    return {index for index, (kind, _) in enumerate(taken) if kind == "const char *"}


def split_accesses(region: Region, known: Addresses, bigendian: bool) -> bool:
    """Read and write in halves what lies across the end of an object, and write a number of
    more than 64 bits that way too, for which C has no constant."""
    changed = False
    work: list[Operation] = ops_of(region)
    while work:
        op = work.pop()
        if not isinstance(op, LoadOp | StoreOp):
            continue
        value = op.result if isinstance(op, LoadOp) else op.value
        width, address = size_of(value), constant(op.address)
        whole = None if address is None else known.object_at(address)
        across = whole is not None and address is not None and address + width > whole.stop
        wide = width > 8 and constant(value) is not None
        if width > 1 and width & (width - 1) == 0 and (across or wide):
            work += _in_halves(op, width // 2, bigendian)
            changed = True
    return changed


def _in_halves(op: LoadOp | StoreOp, half: int, bigendian: bool) -> list[Operation]:
    """Put two reads or writes of `half` bytes in the place of `op`, and give them."""
    block = op.parent_block()
    assert block is not None
    made = _moved(op.address, half)
    places = [op.address, made[-1].results[0]]
    if bigendian:
        places.reverse()
    halves: list[Operation] = []
    if isinstance(op, LoadOp):
        halves += [LoadOp.of(place, half) for place in places]
        joined = compute(PIECE, [halves[1].results[0], halves[0].results[0]], 2 * half)
        op.result.replace_all_uses_with(joined.result)
        made += [*halves, joined]
    else:
        for place, start in zip(places, (0, half), strict=True):
            made += _part(op.value, start, half)
            halves.append(StoreOp.of(place, made[-1].results[0]))
            made.append(halves[-1])
    block.insert_ops_before(made, op)
    block.erase_op(op)
    return halves


def _moved(address: SSAValue, by: int) -> list[Operation]:
    """The operations that work out an address `by` bytes past another; the last gives it."""
    known = constant(address)
    if known is not None:
        return [ConstOp.of(known + by, size_of(address))]
    sides = match(address, "INT_ADD")
    if sides is not None and (moved := constant(sides[1])) is not None:
        address, by = sides[0], moved + by
    step = ConstOp.of(by, size_of(address))
    return [step, compute(INT_ADD, [address, step.result], size_of(address))]


def _part(value: SSAValue, start: int, width: int) -> list[Operation]:
    """The operations that cut `width` bytes out of a number from its byte `start` on; the
    last gives them."""
    number = constant(value)
    if number is not None:
        return [ConstOp.of(number >> (8 * start), width)]
    skipped = ConstOp.of(start, 4)
    return [skipped, compute(SUBPIECE, [value, skipped.result], width)]


_COMPARES = frozenset({"INT_EQUAL", "INT_NOTEQUAL", "INT_LESS", "INT_LESSEQUAL"})
# Operations that tell where one address is from another.
_PLACES = _COMPARES | {"INT_SUB"}


def name_addresses(region: Region, known: Addresses, pointer: int) -> bool:
    """Name the addresses of data that are kept, compared or counted from. An address that
    ends a walk over an object is counted from that object, whose end it is, and not from
    whatever lies after it."""
    changed = False
    ends: list[tuple[Operation, int]] = []
    for op in ops_of(region):
        held = [
            index
            for index, value in enumerate(op.operands)
            if constant(value) is not None and size_of(value) == pointer
        ]
        if isinstance(op, Compute) and name_of(op.result) in _COMPARES:
            ends += [(op, index) for index in held]
            continue
        for index in held:
            changed |= _replace(op, index, _kept(op, index, known))
    for op, index in ends:
        changed |= _replace(op, index, _end(op, index, known))
    for op in ops_of(region):
        changed |= isinstance(op, Compute) and _less_an_address(op, known, pointer)
    _placed(region, known)
    return changed


def _kept(op: Operation, index: int, known: Addresses) -> Operation | None:
    """The name of an address that an operation is given and does not compare. One that the
    code works out from an address it makes in the same object is known by what is done with
    it: it is added to, or a loop walks on from there."""
    value = op.operands[index]
    address = constant(value)
    if address is None:
        return None  # Another branch hands it on as well, and it has its name.
    summed = isinstance(op, high.ArrayIndexOp | LoadOp | StoreOp)
    added = isinstance(op, Compute) and name_of(op.result) == "INT_ADD"
    if (summed and index == 0) or known.is_made(address):
        return known.symbol(value, not summed and not added)
    if not known.is_moved(address) or not (added or (op.successors and _is_walked(value))):
        return None
    return known.symbol(value, False)


def _is_walked(value: SSAValue) -> bool:
    """Whether a loop that begins at a number reads or writes through what it walks with."""
    reached = list(dict.fromkeys(carried(value)))
    for one in reached:
        if any(isinstance(use.operation, LoadOp | StoreOp) and not use.index for use in one.uses):
            return True
        reached += [new for new in dict.fromkeys(carried(one)) if new not in reached]
    return False


def _placed(region: Region, known: Addresses) -> None:
    """Write the texts of one object as addresses in it where another address is taken from
    one of them, or is compared with one: a string written twice may be in two places."""
    symbols: dict[Object | None, list[high.SymbolOp]] = {}
    for op in ops_of(region):
        if isinstance(op, high.SymbolOp):
            symbols.setdefault(_home(op, known), []).append(op)
    for whole, ops in symbols.items():
        if whole is None or len(ops) < 2 or not any(map(_is_placed, ops)):
            continue
        for op in ops:
            _as_part(op, whole, known)


def _is_placed(op: high.SymbolOp) -> bool:
    """Whether something tells where an address is from another."""
    users = [use.operation for use in op.result.uses]
    return any(isinstance(user, Compute) and name_of(user.result) in _PLACES for user in users)


def _home(op: high.SymbolOp, known: Addresses) -> Object | None:
    """The object an address is counted from, which may lie beside it."""
    offset = 0 if op.offset is None else op.offset.data
    return known.object_at(op.address.data - offset)


def _as_part(op: high.SymbolOp, whole: Object, known: Addresses) -> None:
    """Make a symbol the address in an object, and no string of its own."""
    for attr in ("text", "symbol", "offset", "size"):
        op.properties.pop(attr, None)
    op.properties |= known.part(whole, op.address.data)


def _less_an_address(op: Compute, known: Addresses, pointer: int) -> bool:
    """Write a sum with an address below zero, which is how the address taken from another is
    held, as the difference again, with the address named. Only the low half of both may be
    summed, where no more of the difference is read. Whether `op` is one."""
    sides = match(op.result, "INT_ADD")
    step = None if sides is None else constant(sides[1])
    if sides is None or step is None:
        return False
    size = size_of(op.result)
    whole = (sides[0], None) if size == pointer else match(sides[0], "SUBPIECE")
    if whole is None or size_of(whole[0]) != pointer or (whole[1] and constant(whole[1])):
        return size == pointer // 2 and _less_a_low_half(op, known, pointer)
    address = -step % (1 << 8 * size)
    if size != pointer:
        address = known.of_low_half(address, size)
    taken = address if known.is_made(address) else known.nearest_merged(address)
    if known.is_made(step) or taken is None:
        return False
    start = _measured_from(whole[0], taken, known)
    named = known.symbol(ConstOp.of(start, pointer).result, False)
    if named is None:
        return False
    made: list[Operation] = [named, compute(INT_SUB, [whole[0], named.result], pointer)]
    if start != address:
        step = ConstOp.of(start - address, pointer)
        made += [step, compute(INT_ADD, [made[-1].results[0], step.result], pointer)]
    if size != pointer:
        made += _part(made[-1].results[0], 0, size)
    Rewriter.replace_op(op, made)
    return True


def _less_a_low_half(op: Compute, known: Addresses, pointer: int) -> bool:
    """The same of a longer sum of halves: `(int)p - n - (int)a`."""
    rest, step = op.inputs
    size = size_of(op.result)
    address = -cast(int, constant(step)) % (1 << 8 * size)
    taken = known.nearest_merged(address) if address >= SURELY_PLACED else None
    named = None if taken is None else known.symbol(ConstOp.of(taken, pointer).result, False)
    if named is None or known.surely or taken is None:
        return False
    made: list[Operation] = [named, *_part(named.result, 0, size)]
    made.append(compute(INT_SUB, [rest, made[-1].results[0]], size))
    by = ConstOp.of(taken - address, size)
    made += [by, compute(INT_ADD, [made[-1].results[0], by.result], size)]
    Rewriter.replace_op(op, made)
    return True


def _measured_from(value: SSAValue, address: int, known: Addresses) -> int:
    """What to take from a value instead of an address: the start of the object the value is
    counted from, where the address is in none or in another, as `p - (text - 1)` is as much
    as `p - text + 1`."""
    homes = {_home(symbol, known) for symbol in _walked(value)}
    home = homes.pop() if len(homes) == 1 else None
    return address if home is None or home == known.object_at(address) else home.address


def _end(op: Operation, index: int, known: Addresses) -> Operation | None:
    """The name of an address something is compared with: as the end of the object the other
    side is counted from, where it is that."""
    value = op.operands[index]
    address = constant(value)
    assert address is not None
    made = known.symbol(value, True) if known.is_made(address) else None
    whole = _passed(op.operands[1 - index], address, known) or known.object_at(address - 1)
    if whole is None:
        return made
    for other in _walked(op.operands[1 - index]):
        if _home(other, known) != whole:
            continue
        # The start and the end are of one thing, so neither is a string of its own.
        _as_part(other, whole, known)
        made = high.SymbolOp.build(
            properties={"address": IntAttr(address), **known.part(whole, address)},
            result_types=[value.type],
        )
    return made


def _passed(value: SSAValue, address: int, known: Addresses) -> Object | None:
    """The object that begins a few bytes after an address, where the value compared with it is
    only ever counted from that object: a walk down an array ends before its start."""
    homes: set[Object | None] = set()
    seen: set[SSAValue] = set()
    work = [value]
    while work:
        value = work.pop()
        if value in seen:
            continue
        seen.add(value)
        owner = value.owner
        if isinstance(value, BlockArgument) and (edges := predecessors(value.block)):
            work += [edge.operands[value.index] for edge in edges]
        elif isinstance(owner, high.SymbolOp):
            homes.add(_home(owner, known))
        elif (sides := match(value, "INT_ADD")) and constant(sides[1]) is not None:
            work.append(sides[0])
        else:
            return None  # It may be the address of anything.
    home = homes.pop() if len(homes) == 1 else None
    return home if home and home.address - NEAR <= address < home.address else None


def _walked(value: SSAValue) -> list[high.SymbolOp]:
    """The objects an address may have been counted from, back through what works it out and
    through loops."""
    found: list[high.SymbolOp] = []
    seen: set[SSAValue] = set()
    work = [value]
    while work:
        value = work.pop()
        if value in seen:
            continue
        seen.add(value)
        owner = value.owner
        if isinstance(value, BlockArgument):
            work += [edge.operands[value.index] for edge in predecessors(value.block)]
        elif isinstance(owner, high.SymbolOp):
            found.append(owner)
        elif isinstance(owner, Compute | high.ArrayIndexOp | high.FieldAccessOp):
            work += owner.operands
    return found


def narrow_returns(region: Region, context: FunctionContext) -> bool:
    """Hand back the narrow value when every way out widens one of the same width, and all in
    the same way: a caller may read what a negative number is widened to.

    A function that returns `int` leaves it in the low half of a register,
    and what the caller is given is that half.
    """
    exits = [op for op in ops_of(region) if isinstance(op, ReturnOp) and op.values]
    numbers = {op: known for op in exits if (known := constant(op.values[0])) is not None}
    ways = {_widened(op.values[0]) for op in exits if op not in numbers}
    # Only constants, one of them a negative `int`: 32 bits, signed.
    negative = not ways and any(known >> 31 for known in numbers.values())
    way = ("INT_ZEXT", 4) if negative else ways.pop() if len(ways) == 1 else None
    if way is None:
        return False
    name, width = way
    for op, known in numbers.items():
        low = known & (1 << 8 * width) - 1
        if known != evaluate(OPCODE_NUMBERS[name], [low], [width], size_of(op.values[0])):
            return False
    for op in exits:
        if op in numbers:
            made = ConstOp.of(numbers[op], width)
            block = op.parent_block()
            assert block is not None
            block.insert_op_before(made, op)
            op.operands[0] = made.result
        else:
            op.operands[0] = cast(Operation, op.values[0].owner).operands[0]
    signature = context.notes.setdefault("signature", {"params": 0, "returns": True})
    signature |= {"return_size": width, "return_signed": negative or name == "INT_SEXT"}
    if negative:
        signature["return_widened"] = name
    return True


def _widened(value: SSAValue) -> tuple[str, int] | None:
    """How a value is widened, and from how many bytes."""
    name = name_of(value)
    if name not in ("INT_ZEXT", "INT_SEXT"):
        return None
    return name, size_of(cast(Operation, value.owner).operands[0])


def narrow_parameters(region: Region, context: FunctionContext) -> bool:
    """Give a parameter the width of the part of its register the function reads."""
    registers = context.notes.get("parameters", [])
    signature = context.notes.setdefault("signature", {"params": 0, "returns": False})
    sizes: dict[str, int] = signature.setdefault("param_sizes", {})
    bigendian = context.analysis.language.register_space.bigendian
    changed = False
    for op in ops_of(region):
        if not isinstance(op, InputOp):
            continue
        space, offset, size = op.varnode.key
        if op.varnode.key not in registers:
            # Already read as part of its register: note how wide a part.
            for index, (home, start, length) in enumerate(registers):
                if space == home and start <= offset and offset + size <= start + length:
                    sizes[str(index)] = max(size, sizes.get(str(index), 0))
            continue
        uses = list(op.result.uses)
        cuts = [
            use.operation.results[0]
            for use in uses
            if use.index == 0
            and use.operation.results
            and match(use.operation.results[0], "SUBPIECE") is not None
            and constant(use.operation.operands[1]) == 0
        ]
        if not cuts or len(cuts) != len(uses):
            continue
        width = max(size_of(cut) for cut in cuts)
        if width >= size:
            continue
        where = offset + size - width if bigendian else offset
        narrow = InputOp.build(
            properties={"varnode": VarnodeAttr.of(space, where, width)},
            result_types=[int_type(width)],
        )
        block = op.parent_block()
        assert block is not None
        block.insert_op_before(narrow, op)
        for cut in cuts:
            if size_of(cut) == width:
                cut.replace_all_uses_with(narrow.result)
            else:
                cut.owner.operands[0] = narrow.result
        sizes[str(registers.index(op.varnode.key))] = width
        changed = True
    return changed


def called_as(program: ProgramDB, name: str) -> dict[str, Any]:
    """What is known of how the function `name` is called: what was found of one of the
    program's own, or what its header says of a library's."""
    function = program.function_named(name)
    if function is not None and not function.thunk:
        return json.loads(function.signature) if function.signature else {}
    described = by_header(name)
    return {} if described is None else described.signature


def narrow_calls(region: Region, program: ProgramDB) -> bool:
    """Give each call's arguments and result the widths its callee was found to use."""
    changed = False
    for op in ops_of(region):
        if not isinstance(op, high.CallOp):
            continue
        signature = called_as(program, op.callee.data)
        block = op.parent_block()
        assert block is not None
        for index, wanted in signature.get("param_sizes", {}).items():
            if int(index) >= len(op.arguments):
                continue
            value = op.arguments[int(index)]
            if size_of(value) <= wanted:
                continue
            zero = ConstOp.of(0, 4)
            cut = compute(SUBPIECE, [value, zero.result], wanted)
            block.insert_ops_before([zero, cut], op)
            op.operands[int(index)] = cut.result
            changed = True
        width = signature.get("return_size")
        if not op.res or not op.res[0].uses or not width or width >= size_of(op.res[0]):
            continue
        made = high.CallOp.build(
            operands=[list(op.arguments)],
            properties=dict(op.properties),
            attributes=dict(op.attributes),
            result_types=[[int_type(width), *(r.type for r in op.res[1:])]],
        )
        name = "INT_SEXT" if signature.get("return_signed") else "INT_ZEXT"
        name = signature.get("return_widened", name)
        wide = compute(OPCODE_NUMBERS[name], [made.res[0]], size_of(op.res[0]))
        block.insert_ops_before([made, wide], op)
        op.res[0].replace_all_uses_with(wide.result)
        for old, new in zip(op.res[1:], made.res[1:], strict=True):
            old.replace_all_uses_with(new)
        block.erase_op(op)
        changed = True
    return changed


@register_pass
class Types:
    name = "types"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        region, analysis = body_of(module), context.analysis
        told = context.options.get("types", {})
        known = Addresses.of(analysis, context.entry)
        through_pointers(region, analysis.pointer_size)
        changed = split_accesses(region, known, analysis.language.default_space.bigendian)
        changed |= name_bases(region, known, analysis.pointer_size)
        changed |= recover_types(region, known)
        changed |= name_addresses(region, known, analysis.pointer_size)
        changed |= narrow_calls(region, analysis.program)
        if changed:
            # The sums the addresses were made of have nothing left to do.
            simplify(region)
        # C source says how wide the parameters and the result are.
        if analysis.frontend != "c":
            narrowed = narrow_parameters(region, context)
            # The width of a floating-point result was settled when its register was.
            if not context.notes["signature"].get("returns_real"):
                narrowed |= narrow_returns(region, context)
            if narrowed:
                simplify(region)
        function = next(op for op in module.ops if isinstance(op, func.FuncOp))
        # C's standard says what `main` is passed, and that is no structure.
        if told.get("structures") and function.sym_name.data != "main":
            recover_structures(region, context, bool(told.get("structure_arrays")))
