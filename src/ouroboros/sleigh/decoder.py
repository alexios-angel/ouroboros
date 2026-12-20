"""Turns instruction bytes into p-code.

Decoding has three steps. Resolution picks a constructor for the instruction
and, through its operands, a tree of constructors below it. Handle resolution
then computes what each operand stands for: a register, a constant, or memory
at a computed address. Emission finally fills in the p-code templates of the
tree with those handles.
"""

from __future__ import annotations

import enum
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from ouroboros.core import native
from ouroboros.sleigh import image
from ouroboros.sleigh.language import (
    Constructor,
    DecodeError,
    Expression,
    Language,
    Operand,
    Subtable,
    Symbol,
)
from ouroboros.sleigh.types import (
    BRANCH,
    BRANCHIND,
    CALL,
    CALLIND,
    CBRANCH,
    CONST_SPACE,
    INT_ADD,
    LOAD,
    RETURN,
    STORE,
    TPL_BUILD,
    TPL_CROSSBUILD,
    TPL_DELAY_SLOT,
    TPL_LABEL,
    UNIMPLEMENTED,
    RawPcodeOp,
    Varnode,
)

_M32 = 0xFFFFFFFF
_M64 = (1 << 64) - 1
_SIZE_MASK = [0, *((1 << (8 * size)) - 1 for size in range(1, 9))]
MAX_DEPTH = 64
# The temporary that holds a computed address plus a constant sits this far
# past the temporaries the specification itself uses.
_BITRANGE_EA = 0x100

# Kinds of template constant.
_REAL, _HANDLE, _START, _NEXT, _NEXT2, _CURSPACE, _CURSPACE_SIZE, _SPACEID, _RELATIVE = range(9)
_FLOWREF, _FLOWREF_SIZE, _FLOWDEST, _FLOWDEST_SIZE = range(9, 13)
# What a handle constant selects.
_V_SPACE, _V_OFFSET, _V_SIZE, _V_OFFSET_PLUS = range(4)


class MissingSemantics(Exception):
    """A constructor of the instruction has no p-code template."""


class State:
    """One constructor of an instruction's tree, with the handle it stands for.

    The handle is static when `offset_space` is None: `space`, `value` and
    `size` then name a varnode. Otherwise it is memory in `space` whose address
    is the varnode (`offset_space`, `value`, `offset_size`), and the p-code
    loads it into the temporary (`temp_space`, `temp_offset`).
    """

    __slots__ = (
        "ct", "length", "offset", "offset_size", "offset_space", "parent", "size", "space",
        "subs", "temp_offset", "temp_space", "value",
    )  # fmt: skip

    def __init__(self, parent: State | None, offset: int) -> None:
        self.parent = parent
        self.offset = offset
        self.length = 0
        self.ct: Constructor | None = None
        self.subs: list[State] = []
        self.space = CONST_SPACE
        self.offset_space: int | None = None
        self.value = 0
        self.offset_size = 0
        self.size = 0
        self.temp_space = CONST_SPACE
        self.temp_offset = 0


class Walker:
    """Where an expression is evaluated: a place in the tree, the bytes and the context."""

    __slots__ = ("_next2", "address", "context", "data", "language", "next_address", "point")

    def __init__(self, language: Language, data: bytes, address: int, context: int) -> None:
        self.language = language
        self.data = data
        self.address = address
        self.context = context
        self.next_address = address
        self.point = State(None, 0)
        self._next2: Callable[[], int] | None = None

    def next2_address(self) -> int:
        if self._next2 is None:
            raise DecodeError("the instruction after the next is not available")
        return self._next2()

    def out_of_band(
        self, constructor: Constructor, index: int, operand: Operand, expression: Expression
    ) -> int:
        """Evaluate `expression` as operand `index` of `constructor`, found above the point."""
        state: State | None = self.point
        wanted = (constructor.table, constructor.index)
        while state is not None and (
            state.ct is None or (state.ct.table, state.ct.index) != wanted
        ):
            state = state.parent
        if state is None:
            raise DecodeError("an operand is used outside its constructor")
        offset = state.offset + operand.offset if operand.base < 0 else state.subs[index].offset
        scratch = State(None, offset)
        scratch.ct = constructor
        scratch.length = state.length
        saved, self.point = self.point, scratch
        try:
            return expression(self)
        finally:
            self.point = saved


