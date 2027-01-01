"""Many functions of a program, several at once."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from functools import cache
from multiprocessing import parent_process
from pathlib import Path
from threading import Thread

from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import registry
from ouroboros.db.program import ProgramDB

from .listing import Listing
from .pair import NOT_TOLD, TRIES, Verdict, verdict_on
from .program import Program, address_in
from .run import choose

# The last of the steps that say where the code of each function is. Those after it tell more of
# a program. Nobody asks that here, and on a large one it takes most of the time.
LAST = "trampolines"


def follow_code(analysis: Analysis) -> None:
    """Find what each function consists of, and nothing else."""
    later = "SELECT min(priority) > ? FROM worklist", (registry.get("analyzers", LAST).priority,)
    Scheduler(analysis).run(stop=lambda: bool(analysis.program.execute(*later).fetchone()[0]))


@dataclass(frozen=True, slots=True)
class Job:
    """A program and what `ouro` made of it."""

    program: Path
    listing: Path
    project: Path
    tries: int = TRIES

    def missing(self) -> list[int]:
        """Where functions are that there is C for and that the project does not have."""
        with ProgramDB(self.project) as db:
            places = map(address_in, Listing.of(self.listing).functions)
            return [one for one in places if one is not None and db.function_at(one) is None]

    def completed(self, scratch: Path) -> Job:
        """The job with a project that has every function there is C for. Who wrote the C may
        have found some that nobody calls. The project that was given stays as it is."""
        missing = self.missing()
        if not missing:
            return self
        copy = scratch / f"completed.{self.project.name}"
        with closing(sqlite3.connect(self.project)) as given:
            given.execute("VACUUM INTO ?", (str(copy),))
        with ProgramDB(copy, self.program) as db, closing(Analysis(db)) as analysis:
            for place in missing:
                # A function that nobody calls is only kept if the program is entered there.
                db.add_entry(place, "")
                db.add_function(place)
                analysis.schedule("disassemble", place)
                analysis.schedule("function", place)
            follow_code(analysis)
        return replace(self, project=copy)


def pool(processes: int) -> ProcessPoolExecutor:
    """Processes that do not outlive this one, however it ends."""
    return ProcessPoolExecutor(processes, initializer=_watch_parent)


def _watch_parent() -> None:
    Thread(target=_end_with_parent, daemon=True).start()


def _end_with_parent() -> None:
    parent = parent_process()
    if parent is not None:
        parent.join()
        os._exit(1)


@cache
def opened(job: Job) -> tuple[Program, Listing]:
    """What every function of a job needs, read once in each process."""
    program, listing = Program(job.project), Listing.of(job.listing)
    choose(program)
    program.written = frozenset(map(program.place_of, listing.functions))
    if listing.files:
        # Here each function has a name of its own.
        program.first.clear()
    return program, listing


def judged(job: Job, name: str) -> Verdict:
    """The verdict on a function of a job, in a process that may have others of it to do. A
    fault of this tool is the reason for one of them, and ends none of the others."""
    program, listing = opened(job)
    try:
        return verdict_on(program, listing, name, job.tries)
    except Exception as fault:
        return Verdict(NOT_TOLD, f"this tool fails: {fault!r}", place=program.place_of(name))


def verdicts(
    job: Job, names: Sequence[str], workers: ProcessPoolExecutor
) -> Iterator[tuple[str, Verdict]]:
    """The verdict on each function, in their order."""
    return zip(names, workers.map(judged, [job] * len(names), names), strict=True)
