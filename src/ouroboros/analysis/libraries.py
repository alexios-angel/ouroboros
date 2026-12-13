"""Recognise well-known open-source libraries from the text they carry.

Most libraries keep a banner in their data: zlib's ` deflate 1.3 Copyright`,
`OpenSSL 3.0.13 30 Jan 2024`, `libpng version 1.6.43`. The string scanner has
already recorded the program's strings, so a banner names the library, and
usually its version, even in a file with no symbols (CLAUDE.md section 21
item 10, the first of its three layers).

A finding says which text was found. It is evidence that the library's code
is in the file, not proof of the exact build.
"""

from __future__ import annotations

from dataclasses import dataclass

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_analyzer

LIBRARY = "library"
_VERSION = frozenset("0123456789.")


@dataclass(frozen=True, slots=True)
class Banner:
    library: str
    # cryptography, compression, image, database, network, parsing
    kind: str
    # The text that gives the library away; a version, if any, follows it.
    marker: str


BANNERS: tuple[Banner, ...] = (
    Banner("zlib", "compression", "deflate "),
    Banner("zlib", "compression", "inflate "),
    Banner("OpenSSL", "cryptography", "OpenSSL "),
    Banner("BoringSSL", "cryptography", "BoringSSL"),
    Banner("LibreSSL", "cryptography", "LibreSSL "),
    Banner("wolfSSL", "cryptography", "wolfSSL "),
    Banner("Mbed TLS", "cryptography", "mbed TLS "),
    Banner("Mbed TLS", "cryptography", "Mbed TLS "),
    Banner("libsodium", "cryptography", "libsodium"),
    Banner("libgcrypt", "cryptography", "Libgcrypt "),
    Banner("Crypto++", "cryptography", "Crypto++"),
    Banner("zstd", "compression", "zstd "),
    Banner("bzip2", "compression", "bzip2/libbzip2: "),
    Banner("LZ4", "compression", "LZ4 library"),
    Banner("libpng", "image", "libpng version "),
    Banner("libjpeg", "image", "Independent JPEG Group"),
    Banner("SQLite", "database", "SQLite format 3"),
    Banner("libcurl", "network", "libcurl/"),
    Banner("libxml2", "parsing", "libxml2"),
    Banner("PCRE", "parsing", "PCRE2 "),
    Banner("expat", "parsing", "expat_"),
)


def identify(text: str) -> tuple[Banner, str] | None:
    """The library a string is the banner of, and the version it states ("" if none)."""
    for banner in BANNERS:
        at = text.find(banner.marker)
        if at == -1:
            continue
        rest = text[at + len(banner.marker) :]
        version = rest[: next((i for i, c in enumerate(rest) if c not in _VERSION), len(rest))]
        # A word that merely ends with the marker ("xinflate ") is not a banner,
        # and "deflate " alone is an English word: zlib's is followed by a version.
        starts = at == 0 or not text[at - 1].isalnum()
        needs_version = banner.marker.endswith(" ")
        if starts and (version[:1].isdigit() or not needs_version):
            return banner, version.strip(".")
    return None


@register_analyzer
class Libraries:
    """Reports each library whose banner is among the program's strings."""

    name = "libraries"
    # After the strings are recorded.
    priority = 44

    def seed(self, analysis: Analysis) -> None:
        analysis.schedule(self.name, 0)

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        for where, _, text in program.strings():
            found = identify(text)
            if found is None:
                continue
            banner, version = found
            named = f"{banner.library} {version}".strip()
            program.add_finding(
                where, LIBRARY, f"{named} ({banner.kind}): carries {text.strip()!r}"
            )
