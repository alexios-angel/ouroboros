"""What a program is told of the processor it runs on: an ordinary desktop's, the same each run.

Data, read by the process model. A plugin or a user may change it; a run's
record says what the program was told.
"""

from __future__ import annotations

import struct


def _words(text: str) -> tuple[int, ...]:
    return struct.unpack(f"<{len(text) // 4}I", text.encode())


# The time-stamp counter's value when the program starts.
TICKS = 0x0000_2E5A_1C00_0000
BRAND = _words("Intel(R) Core(TM) i7-8700 CPU @ 3.20GHz".ljust(48, "\0"))
_NAME = _words("VBoxVBoxVBox")
_MAKER = _words("GenuineIntel")
# CPUID by leaf: EAX, EBX, EDX, ECX, the order the instruction's definition reads them in.
# Leaf 0 spells the maker in EBX, EDX, ECX. Leaf 1's ECX has no hypervisor bit; that bit and
# the hypervisor's own leaf are questions with a second answer.
CPUID: dict[int, tuple[int, int, int, int]] = {
    0: (0x16, _MAKER[0], _MAKER[1], _MAKER[2]),
    1: (0x000906EA, 0x00100800, 0xBFEBFBFF, 0x7FFAFBBF),
    7: (0, 0x029C67AF, 0, 0),
    0x80000000: (0x80000008, 0, 0, 0),
    0x80000001: (0, 0, 0x2C100800, 0x121),
    # The brand is read EAX, EBX, ECX, EDX: the last two change places here.
    **{
        0x80000002 + part: (
            BRAND[4 * part],
            BRAND[4 * part + 1],
            BRAND[4 * part + 3],
            BRAND[4 * part + 2],
        )
        for part in range(3)
    },
}
# The machine's name and its address on its made-up network (a documentation range).
NAME = "desktop-7f3k2q1"
LOCAL = (192, 0, 2, 77)
HYPERVISOR = 0x40000000
# What the other answer says: a hypervisor whose name is in EBX, ECX, EDX.
HYPERVISOR_NAME = (HYPERVISOR + 1, _NAME[0], _NAME[2], _NAME[1])
