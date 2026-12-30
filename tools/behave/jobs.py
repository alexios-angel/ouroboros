"""Many functions of a program, several at once."""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from functools import cache
from multiprocessing import parent_process
from pathlib import Path
from threading import Thread

from .listing import Listing
from .pair import TRIES, Verdict, verdict_on
from .program import Program


@dataclass(frozen=True, slots=True)
class Job:
    """A program and what `ouro` made of it."""

    program: Path
    listing: Path
    project: Path
    tries: int = TRIES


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
    return Program(job.project), Listing.read(job.listing.read_text(encoding="utf-8"))


def judged(job: Job, name: str) -> Verdict:
    """The verdict on a function of a job, in a process that may have others of it to do."""
    return verdict_on(*opened(job), name, job.tries)


def verdicts(
    job: Job, names: Sequence[str], workers: ProcessPoolExecutor
) -> Iterator[tuple[str, Verdict]]:
    """The verdict on each function, in their order."""
    return zip(names, workers.map(judged, [job] * len(names), names), strict=True)
