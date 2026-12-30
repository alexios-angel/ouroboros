"""The command: look at the functions of programs, print what is said of each, and count."""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .jobs import Job, pool, verdicts
from .listing import Listing
from .pair import DIFFERENT, NOT_TOLD, SAME, TRIES, Verdict


def asked() -> argparse.Namespace:
    """What the command was given."""
    parser = argparse.ArgumentParser(prog="tools.behave", description=__doc__)
    parser.add_argument("program", type=Path, nargs="+")
    parser.add_argument("--c", type=Path, help="the C, if it is there already")
    parser.add_argument("--project", type=Path, help="the project file the C was made with")
    parser.add_argument("--function", action="append", help="look at this one only")
    parser.add_argument("--tries", type=int, default=TRIES)
    parser.add_argument("--jobs", type=int, default=6)
    return parser.parse_args()


def job_of(program: Path, options: argparse.Namespace, scratch: Path) -> Job:
    """The C of a program that is there already, or that `ouro` writes now."""
    listing = options.c or scratch / f"{program.name}.c"
    project = options.project or scratch / f"{program.name}.ouro"
    if not (options.c and options.project):
        how = ["analyze"] if options.c else ["decompile", "--high", "-o", str(listing)]
        command = [sys.executable, "-m", "ouroboros", *how, str(program)]
        subprocess.run([*command, "--project", str(project)], check=True)
    return Job(program, listing, project, options.tries)


def line(name: str, verdict: Verdict) -> str:
    """What is printed of one function."""
    if verdict.said != SAME:
        return f"  {name}: {verdict.said}: {verdict.why}"
    return f"  {name}: same in {verdict.tries} tries, {verdict.seen:.0%} of its code run"


def report(
    program: Path, options: argparse.Namespace, workers: ProcessPoolExecutor
) -> Counter[str]:
    """Print what is said of each function of a program, and give how often each was said."""
    counts = Counter[str]()
    print(program)
    with tempfile.TemporaryDirectory() as scratch:
        job = job_of(program, options, Path(scratch))
        listing = Listing.read(job.listing.read_text(encoding="utf-8"))
        names = options.function or [*listing.functions]
        for name, verdict in verdicts(job, names, workers):
            counts[verdict.said] += 1
            print(line(name, verdict), flush=True)
    return counts


def main() -> int:
    """Fail if a function is different."""
    options = asked()
    counts = Counter[str]()
    with pool(options.jobs) as workers:
        for program in options.program:
            counts += report(program, options, workers)
    every = max(counts.total(), 1)
    for said in (SAME, DIFFERENT, NOT_TOLD):
        print(f"{said:>9} {counts[said]:5,} {counts[said] / every:6.1%}")
    return 1 if counts[DIFFERENT] else 0


if __name__ == "__main__":
    sys.exit(main())
