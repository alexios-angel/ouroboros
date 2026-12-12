"""What the tests share: where the corpus is and how to get one of its binaries analysed."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import load_binary

CORPUS = Path(__file__).resolve().parent / "corpus"


@contextmanager
def analysed(scratch: Path, binary: Path) -> Iterator[Analysis]:
    """Load `binary` into a project under `scratch` and run the analyzers over it."""
    project = scratch / f"{binary.name}.ouro"
    if not project.exists():
        load_binary(binary, project).close()
    with ProgramDB(project, binary) as program:
        analysis = Analysis(program)
        try:
            Scheduler(analysis).run()
            yield analysis
        finally:
            analysis.close()
