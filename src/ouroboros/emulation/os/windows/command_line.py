"""A command line cut into arguments, as the C runtime cuts it.

The rules are the ones Wine's `dlls/shcore/main.c` states: the program's name ends at the
next quote or space whatever is in it; after that, spaces separate arguments outside
quotes, 2n backslashes before a quote are n backslashes and the quote delimits, 2n+1 are n
and a literal quote, and inside quotes a run of quotes is a third as many of them.
"""

from __future__ import annotations

from lark import Token, Transformer, v_args

from ouroboros.core.grammar import Grammar
from ouroboros.emulation.os.windows.declare import INVALID_PARAMETER, encoded, fail, windows
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value

# `ARGUMENT` is one argument as written. `_PIECES` then reads it for what it holds. A run
# of quotes is read the same everywhere, the longest of up to three; what it means is the
# rule's: outside quotes one opens, two are nothing and three are one quote of text;
# inside, one closes, two are a quote of text and close, three are a quote of text.
_ARGUMENT = r"""
    ARGUMENT: (_SLASHES | /[^ \t"\\]/ | _QUOTED_PART)+
    _SLASHES: "\\"+ /(?!["\\])/ | ("\\\\")* "\\\"" | ("\\\\")+ /(?=")/
    _QUOTED_PART: "\"" (_SLASHES | /[^"\\]/ | "\"\"\"")* ("\"\"" | "\"")?
"""


@v_args(inline=True)
class _Unquoted(Transformer[Token, str]):
    def start(self, *parts: str) -> str:
        return "".join(parts)

    def empty(self, pair: Token) -> str:
        return ""


_PIECES = Grammar(
    r"""
    start: (_piece | empty | _quoted)*
    empty: PAIR
    _quoted: _QUOTE _piece* (PAIR | _QUOTE)?
    _piece: TEXT | ESCAPED | HALVED | KEPT | TRIPLE
    TEXT: /[^"\\]+/
    ESCAPED: ("\\\\")* "\\\""
    HALVED: ("\\\\")+ /(?=")/
    KEPT: "\\"+ /(?!["\\])/
    TRIPLE: "\"\"\""
    PAIR: "\"\""
    _QUOTE: "\""
    """,
    transformer=_Unquoted(),
    lexer_callbacks={
        "ESCAPED": lambda token: token.update(value="\\" * (len(token) // 2 - 1) + '"'),
        "HALVED": lambda token: token.update(value="\\" * (len(token) // 2)),
        "TRIPLE": lambda token: token.update(value='"'),
        "PAIR": lambda token: token.update(value='"'),
    },
)


@v_args(inline=True)
class _Cut(Transformer[Token, list[str]]):
    def named(self, name: str, *arguments: Token) -> list[str]:
        return [name, *map(str, arguments)]

    def nameless(self, *arguments: Token) -> list[str]:
        return ["", *map(str, arguments)]

    def after(self, *arguments: Token) -> list[str]:
        return [str(one) for one in arguments]

    def name(self, text: Token | None) -> str:
        return str(text or "")

    def head(self, name: str = "", rest: Token | None = None) -> tuple[str, str]:
        return name, str(rest or "")


_LINE = Grammar(
    r"""
    ?line: named | nameless
    named: name ARGUMENT? (_GAP ARGUMENT)* _GAP?
    nameless: (_GAP ARGUMENT)* _GAP?
    after: ARGUMENT? (_GAP ARGUMENT)* _GAP?
    head: _GAP? (program _GAP? [REST])?
    program: _QUOTE [QUOTED] _QUOTE? -> name
        | BARE -> name
    name: _QUOTE [QUOTED] _QUOTE? | BARE
    _QUOTE.2: "\""
    QUOTED.2: /[^"]+/
    BARE: /[^ \t"][^ \t]*/
    REST: /[^ \t](.|\n)*/
    _GAP: (" " | "\t")+
    """
    + _ARGUMENT,
    start=["line", "after", "head"],
    transformer=_Cut(),
    lexer_callbacks={"ARGUMENT": lambda token: token.update(value=_PIECES.parse(token))},
)


def arguments_of(line: str) -> list[str]:
    """A command line as the arguments Windows cuts it into, the program's name first."""
    return _LINE.parse(line, "line")


def arguments_in(rest: str) -> list[str]:
    """The arguments in the text that follows a program's name."""
    return _LINE.parse(rest, "after")


def program_of(line: str) -> tuple[str, str]:
    """A command line as the program it names and the text after it, as written."""
    return _LINE.parse(line, "head")


@windows("CommandLineToArgvW", 2)
def _split(os: Windows, args: list[Value]) -> Value:
    """The command line as an array of wide strings, in one block the caller frees."""
    line = os.text(args[0], True) if args[0] else None
    if not args[1]:
        return None if args[1] is None else fail(os, INVALID_PARAMETER)
    if line is None:
        return None
    parts = arguments_of(line) if line else [os.path]
    at = os.allocate((len(parts) + 1) * os.word + sum(2 * len(part) + 2 for part in parts))
    place = at + (len(parts) + 1) * os.word
    for index, part in enumerate(parts):
        os.words(at + index * os.word, place)
        os.engine.write(place, encoded(part, True))
        place += 2 * len(part) + 2
    os.put(args[1], len(parts))
    return at