def _match(walker: Walker, tree: tuple[Any, ...]) -> int:
    """The index of the constructor that the decision tree picks at the walker's point."""
    data = walker.data
    base = walker.point.offset
    while tree[0] is not None:
        on_context, a, b, mask, count, children = tree
        if on_context:
            down = walker.language.context_bits - a - b
            index = ((walker.context >> down) if down >= 0 else (walker.context << -down)) & mask
        else:
            raw = data[base + a : base + a + count]
            index = ((int.from_bytes(raw, "big") << (8 * (count - len(raw)))) >> b) & mask
        tree = children[index]
    for index, instruction, context in tree[1]:
        if instruction is not None and instruction is not True:
            if instruction is False:
                continue
            offset, size, mask, value = instruction
            raw = data[base + offset : base + offset + size]
            if (int.from_bytes(raw, "big") << (8 * (size - len(raw)))) & mask != value:
                continue
        if context is not None and context is not True:
            if context is False:
                continue
            offset, size, mask, value = context
            down = walker.language.context_bits - 8 * (offset + size)
            word = (walker.context >> down) if down >= 0 else (walker.context << -down)
            if word & mask != value:
                continue
        return int(index)
    raise DecodeError(f"no constructor matches at {walker.address:#x}")


class Decoded:
    """One decoded instruction. P-code and text are produced when asked for."""

    __slots__ = ("_walker", "address", "commits", "context", "length", "root")

    def __init__(self, walker: Walker, root: State, commits: list[tuple[int, int, int]]) -> None:
        self._walker = walker
        self.address = walker.address
        self.length = root.length
        self.root = root
        self.context = walker.context
        # Each commit is (address, mask, value): the context from that address on.
        self.commits = commits

    def pcode(self) -> list[RawPcodeOp]:
        return _Emitter(self._walker).emit(self.root)

    def mnemonic(self) -> str:
        return _print(self._walker, self.root, body=False)

    def text(self) -> str:
        """The disassembly: the mnemonic, a space and the operands."""
        body = _print(self._walker, self.root, body=True)
        mnemonic = self.mnemonic()
        return f"{mnemonic} {body}" if body else mnemonic


class Decoder:
    """Decodes instructions of one language.

    `decode(data, address, context, next2=None)` is this module's `decode` for
    the language, or its compiled twin (`native/crates/ouro-sleigh`) where one
    is built and takes the language. The two answer alike, and the twin asks
    the Python for whatever it does not repeat.
    """

    __slots__ = ("decode", "language")

    def __init__(self, language: Language) -> None:
        self.language = language
        self.decode: Callable[..., Decoded] = _twin(language) or partial(decode, language)


# The image of each language the compiled decoder was handed, by the path of
# the language's database, so that a language is read once; None for one the
# compiled decoder does not take.
_IMAGES: dict[str, Any] = {}


def image_of(language: Language) -> Any:
    """`language` as the compiled decoder reads it. None where none is built or takes it."""
    module = native.twin("decoder")
    if module is None or module.IMAGE_FORMAT != image.FORMAT:
        return None
    key = str(language.path)
    if key not in _IMAGES:
        flat = image.flat(language)
        _IMAGES[key] = None if flat is None else module.Image(flat)
    return _IMAGES[key]


def _twin(language: Language) -> Callable[..., Decoded] | None:
    """The compiled decoder for `language`, where one is built and takes the language."""
    module = native.twin("decoder")
    found = image_of(language)
    if module is None or found is None:
        return None
    reference = partial(decode, language)
    return module.Decoder(found, reference, DecodeError, Varnode, RawPcodeOp).decode


def decode(
    language: Language,
    data: bytes,
    address: int,
    context: int,
    next2: Callable[[], int] | None = None,
) -> Decoded:
    """Decode the instruction at the start of `data`, which sits at `address`.

    `data` should hold as many bytes as the longest instruction; bytes past
    its end read as zero. `next2` gives the address after the following
    instruction, for the few languages whose specifications ask for it.
    """
    walker = Walker(language, data, address, context)
    walker._next2 = next2
    root = walker.point
    pending: list[tuple[State, tuple[Any, ...], int]] = []
    root.ct = language.constructor(language.root.id, _match(walker, language.root.tree))
    _resolve(walker, root, pending, 0)
    if root.length == 0 or (root.length > len(data) and len(data) < root.length):
        raise DecodeError(f"instruction at {address:#x} runs past the available bytes")
    walker.next_address = address + root.length
    walker.point = root
    _handles(walker, root)
    commits = [_commit(walker, root, *entry) for entry in pending]
    walker.point = root
    return Decoded(walker, root, commits)


