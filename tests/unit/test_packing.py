"""Signs of packing: entropy, odd sections, packer names and imports (section 16)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
from tests.support import CORPUS, analysed

from ouroboros.__main__ import main
from ouroboros.analysis.packing import (
    INDICATOR,
    PACKED,
    PACKED_WITH_IMPORTS,
    PACKING,
    PLAIN,
    entropy,
    import_signs,
    label_of,
)

PLAIN_BINARIES = [
    "elf-x86_64/basic.O2",
    "elf-x86_64/basic.stripped",
    "elf-aarch64/basic.O1",
    "macho-arm64/basic.O1",
    "os-pe-x86_64/winblock.O1.exe",
    "unpack-elf-x86_64/selfdecode.O1",
    "crypto-elf-x86_64/digest.O1",
    "os-elf-x86_64/rawsys.O1",
]


def _found(analysis, kind: str) -> list[str]:
    rows = analysis.program.execute("SELECT detail FROM findings WHERE kind = ?", (kind,))
    return [detail for (detail,) in rows.fetchall()]


def test_entropy_runs_from_none_to_eight_bits() -> None:
    assert entropy(Counter()) == 0.0
    assert entropy(Counter(bytes(4096))) == 0.0
    assert entropy(Counter(bytes(range(256)) * 4)) == pytest.approx(8.0)
    assert entropy(Counter(b"abab")) == pytest.approx(1.0)


def test_one_sign_alone_never_labels_a_file() -> None:
    assert label_of(1, 0, False) == PLAIN, "entropy alone flags every compressed resource"
    assert label_of(0, 2, True) == PLAIN, "imports alone say nothing about the code"
    assert label_of(2, 0, False) == PACKED
    assert label_of(1, 1, False) == PACKED
    assert label_of(1, 1, True) == PACKED_WITH_IMPORTS


def test_imports_that_only_fetch_other_imports_are_a_sign() -> None:
    signs, reaching = import_signs(["GetProcAddress", "LoadLibraryA"])
    assert len(signs) == 1 and "GetProcAddress, LoadLibraryA" in signs[0] and not reaching
    assert import_signs(["puts", "dlopen"]) == ([], False)
    assert import_signs([]) == ([], False)
    signs, reaching = import_signs(["puts", "WriteProcessMemory"])
    assert reaching and "WriteProcessMemory" in signs[0]


def test_the_noisy_fixture_is_labelled_with_every_sign_printed(tmp_path: Path, capsys) -> None:
    binary = CORPUS / "packing-elf-x86_64" / "noisy.O1"
    with analysed(tmp_path, binary) as analysis:
        signs = _found(analysis, INDICATOR)
        labels = _found(analysis, PACKING)
        assert analysis.program.meta("packing") == PACKED
    assert len(signs) == 3
    assert any("UPX1 holds 7.9" in sign for sign in signs)
    assert any("writable and executable" in sign for sign in signs)
    assert any("a name UPX leaves" in sign for sign in signs)
    assert labels == [f"{PACKED}: 3 signs; the code in the file may not be what runs"]
    project = str(tmp_path / "r.ouro")
    assert main(["analyze", str(binary), "--project", project]) == 0
    capsys.readouterr()
    assert main(["report", str(binary), "--project", project]) == 0
    assert f"packing: {PACKED}" in capsys.readouterr().out


def test_a_file_with_no_format_is_not_judged_by_permissions_it_does_not_state(
    tmp_path: Path,
) -> None:
    from ouroboros.loaders.common import load_binary

    for name in ("blob.bin", "blob.hex"):
        binary = CORPUS / "raw-x86_64" / name
        options = {"language": "x86:LE:64:default"}
        load_binary(binary, tmp_path / f"{name}.ouro", options=options).close()
        with analysed(tmp_path, binary) as analysis:
            assert analysis.program.meta("packing") == PLAIN
            assert _found(analysis, INDICATOR) == []


@pytest.mark.parametrize("name", PLAIN_BINARIES)
def test_plain_programs_are_plain(name: str, tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / name) as analysis:
        assert analysis.program.meta("packing") == PLAIN
        assert _found(analysis, PACKING) == []
        assert _found(analysis, INDICATOR) == [], "no sign fires on an ordinary build"
