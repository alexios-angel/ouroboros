"""An ELF whose section headers were removed still loads, through its program headers.

Packers (UPX among them) strip the section headers; the PT_LOAD segments and the entry
point in the ELF header are all a loader has left. The fixture is a normal program with
those header fields zeroed, so what it should recover is known from the ordinary build.
"""

from __future__ import annotations

from pathlib import Path

from tests.support import CORPUS, analysed

from ouroboros.passes.pipeline import PassPipeline

NOSH = CORPUS / "nosh-elf-x86_64" / "basic.O1"


def test_it_loads_and_maps_an_executable_segment(tmp_path: Path) -> None:
    with analysed(tmp_path, NOSH) as analysis:
        segments = analysis.program.segments()
        assert segments, "no segments were mapped from the program headers"
        assert any(segment.executable for segment in segments)


def test_the_entry_point_is_a_function_that_decompiles(tmp_path: Path) -> None:
    with analysed(tmp_path, NOSH) as analysis:
        entry = int(analysis.program.meta("entry"))
        assert analysis.program.function_at(entry) is not None
        assert PassPipeline().compute(analysis, entry).text
