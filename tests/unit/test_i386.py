"""A 32-bit x86 ELF program: where its import stubs start, and a call that goes nowhere."""

from __future__ import annotations

from pathlib import Path

from tests.support import CORPUS, analysed

from ouroboros.analysis.syscalls import RAW_CALL
from ouroboros.passes.pipeline import PassPipeline

STUBS = CORPUS / "elf-i386" / "stubs.O1"


def test_import_stubs_start_sixteen_bytes_apart(tmp_path: Path) -> None:
    """The file says an entry is 4 bytes, which would start a function inside each stub."""
    with analysed(tmp_path, STUBS) as analysis:
        program = analysis.program
        plt = next(segment for segment in program.segments() if segment.name == ".plt")
        inside = range(plt.start, plt.start + plt.size)
        assert sorted(at for at, _ in program.entries() if at in inside) == list(inside[::16])


def test_every_function_has_code_at_its_entry_and_decompiles(tmp_path: Path) -> None:
    with analysed(tmp_path, STUBS) as analysis:
        program = analysis.program
        entries = [entry for (entry,) in program.execute("SELECT entry FROM functions")]
        assert len(entries) >= 4
        for entry in entries:
            starts = program.execute("SELECT 1 FROM blocks WHERE start = ?", (entry,)).fetchone()
            assert starts, f"no code at {entry:#x}"
            assert PassPipeline().compute(analysis, entry).text


def test_a_call_to_where_the_file_maps_nothing_is_a_finding_not_a_function(tmp_path: Path) -> None:
    with analysed(tmp_path, STUBS) as analysis:
        program = analysis.program
        assert program.function_at(0) is None
        calls = [(kind, detail) for _, kind, detail in program.findings() if "0x0" in detail]
        assert [kind for kind, _ in calls] == ["call outside the program"], calls


RAWSYS = CORPUS / "elf-i386" / "rawsys.O1"


def test_int_0x80_system_calls_are_named(tmp_path: Path) -> None:
    """A 32-bit program enters the kernel with `int 0x80`, its number in EAX."""
    with analysed(tmp_path, RAWSYS) as analysis:
        program = analysis.program
        found = [
            d for (d,) in program.execute("SELECT detail FROM findings WHERE kind = ?", (RAW_CALL,))
        ]
        assert sorted(detail.split()[0] for detail in found) == ["exit", "getpid", "write"]
        entry = int(program.meta("entry"))
        text = PassPipeline().compute(analysis, entry).text
        # The text's address comes from a position-independent helper call,
        # which is not followed yet, so only the call's shape is checked.
        assert "write(1, " in text and ", 6);" in text
        assert "= getpid();" in text
        assert "exit(" in text
        assert "swi" not in text