def _resolve(
    walker: Walker,
    state: State,
    pending: list[tuple[State, tuple[Any, ...], int]],
    depth: int,
) -> None:
    if depth > MAX_DEPTH:
        raise DecodeError("constructors nest too deeply")
    ct = state.ct
    assert ct is not None
    language = walker.language
    walker.point = state
    for change in ct.context:
        if change[0] == "op":
            _, word, shift, mask, expression = change
            value = (expression(walker) << shift) & mask
            down = language.context_bits - 32 * (word + 1)
            walker.context = (walker.context & ~(mask << down)) | (value << down)
        else:
            _, _, word, mask = change
            down = language.context_bits - 32 * (word + 1)
            pending.append((state, change, walker.context & (mask << down)))
    subs = state.subs
    end = ct.minlen + state.offset
    for operand in ct.operands:
        base = operand.base
        start = state.offset if base < 0 else subs[base].offset + subs[base].length
        sub = State(state, start + operand.offset)
        subs.append(sub)
        walker.point = sub
        subtable = operand.subtable
        if subtable is not None:
            sub.ct = language.constructor(subtable.id, _match(walker, subtable.tree))
            _resolve(walker, sub, pending, depth + 1)
        else:
            symbol = operand.symbol
            if symbol is not None and not symbol.filled:
                assert symbol.expression is not None
                index = symbol.expression(walker)
                table = symbol.table
                missing = 0xBADBEEF if symbol.kind == "valuemap" else None
                if not 0 <= index < len(table) or table[index] == missing:
                    raise DecodeError(f"{symbol.name} has no entry {index}")
            sub.length = operand.minlen
        if sub.offset + sub.length > end:
            end = sub.offset + sub.length
    state.length = end - state.offset


def _handles(walker: Walker, state: State) -> None:
    """Fill in the handle of every state below and including `state`."""
    ct = state.ct
    assert ct is not None
    for sub, operand in zip(state.subs, ct.operands, strict=True):
        if operand.subtable is not None:
            _handles(walker, sub)
            continue
        walker.point = sub
        symbol = operand.symbol
        if symbol is None:
            assert operand.expression is not None
            sub.value = operand.expression(walker)
        else:
            _symbol_handle(walker, symbol, sub)
    walker.point = state
    template = ct.template
    if template is not None and template[2] is not None:
        _fix_handle(walker, template[2], state)


def _commit(
    walker: Walker, root: State, state: State, change: tuple[Any, ...], value: int
) -> tuple[int, int, int]:
    kind, target, word, mask = change
    if kind == "commit_operand":
        handle = state.subs[target]
    else:
        symbol = walker.language.symbol(target)
        handle = State(None, 0)
        walker.point = root
        if isinstance(symbol, Symbol):
            _symbol_handle(walker, symbol, handle)
    down = walker.language.context_bits - 32 * (word + 1)
    return handle.value, mask << down, value


def _symbol_handle(walker: Walker, symbol: Symbol, state: State) -> None:
    """Make `state` the static handle that `symbol` stands for at the walker's point."""
    kind = symbol.kind
    state.offset_space = None
    if kind == "varnode":
        assert symbol.varnode is not None
        state.space, state.value, state.size = symbol.varnode
    elif kind == "varlist":
        assert symbol.expression is not None
        member = symbol.table[symbol.expression(walker)]
        state.space, state.value, state.size = member.varnode
    elif kind == "valuemap":
        assert symbol.expression is not None
        state.space, state.value, state.size = (
            CONST_SPACE,
            symbol.table[symbol.expression(walker)],
            0,
        )
    elif kind in ("start", "end", "next2"):
        assert symbol.expression is not None
        space = walker.language.default_space
        state.space, state.value, state.size = space.index, symbol.expression(walker), space.size
    elif kind == "epsilon":
        state.space, state.value, state.size = CONST_SPACE, 0, 0
    else:
        assert symbol.expression is not None
        state.space, state.value, state.size = CONST_SPACE, symbol.expression(walker), 0


def _fix(walker: Walker, const: list[Any]) -> int:
    """The number a template constant stands for at the walker's point."""
    kind = const[0]
    if kind in (_REAL, _RELATIVE):
        return int(const[1])
    if kind == _HANDLE:
        hand = walker.point.subs[const[1]]
        select = const[2]
        static = hand.offset_space is None
        if select == _V_SPACE:
            return hand.space if static else hand.temp_space
        if select == _V_OFFSET:
            return hand.value if static else hand.temp_offset
        if select == _V_SIZE:
            return hand.size
        plus = const[3]
        value = hand.value if static else hand.temp_offset
        if hand.space != CONST_SPACE:
            return value + (plus & 0xFFFF)
        return value >> (8 * (plus >> 16))
    if kind == _START:
        return walker.address
    if kind == _NEXT:
        return walker.next_address
    if kind == _NEXT2:
        return walker.next2_address()
    if kind == _CURSPACE:
        return walker.language.default_space.index
    if kind == _CURSPACE_SIZE:
        return walker.language.default_space.size
    if kind == _SPACEID:
        return int(const[1])
    raise DecodeError(f"template constant {kind} needs a flow override")


