#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.13.*"
# dependencies = ["pyghidra==3.2.0"]
# ///
"""Start a class of Ghidra's through PyGhidra's launcher, with what Python prints written to
a file: a Python script that Ghidra's headless analyzer runs prints there, and Ghidra's own
log goes to the standard output as before.

    pyghidra_printed.py <file> --install-dir <ghidra> -X mx768m <class> <its arguments>

PyGhidra comes from the wheels Ghidra ships: `dump_objects.py` runs this with
`UV_FIND_LINKS` set to Ghidra's `Ghidra/Features/PyGhidra/pypkg/dist`.
"""

import argparse
import runpy
import sys
from pathlib import Path

# This folder's `ghidra/` holds Ghidra scripts in Java, and would hide Java's `ghidra` package.
HERE = Path(__file__).resolve().parent
sys.path[:] = [entry for entry in sys.path if Path(entry or ".").resolve() != HERE]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("printed", help="the file what Python prints is written to")
    parser.add_argument("launch", nargs=argparse.REMAINDER, help="the launcher's arguments")
    args = parser.parse_args()
    sys.argv = ["ghidra_launch", *args.launch]
    with Path(args.printed).open("w") as sys.stdout:
        runpy.run_module("pyghidra.ghidra_launch", run_name="__main__")


if __name__ == "__main__":
    main()
