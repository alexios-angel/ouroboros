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


def decompile_binaries() -> list[Path]:
    """The corpus binaries whose decompiled C is kept as goldens."""
    found = [
        path
        for folder in (
            "elf-x86_64",
            "obf-x86_64",
            "elf-aarch64",
            "os-elf-x86_64",
            "os-elf-aarch64",
            "mt-elf-x86_64",
            "mt-elf-aarch64",
            "sym-elf-x86_64",
            "sym-elf-aarch64",
            "lib-elf-x86_64",
            "lib-elf-aarch64",
        )
        for path in sorted((CORPUS / folder).iterdir())
        if path.suffix in (".O0", ".O1", ".O2", ".stripped")
    ]
    return found


def golden_c(binary: Path) -> Path:
    return CORPUS / "golden" / "c" / f"{binary.parent.name}.{binary.name}.c"


def golden_names(binary: Path) -> Path:
    """The stored name suggestions for a corpus binary."""
    return CORPUS / "golden" / "names" / f"{binary.parent.name}.{binary.name}.json"


def golden_named(binary: Path) -> Path:
    """The C of a corpus binary with those suggestions applied."""
    return CORPUS / "golden" / "c-named" / f"{binary.parent.name}.{binary.name}.c"
