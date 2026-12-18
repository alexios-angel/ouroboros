"""Parses SLEIGH source into a lark tree."""

from __future__ import annotations

from functools import cache
from importlib.resources import files
from importlib.resources.abc import Traversable

from lark import Lark, Token, Tree
from lark.exceptions import UnexpectedInput

from ouroboros.core.grammar import compiled
from ouroboros.sleigh.slaspec.errors import SleighError
from ouroboros.sleigh.slaspec.lexer import Line, lines


@cache
def _grammar() -> Lark:
    text = files("ouroboros.sleigh.slaspec").joinpath("sleigh.lark").read_text(encoding="utf-8")
    return compiled(text, lexer="contextual", maybe_placeholders=True)


def parse(
    folder: Traversable, name: str, defines: dict[str, str] | None = None
) -> tuple[Tree[Token], list[Line]]:
    """The tree of the specification `name`, and the source lines its tokens point into.

    A token's `line` counts from 1 into the returned list. `defines` are the macros
    defined before the source begins.
    """
    source = list(lines(folder, name, dict(defines or {})))
    try:
        tree = _grammar().parse("\n".join(text for _, text, _ in source))
    except UnexpectedInput as error:
        file, text, number = source[error.line - 1]
        raise SleighError(f"{file}:{number}: cannot parse: {text.strip()}\n{error}") from None
    return tree, source
