#!/usr/bin/env -S uv run
"""Write the systems' call numbers and constants as data, from Cosmopolitan Libc's two tables.

`libc/sysv/syscalls.sh` gives each system call one row with its number on
NetBSD, OpenBSD, FreeBSD, macOS and Linux packed into one hexadecimal word, and
its number on 64-bit ARM Linux beside it. `libc/sysv/consts.sh` gives each
constant one row with a column for each system. Both are ISC-licensed; the
notice goes into the data file. Run it on a checkout of the repository:

    tools/abi/harvest_sysv.py <cosmopolitan checkout> [--commit <id>]
"""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "src/ouroboros/abi/sysv.json"
NOTICE = (
    "Numbers and names from Cosmopolitan Libc (libc/sysv/syscalls.sh, libc/sysv/consts.sh). "
    "Copyright 2020 Justine Alexandra Roberts Tunney. Permission to use, copy, modify, and/or "
    "distribute this software for any purpose with or without fee is hereby granted, provided "
    "that the above copyright notice and this permission notice appear in all copies. THE "
    'SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH REGARD TO THIS '
    "SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL "
    "THE AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY "
    "DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF "
    "CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE "
    "OR PERFORMANCE OF THIS SOFTWARE."
)
# The systems of a constant's row, in the order of its columns.
SYSTEMS = (
    "linux",
    "linux-arm64",
    "macos",
    "macos-arm64",
    "freebsd",
    "openbsd",
    "netbsd",
    "windows",
)
ABSENT, CANCELLABLE = 0xFFF, 0x800


def number(field: int) -> int | None:
    """A call's number from its three hexadecimal digits: all ones means the system lacks it."""
    return None if field == ABSENT else field & ~CANCELLABLE


def calls(text: str) -> dict[str, dict[str, int]]:
    table: dict[str, dict[str, int]] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[0] != "scall":
            continue
        name = parts[1].removeprefix("__").removeprefix("sys_")
        word, arm = int(parts[2], 16), int(parts[3], 16)
        row = {
            "linux": number(word & 0xFFF),
            "macos": number(word >> 12 & 0xFFF),
            "freebsd": number(word >> 28 & 0xFFF),
            "openbsd": number(word >> 40 & 0xFFF),
            "netbsd": number(word >> 52 & 0xFFF),
            "linux-arm64": number(arm),
        }
        if word >> 12 & 0xFFF != ABSENT:
            # macOS numbers carry a class: 1 for a Mach trap, 2 for a Unix call.
            row["macos-class"] = word >> 24 & 0xF
        table.setdefault(name, {k: v for k, v in row.items() if v is not None})
    return table


def constants(text: str) -> dict[str, dict[str, list[int | None]]]:
    groups: dict[str, dict[str, list[int | None]]] = {}
    for line in text.splitlines():
        parts = line.split("#")[0].split()
        if len(parts) != 3 + len(SYSTEMS) or parts[0] != "syscon":
            continue
        try:
            values = [int(value, 0) for value in parts[3:]]
        except ValueError:
            continue
        # Minus one in a column means the system has no such constant.
        groups.setdefault(parts[1], {})[parts[2]] = [None if v == -1 else v for v in values]
    return groups


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--commit", default="")
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args()
    sysv = args.checkout / "libc/sysv"
    data = {
        "notice": NOTICE,
        "commit": args.commit,
        "systems": SYSTEMS,
        "calls": calls((sysv / "syscalls.sh").read_text()),
        "constants": constants((sysv / "consts.sh").read_text()),
    }
    args.output.write_text(json.dumps(data, separators=(",", ":"), sort_keys=True) + "\n")
    print(
        f"{args.output}: {len(data['calls'])} calls, "
        f"{sum(len(g) for g in data['constants'].values())} constants"
    )


if __name__ == "__main__":
    main()
