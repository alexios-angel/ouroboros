"""Recognise known cryptography from the constants it carries, for readability.

Ciphers, hashes and checksums carry fixed tables and magic numbers: the AES
S-box, the SHA-256 round constants, the CRC32 table of a polynomial. When one
turns up in a program's data, the function that uses it is doing that
algorithm, so `ouro` names it (`sha256_transform`, `aes`, `crc32`) and
notes what it is. A reader then sees the algorithm instead of a page of shifts
and table lookups (section 21 of CLAUDE.md).

This is identification for readability, the same thing FLIRT, findcrypt and
signsrch do; `ouro` never runs the program, recovers no keys and breaks no
cipher, and a finding states what was recognised without judging it
(section 11 item 8). The table is open data: a plugin or a new row adds a rare
or home-grown algorithm without changing this scanner.
"""

from __future__ import annotations

from dataclasses import dataclass

from ouroboros.analysis.flow import function_containing
from ouroboros.analysis.session import Analysis
from ouroboros.analysis.signatures import CHUNK, chunks
from ouroboros.core.registry import register_analyzer

CRYPTO = "cryptography"


def words(*values: int) -> tuple[bytes, bytes]:
    """A table of 32-bit constants as it lies in memory, in either byte order."""
    return (
        b"".join(value.to_bytes(4, "little") for value in values),
        b"".join(value.to_bytes(4, "big") for value in values),
    )


@dataclass(frozen=True, slots=True)
class Signature:
    """One recognisable algorithm and the bytes that give it away."""

    algorithm: str
    # cipher, hash or checksum
    kind: str
    # One plain line: what the constant is.
    tells: str
    # The name for a function that uses it and has none of its own.
    name: str
    # Any one of these, found in the program's data, is a match.
    patterns: tuple[bytes, ...]


# Nearly every AES implementation carries this table as it is.
_AES_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76"
    "ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d83115"
    "04c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f84"
    "53d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa8"
    "51a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d1973"
    "60814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479"
    "e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a"
    "703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df"
    "8ca1890dbfe6426841992d0fb054bb16"
)

# fmt: off
SIGNATURES: tuple[Signature, ...] = (
    Signature("AES", "cipher", "AES forward S-box", "aes", (_AES_SBOX,)),
    Signature("ChaCha/Salsa20", "cipher", "ChaCha/Salsa20 state constant", "chacha_block",
              (b"expand 32-byte k",)),
    Signature("SHA-256", "hash", "SHA-256 round constants", "sha256_transform", words(
        0x428A2F98, 0x71374491, 0xB5C0FBCF, 0xE9B5DBA5,
        0x3956C25B, 0x59F111F1, 0x923F82A4, 0xAB1C5ED5,
    )),
    Signature("SHA-256", "hash", "SHA-256 initial hash values", "sha256_init", words(
        0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A,
        0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19,
    )),
    Signature("SHA-1", "hash", "SHA-1 initial hash values", "sha1_init", words(
        0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0,
    )),
    Signature("MD5", "hash", "MD5 per-round sine constants", "md5_transform", words(
        0xD76AA478, 0xE8C7B756, 0x242070DB, 0xC1BDCEEE,
        0xF57C0FAF, 0x4787C62A, 0xA8304613, 0xFD469501,
    )),
    Signature("CRC-32", "checksum", "CRC-32 (IEEE) lookup table", "crc32", words(
        0x00000000, 0x77073096, 0xEE0E612C, 0x990951BA,
        0x076DC419, 0x706AF48F, 0xE963A535, 0x9E6495A3,
    )),
)
# fmt: on

# A piece of data is read this much past its end, so a constant across two pieces is seen whole.
LONGEST = max(len(pattern) for signature in SIGNATURES for pattern in signature.patterns)


def matches(data: bytes) -> list[tuple[int, Signature]]:
    """Every place in `data` where a known constant starts, in order."""
    found = []
    for signature in SIGNATURES:
        for pattern in signature.patterns:
            at = data.find(pattern)
            while at != -1:
                found.append((at, signature))
                at = data.find(pattern, at + 1)
    return sorted(found, key=lambda match: match[0])


@register_analyzer
class Crypto:
    """Finds known cryptographic constants and names the functions that use them."""

    name = "crypto"
    # After the strings and the functions are known.
    priority = 42

    def seed(self, analysis: Analysis) -> None:
        for segment in analysis.program.segments():
            if segment.readable and not segment.executable and segment.file_size:
                analysis.schedule(self.name, segment.start)

    def run(self, analysis: Analysis, address: int) -> None:
        segment = analysis.program.segment_at(address)
        if segment is None or segment.start != address:
            return
        for base, data in chunks(analysis, segment, LONGEST):
            for at, signature in matches(data):
                # A match in the part shared with the next piece is counted there.
                if at < CHUNK:
                    self._record(analysis, base + at, signature)

    def _record(self, analysis: Analysis, where: int, signature: Signature) -> None:
        program = analysis.program
        users = sorted(
            {
                entry
                for xref in program.xrefs_to(where)
                if (entry := function_containing(analysis, xref.source)) is not None
            }
        )
        names = []
        for entry in users:
            function = program.function_at(entry)
            if function is None:
                continue
            unnamed = function.name == f"FUN_{entry:08x}"
            if unnamed and program.function_named(signature.name) is None:
                program.rename_function(entry, signature.name)
                names.append(signature.name)
            else:
                names.append(function.name)
        # The finding belongs to the constant, not to a function: decompiling a
        # function forgets that function's findings, and this one must stay.
        used = f" (used by {', '.join(names)})" if names else ""
        program.add_finding(where, CRYPTO, f"{signature.algorithm}: {signature.tells}{used}")
