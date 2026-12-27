"""Where control can go from an instruction, in Ghidra's words, read off the p-code templates
of its constructors.
"""

from __future__ import annotations

import enum
from typing import Any

from ouroboros.sleigh.decoder import _HANDLE, _NEXT, _NEXT2, _RELATIVE, _START, Decoded, _Emitter
from ouroboros.sleigh.types import BRANCH, BRANCHIND, CALL, CALLIND, CBRANCH, RETURN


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

    `decoded` is one the decoder's own `decode` made: the compiled one keeps no tree.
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
