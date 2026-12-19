#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.13.*"
# dependencies = ["pyghidra==3.2.0"]
# ///
"""PyGhidra's command line, for the goldens `dump_pyghidra.py` writes:

    pyghidra_cli.py parse <cases.json>    what PyGhidra's parser makes of each command line
                                          the file lists, as JSON on the standard output
    pyghidra_cli.py run <its words>       PyGhidra's command line itself

PyGhidra comes from the wheels Ghidra ships: `dump_pyghidra.py` runs this with
`UV_FIND_LINKS` set to Ghidra's `Ghidra/Features/PyGhidra/pypkg/dist`.
"""

import argparse
import contextlib
import io
import json
import runpy
import sys
from pathlib import Path

# This folder's `ghidra/` holds Ghidra scripts in Java, and would hide Java's `ghidra` package.
HERE = Path(__file__).resolve().parent
sys.path[:] = [entry for entry in sys.path if Path(entry or ".").resolve() != HERE]


def parsed(words: list[str]) -> dict[str, object]:
    """What PyGhidra's parser makes of `words`, read in the current folder."""
    from pyghidra.__main__ import PyGhidraArgs, _get_parser

    parser = _get_parser()
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            args = parser.parse_args(words, namespace=PyGhidraArgs(parser))
    except SystemExit as stop:
        return {"words": words, "error": stop.code}
    return {
        "words": words,
        "binary": None if args.binary_path is None else str(args.binary_path),
        "script": None if args.script_path is None else str(args.script_path),
        "args": [str(one) for one in args.script_args],
        "valid": args.valid,
        "skip_analysis": args.skip_analysis,
        "project_name": args.project_name,
        "project_path": None if args.project_path is None else str(args.project_path),
        "install_dir": None if args.install_dir is None else str(args.install_dir),
        "verbose": args.verbose,
        "debug": args.debug,
        "gui": args.gui,
        "java": args.jvm_args,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["parse", "run"])
    parser.add_argument("words", nargs=argparse.REMAINDER, help="the mode's arguments")
    args = parser.parse_args()
    if args.mode == "parse":
        (cases,) = args.words
        print(json.dumps([parsed(words) for words in json.loads(Path(cases).read_text())]))
    else:
        sys.argv = ["pyghidra", *args.words]
        runpy.run_module("pyghidra", run_name="__main__")


if __name__ == "__main__":
    main()