def _fix_space(walker: Walker, const: list[Any]) -> int:
    kind = const[0]
    if kind == _SPACEID:
        return int(const[1])
    if kind == _CURSPACE:
        return walker.language.default_space.index
    if kind == _HANDLE and const[2] == _V_SPACE:
        hand = walker.point.subs[const[1]]
        return hand.space if hand.offset_space is None else hand.temp_space
    raise DecodeError("a template constant is not an address space")


def _fix_handle(walker: Walker, template: list[Any], state: State) -> None:
    """Compute the handle a constructor exports from its result template."""
    space, size, ptr_space, ptr_offset, ptr_size, temp_space, temp_offset = template
    spaces = walker.language.spaces
    if ptr_space[0] == _REAL:
        # A static result: a varnode or constant, possibly one operand passed on.
        if space[0] == _HANDLE and space[2] == _V_SPACE:
            state.space = walker.point.subs[space[1]].space
        else:
            state.space = _fix_space(walker, space)
        state.size = _fix(walker, size)
        if ptr_offset[0] == _HANDLE:
            other = walker.point.subs[ptr_offset[1]]
            state.offset_space = other.offset_space
            state.value = other.value
            state.offset_size = other.offset_size
            state.temp_space = other.temp_space
            state.temp_offset = other.temp_offset
        else:
            state.offset_space = None
            state.value = _fix(walker, ptr_offset) & spaces[state.space].mask
        return
    state.space = _fix_space(walker, space)
    state.size = _fix(walker, size)
    state.value = _fix(walker, ptr_offset)
    state.offset_space = _fix_space(walker, ptr_space)
    if state.offset_space == CONST_SPACE:
        # The address is a constant, so the result is static after all.
        state.offset_space = None
        state.value &= spaces[state.space].mask
    else:
        state.offset_size = _fix(walker, ptr_size)
        state.temp_space = _fix_space(walker, temp_space)
        state.temp_offset = _fix(walker, temp_offset)


