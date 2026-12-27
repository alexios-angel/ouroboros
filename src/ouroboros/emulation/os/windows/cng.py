"""The newer Windows cryptographic interface (CNG, `bcrypt.dll`), on the provider's ciphers.

Hashes, AES and RC4 are those of `crypt.py`; this module is only how CNG asks for
them. Each function answers an NTSTATUS. What each takes and gives follows Wine's
dlls/bcrypt/bcrypt_main.c.

ponytail: no HMAC, no GCM or CFB chaining, no RSA or elliptic-curve keys, no key
derivation (`BCryptDeriveKeyPBKDF2`); each is refused as not supported and so is seen.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass

from ouroboros.emulation.os.windows.crypt import (
    AES,
    CBC,
    ECB,
    HASHES,
    NAMES,
    RC4,
    Hash,
    Key,
    held,
    make,
    run,
    told,
)
from ouroboros.emulation.os.windows.declare import windows
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value

INVALID_HANDLE, NOT_SUPPORTED, TOO_SMALL, INVALID_PARAMETER = (
    0xC0000008,
    0xC00000BB,
    0xC0000023,
    0xC000000D,
)
DIGESTS = {name.upper(): number for number, name in HASHES.items()}
SIZES = {size: number for number, size in AES.items()}
MODES = {"ChainingModeCBC": CBC, "ChainingModeECB": ECB}
PADDED = 1


@dataclass
class Provider:
    """An algorithm asked for by name, and the chaining mode its keys start with."""

    name: str
    mode: int = CBC
    # Opened with the HMAC flag: its hashes are keyed with the secret they are made with.
    keyed: bool = False


def cng(name: str, count: int) -> Callable[[Callable[..., Value]], Callable[..., Value]]:
    """Register a model: its status, a bad handle's status, or an unknown when it cannot tell."""

    def wrap(function: Callable[..., Value]) -> Callable[..., Value]:
        def answered(os: Windows, args: list[Value]) -> Value:
            try:
                return function(os, *args)
            except LookupError:
                return INVALID_HANDLE
            except TypeError:
                return None

        windows(name, count)(answered)
        return function

    return wrap


@cng("BCryptOpenAlgorithmProvider", 4)
def _open(os: Windows, at: Value, name_at: int, _implementation: Value, flags: Value) -> Value:
    name = os.text(name_at, wide=True)
    if name is None:
        return None
    if name not in DIGESTS and name not in ("AES", "RC4", "RNG"):
        return NOT_SUPPORTED
    handle = os.handle()
    os.store.crypto[handle] = Provider(name, keyed=bool((flags or 0) & 8))
    os.put(at, handle, os.word)
    return 0


@cng("BCryptCloseAlgorithmProvider", 2)
@cng("BCryptDestroyKey", 1)
@cng("BCryptDestroyHash", 1)
def _close(os: Windows, handle: Value, *_flags: Value) -> Value:
    return 0 if os.store.crypto.pop(handle or 0, None) is not None else INVALID_HANDLE


@cng("BCryptSetProperty", 5)
def _set(os: Windows, handle: Value, name_at: int, at: int, count: int, _flags: Value) -> Value:
    thing = os.store.crypto[handle or 0]
    name = os.text(name_at, wide=True)
    if name == "ChainingMode":
        mode = MODES.get(os.text(at, wide=True) or "")
        if mode is None:
            return NOT_SUPPORTED
        thing.mode = mode
    elif name == "IV" and isinstance(thing, Key):
        thing.iv, thing.chain = os.engine.read(at, count), None
    return 0


@cng("BCryptGetProperty", 6)
def _get(
    os: Windows, handle: Value, name_at: int, at: Value, room: int, got: Value, _f: Value
) -> Value:
    thing = os.store.crypto[handle or 0]
    name = os.text(name_at, wide=True)
    digest = DIGESTS.get(getattr(thing, "name", ""), getattr(thing, "algorithm", 0))
    answers = {"ObjectLength": 618, "BlockLength": 16}
    if digest in HASHES:
        answers["HashDigestLength"] = len(Hash(digest).value())
    if isinstance(thing, Key):
        answers["KeyLength"] = len(thing.material) * 8
        answers["KeyStrength"] = answers["KeyLength"]
    if name not in answers:
        return NOT_SUPPORTED
    os.put(got, 4)
    if at and room < 4:
        return TOO_SMALL
    os.put(at, answers[name])
    return 0


