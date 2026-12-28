"""The decoder answers as the one in Python did, which commit 1c5096a92f19 has last."""

from __future__ import annotations

import gzip
import json
import random
import shutil
from collections.abc import Callable, Iterable, Iterator
from itertools import batched
from operator import attrgetter
from pathlib import Path
from typing import Any

import pytest
from tests.answers import recorded
from tests.support import written_language

from ouroboros import _ouro
from ouroboros._ouro import Decoded
from ouroboros.sleigh import image
from ouroboros.sleigh.decoder import DecodeError, Decoder, Language
from ouroboros.sleigh.specs import psla_path
from ouroboros.sleigh.types import RawPcodeOp, Varnode

GOLDEN = Path(__file__).resolve().parents[1] / "corpus" / "golden" / "pcode"
LANGUAGES = {"x86_64": "x86:LE:64:default", "aarch64": "AARCH64:LE:64:v8A"}
KEPT = recorded("decoder")
# Code, the address it is at and the context it is read in.
type Question = tuple[bytes, int, int]


@pytest.fixture(params=sorted(LANGUAGES))
def pair(request: pytest.FixtureRequest) -> Iterator[tuple[str, Language, Decoder]]:
    """A processor, its language and its decoder."""
    language_id = LANGUAGES[request.param]
    language = Language(language_id, psla_path(language_id, False))
    yield request.param, language, Decoder(language)
    language.close()


def rows_of(path: Path) -> list[tuple[bytes, int]]:
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        return [(bytes.fromhex(row["b"]), row["a"]) for row in map(json.loads, lines)]


def rows(arch: str) -> list[tuple[bytes, int]]:
    """The bytes and the address of each instruction of the p-code goldens of `arch`."""
    paths = sorted(GOLDEN.glob("*.jsonl.gz"))
    of_arch = [path for path in paths if path.name.split(".")[0].endswith(arch)]
    return [row for path in of_arch for row in rows_of(path)]


def answer(call: Callable[[], Any]) -> tuple[str, Any]:
    try:
        return "ok", call()
    except Exception as error:
        return type(error).__name__, str(error)


HANDLE = attrgetter(
    "space", "value", "size", "offset_space", "offset_size", "temp_space", "temp_offset"
)


def operands(decoded: Decoded) -> list[Any]:
    """What an instruction prints after its mnemonic, with all that is known of its operands."""
    return [
        piece
        if isinstance(piece, str)
        else (piece.shown, piece.handle and HANDLE(piece.handle), piece.code, piece.indirect)
        for piece in decoded.printed()
    ]


def everything(decoder: Decoder, data: bytes, address: int, context: int) -> Any:
    """Every answer the decoder gives for one instruction, errors and their text too."""
    kind, decoded = answer(lambda: decoder.decode(data, address, context))
    if kind != "ok":
        return kind, decoded
    return (
        (decoded.address, decoded.length, decoded.context, decoded.commits),
        answer(decoded.pcode),
        answer(decoded.text),
        answer(decoded.mnemonic),
        answer(lambda: operands(decoded)),
        answer(decoded.flows),
    )


def hold(name: str, decoder: Decoder, asked: Iterable[Question], together: int) -> list[Any]:
    """Hold what the decoder says of the code `asked` to what is recorded, with one line for
    each run of `together` questions, and give all of it."""
    said = []
    for batch in batched(asked, together):
        answers = [everything(decoder, *question) for question in batch]
        KEPT.hold((name, batch), answers)
        said += answers
    return said


def test_every_golden_instruction_is_answered_as_recorded(
    pair: tuple[str, Language, Decoder],
) -> None:
    arch, language, decoder = pair
    context = language.default_context()
    asked = [(data + bytes(16), address, context) for data, address in rows(arch)]
    assert asked
    hold(arch, decoder, asked, 100)


def flipped(code: bytes, chosen: random.Random) -> bytes:
    """`code` with a bit or two flipped near its start."""
    changed = bytearray(code)
    for _ in range(chosen.randrange(1, 3)):
        changed[chosen.randrange(6)] ^= 1 << chosen.randrange(8)
    return bytes(changed)


def near_code(arch: str, language: Language) -> Iterator[Question]:
    """Real instructions with a bit or two changed, and bytes nobody chose, some of them in a
    context nobody chose."""
    context, found, chosen = language.default_context(), rows(arch), random.Random(20261215)
    addresses = (0, 0x1000, 0x401000, 0x7FFF_FFFF_F000, 0xFFFF_FFFF_FFFF_FFF0)
    for _ in range(4000):
        if chosen.random() < 0.5:
            data = flipped(chosen.choice(found)[0] + bytes(16), chosen)
        else:
            data = chosen.randbytes(chosen.choice((1, 2, 4, 8, 16, 20)))
        address, used = chosen.choice((*addresses, chosen.getrandbits(64))), context
        if language.context_bits and chosen.random() < 0.4:
            used ^= chosen.getrandbits(language.context_bits)
        yield data, address, used


def test_bytes_and_contexts_nobody_chose_are_answered_as_recorded(
    pair: tuple[str, Language, Decoder],
) -> None:
    arch, language, decoder = pair
    said = hold(arch, decoder, near_code(arch, language), 10)
    # Both kinds of answer were recorded.
    assert 400 < sum(isinstance(one[0], str) for one in said) < 3600


def any_code(name: str) -> Iterator[Question]:
    """Bytes nobody chose for the fixture language `name`."""
    chosen = random.Random(f"{name} 20261228")
    for _ in range(3000):
        data = chosen.randbytes(chosen.choice((1, 2, 8)))
        if chosen.random() < 0.5:
            # The first byte is one that some instruction of the language begins with.
            data = bytes((data[0] % 17,)) + data[1:]
        address = chosen.choice((0, 5, 0x1000, 0xFFFFFFFF, chosen.getrandbits(32)))
        # With no more than the lowest bits set, the highest field is 0, as some code needs it.
        yield data, address, chosen.getrandbits(128) >> chosen.choice((0, 2, 124))


@pytest.mark.parametrize("name", ["modes", "flows"])
def test_what_code_does_elsewhere_is_answered_as_recorded(name: str, tmp_path: Path) -> None:
    language = written_language(name, tmp_path)
    said = hold(name, Decoder(language), any_code(name), 10)
    language.close()
    decoded = [one for one in said if not isinstance(one[0], str)]
    commits = sum(len(facts[3]) for facts, *_ in decoded)
    targets = sum(len(flows[1][1]) for *_, flows in decoded if flows[0] == "ok")
    # `modes` changes how other code is read, and `flows` goes to other code.
    assert (commits if name == "modes" else targets) > 200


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