class _Emitter:
    """Fills in the templates of one instruction's tree."""

    __slots__ = ("label_base", "label_count", "label_refs", "labels", "ops", "unique", "walker")

    def __init__(self, walker: Walker) -> None:
        self.walker = walker
        self.ops: list[RawPcodeOp] = []
        self.labels: dict[int, int] = {}
        self.label_refs: list[int] = []
        self.label_base = 0
        self.label_count = 0
        self.unique = (walker.address & walker.language.unique_mask) << 8

    def emit(self, root: State) -> list[RawPcodeOp]:
        walker = self.walker
        walker.point = root
        assert root.ct is not None
        try:
            self.build(root.ct.template, -1)
        except MissingSemantics:
            return [RawPcodeOp(UNIMPLEMENTED, None, ())]
        finally:
            walker.point = root
        for at in self.label_refs:
            op = self.ops[at]
            target = op.inputs[0]
            label = self.labels.get(target.offset)
            if label is None:
                raise DecodeError("a template jumps to a label it does not define")
            distance = (label - at) & (_SIZE_MASK[target.size] if target.size < 8 else _M64)
            relative = Varnode(target.space, distance, target.size)
            self.ops[at] = RawPcodeOp(op.opcode, op.output, (relative, *op.inputs[1:]))
        return self.ops

    def build(self, template: list[Any] | None, section: int) -> None:
        if template is None:
            raise MissingSemantics
        walker = self.walker
        old_base = self.label_base
        self.label_base = self.label_count
        self.label_count += template[1]
        for op in template[3]:
            code = op[0]
            if code == TPL_BUILD:
                index = op[2][0][1][1]
                ct = walker.point.ct
                assert ct is not None
                if ct.operands[index].subtable is None:
                    continue
                parent = walker.point
                walker.point = parent.subs[index]
                sub = walker.point.ct
                assert sub is not None
                if section < 0:
                    self.build(sub.template, -1)
                elif section in sub.named:
                    self.build(sub.named[section], section)
                else:
                    self.build_empty(sub, section)
                walker.point = parent
            elif code == TPL_LABEL:
                self.label(op)
            elif code in (TPL_DELAY_SLOT, TPL_CROSSBUILD):
                # ponytail: delay slots and crossbuilds need the neighbouring
                # instructions; x86 and AArch64 have neither. Add them with the
                # first language that does (MIPS, SPARC, PowerPC VLE).
                raise DecodeError("delay slots and crossbuilds are not supported yet")
            else:
                self.dump(op)
        self.label_base = old_base

    def label(self, op: list[Any]) -> None:
        """Mark where a label of the templates falls among the operations made so far."""
        self.labels[op[2][0][1][1] + self.label_base] = len(self.ops)

    def build_empty(self, ct: Constructor, section: int) -> None:
        """Run a named section in the subtables of a constructor that has none itself."""
        walker = self.walker
        parent = walker.point
        for index, operand in enumerate(ct.operands):
            if operand.subtable is None:
                continue
            walker.point = parent.subs[index]
            sub = walker.point.ct
            assert sub is not None
            if section in sub.named:
                self.build(sub.named[section], section)
            else:
                self.build_empty(sub, section)
            walker.point = parent

    def location(self, template: list[Any]) -> Varnode:
        walker = self.walker
        space = _fix_space(walker, template[0])
        size = _fix(walker, template[2])
        offset = _fix(walker, template[1])
        if space == CONST_SPACE:
            return Varnode(space, offset & _SIZE_MASK[min(size, 8)], size)
        language = walker.language
        if space == language.unique_space.index:
            return Varnode(space, (offset | self.unique) & _M64, size)
        return Varnode(space, offset & language.spaces[space].mask, size)

    def dynamic(self, template: list[Any]) -> State | None:
        """The handle a varnode template reads through, when that handle is memory."""
        offset = template[1]
        if offset[0] != _HANDLE:
            return None
        hand = self.walker.point.subs[offset[1]]
        return None if hand.offset_space is None else hand

    def pointer(self, template: list[Any], hand: State) -> tuple[Varnode, Varnode]:
        """The space constant and address varnode of a memory handle.

        When the template adds a constant to the address, the sum is computed
        into a temporary first.
        """
        language = self.walker.language
        space = hand.offset_space
        assert space is not None
        if space == CONST_SPACE:
            address = Varnode(space, hand.value & _SIZE_MASK[hand.offset_size], hand.offset_size)
        elif space == language.unique_space.index:
            address = Varnode(space, (hand.value | self.unique) & _M64, hand.offset_size)
        else:
            address = Varnode(space, hand.value & language.spaces[space].mask, hand.offset_size)
        offset = template[1]
        if offset[2] == _V_OFFSET_PLUS and offset[3] & 0xFFFF:
            plus = Varnode(CONST_SPACE, offset[3] & 0xFFFF, address.size)
            summed = Varnode(
                language.unique_space.index, language.unique_base + _BITRANGE_EA, address.size
            )
            self.ops.append(RawPcodeOp(INT_ADD, summed, (address, plus)))
            address = summed
        return Varnode(CONST_SPACE, hand.space, 4), address

    def dump(self, op: list[Any]) -> None:
        code, out_template, in_templates = op
        ops = self.ops
        inputs = []
        for template in in_templates:
            varnode = self.location(template)
            hand = self.dynamic(template)
            if hand is not None:
                space, address = self.pointer(template, hand)
                ops.append(RawPcodeOp(LOAD, varnode, (space, address)))
            inputs.append(varnode)
        if in_templates and in_templates[0][1][0] == _RELATIVE:
            first = inputs[0]
            inputs[0] = Varnode(first.space, first.offset + self.label_base, first.size)
            self.label_refs.append(len(ops))
        if out_template is None:
            ops.append(RawPcodeOp(code, None, tuple(inputs)))
            return
        output = self.location(out_template)
        ops.append(RawPcodeOp(code, output, tuple(inputs)))
        hand = self.dynamic(out_template)
        if hand is not None:
            space, address = self.pointer(out_template, hand)
            ops.append(RawPcodeOp(STORE, None, (space, address, output)))


def _number(value: int) -> str:
    return f"0x{value:x}" if value >= 0 else f"-0x{-value:x}"


def _print(walker: Walker, state: State, *, body: bool) -> str:
    """The mnemonic of the instruction at `state`, or its operands when `body` is set."""
    ct = state.ct
    assert ct is not None
    if ct.flowthru >= 0 and ct.operands[ct.flowthru].subtable is not None:
        return _print(walker, state.subs[ct.operands[ct.flowthru].index], body=body)
    if body:
        pieces = [] if ct.first < 0 else ct.pieces[ct.first + 1 :]
    else:
        pieces = ct.pieces if ct.first < 0 else ct.pieces[: ct.first]
    return "".join(_piece(walker, state, piece) for piece in pieces)


def _piece(walker: Walker, state: State, piece: str | int) -> str:
    if isinstance(piece, str):
        return piece
    ct = state.ct
    assert ct is not None
    operand = ct.operands[piece]
    sub = state.subs[operand.index]
    if operand.subtable is not None:
        below = sub.ct
        assert below is not None
        return "".join(_piece(walker, sub, inner) for inner in below.pieces)
    saved, walker.point = walker.point, sub
    try:
        symbol = operand.symbol
        if symbol is None:
            assert operand.expression is not None
            return _number(operand.expression(walker))
        return _symbol_text(walker, symbol)
    finally:
        walker.point = saved


