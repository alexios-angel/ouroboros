"""Lark grammars for the rest of ouroboros: one way to build a parser, and shared pieces.

`compiled` builds a parser the way every grammar here wants one (LALR unless told
otherwise) and lets the grammar import from `ouro.lark`, which sits beside this module
and holds the terminals more than one grammar needs: names, numbers, quoted text,
comments, blanks.
"""

from typing import Any

from lark import Lark
from lark.load_grammar import FromPackageLoader

# Read through the package, so it is found inside the single-file build too.
_SHARED = FromPackageLoader(__package__ or "ouroboros.core", ("",))


def compiled(text: str, **options: Any) -> Lark:
    """A parser for the grammar `text`, which may `%import ouro (...)`."""
    options.setdefault("parser", "lalr")
    return Lark(text, import_paths=[_SHARED], **options)
