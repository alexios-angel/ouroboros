"""The compiled decoder answers as the Python one does, and steps aside when it should."""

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

from ouroboros.sleigh import decoder as reference
from ouroboros.sleigh import image
from ouroboros.sleigh.decoder import Decoder, Language
from ouroboros.sleigh.specs import psla_path

GOLDEN = Path(__file__).resolve().parents[1] / "corpus" / "golden" / "pcode"
LANGUAGES = {"x86_64": "x86:LE:64:default", "aarch64": "AARCH64:LE:64:v8A"}


@pytest.fixture(params=sorted(LANGUAGES))
def pair(request: pytest.FixtureRequest) -> Iterator[tuple[str, Language, Decoder]]:
    """A processor, its language and a decoder that must be the compiled one."""
    language_id = LANGUAGES[request.param]
    language = Language(language_id, psla_path(language_id, False))
    decoder = Decoder(language)
    assert counts(decoder) == (0, 0, 0), "the decoder is not the compiled one"
    yield request.param, language, decoder
    language.close()


def counts(decoder: Decoder) -> tuple[int, int, int]:
    """How often the compiled decoder answered, asked the Python, and failed."""
    return decoder.decode.__self__.counts()  # ty: ignore[unresolved-attribute]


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
    # Each instruction is four questions, and the compiled decoder answered every one itself.
    assert counts(decoder) == (4 * len(found), 0, 0)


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
    # Both kinds of answer were compared, and none of them by asking the Python.
    assert 400 < refused < 3600
    assert counts(decoder)[1:] == (0, 0)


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
    assert counts(decoder)[1:] == (0, 0)


def test_what_the_compiled_decoder_does_not_take_goes_to_the_python(
    pair: tuple[str, Language, Decoder],
) -> None:
    arch, language, decoder = pair
    data, address = rows(arch)[0]
    context = language.default_context()
    want = everything(partial(reference.decode, language), data + bytes(16), address, context)
    # A caller that gives the address after the next instruction, bytes that
    # are not `bytes`, and a number that is not a plain one.
    asked = [
        lambda: decoder.decode(data + bytes(16), address, context, lambda: address + 8),
        lambda: decoder.decode(bytearray(data + bytes(16)), address, context),
        lambda: decoder.decode(data + bytes(16), address, context, next2=None),
        lambda: decoder.decode(data + bytes(16), True + address - 1, context),
    ]
    for at, ask in enumerate(asked, start=1):
        decoded = ask()
        answers = (
            (decoded.address, decoded.length, decoded.context, list(decoded.commits)),
            answer(decoded.pcode),
            answer(decoded.text),
            answer(decoded.mnemonic),
        )
        assert answers == want
        is_python = isinstance(decoded, reference.Decoded)
        assert is_python == (at in (1, 2)), at
    assert counts(decoder)[1:] == (2, 0)


def test_a_language_is_decoded_by_the_python_when_told_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    language = Language("x86:LE:64:default", psla_path("x86:LE:64:default", False))
    try:
        assert not isinstance(Decoder(language).decode, partial)
        monkeypatch.setenv("OURO_PURE", "1")
        assert isinstance(Decoder(language).decode, partial)
    finally:
        language.close()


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

        # A language the compiled decoder does not take is remembered as such.
        def refuse(language: Language) -> bytes:
            raise image.Unsupported("for the test")

        cache.unlink()
        monkeypatch.setattr(image, "build", refuse)
        assert image.flat(language) is None
        monkeypatch.setattr(image, "build", lambda language: pytest.fail("built again"))
        assert image.flat(language) is None
    finally:
        language.close()