def _symbol_text(walker: Walker, symbol: Symbol) -> str:
    kind = symbol.kind
    if kind == "varnode":
        return symbol.name
    if kind == "epsilon":
        return "0"
    assert symbol.expression is not None
    value = symbol.expression(walker)
    if kind == "varlist":
        return str(symbol.table[value].name)
    if kind == "name":
        return str(symbol.table[value])
    if kind == "valuemap":
        return _number(symbol.table[value])
    return _number(value)


@dataclass(slots=True, frozen=True)
class Scalar:
    """A number an operand shows, as Ghidra's `Scalar` holds it: `bits` wide, and read
    signed or not as it was made. `value` is the number read that way."""

    bits: int
    value: int
    signed: bool

    @property
    def unsigned(self) -> int:
        return self.value & ((1 << self.bits) - 1)


def _scalar(bits: int, value: int, signed: bool) -> Scalar:
    kept = value & ((1 << bits) - 1)
    if signed and kept >> (bits - 1):
        kept -= 1 << bits
    return Scalar(bits, kept, signed)


class _Shown:
    """The handle of one operand as it is printed, which printing may turn from a
    constant into the address a constructor exports it as."""

    __slots__ = ("fixable", "offset_size", "size", "space", "value")

    def __init__(self, state: State) -> None:
        # A handle printed is always a varnode, never memory at a computed address.
        self.space = state.space
        self.value = state.value
        self.size = state.size
        self.offset_size = state.offset_size
        self.fixable = True


def _operand_lists(decoded: Decoded) -> list[list[str | _Shown]]:
    """What each operand of `decoded` prints, in the order the operands print: its
    characters, and a handle for each value. `decoded` is one this module's `decode` made:
    the compiled decoder keeps no tree."""
    walker = decoded._walker
    state, pieces = _printed(decoded)
    found = []
    for piece in pieces:
        listed: list[str | _Shown] = []
        _listed(walker, state, piece, listed)
        found.append(listed)
    return found


def operand_objects(decoded: Decoded) -> list[list[Scalar | int | str]]:
    """What each operand of `decoded` shows, in the order the operands print, as
    Ghidra's `Instruction.getOpObjects` gives them: a register by its name, an address,
    a scalar, or text for a register the language has no name for."""
    language = decoded._walker.language
    operands = []
    for listed in _operand_lists(decoded):
        shown = (_object(language, thing) for thing in listed if isinstance(thing, _Shown))
        operands.append([thing for thing in shown if thing is not None])
    return operands


def operand_texts(decoded: Decoded, address: Callable[[int], str]) -> list[str]:
    """What each operand of `decoded` prints, in the order the operands print, as Ghidra's
    `getDefaultOperandRepresentation` writes it, with each address written by `address`."""
    language = decoded._walker.language
    return [
        "".join(_text(language, thing, address) for thing in listed)
        for listed in _operand_lists(decoded)
    ]


def _text(language: Language, thing: str | _Shown, address: Callable[[int], str]) -> str:
    if isinstance(thing, str):
        return thing
    shown = _object(language, thing)
    if isinstance(shown, Scalar):
        return _number(shown.value)
    if isinstance(shown, int):
        return address(shown)
    return shown or ""


def instruction_text(decoded: Decoded, address: Callable[[int], str]) -> str:
    """`decoded` as Ghidra's `Instruction.toString` writes it: the mnemonic, then each
    operand as `operand_texts` writes it with the text its constructor puts before and after
    it, a space between the two where there is either."""
    texts = operand_texts(decoded, address)
    marks = _separators(decoded)
    body = marks[0] + "".join(text + after for text, after in zip(texts, marks[1:], strict=True))
    mnemonic = decoded.mnemonic()
    return f"{mnemonic} {body}" if marks[0] or texts else mnemonic


def _separators(decoded: Decoded) -> list[str]:
    """The text before each operand of `decoded` and after the last, as Ghidra's
    `getSeparator` gives it: a comma and the blanks after it as a comma."""
    state, _ = _printed(decoded)
    ct = state.ct
    assert ct is not None
    found = [""]
    for piece in [] if ct.first < 0 else ct.pieces[ct.first + 1 :]:
        if isinstance(piece, int):
            found.append("")
        else:
            found[-1] += piece
    return [re.sub(r",\s+", ",", one) for one in found]


