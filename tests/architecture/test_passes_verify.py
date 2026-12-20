"""The IR is valid after every decompiler pass, for every function of the corpus."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.support import CORPUS, analysed

from ouroboros.passes.pipeline import DEFAULT_PASSES, HIGH_PASSES, PassPipeline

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


@pytest.mark.parametrize("high", [False, True], ids=["c", "c-high"])
@pytest.mark.parametrize("binary", BINARIES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_pass_leaves_valid_ir(binary: Path, high: bool, tmp_path: Path) -> None:
    # In debug mode the pipeline verifies the module after each pass; `high` adds the
    # passes over C's syntax tree, as `ouro decompile --high` does.
    passes = (*DEFAULT_PASSES, *HIGH_PASSES) if high else DEFAULT_PASSES
    pipeline = PassPipeline(passes, debug=True, emitter="c-high" if high else "c")
    with analysed(tmp_path, binary) as analysis:
        failed = [
            f"{entry:#x}: {type(result).__name__}: {result}"
            for entry, result in pipeline.run(analysis)
            if isinstance(result, Exception)
        ]
    assert not failed, "\n".join(failed)
