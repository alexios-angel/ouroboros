#!/usr/bin/env -S uv run
"""Write `sleigh/slatypes.py`: the type Ghidra's compiler gives each attribute of a `.sla` file,
by the element it is in, read from the `.sla` files it made: those under
`src/ouroboros/_specs` and the goldens in `tests/corpus/golden/sleigh`.

The packed format says an attribute's type with each value, and reading needs no table; writing
a file Ghidra reads does, since Ghidra asks for each attribute as the type it wrote. Every
element and attribute the compiled languages hold has one type there, a signed number whichever
its sign; this fails if one has two. A table that exists is not written over: to make it
again, delete it first and say why in the commit.
"""

from __future__ import annotations

import argparse
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from ouroboros.sleigh.slaformat import ATTRIBUTES, ELEMENTS  # noqa: E402

NAMES = {
    1: "BOOLEAN",
    2: "SIGNED",
    3: "SIGNED",
    4: "UNSIGNED",
    5: "SPACE",
    6: "SPECIAL",
    7: "STRING",
}
OUTPUT = ROOT / "src" / "ouroboros" / "sleigh" / "slatypes.py"


def types(data: bytes) -> dict[tuple[str, str], str]:
    """The type of each attribute in the decompressed stream `data`, by its element."""
    found: dict[tuple[str, str], str] = {}
    stack: list[str] = []
    at = 0

    def byte() -> int:
        nonlocal at
        at += 1
        return data[at - 1]

    while at < len(data):
        header = byte()
        number = header & 0x1F
        if header & 0x20:
            number = (number << 7) | (byte() & 0x7F)
        if header & 0xC0 == 0x40:
            stack.append(ELEMENTS[number])
        elif header & 0xC0 == 0x80:
            stack.pop()
        else:
            code, length = divmod(byte(), 16)
            if code in (2, 3, 4, 5):
                at += length
            elif code == 7:
                size = 0
                for _ in range(length):
                    size = (size << 7) | (byte() & 0x7F)
                at += size
            key = (stack[-1], ATTRIBUTES[number])
            if found.setdefault(key, NAMES[code]) != NAMES[code]:
                raise SystemExit(f"{key} is written as {found[key]} and as {NAMES[code]}")
    return found


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    if OUTPUT.exists():
        raise SystemExit(f"{OUTPUT.relative_to(ROOT)} exists; delete it first to make it again")
    found: dict[tuple[str, str], str] = {}
    folders = (
        ROOT / "src" / "ouroboros" / "_specs",
        ROOT / "tests" / "corpus" / "golden" / "sleigh",
    )
    for path in sorted(path for folder in folders for path in folder.rglob("*.sla")):
        for key, name in types(zlib.decompress(path.read_bytes()[4:])).items():
            if found.setdefault(key, name) != name:
                raise SystemExit(f"{key} is written as {found[key]} and as {name}")
    rows = "".join(f"    {key!r}: {name},\n" for key, name in sorted(found.items()))
    OUTPUT.write_text(
        '"""The type of each attribute of a compiled SLEIGH file, by the element it is in.\n\n'
        "Written by tools/golden/dump_sla_types.py from the `.sla` files Ghidra compiled;\n"
        'not edited by hand.\n"""\n\n'
        "BOOLEAN, SIGNED, UNSIGNED, SPACE, SPECIAL, STRING = 1, 2, 4, 5, 6, 7\n\n"
        f"TYPES: dict[tuple[str, str], int] = {{\n{rows}}}\n",
        encoding="utf-8",
    )
    print(f"wrote {OUTPUT.relative_to(ROOT)}: {len(found)} attributes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
