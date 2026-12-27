"""PyGhidra's command line, `ouro pyghidra [binary] [script.py [args...]]`, and Ghidra's
`pyghidraRun -H`, which is `analyzeHeadless` with scripts in Python (`ouro headless`).
"""

from __future__ import annotations

import argparse
import code
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ouroboros.api import headless
from ouroboros.api.flat import FlatProgramAPI as Flat
from ouroboros.api.ghidra.objects import importable
from ouroboros.api.project import Project
from ouroboros.api.pyghidra import (
    GUI,
    INTERRUPTED,
    NO_JAVA,
    modules,
    opened_program,
    run_on,
)
from ouroboros.api.script import SHIPPED, Current, Headless, Script


class _Words(argparse.Namespace):
    """What the command line says, with the binary and the script found as PyGhidra finds
    them among the words that are not options."""

    def __init__(self) -> None:
        super().__init__()
        self.binary_path: Path | None = None
        self.script_path: Path | None = None
        self.script_args: list[str] = []
        self.missing: list[str] = []
        self.valid = True


class _Paths(argparse.Action):
    """The words that are not options: an optional binary, then a script ending in `.py`,
    then what is the script's. A binary must come before the script, and each of the two
    must be there."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        assert isinstance(namespace, _Words)
        words = list(values)
        while words and namespace.script_path is None:
            path = Path(words.pop(0))
            if not path.exists():
                namespace.missing.append(str(path))
                namespace.valid = False
            if path.suffix == ".py":
                namespace.script_path = path
            elif namespace.binary_path is None:
                namespace.binary_path = path
                # A second binary is not taken: the word after the binary is the script.
                namespace.valid &= not words or words[0].endswith(".py")
        namespace.script_args += words


class _Rest(argparse.Action):
    """The words argparse leaves after the two above, kept as they are for the script (when
    there is one), as PyGhidra keeps them."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        assert isinstance(namespace, _Words)
        namespace.script_args += values


def parser(prog: str) -> argparse.ArgumentParser:
    made = argparse.ArgumentParser(
        prog=prog,
        description="PyGhidra's command line: run a script in Python on a binary's program, "
        "or on none, or open Python's console on it.",
    )
    made.add_argument("-v", "--verbose", action="store_true", help="taken: " + NO_JAVA)
    made.add_argument("-d", "--debug", action="store_true", help="log `pyghidra` at DEBUG")
    made.add_argument("-g", "--gui", action="store_true", help="refused: " + GUI)
    made.add_argument(
        "--install-dir", type=Path, metavar="", help="taken: ouro needs no Ghidra install"
    )
    made.add_argument(
        "--skip-analysis", action="store_true", help="the program imported is not analysed"
    )
    made.add_argument("binary_path", action=_Paths, nargs="*", help="a binary, which is optional")
    made.add_argument(
        "script_path",
        action=_Paths,
        nargs="*",
        help="a script in Python, ending in .py; with none, Python's console",
    )
    made.add_argument("--project-name", metavar="name", help="the project's name")
    made.add_argument("--project-path", type=Path, metavar="path", help="the project's location")
    made.add_argument("-D", dest="java_d", action="append", default=[], metavar="", help=NO_JAVA)
    made.add_argument("-X", dest="java_x", action="append", default=[], metavar="", help=NO_JAVA)
    made.add_argument(
        "script_args", action=_Rest, nargs=argparse.REMAINDER, help="the script's arguments"
    )
    return made


def _console(api: Flat | None, project: Project | None) -> None:
    state = Headless(script_paths=[Path.home() / "ouro_scripts", SHIPPED], project=project)
    shell = Script(state, None if api is None else Current(api), Path("pyghidra"), ())
    banner = "Python Interpreter for ouro, with Ghidra's script names\n"
    banner += f"Python {sys.version} on {sys.platform}"
    try:
        with importable(modules()):
            code.interact(banner=banner, local=shell.namespace(), exitmsg="")
    finally:
        shell.release()


def _go(args: _Words) -> None:
    """What the command line asks for: its script, or else Python's console, on the
    binary's program or on none."""
    analyze = not args.skip_analysis
    location, name = args.project_path, args.project_name
    if args.script_path is not None:
        run_on(
            args.binary_path, args.script_path, location, name, args.script_args, analyze,
            None, None, None, None, True,
        )  # fmt: skip
        return
    if args.binary_path is None:
        _console(None, None)
        return
    opened = opened_program(args.binary_path, location, name, analyze, None, None, None, None, True)
    with opened as (project, api):
        _console(api, project)


def main(argv: Sequence[str], prog: str = "ouro pyghidra") -> int:
    made = parser(prog)
    args = made.parse_args(argv, namespace=_Words())
    if not args.valid:
        made.print_usage(sys.stderr)
        missing = f": there is no {', '.join(args.missing)}" if args.missing else ""
        print(f"{prog}: the binary comes before the script, one of each{missing}", file=sys.stderr)
        return 2
    if args.gui:
        print(f"{prog}: -g: {GUI}", file=sys.stderr)
        return 2
    if args.debug:
        logging.getLogger("pyghidra").setLevel(logging.DEBUG)
    if args.java_d or args.java_x:
        given = " ".join(
            [*(f"-D{one}" for one in args.java_d), *(f"-X{one}" for one in args.java_x)]
        )
        print(f"{prog}: {given} are for Java, and {NO_JAVA}", file=sys.stderr)
    try:
        _go(args)
    except KeyboardInterrupt:
        return INTERRUPTED
    return 0


def launch(argv: Sequence[str], prog: str = "pyghidraRun") -> int:
    """Ghidra's `pyghidraRun`: with `-H` (`--headless`), Ghidra's `analyzeHeadless` with
    scripts in Python, which is `ouro headless`; without it, Ghidra's window, refused."""
    flags = {"-H", "--headless", "--console", "--dev"}
    if not {"-H", "--headless"} & set(argv):
        print(f"{prog}: without -H it opens {GUI}", file=sys.stderr)
        return 2
    return headless.main([word for word in argv if word not in flags], prog, modules())