def _key(os: Windows, provider: Value, at: Value, material: bytes) -> Value:
    made = os.store.crypto[provider or 0]
    if not isinstance(made, Provider):
        return INVALID_HANDLE
    algorithm = RC4 if made.name == "RC4" else SIZES.get(len(material)) if made.name == "AES" else 0
    if not algorithm:
        return INVALID_PARAMETER
    key = Key(algorithm, material, mode=made.mode)
    told(os, "made from bytes the program held", key, make(os, at, key))
    return 0


@cng("BCryptGenerateSymmetricKey", 7)
def _generate(
    os: Windows,
    provider: Value,
    at: Value,
    _o: Value,
    _n: Value,
    secret: int,
    count: int,
    _f: Value,
) -> Value:
    return _key(os, provider, at, os.engine.read(secret, count))


@cng("BCryptImportKey", 9)
def _import(
    os: Windows,
    provider: Value,
    _with: Value,
    kind_at: int,
    at: Value,
    _o: Value,
    _n: Value,
    blob_at: int,
    count: int,
    _f: Value,
) -> Value:
    """A plain key in a `KeyDataBlob`: twelve bytes of header, the last four its length."""
    blob = os.engine.read(blob_at, count)
    if os.text(kind_at, wide=True) != "KeyDataBlob" or len(blob) < 12:
        return NOT_SUPPORTED
    return _key(os, provider, at, blob[12 : 12 + int.from_bytes(blob[8:12], "little")])


def cipher(decipher: bool) -> Callable[..., Value]:
    def answer(
        os: Windows,
        handle: Value,
        at: int,
        count: int,
        _pad: Value,
        iv: Value,
        iv_count: Value,
        to: Value,
        room: int,
        got: Value,
        flags: int,
    ) -> Value:
        key = held(os, handle, Key)[1]
        padded = bool(flags & PADDED)
        if not to:
            # Asked how much room the result needs.
            grows = padded and not decipher and key.algorithm in AES
            os.put(got, count + 16 - count % 16 if grows else count)
            return 0
        before = deepcopy(key)
        if iv:
            # The program's own buffer carries the chain from one call to the next.
            key.chain = os.engine.read(iv, iv_count or 16)
        try:
            out = run(os, key, os.engine.read(at, count), padded, decipher)
        except LookupError:
            os.store.crypto[handle or 0] = before
            return INVALID_PARAMETER
        os.put(got, len(out))
        if len(out) > room:
            os.store.crypto[handle or 0] = before
            return TOO_SMALL
        os.engine.write(to, out)
        if iv and key.chain:
            os.engine.write(iv, key.chain)
        verb, name = "deciphered" if decipher else "enciphered", NAMES.get(key.algorithm, "AES")
        detail = f"{count} bytes at {at:#x} {verb} to {to:#x} with {name}, key {handle:#x}"
        os.engine.emit("cipher", detail, "" if decipher else "T1486")
        return 0

    return answer


cng("BCryptEncrypt", 10)(cipher(False))
cng("BCryptDecrypt", 10)(cipher(True))


@cng("BCryptCreateHash", 7)
def _create(
    os: Windows,
    provider: Value,
    at: Value,
    _o: Value,
    _n: Value,
    secret: Value,
    count: Value,
    _f: Value,
) -> Value:
    """A hash, keyed when its provider was opened for HMAC; a plain provider takes no
    notice of a secret (Wine's `dlls/bcrypt/bcrypt_main.c`)."""
    made = os.store.crypto[provider or 0]
    if not isinstance(made, Provider) or made.name not in DIGESTS:
        return NOT_SUPPORTED
    key = os.engine.read(secret, count or 0) if made.keyed and secret else None
    make(os, at, Hash(DIGESTS[made.name], secret=b"" if made.keyed and key is None else key))
    return 0


@cng("BCryptHashData", 4)
def _data(os: Windows, handle: Value, at: int, count: int, _flags: Value) -> Value:
    held(os, handle, Hash)[1].data += os.engine.read(at, count)
    return 0


@cng("BCryptFinishHash", 4)
def _finish(os: Windows, handle: Value, at: int, count: int, _flags: Value) -> Value:
    thing = held(os, handle, Hash)[1]
    value = thing.value()
    if count != len(value):
        return INVALID_PARAMETER
    os.engine.write(at, value)
    os.engine.emit("hash", f"{HASHES[thing.algorithm]} of {len(thing.data)} bytes: {value.hex()}")
    return 0
