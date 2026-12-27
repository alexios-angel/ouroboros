"""What a decoded instruction shows of its operands: the objects each is made of, as Ghidra
gives them to a script, their text, and which of them are read and written.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from ouroboros.sleigh.decoder import (
    _HANDLE,
    _SPACEID,
    _V_SPACE,
    Decoded,
    State,
    Walker,
    _fix,
    _fix_space,
    _number,
)
from ouroboros.sleigh.language import Language
from ouroboros.sleigh.types import BRANCHIND, CALLIND, CONST_SPACE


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
    characters, and a handle for each value. `decoded` is one the decoder's own `decode` made:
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
    # The operands that print something, each with the values it shows.
    printed: list[tuple[int, list[_Shown]]] = []
    for piece in ct.pieces:
        if isinstance(piece, str):
            out.extend(piece)
            continue
        before = len(out)
        _listed(walker, state, piece, out)
        if len(out) > before:
            shown = [thing for thing in out[before:] if isinstance(thing, _Shown)]
            printed.append((piece, shown))
    if len(printed) == 1 and len(printed[0][1]) == 1:
        piece, (one,) = printed[0]
        _show_exported(walker, state, piece, one)


def _show_exported(walker: Walker, state: State, piece: int, shown: _Shown) -> None:
    """Show the one value the constructor at `state` prints, which its operand `piece` has,
    as the address of the varnode the constructor exports, where it is that address."""
    ct = state.ct
    assert ct is not None
    result = None if ct.template is None else ct.template[2]
    if not shown.fixable or result is None:
        return
    space, size, _, offset = result[:4]
    temporary = space[0] == _SPACEID and walker.language.spaces[int(space[1])].kind == "unique"
    if shown.space != CONST_SPACE or temporary or list(offset[:2]) != [_HANDLE, piece]:
        shown.fixable = False
        return
    walker.point = state
    # ponytail: every space `ouro` reads is addressed by the byte, so the value needs no
    # scaling by the space's word size, as Ghidra's does.
    shown.space = _fix_space(walker, space)
    shown.size = _fix(walker, size)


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
