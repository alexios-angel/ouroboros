"""`ouro describe`: what is at an address."""

from __future__ import annotations

from pathlib import Path

from tests.support import CORPUS, analysed

from ouroboros.__main__ import main

BINARY = CORPUS / "elf-x86_64" / "basic.O2"


def test_an_address_is_described_by_segment_symbol_and_function(tmp_path: Path) -> None:
    with analysed(tmp_path, BINARY) as analysis:
        program = analysis.program
        gcd = program.function_named("gcd")
        assert gcd is not None
        at_entry = program.describe(gcd.entry)
        inside = program.describe(gcd.entry + 4)
        nowhere = program.describe(1)
        text_address, _, text = next(iter(program.strings()))
        string = program.describe(text_address)
    assert at_entry[0].startswith("segment .text r-x")
    assert "symbol gcd" in at_entry and "function gcd, 0x0 from its entry" in at_entry
    assert any(line.startswith("instruction ") for line in at_entry)
    assert "symbol gcd + 0x4" in inside
    assert nowhere == ["0x1 is in no segment of the program"]
    assert f"string {text!r}" in string


def test_the_command_takes_a_name_or_an_address(tmp_path: Path, capsys) -> None:
    project = ["--project", str(tmp_path / "p.ouro")]
    assert main(["analyze", str(BINARY), *project]) == 0
    capsys.readouterr()
    assert main(["describe", str(BINARY), "gcd", *project]) == 0
    by_name = capsys.readouterr().out
    assert main(["describe", str(BINARY), by_name.split()[0], *project]) == 0
    assert capsys.readouterr().out == by_name
    assert main(["describe", str(BINARY), "no_such_symbol", *project]) == 1
