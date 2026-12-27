"""The cryptographic provider of Windows (`advapi32`'s `Crypt*` functions), computed in the model.

A sample that hashes, derives a key and deciphers its own settings can only be
followed if the answers are the real ones, so they are computed: hashes by the
standard library, AES, RC4 and RSA here in plain Python. Every key brought in,
made or sent out and every run of a cipher is an event, which is what a
defender reads this for. Nothing leaves the model.

Behaviour was checked against Wine's `dlls/rsaenh/rsaenh.c` and `implglue.c`
(key blobs, the key derived from a hash, padding, and RSA results stored least
significant byte first); nothing is copied from them.

ponytail: one provider for every name asked; no DES, 3DES or RC2, no signing,
no HMAC, no hashing of data as it is enciphered, CBC and ECB only. Each is
refused as the real provider refuses an algorithm it lacks, never guessed.
"""

from __future__ import annotations

import hashlib
import hmac
import struct
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from ouroboros.emulation.os.process import Process, library
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value

HASHES = {0x8002: "md4", 0x8003: "md5", 0x8004: "sha1", 0x800C: "sha256"}
HASHES |= {0x800D: "sha384", 0x800E: "sha512"}
RC4, RSA_EXCHANGE, RSA_SIGN = 0x6801, 0xA400, 0x2400
AES = {0x660E: 16, 0x660F: 24, 0x6610: 32}
NAMES = {RC4: "RC4", RSA_EXCHANGE: "RSA", RSA_SIGN: "RSA", 0x660E: "AES-128"}
NAMES |= {0x660F: "AES-192", 0x6610: "AES-256"}
SIMPLE, PUBLIC, PRIVATE, PLAIN = 1, 6, 7, 8
CBC, ECB = 1, 2
MORE_DATA, BAD_DATA, BAD_ALGORITHM, BAD_KEY = 234, 0x80090005, 0x80090008, 0x80090003
BAD_TYPE, BAD_HASH = 0x8009000A, 0x80090002


def xtime(a: int) -> int:
    return (a << 1 ^ 0x1B) & 0xFF if a & 0x80 else a << 1


def times(a: int, b: int) -> int:
    """A product in the field AES works in."""
    result = 0
    while b:
        result ^= a if b & 1 else 0
        a, b = xtime(a), b >> 1
    return result


def _boxes() -> tuple[list[int], list[int]]:
    """The substitution table and its inverse: a field inverse, then a fixed mix of bits."""
    box, p, q = [0x63] * 256, 1, 1
    while True:
        p = p ^ xtime(p)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q = (q ^ (0x09 if q & 0x80 else 0)) & 0xFF
        turned = [(q << s | q >> 8 - s) & 0xFF for s in range(5)]
        box[p] = turned[0] ^ turned[1] ^ turned[2] ^ turned[3] ^ turned[4] ^ 0x63
        if p == 1:
            break
    inverse = [0] * 256
    for at, value in enumerate(box):
        inverse[value] = at
    return box, inverse


SBOX, INVERSE = _boxes()
ROWS = [(i + 4 * (i % 4)) % 16 for i in range(16)]
BACK = [(i - 4 * (i % 4)) % 16 for i in range(16)]


def schedule(key: bytes) -> list[list[int]]:
    """The round keys of AES for a key of 16, 24 or 32 bytes."""
    count = len(key) // 4
    words = [list(key[i : i + 4]) for i in range(0, len(key), 4)]
    constant = 1
    for i in range(count, 4 * (count + 7)):
        last = words[-1]
        if i % count == 0:
            last = [SBOX[b] for b in last[1:] + last[:1]]
            last[0] ^= constant
            constant = xtime(constant)
        elif count > 6 and i % count == 4:
            last = [SBOX[b] for b in last]
        words.append([a ^ b for a, b in zip(words[i - count], last, strict=True)])
    return [[b for word in words[r : r + 4] for b in word] for r in range(0, len(words), 4)]


def _mix(state: list[int], by: tuple[int, int, int, int]) -> list[int]:
    return [
        times(state[c + r], by[0])
        ^ times(state[c + (r + 1) % 4], by[1])
        ^ times(state[c + (r + 2) % 4], by[2])
        ^ times(state[c + (r + 3) % 4], by[3])
        for c in range(0, 16, 4)
        for r in range(4)
    ]