def operand_marks(decoded: Decoded) -> list[tuple[bool, bool]]:
    """For each operand of `decoded`, in the order the operands print: whether its
    constructor names it an address in code, and whether a computed branch or call of that
    constructor goes where it points, which Ghidra's prototype calls indirect."""
    state, pieces = _printed(decoded)
    ct = state.ct
    assert ct is not None
    ops = [] if ct.template is None else ct.template[3]
    computed = (op for op in ops if op[0] in (BRANCHIND, CALLIND))
    targets = {op[2][0][0][1] for op in computed if op[2][0][0][0] == _HANDLE}
    return [(bool(ct.operands[piece].code), piece in targets) for piece in pieces]


def operand_handles(decoded: Decoded) -> list[State | None]:
    """What each operand of `decoded` stands for, in the order the operands print, as
    Ghidra's prototype finds an operand's handle: memory at a computed address where its
    `offset_space` is set, else a varnode or a constant; None for an operand whose
    constructor exports nothing, which Ghidra's handle calls invalid."""
    state, pieces = _printed(decoded)
    # An operand's state is made in the order of the constructor's operands, which is the
    # order SLEIGH numbers them in.
    subs = [state.subs[piece] for piece in pieces]
    return [sub if _exports(sub) else None for sub in subs]


def _exports(state: State) -> bool:
    """Whether the operand at `state` has a handle: one that is no subtable has; a
    constructor has where it exports something, and where that is an operand's handle passed
    on, where that operand has."""
    ct = state.ct
    if ct is None:
        return True
    if ct.template is None or ct.template[2] is None:
        return False
    space = ct.template[2][0]
    if space[0] == _HANDLE and space[2] == _V_SPACE:
        return _exports(state.subs[space[1]])
    return True


def _printed(decoded: Decoded) -> tuple[State, list[int]]:
    """The place in the tree of `decoded` whose constructor prints the operands, and the
    operands it prints, in their order."""
    state = decoded.root
    ct = state.ct
    assert ct is not None
    while ct.flowthru >= 0 and ct.operands[ct.flowthru].subtable is not None:
        state = state.subs[ct.operands[ct.flowthru].index]
        ct = state.ct
        assert ct is not None
    pieces = [] if ct.first < 0 else ct.pieces[ct.first + 1 :]
    return state, [piece for piece in pieces if isinstance(piece, int)]


class FlowFlag(enum.IntFlag):
    """What Ghidra's prototype of an instruction notes of an operation that sends control
    elsewhere, by Ghidra's numbers."""

    RETURN = 0x01
    CALL_INDIRECT = 0x02
    BRANCH_INDIRECT = 0x04
    CALL = 0x08
    JUMPOUT = 0x10
    NO_FALLTHRU = 0x20
    BRANCH_TO_END = 0x40
    LABEL = 0x100


# The flags of an operation that are the same wherever it goes.
_FIXED_FLOWS = {
    BRANCHIND: FlowFlag.BRANCH_INDIRECT | FlowFlag.NO_FALLTHRU,
    CALLIND: FlowFlag.CALL_INDIRECT,
    RETURN: FlowFlag.RETURN | FlowFlag.NO_FALLTHRU,
}
# Where a branch goes that stays in the instruction: to its start, or to a label in it.
_WITHIN = (_START, _RELATIVE)


class Noted(_Emitter):
    """The p-code of one decoded instruction (`ops`), with what Ghidra's prototype notes of
    each operation that sends control elsewhere, in the order of the p-code: its flags
    (`flags`, where a label of the p-code's own counts as one), and the addresses its
    branches and calls name (`flows`, as Ghidra's `getFlows` gives them: None for one that
    is not in the program's memory).

    `decoded` is one this module's `decode` made: the compiled decoder keeps no tree.
    """

    __slots__ = ("flags", "flows")

    def __init__(self, decoded: Decoded) -> None:
        super().__init__(decoded._walker)
        self.flags: list[FlowFlag] = []
        self.flows: list[int | None] = []
        # An instruction with no semantics is one operation that says so.
        self.ops = self.emit(decoded.root)

    def label(self, op: list[Any]) -> None:
        self.flags.append(FlowFlag.LABEL)
        super().label(op)

    def dump(self, op: list[Any]) -> None:
        code = op[0]
        fixed = _FIXED_FLOWS.get(code)
        if fixed is not None:
            self.flags.append(fixed)
        elif code in (BRANCH, CBRANCH, CALL):
            self._note(code, op[2][0][1])
        super().dump(op)

    def _note(self, code: int, destination: list[Any]) -> None:
        """Note a branch or a call to `destination`, a template constant."""
        kind = destination[0]
        if code == CALL:
            flags = FlowFlag.CALL
        elif kind == _NEXT:
            flags = FlowFlag.BRANCH_TO_END
        elif code == BRANCH:
            flags = FlowFlag.NO_FALLTHRU
            if kind not in _WITHIN:
                flags |= FlowFlag.JUMPOUT
        else:
            flags = FlowFlag(0) if kind in _WITHIN else FlowFlag.JUMPOUT
        self.flags.append(flags)
        if flags & (FlowFlag.JUMPOUT | FlowFlag.CALL):
            self._flow(destination)

    def _flow(self, destination: list[Any]) -> None:
        """Note where a branch or call out of the instruction goes: the address of an
        operand, or the one after the next instruction. Ghidra notes none for memory at a
        computed address, nor for a number written in the template."""
        walker = self.walker
        if destination[0] == _NEXT2:
            self.flows.append(walker.next2_address())
        elif destination[0] == _HANDLE:
            hand = walker.point.subs[destination[1]]
            if hand.offset_space is None:
                # ponytail: a script's addresses are of the default space; another space's
                # is not followed until a language `ouro` reads has code in two.
                memory = hand.space == walker.language.default_space.index
                self.flows.append(hand.value if memory else None)


