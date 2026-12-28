"""Turns instruction bytes into p-code, with the compiled decoder (`crates/ouro-sleigh`)."""

from __future__ import annotations

from ouroboros import _ouro
from ouroboros._ouro import DecodeError
from ouroboros.sleigh import image
from ouroboros.sleigh.language import Language
from ouroboros.sleigh.types import RawPcodeOp, Varnode


class Decoder:
    """Decodes instructions of one language, with `decode(data, address, context)`.

    `data` should hold as many bytes as the longest instruction; bytes past its end read as
    zero.
    """

    __slots__ = ("decode", "language")

    def __init__(self, language: Language) -> None:
        self.language = language
        self.decode = _ouro.Decoder(image_of(language), Varnode, RawPcodeOp).decode


# The image of each language, by the path of the language's database, so that a
# language is read once.
_IMAGES: dict[str, _ouro.Image] = {}


def image_of(language: Language) -> _ouro.Image:
    """`language` as the decoder reads it."""
    key = str(language.path)
    if key not in _IMAGES:
        _IMAGES[key] = _ouro.Image(image.flat(language))
    return _IMAGES[key]


__all__ = ["DecodeError", "Decoder", "Language", "image_of"]