def aes_block(keys: list[list[int]], data: bytes, decipher: bool = False) -> bytes:
    """One block of sixteen bytes through AES."""
    last = len(keys) - 1
    if decipher:
        state = [a ^ b for a, b in zip(data, keys[last], strict=True)]
        for turn in range(last - 1, -1, -1):
            state = [INVERSE[state[BACK[i]]] ^ keys[turn][i] for i in range(16)]
            state = _mix(state, (14, 11, 13, 9)) if turn else state
        return bytes(state)
    state = [a ^ b for a, b in zip(data, keys[0], strict=True)]
    for turn in range(1, last + 1):
        state = [SBOX[state[ROWS[i]]] for i in range(16)]
        state = _mix(state, (2, 3, 1, 1)) if turn != last else state
        state = [a ^ b for a, b in zip(state, keys[turn], strict=True)]
    return bytes(state)


@dataclass
class Hash:
    algorithm: int
    # ponytail: what was hashed is kept whole, so a kept machine can be gone back to;
    # a running digest if a sample hashes more than memory likes.
    data: bytearray = field(default_factory=bytearray)
    # A keyed hash (HMAC) holds its secret; a plain one holds none.
    secret: bytes | None = None

    def value(self) -> bytes:
        name = HASHES[self.algorithm]
        if self.secret is not None:
            return hmac.new(self.secret, bytes(self.data), name).digest()
        return hashlib.new(name, bytes(self.data)).digest()


@dataclass
class Key:
    algorithm: int
    material: bytes = b""
    # An RSA key: modulus, public exponent, and the private one when it is held.
    n: int = 0
    e: int = 0
    d: int = 0
    primes: tuple[int, int] = (0, 0)
    mode: int = CBC
    iv: bytes = bytes(16)
    # What chaining carries from one call to the next: the last block, or RC4's state.
    chain: bytes | None = None
    stream: list[int] | None = None

    @property
    def size(self) -> int:
        """Length of the modulus in bytes, for an RSA key."""
        return (self.n.bit_length() + 7) // 8

    def rc4(self, data: bytes) -> bytes:
        if self.stream is None:
            s, j = list(range(256)), 0
            for i in range(256):
                j = (j + s[i] + self.material[i % len(self.material)]) & 0xFF
                s[i], s[j] = s[j], s[i]
            self.stream = [*s, 0, 0]
        s, out = self.stream, bytearray()
        i, j = s[256], s[257]
        for byte in data:
            i = (i + 1) & 0xFF
            j = (j + s[i]) & 0xFF
            s[i], s[j] = s[j], s[i]
            out.append(byte ^ s[(s[i] + s[j]) & 0xFF])
        s[256], s[257] = i, j
        return bytes(out)

    def blocks(self, data: bytes, decipher: bool) -> bytes:
        """Whole blocks through AES in this key's mode, the chain carried on."""
        keys, out = schedule(self.material), bytearray()
        chain = self.iv if self.chain is None else self.chain
        for at in range(0, len(data), 16):
            block = data[at : at + 16]
            if self.mode == ECB:
                out += aes_block(keys, block, decipher)
            elif decipher:
                plain = aes_block(keys, block, True)
                out += bytes(a ^ b for a, b in zip(plain, chain, strict=True))
                chain = block
            else:
                chain = aes_block(keys, bytes(a ^ b for a, b in zip(block, chain, strict=True)))
                out += chain
        self.chain = chain
        return bytes(out)


def drawn(os: Process, count: int) -> bytes:
    """The model's own bytes in place of random ones: the same in every run."""
    start = os.files.drawn
    os.files.drawn += count
    # A hash of the count so far: fixed, yet varied enough for a search for primes to end.
    return hashlib.shake_256(b"ouro" + start.to_bytes(8, "little")).digest(count)