def _listed(walker: Walker, state: State, piece: int, out: list[str | _Shown]) -> None:
    """Add what operand `piece` of the constructor at `state` prints: its characters, and
    a handle for each value."""
    ct = state.ct
    assert ct is not None
    operand = ct.operands[piece]
    sub = state.subs[operand.index]
    if operand.subtable is not None:
        _constructor_listed(walker, sub, out)
        return
    symbol = operand.symbol
    if symbol is not None and symbol.kind == "name":
        assert symbol.expression is not None
        walker.point = sub
        out.extend(str(symbol.table[symbol.expression(walker)]))
        return
    shown = _Shown(sub)
    if symbol is None and shown.offset_size == 0:
        shown.offset_size = sub.length
    out.append(shown)


def _constructor_listed(walker: Walker, state: State, out: list[str | _Shown]) -> None:
    """Add what the constructor at `state` prints. Where it prints one value, and exports
    that value as the address of a varnode, the value is shown as that address."""
    ct = state.ct
    assert ct is not None
    printed = 0
    last: _Shown | None = None
    last_piece = -1
    for piece in ct.pieces:
        if isinstance(piece, str):
            out.extend(piece)
            continue
        before = len(out)
        _listed(walker, state, piece, out)
        if len(out) == before:
            continue
        printed += 1
        if printed == 1:
            for thing in out[before:]:
                if not isinstance(thing, _Shown):
                    continue
                if last is not None:
                    last = None
                    break
                last, last_piece = thing, piece
    template = ct.template
    if printed != 1 or last is None or not last.fixable or template is None:
        return
    result = template[2]
    if result is None:
        return
    space, size, _, ptr_offset = result[:4]
    if last.space != CONST_SPACE or (
        space[0] == _SPACEID and walker.language.spaces[int(space[1])].kind == "unique"
    ):
        last.fixable = False
        return
    if ptr_offset[0] != _HANDLE or ptr_offset[1] != last_piece:
        last.fixable = False
        return
    walker.point = state
    # ponytail: every space `ouro` reads is addressed by the byte, so the value needs no
    # scaling by the space's word size, as Ghidra's does.
    last.space = _fix_space(walker, space)
    last.size = _fix(walker, size)


def _object(language: Language, shown: _Shown) -> Scalar | int | str | None:
    space = language.spaces[shown.space]
    if space.name == "register":
        name = language.register_name(shown.space, shown.value, shown.size)
        return name or f"<BAD_register_{shown.value}:{shown.size}>"
    if shown.space == CONST_SPACE:
        return constant(language, shown)
    if space.kind != "ram":
        return None
    # ponytail: a register mapped into memory is shown as its address; no language `ouro`
    # reads maps one.
    return shown.value & space.mask


def constant(language: Language, hand: State | _Shown) -> Scalar:
    """The number a handle in the constant space stands for, as Ghidra makes a `Scalar` of
    it."""
    size = hand.size or hand.offset_size or language.default_space.size
    # Ghidra holds the value in 64 bits, and calls it signed when that reads negative.
    value = (hand.value + (1 << 63)) % (1 << 64) - (1 << 63)
    return _scalar(8 * size, value, value < 0)


__all__ = [
    "DecodeError",
    "Decoded",
    "Decoder",
    "FlowFlag",
    "Language",
    "Noted",
    "Scalar",
    "Subtable",
    "constant",
    "instruction_text",
    "operand_handles",
    "operand_marks",
    "operand_objects",
    "operand_texts",
]
