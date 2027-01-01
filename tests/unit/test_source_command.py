"""`ouro source` writes a whole program as source files, within the limits it is given."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ouroboros.__main__ import main
from ouroboros.api import source

CORPUS = Path(__file__).parents[1] / "corpus"
PROGRAM = CORPUS / "elf-x86_64" / "basic.O2"


def files(folder: Path) -> dict[str, bytes]:
    found = (path for path in folder.rglob("*") if path.is_file())
    return {str(path.relative_to(folder)): path.read_bytes() for path in found}


def test_the_same_files_are_written_with_any_number_of_threads(tmp_path: Path) -> None:
    for jobs in ("1", "8"):
        assert main(["source", str(PROGRAM), "-o", str(tmp_path / jobs), "-j", jobs]) == 0
    one = files(tmp_path / "1")
    assert one == files(tmp_path / "8")
    assert "ouro.h" in one
    # Its types say that the code was read as that of a 64-bit program.
    line = b"static uint32_t gcd(uint32_t param_1, uint32_t param_2)\n{\n"
    assert any(line in text for name, text in one.items() if name.endswith(".c"))


def test_too_little_storage_is_an_error_and_leaves_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    assert main(["source", str(PROGRAM), "-o", str(out), "--storage", "1K"]) == 1
    assert "1000 bytes that may be written" in capsys.readouterr().err
    assert files(out) == {}


def test_a_size_that_is_none_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["source", str(PROGRAM), "-o", str(tmp_path), "--memory", "much"]) == 1
    assert "much" in capsys.readouterr().err


@pytest.mark.parametrize("size", [4, 20, 60])
def test_a_program_that_is_cut_off_in_its_header_is_an_error(
    size: int, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cut = tmp_path / "cut"
    cut.write_bytes(PROGRAM.read_bytes()[:size])
    assert main(["source", str(cut), "-o", str(tmp_path / "out")]) == 1
    assert "ELF" in capsys.readouterr().err


@pytest.mark.parametrize(
    "name", ["elf-x86_64/basic.O2", "elf-aarch64/basic.O1", "elf-i386/rawsys.O1"]
)
def test_a_small_file_says_the_same_of_the_processor(name: str, tmp_path: Path) -> None:
    program = CORPUS / name
    small = tmp_path / "small"
    small.write_bytes(source.stand_in(program.read_bytes()))
    # Bytes that are no ELF file make `processor` open the file that is named.
    whole, stand_in = (source.processor(path, b"") for path in (program, small))
    assert whole == stand_in
    assert json.loads(whole[1])["pointer_size"] in (4, 8)
