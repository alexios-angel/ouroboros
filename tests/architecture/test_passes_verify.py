"""The IR is valid after every decompiler pass, for every function of the corpus."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.support import CORPUS, analysed

from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.roads import DEFAULT_PASSES

BINARIES = sorted(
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
        "os-pe-x86_64",
        "env-elf-x86_64",
        "env-pe-x86_64",
    )
    for path in (CORPUS / folder).iterdir()
    if path.suffix in (".O0", ".O1", ".O2")
)


JAVA = [
    *sorted(path for path in (CORPUS / "bytecode").iterdir() if path.suffix in (".class", ".jar")),
    CORPUS / "java-source/Steps.json",
]
# In debug mode the pipeline verifies the module after each pass; printing from the syntax
# tree adds the passes that output has, as `ouro decompile --high` does.
C_OUTPUTS = ("c", "c-high", "c-abstract")
CASES = [
    *((path, DEFAULT_PASSES, emitter) for path in BINARIES for emitter in C_OUTPUTS),
    *((path, (), "java") for path in JAVA),
]


@pytest.mark.parametrize(
    ("binary", "passes", "emitter"),
    [pytest.param(*case, id=f"{case[0].parent.name}/{case[0].name}-{case[2]}") for case in CASES],
)
def test_every_pass_leaves_valid_ir(
    binary: Path, passes: tuple[str, ...], emitter: str, tmp_path: Path
) -> None:
    pipeline = PassPipeline(passes, debug=True, emitter=emitter)
    with analysed(tmp_path, binary) as analysis:
        failed = [
            f"{entry:#x}: {type(result).__name__}: {result}"
            for entry, result in pipeline.run(analysis)
            if isinstance(result, Exception)
        ]
    assert not failed, "\n".join(failed)
