"""Recognise known cryptography from the constants it carries, for readability.

Ciphers, hashes and checksums carry fixed tables and magic numbers: the AES
S-box, the SHA-256 round constants, the CRC32 table of a polynomial. When one
turns up in a program's data, the function that uses it is doing that
algorithm, so `ouro` names it (`sha256_transform`, `aes_encrypt`, `crc32`) and
notes what it is. A reader then sees the algorithm instead of a page of shifts
and table lookups (section 21 of CLAUDE.md).

This is identification for readability, the same thing FLIRT, findcrypt and
signsrch do; `ouro` never runs the program, recovers no keys and breaks no
cipher, and a finding states what was recognised without judging it
(section 11 item 8). The table is open data: a plugin or a new row adds a rare
or home-grown algorithm without changing this scanner.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ouroboros.analysis.flow import function_containing
from ouroboros.analysis.session import Analysis
from ouroboros.analysis.signatures import CHUNK, chunks
from ouroboros.core.registry import register_analyzer

CRYPTO = "cryptography"


def _words_le(words: tuple[int, ...]) -> bytes:
    return b"".join(w.to_bytes(4, "little") for w in words)


def _words_be(words: tuple[int, ...]) -> bytes:
    return b"".join(w.to_bytes(4, "big") for w in words)


@dataclass(frozen=True, slots=True)
class Signature:
    """One recognisable algorithm and the bytes that give it away."""

    algorithm: str
    kind: str  # cipher, hash, checksum, encoding
    tells: str  # one plain line: what it is
    patterns: tuple[bytes, ...] = field(default_factory=tuple)
    name: str = ""  # the C name to give an unnamed function that uses it

    @classmethod
    def table(
        cls, algorithm: str, kind: str, tells: str, name: str, words: tuple[int, ...]
    ) -> Signature:
        """A signature from the first words of a constant table, either byte order."""
        return cls(algorithm, kind, tells, (_words_le(words), _words_be(words)), name)

    @classmethod
    def blob(cls, algorithm: str, kind: str, tells: str, name: str, data: bytes) -> Signature:
        """A signature from a byte table carried verbatim (byte order does not matter)."""
        return cls(algorithm, kind, tells, (data,), name)


# The first 256 bytes of the AES forward S-box: carried verbatim by nearly
# every AES implementation, and distinctive enough on its own.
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

SIGNATURES: tuple[Signature, ...] = (
    Signature.blob("AES", "cipher", "AES block cipher (Rijndael forward S-box)", "aes", _AES_SBOX),
    Signature.table(
        "SHA-256",
        "hash",
        "SHA-256 round constants",
        "sha256_transform",
        (
            0x428A2F98,
            0x71374491,
            0xB5C0FBCF,
            0xE9B5DBA5,
            0x3956C25B,
            0x59F111F1,
            0x923F82A4,
            0xAB1C5ED5,
        ),
    ),
    Signature.table(
        "SHA-256",
        "hash",
        "SHA-256 initial hash values",
        "sha256_init",
        (
            0x6A09E667,
            0xBB67AE85,
            0x3C6EF372,
            0xA54FF53A,
            0x510E527F,
            0x9B05688C,
            0x1F83D9AB,
            0x5BE0CD19,
        ),
    ),
    Signature.table(
        "SHA-1",
        "hash",
        "SHA-1 initial hash values",
        "sha1_transform",
        (0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0),
    ),
    Signature.table(
        "MD5",
        "hash",
        "MD5 per-round sine constants",
        "md5_transform",
        (
            0xD76AA478,
            0xE8C7B756,
            0x242070DB,
            0xC1BDCEEE,
            0xF57C0FAF,
            0x4787C62A,
            0xA8304613,
            0xFD469501,
        ),
    ),
    Signature.table(
        "CRC-32",
        "checksum",
        "CRC-32 (IEEE) lookup table",
        "crc32",
        (
            0x00000000,
            0x77073096,
            0xEE0E612C,
            0x990951BA,
            0x076DC419,
            0x706AF48F,
            0xE963A535,
            0x9E6495A3,
        ),
    ),
    Signature.blob(
        "ChaCha/Salsa20",
        "cipher",
        "ChaCha/Salsa20 state constant",
        "chacha_block",
        b"expand 32-byte k",
    ),
)

# A table short enough to print would not be worth labelling; these are not.
_LONGEST = max(len(p) for s in SIGNATURES for p in s.patterns)


@register_analyzer
class Crypto:
    """Names and annotates functions that carry a known cryptographic constant."""

    name = "crypto"
    # After strings and function recovery, so the functions and their data exist.
    priority = 42

    def seed(self, analysis: Analysis) -> None:
        for segment in analysis.program.segments():
            if segment.readable and not segment.executable and segment.file_size:
                analysis.schedule(self.name, segment.start)

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        segment = program.segment_at(address)
        if segment is None or segment.start != address:
            return
        for base, data in chunks(analysis, segment, _LONGEST):
            for signature in SIGNATURES:
                for pattern in signature.patterns:
                    at = data.find(pattern)
                    while at != -1:
                        # A match in the overlap tail is re-found at the start
                        # of the next chunk, so count it there, not twice.
                        if at < CHUNK:
                            self._record(analysis, base + at, signature)
                        at = data.find(pattern, at + 1)

    def _record(self, analysis: Analysis, where: int, signature: Signature) -> None:
        program = analysis.program
        # The functions that reach the constant; name an unnamed one for it.
        users: list[int] = sorted(
            {
                found
                for xref in program.xrefs_to(where)
                if (found := function_containing(analysis, xref.source)) is not None
            }
        )
        names = []
        for entry in users:
            function = program.function_at(entry)
            if function is None:
                continue
            if (
                signature.name
                and function.name == f"FUN_{entry:08x}"
                and program.function_named(signature.name) is None
            ):
                program.rename_function(entry, signature.name)
                names.append(signature.name)
            else:
                names.append(function.name)
        # The finding is kept on the constant, not a function, so decompiling a
        # function (which forgets that function's findings) cannot wipe it; the
        # function it belongs to is named in the detail instead.
        detail = f"{signature.algorithm}: {signature.tells}"
        if names:
            detail += f" (used by {', '.join(names)})"
        program.add_finding(where, CRYPTO, detail)
