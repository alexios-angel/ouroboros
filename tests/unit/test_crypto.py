"""Known cryptography recognised from the constants it carries (section 21).

The fixture carries a CRC-32 table and the AES S-box verbatim. `ouro` finds
them, names the stripped functions that use them, and records a finding, so the
C reads as `crc32` and `aes` instead of a page of table lookups.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.support import CORPUS, analysed

from ouroboros.__main__ import main
from ouroboros.analysis.crypto import CHUNK, CRYPTO, LONGEST, SIGNATURES, matches, words


def _algorithms(analysis) -> set[str]:
    rows = analysis.program.execute(
        "SELECT detail FROM findings WHERE kind = ?", (CRYPTO,)
    ).fetchall()
    return {detail.split(":", 1)[0] for (detail,) in rows}


@pytest.mark.parametrize("folder", ["crypto-elf-x86_64", "crypto-elf-aarch64"])
def test_the_carried_constants_are_identified(folder: str, tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / folder / "digest.O1") as analysis:
        found = _algorithms(analysis)
    assert {"AES", "CRC-32"} <= found


def test_stripped_functions_are_named_for_their_algorithm(tmp_path: Path) -> None:
    # The x86 fixture is stripped, so the two functions have no names of their
    # own; recognition gives them readable ones.
    with analysed(tmp_path, CORPUS / "crypto-elf-x86_64" / "digest.O1") as analysis:
        names = {f.name for f in analysis.program.functions()}
    assert {"aes", "crc32"} <= names


@pytest.mark.parametrize("function", ["crc32", "aes"])
def test_named_function_matches_its_golden(function: str, tmp_path: Path) -> None:
    binary = CORPUS / "crypto-elf-x86_64" / "digest.O1"
    golden = CORPUS / "golden" / "c-crypto" / f"crypto-elf-x86_64.{function}.c"
    out = tmp_path / "out.c"
    assert (
        main(
            [
                "decompile",
                str(binary),
                "--project",
                str(tmp_path / "p.ouro"),
                "--function",
                function,
                "-o",
                str(out),
            ]
        )
        == 0
    )
    assert out.read_text() == golden.read_text(encoding="utf-8")


def test_no_cryptography_found_in_the_plain_corpus(tmp_path: Path) -> None:
    # The signatures must be specific: a program that does no cryptography
    # carries none of these constants.
    for binary in sorted((CORPUS / "elf-x86_64").glob("*.O0")):
        with analysed(tmp_path, binary) as analysis:
            assert _algorithms(analysis) == set(), f"false positive in {binary.name}"


def test_a_table_is_matched_in_either_byte_order() -> None:
    little, big = words(0x428A2F98, 0x71374491)
    assert little == bytes.fromhex("982f8a4291443771")
    assert big == bytes.fromhex("428a2f9871374491")
    for signature in SIGNATURES:
        for pattern in signature.patterns:
            assert [found.name for _, found in matches(b"\0" * 5 + pattern)] == [signature.name]


def test_a_constant_across_two_pieces_is_seen_once() -> None:
    # A piece of data is read LONGEST bytes past its end, so a constant that
    # starts in one piece and ends in the next is whole in the first, and the
    # second, which starts after it began, does not hold its start at all.
    sbox = SIGNATURES[0].patterns[0]
    start = CHUNK - 10
    data = bytes(start) + sbox + bytes(CHUNK)
    first, second = data[: CHUNK + LONGEST], data[CHUNK : 2 * CHUNK + LONGEST]
    assert [at for at, _ in matches(first) if at < CHUNK] == [start]
    assert [at for at, _ in matches(second) if at < CHUNK] == []
