"""Open-source libraries recognised from the banner text they carry."""

from __future__ import annotations

from pathlib import Path

from tests.support import CORPUS, analysed

from ouroboros.analysis.crypto import CRYPTO
from ouroboros.analysis.libraries import LIBRARY, identify


def _found(analysis, kind: str) -> list[str]:
    rows = analysis.program.execute("SELECT detail FROM findings WHERE kind = ?", (kind,))
    return [detail for (detail,) in rows.fetchall()]


def test_a_banner_names_the_library_and_its_version() -> None:
    zlib = identify(" deflate 1.3 Copyright 1995-2023 Jean-loup Gailly and Mark Adler ")
    assert zlib is not None and (zlib[0].library, zlib[1]) == ("zlib", "1.3")
    openssl = identify("OpenSSL 3.0.13 30 Jan 2024")
    assert openssl is not None and (openssl[0].library, openssl[1]) == ("OpenSSL", "3.0.13")
    png = identify("libpng version 1.6.43")
    assert png is not None and png[1] == "1.6.43"
    sqlite = identify("SQLite format 3")
    assert sqlite is not None and sqlite[1] == ""


def test_ordinary_text_is_not_a_banner() -> None:
    for text in ("deflate the buffer", "cannot inflate ", "MyOpenSSL 1.0", "usage: %s file\n"):
        assert identify(text) is None, text


def test_zlib_is_found_in_a_stripped_program(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "libs-elf-x86_64" / "packs.O1") as analysis:
        libraries = _found(analysis, LIBRARY)
        crypto = _found(analysis, CRYPTO)
        names = {function.name for function in analysis.program.functions()}
    assert len(libraries) == 1 and libraries[0].startswith("zlib 1.")
    # The checksum inside the library is recognised too, and named.
    assert any(detail.startswith("CRC-32") for detail in crypto)
    assert "crc32" in names


def test_the_plain_corpus_carries_no_library(tmp_path: Path) -> None:
    for binary in sorted((CORPUS / "elf-x86_64").glob("*.O2")):
        with analysed(tmp_path, binary) as analysis:
            assert _found(analysis, LIBRARY) == [], binary.name
