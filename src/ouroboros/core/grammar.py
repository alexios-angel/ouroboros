"""Lark grammars for the rest of ouroboros: one way to build a parser, and shared pieces.

`compiled` builds a parser the way every grammar here wants one (LALR unless told
otherwise) and lets the grammar import from `ouro.lark`, which sits beside this module
and holds the terminals more than one grammar needs: names, numbers, quoted text,
comments, blanks.

A module holds its grammar as a `Grammar`, which is compiled when it first reads
something: every `ouro` command imports every reader, and few commands use any of them.

A grammar is written so that what it gives is already sorted out: a keyword is a terminal
of its own, each form of a command is a rule or an alias, and the code that follows goes
by a token's type or a rule's name. It does not compare, cut or search the text again.

`Words` is a grammar over a list of words, which is how a program's arguments are read
once the command line is cut into them. The words are read as one text in which a NUL
ends each word, so a keyword is written `_ADD.2: "add"i Z`: it is the whole word, in any
case, and it wins over `WORD` wherever the grammar allows it and nowhere else.
"""

from collections.abc import Iterable
from functools import cached_property
from typing import Any

from lark import Lark, Token
from lark.load_grammar import FromPackageLoader

# Read through the package, so it is found inside the single-file build too.
_SHARED = FromPackageLoader(__package__ or "ouroboros.core", ("",))


def compiled(text: str, **options: Any) -> Lark:
    """A parser for the grammar `text`, which may `%import ouro (...)`."""
    options.setdefault("parser", "lalr")
    return Lark(text, import_paths=[_SHARED], **options)


class Grammar:
    """A grammar that is compiled when it is first asked to read."""

    def __init__(self, text: str, **options: Any) -> None:
        self.text, self.options = text, options

    @cached_property
    def parser(self) -> Lark:
        return compiled(self.text, **self.options)

    def parse(self, text: str, start: str | None = None) -> Any:
        """The tree of `text`, or what the grammar's own transformer makes of it."""
        return self.parser.parse(text, start=start)


def _whole(token: Token) -> Token:
    return token.update(value=token[:-1])


class Words(Grammar):
    """A grammar over a list of words. It has `WORD` (any one word) and `Z` (the end of a
    word, for its keywords) without importing them, and a word reaches a rule or a
    callback without the NUL that ended it."""

    def __init__(self, text: str, **options: Any) -> None:
        callbacks = {"WORD": _whole, **options.pop("lexer_callbacks", {})}
        super().__init__(f"{text}\n%import ouro (WORD, Z)\n", lexer_callbacks=callbacks, **options)

    def read(self, words: Iterable[str], start: str | None = None) -> Any:
        return self.parse("".join(f"{word}\0" for word in words), start)
