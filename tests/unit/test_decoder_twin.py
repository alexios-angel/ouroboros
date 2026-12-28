"""The decoder answers as the Python one does, whose tree of an instruction is still read."""

from __future__ import annotations

import gzip
import json
import random
import shutil
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from tests.support import written_language

from ouroboros import _ouro
from ouroboros.sleigh import decoder as reference
from ouroboros.sleigh import image
from ouroboros.sleigh.decoder import DecodeError, Decoder, Language
from ouroboros.sleigh.specs import psla_path
from ouroboros.sleigh.types import RawPcodeOp, Varnode

GOLDEN = Path(__file__).resolve().parents[1] / "corpus" / "golden" / "pcode"
LANGUAGES = {"x86_64": "x86:LE:64:default", "aarch64": "AARCH64:LE:64:v8A"}


@pytest.fixture(params=sorted(LANGUAGES))
def pair(request: pytest.FixtureRequest) -> Iterator[tuple[str, Language, Decoder]]:
    """A processor, its language and its decoder."""
    language_id = LANGUAGES[request.param]
    language = Language(language_id, psla_path(language_id, False))
    yield request.param, language, Decoder(language)
    language.close()


def rows(arch: str) -> list[tuple[bytes, int]]:
    found = []
    for path in sorted(GOLDEN.glob("*.jsonl.gz")):
        if path.name.split(".")[0].endswith(arch):
            with gzip.open(path, "rt", encoding="utf-8") as lines:
                found += [(bytes.fromhex(row["b"]), row["a"]) for row in map(json.loads, lines)]
    return found


def answer(call: Callable[[], Any]) -> tuple[str, Any]:
    try:
        return "ok", call()
    except Exception as error:
        return type(error).__name__, str(error)


def everything(decode: Callable[..., Any], data: bytes, address: int, context: int) -> Any:
    """Every answer a decoder gives for one instruction, errors and their text too."""
    kind, decoded = answer(lambda: decode(data, address, context))
    if kind != "ok":
        return kind, decoded
    return (
        (decoded.address, decoded.length, decoded.context, list(decoded.commits)),
        answer(decoded.pcode),
        answer(decoded.text),
        answer(decoded.mnemonic),
    )


def test_every_golden_instruction_is_answered_alike(pair: tuple[str, Language, Decoder]) -> None:
    arch, language, decoder = pair
    python, context = partial(reference.decode, language), language.default_context()
    found = rows(arch)
    assert found
    for data, address in found:
        data += bytes(16)
        assert everything(decoder.decode, data, address, context) == everything(
            python, data, address, context
        ), f"{address:#x} {data.hex()}"


def test_bytes_and_contexts_nobody_chose_are_answered_alike(
    pair: tuple[str, Language, Decoder],
) -> None:
    arch, language, decoder = pair
    python, context = partial(reference.decode, language), language.default_context()
    found, chosen, refused = rows(arch), random.Random(20261215), 0
    addresses = (0, 0x1000, 0x401000, 0x7FFF_FFFF_F000, 0xFFFF_FFFF_FFFF_FFF0)
    for _ in range(4000):
        if chosen.random() < 0.5:
            # A real instruction with a bit or two flipped near its start.
            flipped = bytearray(chosen.choice(found)[0] + bytes(16))
            for _ in range(chosen.randrange(1, 3)):
                flipped[chosen.randrange(6)] ^= 1 << chosen.randrange(8)
            data = bytes(flipped)
        else:
            data = chosen.randbytes(chosen.choice((1, 2, 4, 8, 16, 20)))
        address = chosen.choice((*addresses, chosen.getrandbits(64)))
        used = context
        if language.context_bits and chosen.random() < 0.4:
            used ^= chosen.getrandbits(language.context_bits)
        want = everything(python, data, address, used)
        assert everything(decoder.decode, data, address, used) == want, f"{address:#x} {data.hex()}"
        refused += isinstance(want[0], str)
    # Both kinds of answer were compared.
    assert 400 < refused < 3600


def test_changes_of_the_context_elsewhere_are_answered_alike(tmp_path: Path) -> None:
    language = written_language("modes", tmp_path)
    decoder, python = Decoder(language), partial(reference.decode, language)
    chosen, reached = random.Random(20261228), 0
    for _ in range(3000):
        data = chosen.randbytes(chosen.choice((1, 2, 8)))
        address = chosen.choice((0, 5, 0x1000, 0xFFFFFFFF, chosen.getrandbits(32)))
        # With no more than the lowest bits set, the highest field is 0, as some code needs it.
        context = chosen.getrandbits(128) >> chosen.choice((0, 2, 124))
        want = everything(python, data, address, context)
        assert everything(decoder.decode, data, address, context) == want, f"{data.hex()}"
        reached += want[0] != "DecodeError" and len(want[0][3])
    language.close()
    assert reached > 1000


def test_an_address_that_64_bits_do_not_hold_has_no_instruction(
    pair: tuple[str, Language, Decoder],
) -> None:
    arch, language, decoder = pair
    data, _ = rows(arch)[0]
    for address in (1 << 64, -1):
        with pytest.raises(DecodeError, match=f"have the address {address}"):
            decoder.decode(data + bytes(16), address, language.default_context())


def test_a_damaged_language_is_no_fault_of_the_bytes() -> None:
    language = Language("x86:LE:64:default", psla_path("x86:LE:64:default", False))
    words = bytearray(image.flat(language))
    language.close()
    # Every reference of the image, by the word it is in, now leads to the image's start.
    for at in range(8 * 16, len(words) - 8, 8 * 97):
        words[at : at + 8] = bytes(8)
    damaged = _ouro.Decoder(_ouro.Image(bytes(words)), Varnode, RawPcodeOp)
    chosen, met = random.Random(20261228), set()
    for _ in range(3000):
        met.add(answer(lambda: damaged.decode(chosen.randbytes(16), 0x1000, 0).pcode())[0])
    assert met == {"ok", "DecodeError", "ValueError"}


def test_the_image_is_kept_beside_the_database_and_built_again_when_damaged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = tmp_path / "x86.psla"
    shutil.copy(psla_path("x86:LE:64:default", False), kept)
    language = Language("x86:LE:64:default", kept)
    try:
        built = image.build(language)
        assert image.flat(language) == built
        (cache,) = tmp_path.glob("x86.*.image")
        # The second time it is read, not built.
        monkeypatch.setattr(image, "build", lambda language: pytest.fail("built again"))
        assert image.flat(language) == built
        monkeypatch.undo()
        cache.write_bytes(cache.read_bytes()[:-9])
        assert image.flat(language) == built
        assert image.flat(language) == cache.read_bytes()[:-4]

        # A language the decoder does not take is refused, and nothing is kept for it.
        cache.unlink()
        language.context_bits = 160
        with pytest.raises(image.Unsupported, match="x86:LE:64:default: a context register wider"):
            image.flat(language)
        assert not list(tmp_path.glob("x86.*.image"))
    finally:
        language.close()
