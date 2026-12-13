"""Code a program decrypts into itself at run time, recovered by emulation.

The fixture holds an XOR-encoded copy of a function and decodes it into a
static buffer before calling it; the bytes in the file are not the
instructions that run. `ouro` never runs the program: the unpacker is followed
in the bounded emulator and what it writes then enters is the recovered code.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.support import CORPUS, analysed

from ouroboros.__main__ import main
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.unpack import PACKED, UNPACKED, _region, unpack_all

# Per fixture: the entry the code is unpacked to, its raw bytes, and the
# instructions they decode to (the file never holds these; the run writes them).
FIXTURES = {
    "unpack-elf-x86_64": (0x104030, "8d472ac3", ["LEA EAX,[RDI + 0x2a]", "RET"]),
    "unpack-elf-aarch64": (0x1030784, "00a80011c0035fd6", ["add w0, w0, #0x2a", "ret"]),
}


@pytest.mark.parametrize("folder", FIXTURES)
def test_recovered_bytes_equal_the_hidden_function(folder: str, tmp_path: Path) -> None:
    entry, want_hex, _ = FIXTURES[folder]
    with analysed(tmp_path, CORPUS / folder / "selfdecode.O1") as analysis:
        found = dict(unpack_all(analysis))
    assert entry in found
    assert found[entry].hex() == want_hex


@pytest.mark.parametrize("folder", FIXTURES)
def test_recovered_region_disassembles_to_the_hidden_instructions(
    folder: str, tmp_path: Path
) -> None:
    entry, want_hex, want_text = FIXTURES[folder]
    with analysed(tmp_path, CORPUS / folder / "selfdecode.O1") as analysis:
        unpack_all(analysis)
        # Drain the disassembly the recovery scheduled for the written region.
        Scheduler(analysis).run()
        rows = analysis.program.execute(
            "SELECT text FROM instructions WHERE address >= ? AND address < ? ORDER BY address",
            (entry, entry + len(want_hex) // 2),
        ).fetchall()
    assert [text for (text,) in rows] == want_text


@pytest.mark.parametrize("folder", FIXTURES)
def test_finding_names_writer_and_entry(folder: str, tmp_path: Path) -> None:
    entry, _, _ = FIXTURES[folder]
    with analysed(tmp_path, CORPUS / folder / "selfdecode.O1") as analysis:
        unpack_all(analysis)
        findings = analysis.program.execute(
            "SELECT address, detail FROM findings WHERE kind = ?", (UNPACKED,)
        ).fetchall()
    assert any(address == entry and "written by 0x" in detail for address, detail in findings)


@pytest.mark.parametrize("folder", FIXTURES)
def test_recovered_function_decompiles_to_its_golden(folder: str, tmp_path: Path) -> None:
    entry, _, _ = FIXTURES[folder]
    golden = CORPUS / "golden" / "c-unpacked" / f"{folder}.selfdecode.O1.c"
    binary = CORPUS / folder / "selfdecode.O1"
    out = tmp_path / "out.c"
    assert (
        main(
            [
                "unpack",
                str(binary),
                "--project",
                str(tmp_path / "p.ouro"),
                "--function",
                f"unpacked_{entry:#x}",
                "-o",
                str(out),
            ]
        )
        == 0
    )
    assert out.read_text() == golden.read_text(encoding="utf-8")


def test_a_region_whose_key_is_unknown_is_not_decoded() -> None:
    # The decision that separates recoverable from not: a written byte the
    # emulator could not resolve leaves the region unknown, so it is reported
    # as packed, never guessed into instructions.
    assert _region({0x100: 0x90, 0x101: None, 0x102: 0x90}, 0x100) is None
    assert _region({0x100: 0x90, 0x101: 0x91}, 0x100) == (0x100, b"\x90\x91")
    assert PACKED != UNPACKED
