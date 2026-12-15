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
case, and it wins over `WORD` wherever the grammar allows it and nowhere else. A value
that hangs on its switch (`name=x`) is the switch without `Z` and then `WORD`, which is
the rest of that word. `_WORD` is a word nobody reads.
"""

from collections.abc import Callable, Iterable, Iterator
from functools import cached_property
from typing import Any

from lark import Lark, Token
from lark.lark import PostLex
from lark.load_grammar import FromPackageLoader

# Read through the package, so it is found inside the single-file build too.
_SHARED = FromPackageLoader(__package__ or "ouroboros.core", ("",))


class _Changed(PostLex):
    """Tokens changed by their type, once the lexer has made them."""

    always_accept = ()

    def __init__(self, changes: dict[str, Callable[[Token], Token]]) -> None:
        self.changes = changes

    def process(self, stream: Iterator[Token]) -> Iterator[Token]:
        for token in stream:
            change = self.changes.get(token.type)
            yield token if change is None else change(token)


def compiled(text: str, **options: Any) -> Lark:
    """A parser for the grammar `text`, which may `%import ouro (...)`. Each of its
    `lexer_callbacks` changes the tokens of the terminal it is named for."""
    options.setdefault("parser", "lalr")
    # The callbacks run after lark's lexer and not in it: lark 1.3.1 loses the callback of
    # a terminal that has keywords among its words, unless it is the last one named.
    changes = options.pop("lexer_callbacks", None)
    if changes:
        options["postlex"] = _Changed(changes)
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


def abbreviated(word: str, least: int = 1) -> str:
    """Grammar text for a word that may be cut short, to no fewer than `least` letters and
    in any case: `abbreviated("file", 2)` is `"fi"i ("l"i ("e"i)?)?`."""
    text = ""
    for letter in reversed(word[least:]):
        text = f' ("{letter}"i{text})?'
    return f'"{word[:least]}"i{text}'


def _whole(token: Token) -> Token:
    return token.update(value=token[:-1])


class Words(Grammar):
    """A grammar over a list of words. It has `WORD` (any one word), `_WORD` (one that is
    passed over) and `Z` (the end of a word, for its keywords) without importing them. A
    word reaches a rule or a callback without the NUL that ended it, and so does a word
    of any terminal named in `whole`."""

    def __init__(self, text: str, whole: Iterable[str] = (), **options: Any) -> None:
        callbacks = dict.fromkeys(("WORD", *whole), _whole) | options.pop("lexer_callbacks", {})
        text = f"{text}\n_WORD: WORD\n%import ouro (WORD, Z)\n"
        super().__init__(text, lexer_callbacks=callbacks, **options)

    def read(self, words: Iterable[str], start: str | None = None) -> Any:
        return self.parse("".join(f"{word}\0" for word in words), start)