def prime(os: Process, bits: int) -> int:
    """A prime of `bits` bits found from the model's bytes, by Miller and Rabin's test."""
    while True:
        n = int.from_bytes(drawn(os, bits // 8), "big") | 1 << bits - 1 | 1 << bits - 2 | 1
        if all(n % p for p in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)) and all(
            pow(base, n - 1, n) == 1 for base in (2, 3, 5, 7)
        ):
            return n


def held(os: Process, handle: Value, kind: type) -> tuple[Windows, Any]:
    """The model and the key or hash a handle names; when it names none, the error is set."""
    assert isinstance(os, Windows)
    thing = os.store.crypto.get(handle or 0)
    if not isinstance(thing, kind):
        os.last_error = BAD_HASH if kind is Hash else BAD_KEY
        raise LookupError
    return os, thing


def model(name: str, count: int) -> Callable[[Callable[..., Value]], Callable[..., Value]]:
    """Register a model: 1, or 0 with the error set, or an unknown when it cannot tell."""

    def wrap(function: Callable[..., Value]) -> Callable[..., Value]:
        def answered(os: Process, args: list[Value]) -> Value:
            try:
                return function(os, *args)
            except LookupError:
                return 0
            except TypeError:
                # An argument nobody knows met arithmetic.
                return None

        library(name, count)(answered)
        return function

    return wrap


def give(os: Windows, at: Value, size_at: Value, data: bytes) -> int:
    """Hand back bytes the way these functions do: the length always, the bytes if they fit."""
    if not size_at:
        return 0
    room = int.from_bytes(os.engine.read(size_at, 4), "little")
    os.put(size_at, len(data))
    if not at:
        return 1
    if room < len(data):
        os.last_error = MORE_DATA
        return 0
    os.engine.write(at, data)
    return 1


def make(os: Windows, at: Value, thing: Key | Hash) -> int:
    handle = os.handle()
    os.store.crypto[handle] = thing
    os.put(at, handle, os.word)
    return handle


@model("CryptAcquireContextA", 5)
@model("CryptAcquireContextW", 5)
def _provider(os: Process, at: Value, *_rest: Value) -> Value:
    assert isinstance(os, Windows)
    os.put(at, os.handle(), os.word)
    return 1


library("CryptReleaseContext", 2)(lambda _os, _args: 1)


def _random(os: Process, at: Value, count: Value) -> Value:
    if at is None or count is None:
        return None
    os.engine.write(at, drawn(os, count))
    os.engine.emit("random", f"{count} bytes asked for at {at:#x}: given the model's fixed bytes")
    return 1


library("CryptGenRandom", 3)(lambda os, args: _random(os, args[2], args[1]))
# `RtlGenRandom` by its exported name; `BCryptGenRandom` answers 0 for success.
library("SystemFunction036", 2)(lambda os, args: _random(os, args[0], args[1]))
library("BCryptGenRandom", 4)(lambda os, args: _random(os, args[1], args[2]) and 0)

# Hashes


@model("CryptCreateHash", 5)
def _create_hash(
    os: Process, _provider: Value, algorithm: int, _key: Value, _f: Value, at: Value
) -> Value:
    assert isinstance(os, Windows)
    if algorithm not in HASHES or HASHES[algorithm] not in hashlib.algorithms_available:
        os.last_error = BAD_ALGORITHM
        return 0
    make(os, at, Hash(algorithm))
    return 1


@model("CryptHashData", 4)
def _hash_data(os: Process, handle: Value, at: int, count: int, _flags: Value) -> Value:
    held(os, handle, Hash)[1].data += os.engine.read(at, count)
    return 1


@model("CryptGetHashParam", 5)
def _hash_param(
    os: Process, handle: Value, which: int, at: Value, size_at: Value, _f: Value
) -> Value:
    windows, thing = held(os, handle, Hash)
    value = thing.value()
    answers = {1: thing.algorithm.to_bytes(4, "little"), 2: value}
    answers[4] = len(value).to_bytes(4, "little")
    if which not in answers:
        windows.last_error = BAD_TYPE
        return 0
    if which == 2 and at:
        os.engine.emit(
            "hash", f"{HASHES[thing.algorithm]} of {len(thing.data)} bytes: {value.hex()}"
        )
    return give(windows, at, size_at, answers[which])


def _destroy(os: Process, handle: Value) -> Value:
    assert isinstance(os, Windows)
    return int(os.store.crypto.pop(handle or 0, None) is not None)


model("CryptDestroyHash", 1)(_destroy)
model("CryptDestroyKey", 1)(_destroy)


def _duplicate(os: Process, handle: Value, _reserved: Value, _flags: Value, at: Value) -> Value:
    windows, thing = held(os, handle, object)
    make(windows, at, deepcopy(thing))
    return 1


model("CryptDuplicateHash", 4)(_duplicate)
model("CryptDuplicateKey", 4)(_duplicate)

# Keys


def told(os: Process, how: str, key: Key, handle: int) -> None:
    """Put a key on the record: which, how it came, and the key itself."""
    if key.n:
        detail = f"{key.n.bit_length()}-bit RSA, {'private' if key.d else 'public'}: n={key.n:#x}"
    else:
        detail = f"{NAMES.get(key.algorithm, hex(key.algorithm))}: {key.material.hex()}"
    os.engine.emit("key", f"key {handle:#x} {how}: {detail}")


def symmetric(os: Windows, algorithm: int, flags: int) -> int:
    """How many bytes a key of this algorithm has; the top half of the flags may say."""
    asked = flags >> 16
    if algorithm in AES:
        return AES[algorithm]
    if algorithm == RC4:
        return asked // 8 if asked else 16
    os.last_error = BAD_ALGORITHM
    raise LookupError


@model("CryptGenKey", 4)
def _generate(os: Process, _provider: Value, algorithm: int, flags: int, at: Value) -> Value:
    assert isinstance(os, Windows)
    # The two names a caller may give for "the provider's exchange key" and "its signing key".
    algorithm = {1: RSA_EXCHANGE, 2: RSA_SIGN}.get(algorithm, algorithm)
    if algorithm in (RSA_EXCHANGE, RSA_SIGN):
        bits = flags >> 16 or 2048
        p, q = prime(os, bits // 2), prime(os, bits // 2)
        key = Key(algorithm, n=p * q, e=65537, primes=(p, q))
        key.d = pow(key.e, -1, (p - 1) * (q - 1))
    else:
        key = Key(algorithm, drawn(os, symmetric(os, algorithm, flags)))
    told(os, "made from the model's fixed bytes", key, make(os, at, key))
    return 1


@model("CryptDeriveKey", 5)
def _derive(
    os: Process, _provider: Value, algorithm: int, base: Value, flags: int, at: Value
) -> Value:
    windows, thing = held(os, base, Hash)
    size, value = symmetric(windows, algorithm, flags), thing.value()
    if len(value) < size:
        # A hash shorter than the key is stretched: hashed again under two fixed paddings.
        name = HASHES[thing.algorithm]
        value = b"".join(
            hashlib.new(name, bytes(pad ^ b for b in value.ljust(64, b"\0"))).digest()
            for pad in (0x36, 0x5C)
        )
    key = Key(algorithm, value[:size])
    told(os, f"derived from a {HASHES[thing.algorithm]} hash", key, make(windows, at, key))
    return 1


def header(kind: int, algorithm: int) -> bytes:
    return bytes([kind, 2, 0, 0]) + algorithm.to_bytes(4, "little")


def number(data: bytes, at: int, size: int) -> int:
    if len(data) < at + size:
        raise LookupError
    return int.from_bytes(data[at : at + size], "little")


def wrap(os: Process, key: Key, data: bytes) -> bytes:
    """RSA with the first kind of padding, the result least significant byte first."""
    fill = bytes(b or 1 for b in drawn(os, key.size - 3 - len(data)))
    block = int.from_bytes(b"\0\2" + fill + b"\0" + data, "big")
    return pow(block, key.e, key.n).to_bytes(key.size, "little")


def unwrap(os: Windows, key: Key, data: bytes) -> bytes:
    block = pow(int.from_bytes(data, "little"), key.d, key.n).to_bytes(key.size, "big")
    end = block.find(b"\0", 2)
    if not key.d or block[:2] != b"\0\2" or end < 10:
        os.last_error = BAD_DATA
        raise LookupError
    return block[end + 1 :]


@model("CryptImportKey", 6)
def _import(
    os: Process, _provider: Value, at: int, count: int, with_key: Value, _f: Value, to: Value
) -> Value:
    assert isinstance(os, Windows)
    blob = os.engine.read(at, min(count, 1 << 16))
    kind, algorithm = (blob[0], number(blob, 4, 4)) if len(blob) >= 8 else (0, 0)
    os.last_error = BAD_DATA
    if kind == PLAIN:
        key = Key(algorithm, blob[12 : 12 + number(blob, 8, 4)])
    elif kind in (PUBLIC, PRIVATE):
        size = number(blob, 12, 4) // 8
        key = Key(algorithm, n=number(blob, 20, size), e=number(blob, 16, 4))
        if kind == PRIVATE:
            half = size // 2
            key.primes = (number(blob, 20 + size, half), number(blob, 20 + size + half, half))
            key.d = number(blob, 20 + size + 5 * half, size)
    elif kind == SIMPLE:
        outer = held(os, with_key, Key)[1]
        key = Key(algorithm, unwrap(os, outer, blob[12 : 12 + outer.size]))
    else:
        os.last_error = BAD_TYPE
        return 0
    os.last_error = 0
    told(os, f"brought in from a blob of {count} bytes", key, make(os, to, key))
    return 1


@model("CryptExportKey", 6)
def _export(
    os: Process, handle: Value, to_key: Value, kind: int, _f: Value, at: Value, size_at: Value
) -> Value:
    windows, key = held(os, handle, Key)
    if kind == PLAIN and key.material:
        blob = header(PLAIN, key.algorithm) + len(key.material).to_bytes(4, "little") + key.material
    elif kind == SIMPLE and key.material:
        outer = held(os, to_key, Key)[1]
        blob = header(SIMPLE, key.algorithm) + RSA_EXCHANGE.to_bytes(4, "little")
        # Asked only for the length, nothing is drawn, so asking twice changes nothing.
        blob += wrap(os, outer, key.material) if at else bytes(outer.size)
    elif kind in (PUBLIC, PRIVATE) and key.n and (kind == PUBLIC or key.d):
        size, (p, q) = key.size, key.primes
        blob = header(kind, key.algorithm) + (b"RSA1" if kind == PUBLIC else b"RSA2")
        blob += (size * 8).to_bytes(4, "little") + key.e.to_bytes(4, "little")
        blob += key.n.to_bytes(size, "little")
        if kind == PRIVATE:
            if not p:
                windows.last_error = BAD_KEY
                return 0
            parts = (p, q, key.d % (p - 1), key.d % (q - 1), pow(q, -1, p))
            blob += b"".join(part.to_bytes(size // 2, "little") for part in parts)
            blob += key.d.to_bytes(size, "little")
    else:
        windows.last_error = BAD_TYPE
        return 0
    if at:
        sort = {PLAIN: "plain", SIMPLE: "wrapped", PUBLIC: "public", PRIVATE: "private"}[kind]
        told(os, f"sent out as a {sort} blob of {len(blob)} bytes", key, handle or 0)
    return give(windows, at, size_at, blob)


@model("CryptSetKeyParam", 4)
def _set_param(os: Process, handle: Value, which: int, at: int, _flags: Value) -> Value:
    key = held(os, handle, Key)[1]
    if which == 1:
        key.iv, key.chain = os.engine.read(at, 16), None
    elif which == 4:
        key.mode = int.from_bytes(os.engine.read(at, 4), "little")
    # Padding has one kind, and the other settings change nothing computed here.
    return 1


@model("CryptGetKeyParam", 5)
def _get_param(
    os: Process, handle: Value, which: int, at: Value, size_at: Value, _f: Value
) -> Value:
    windows, key = held(os, handle, Key)
    bits = key.n.bit_length() if key.n else len(key.material) * 8
    block = bits if key.n else 128 if key.algorithm in AES else 0
    answers = {1: key.iv, 7: key.algorithm.to_bytes(4, "little"), 4: key.mode.to_bytes(4, "little")}
    answers |= {8: block.to_bytes(4, "little"), 9: bits.to_bytes(4, "little")}
    if which not in answers:
        windows.last_error = BAD_TYPE
        return 0
    return give(windows, at, size_at, answers[which])


# Ciphers


def refuse(os: Windows, error: int) -> int:
    os.last_error = error
    raise LookupError


def run(os: Windows, key: Key, data: bytes, final: bool, decipher: bool) -> bytes:
    """`data` through the key's cipher, as the provider pads and chains it."""
    if key.n:
        return unwrap(os, key, data) if decipher else wrap(os, key, data)
    if key.algorithm == RC4:
        return key.rc4(data)
    if key.algorithm not in AES or key.mode not in (CBC, ECB):
        refuse(os, BAD_ALGORITHM)
    if not decipher and final:
        data += bytes([16 - len(data) % 16]) * (16 - len(data) % 16)
    if len(data) % 16:
        refuse(os, BAD_DATA)
    out = key.blocks(data, decipher)
    if final:
        key.chain = None
        if decipher:
            if not out or not 1 <= out[-1] <= 16 or out[-out[-1] :] != out[-1:] * out[-1]:
                refuse(os, BAD_DATA)
            out = out[: -out[-1]]
    return out


def cipher(decipher: bool) -> Callable[..., Value]:
    def answer(
        os: Process,
        handle: Value,
        _hash: Value,
        final: int,
        _flags: Value,
        at: Value,
        size_at: int,
        room: int = 1 << 32,
    ) -> Value:
        windows, key = held(os, handle, Key)
        count = int.from_bytes(os.engine.read(size_at, 4), "little")
        block = key.algorithm in AES
        if not decipher and (not at or count > room):
            # Asked how much room the result needs.
            need = key.size if key.n else count + 16 - count % 16 if block and final else count
            windows.put(size_at, need)
            return 1 if not at else refuse(windows, MORE_DATA)
        if not at:
            return None
        before = deepcopy(key)
        out = run(windows, key, os.engine.read(at, count), bool(final), decipher)
        windows.put(size_at, len(out))
        if len(out) > room:
            windows.store.crypto[handle or 0] = before
            refuse(windows, MORE_DATA)
        os.engine.write(at, out)
        verb, name = "deciphered" if decipher else "enciphered", NAMES[key.algorithm]
        detail = f"{count} bytes at {at:#x} {verb} with {name}, key {handle:#x}"
        os.engine.emit("cipher", detail, "" if decipher else "T1486")
        return 1

    return answer


model("CryptEncrypt", 7)(cipher(False))
model("CryptDecrypt", 6)(cipher(True))


BAD_TAG, BAD_ENCODING = 0x8009310B, 0x80093102


def _der(data: bytes, at: int) -> tuple[int, bytes, int]:
    """One DER value at `at`: its tag, its contents, and where the next one starts."""
    tag, length, at = data[at], data[at + 1], at + 2
    if length & 0x80:
        count = length & 0x7F
        length, at = int.from_bytes(data[at : at + count], "big"), at + count
    if at + length > len(data):
        raise IndexError
    return tag, data[at : at + length], at + length


def rsa_public_blob(encoded: bytes) -> bytes | None:
    """An RSA public key written in DER (a sequence of modulus and exponent) as the blob
    the provider imports; nothing when the bytes are not that."""
    try:
        tag, body, _ = _der(encoded, 0)
        first, modulus, then = _der(body, 0)
        second, exponent, _ = _der(body, then)
    except IndexError:
        return None
    if (tag, first, second) != (0x30, 2, 2):
        return None
    modulus = modulus.lstrip(b"\0")
    head = (6, 2, 0, 0xA400, b"RSA1", 8 * len(modulus), int.from_bytes(exponent, "big"))
    return struct.pack("<2BHI4s2I", *head) + modulus[::-1]


@library("CryptDecodeObjectEx", 8)
def _decode_object(os: Process, args: list[Value]) -> Value:
    """Checked against Wine's `dlls/crypt32/decode.c`: with the allocate flag the record is
    made for the caller and its address left; else it is copied if there is room.

    ponytail: an RSA public key (structure 19) only; every other structure is nobody-knows.
    """
    assert isinstance(os, Windows)
    _, wanted, encoded, size, flags, _, to, counted = args
    if wanted != 19 or None in (encoded, size, flags) or not counted:
        return None
    blob = rsa_public_blob(os.engine.read(encoded or 0, size or 0))
    if blob is None:
        os.last_error = BAD_TAG
        return 0
    if (flags or 0) & 0x8000:
        made = os.allocate(len(blob))
        os.engine.write(made, blob)
        os.words(to or 0, made)
    elif to:
        if int.from_bytes(os.engine.read(counted, 4), "little") < len(blob):
            os.put(counted, len(blob))
            os.last_error = MORE_DATA
            return 0
        os.engine.write(to, blob)
    os.put(counted, len(blob))
    return 1
