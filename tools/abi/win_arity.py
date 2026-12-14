#!/usr/bin/env -S uv run
"""Write how many arguments each Win32 function takes, from the 32-bit import libraries.

On 32-bit Windows a function of the system takes its own arguments off the
stack, and its name in an import library says how many bytes: `_CreateFileA@28`.
The emulator needs that count to give a call of a function it has no model of
the right way back. mingw-w64's import libraries are read with `nm`; the result
is one JSON object, name to argument count, committed as data.
"""

import argparse
import json
import subprocess
from pathlib import Path

OUT = Path(__file__).parents[2] / "src/ouroboros/emulation/os/windows/win32_arity.json"
# What each library exports, from the 64-bit import libraries, where every name is listed.
EXPORTS = OUT.with_name("win32_exports.json")
# The libraries a program is likely to import from; the C runtime is left out, since
# its functions leave their arguments for the caller.
LIBRARIES = [
    "kernel32",
    "ntdll",
    "user32",
    "advapi32",
    "ws2_32",
    "wininet",
    "shell32",
    "ole32",
    "crypt32",
    "shlwapi",
    "psapi",
    "iphlpapi",
    "winhttp",
    "urlmon",
    "gdi32",
    "netapi32",
    "wtsapi32",
    "userenv",
    "oleaut32",
    "version",
    "secur32",
    "dnsapi",
    "bcrypt",
    "ncrypt",
    "rpcrt4",
    "setupapi",
    "mpr",
    "winmm",
    "imagehlp",
    "dbghelp",
    "wintrust",
    "comctl32",
    "comdlg32",
    "msvcrt",
    # The C functions the system library exports too; mingw keeps them apart.
    "ntdllcrt",
]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default="i686-w64-mingw32-gcc")
    parser.add_argument("-o", "--output", type=Path, default=OUT)
    parser.add_argument("--wide", default="x86_64-w64-mingw32-", help="the 64-bit tools' prefix")
    args = parser.parse_args()
    counts: dict[str, int] = {}
    for library in LIBRARIES:
        archive = subprocess.run(
            [args.compiler, f"-print-file-name=lib{library}.a"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()  # fmt: skip
        listing = subprocess.run(
            [args.compiler.removesuffix("gcc") + "nm", archive],
            check=True, capture_output=True, text=True,
        ).stdout  # fmt: skip
        for line in listing.splitlines():
            # A line is an address, the letter T and the name: "00000000 T _CreateFileA@28".
            name, at, size = line.rpartition(" T _")[2].rpartition("@")
            if " T _" in line and at and size.isdecimal():
                counts.setdefault(name, int(size) // 4)
    args.output.write_text(json.dumps(dict(sorted(counts.items())), separators=(",", ":")))
    exports: dict[str, list[str]] = {}
    for library in LIBRARIES:
        archive = subprocess.run(
            [args.wide + "gcc", f"-print-file-name=lib{library}.a"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()  # fmt: skip
        listing = subprocess.run(
            [args.wide + "nm", archive], check=True, capture_output=True, text=True
        ).stdout
        # A line is an address, the letter I and the name: "0000000000000000 I __imp_Sleep".
        names = {line.rpartition(" I __imp_")[2] for line in listing.splitlines()
                 if " I __imp_" in line}  # fmt: skip
        exports[library] = sorted(names)
    EXPORTS.write_text(json.dumps(exports, separators=(",", ":")))
    print(f"{sum(map(len, exports.values()))} exported names -> {EXPORTS}")
    print(f"{len(counts)} functions -> {args.output}")


if __name__ == "__main__":
    main()
