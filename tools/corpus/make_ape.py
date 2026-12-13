#!/usr/bin/env -S uv run
"""Make a file of the Actually Portable Executable shape from a corpus ELF program.

The result starts with the Unix-only magic, spells the program's own ELF header
in a `printf` line in unused room after the program headers, and is otherwise
the program byte for byte. It is a test input for the loader and is never run.
"""

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "source", type=Path, nargs="?", default=ROOT / "tests/corpus/emu-elf-x86_64/decode.O1"
    )
    parser.add_argument(
        "output", type=Path, nargs="?", default=ROOT / "tests/corpus/emu-elf-x86_64/decode.O1.ape"
    )
    args = parser.parse_args()
    data = bytearray(args.source.read_bytes())
    header = bytes(data[:64])
    line = b"'\nprintf '" + b"".join(b"\\%03o" % byte for byte in header) + b"'\n"
    room = data.find(bytes(len(line) + 16), 64, 8192)
    if room < 0:
        raise SystemExit("no unused room for the script in the first 8192 bytes")
    data[:64] = b"jartsr='\n".ljust(64, b"\0")
    data[room + 8 : room + 8 + len(line)] = line
    args.output.write_bytes(data)
    print(f"{args.output}: the script is at {room + 8:#x}")


if __name__ == "__main__":
    main()
