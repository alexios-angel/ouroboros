"""The command: look at the functions of programs, print what is said of each, and count."""

from __future__ import annotations

import argparse
import random
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path

from ouroboros.analysis.session import Analysis
from ouroboros.loaders.common import load_binary

from .jobs import Job, follow_code, pool, verdicts
from .listing import Listing
from .pair import DIFFERENT, NOT_TOLD, SAME, TRIES, Verdict

# What else is said of a function.
UNSET = "reads a variable nobody set"
HANDED = "hands over something else on the stack"


def asked() -> argparse.Namespace:
    """What the command was given."""
    parser = argparse.ArgumentParser(prog="tools.behave", description=__doc__)
    parser.add_argument("program", type=Path, nargs="+")
    parser.add_argument("--c", type=Path, help="the C, if it is there: a file, or a folder of them")
    parser.add_argument("--project", type=Path, help="the project file the C was made with")
    parser.add_argument("--function", action="append", help="look at this one only")
    parser.add_argument("--sample", type=int, help="look at so many of them, drawn at random")
    parser.add_argument("--seed", default="", help="what those are drawn by")
    parser.add_argument("--tries", type=int, default=TRIES)
    parser.add_argument("--jobs", type=int, default=6)
    return parser.parse_args()


def job_of(program: Path, options: argparse.Namespace, scratch: Path) -> Job:
    """The C of a program that is there already, or that `ouro` writes now."""
    listing = options.c or scratch / f"{program.name}.c"
    project = options.project or scratch / f"{program.name}.ouro"
    if not options.c:
        how = ["decompile", "--high", "-o", str(listing), "--project", str(project)]
        subprocess.run([sys.executable, "-m", "ouroboros", *how, str(program)], check=True)
    elif not options.project:
        with load_binary(program, project) as db, closing(Analysis(db)) as analysis:
            follow_code(analysis)
    return Job(program, listing, project, options.tries).completed(scratch)


def line(name: str, verdict: Verdict) -> str:
    """What is printed of one function."""
    where = f"  {name}" if verdict.place is None else f"  {name} at {verdict.place:#x}"
    more = f"; {UNSET}" if verdict.unset else ""
    more += f"; {HANDED}: {verdict.handed}" if verdict.handed else ""
    if verdict.said != SAME:
        return f"{where}: {verdict.said}: {verdict.why}{more}"
    return f"{where}: same in {verdict.tries} tries, {verdict.share:.0%} of its code run{more}"


def report(
    program: Path, options: argparse.Namespace, workers: ProcessPoolExecutor
) -> Iterator[Verdict]:
    """Print what is said of each function of a program, and give it."""
    print(program)
    with tempfile.TemporaryDirectory() as scratch:
        job = job_of(program, options, Path(scratch))
        names = options.function or [*Listing.of(job.listing).functions]
        if options.sample and options.sample < len(names):
            names = random.Random(options.seed).sample(sorted(names), options.sample)
        for name, verdict in verdicts(job, names, workers):
            print(line(name, verdict), flush=True)
            yield verdict


def main() -> int:
    """Fail if a function is different."""
    options = asked()
    with pool(options.jobs) as workers:
        found = [one for program in options.program for one in report(program, options, workers)]
    counts = Counter(one.said for one in found)
    for said in (SAME, DIFFERENT, NOT_TOLD):
        print(f"{said:>9} {counts[said]:5,} {counts[said] / max(len(found), 1):6.1%}")
    size = max(sum(one.size for one in found), 1)
    print(f"{sum(one.ran for one in found) / size:.1%} of the code of the first two was run")
    print(f"{UNSET}: {sum(one.unset for one in found):,} functions")
    print(f"{HANDED}: {sum(bool(one.handed) for one in found):,} functions")
    return 1 if counts[DIFFERENT] else 0


if __name__ == "__main__":
    sys.exit(main())
