"""The SLEIGH preprocessor: includes, defines and conditionals.

It works a line at a time and hands on plain text; `sleigh.lark` does the
rest. Each line that survives keeps the file and line number it came from.
"""

from __future__ import annotations

from collections.abc import Iterator
from importlib.resources.abc import Traversable
from pathlib import PurePosixPath

from lark import Token, Transformer, Tree
from lark.exceptions import LarkError, VisitError

from ouroboros.core.grammar import compiled
from ouroboros.sleigh.slaspec.errors import PreprocessorError

Line = tuple[str, str, int]

_DIRECTIVES = compiled(
    r"""
    start: "@define" NAME [value]         -> define
        | "@undef" NAME                   -> undef
        | "@include" STRING               -> include
        | "@ifdef" NAME                   -> ifdef
        | "@ifndef" NAME                  -> ifndef
        | "@if" either                    -> if_
        | "@elif" either                  -> elif_
        | "@else"                         -> else_
        | "@endif"                        -> endif
    ?value: STRING | NAME
    ?either: either "||" both -> either
        | both
    ?both: both "&&" term -> both
        | term
    ?term: "(" either ")"
        | "defined" "(" NAME ")" -> defined
        | value "==" value -> equal
        | value "!=" value -> unequal
    NAME: ("_" | "." | LETTER | DIGIT)+
    STRING: ESCAPED_STRING
    %import common (LETTER, DIGIT, ESCAPED_STRING, SH_COMMENT)
    %import ouro.BLANK
    %ignore BLANK
    %ignore SH_COMMENT
    """,
)


class _Condition(Transformer[Token, bool]):
    """Works out an `@if` condition against the defines."""

    def __init__(self, defines: dict[str, str]) -> None:
        super().__init__()
        self.defines = defines

    def _text(self, token: Token) -> str:
        if token.type == "STRING":
            return token[1:-1]
        if token not in self.defines:
            raise PreprocessorError(f"{token} is not defined")
        return self.defines[token]

    def either(self, items: list[bool]) -> bool:
        return items[0] or items[1]

    def both(self, items: list[bool]) -> bool:
        return items[0] and items[1]

    def defined(self, items: list[Token]) -> bool:
        return items[0] in self.defines

    def equal(self, items: list[Token]) -> bool:
        return self._text(items[0]) == self._text(items[1])

    def unequal(self, items: list[Token]) -> bool:
        return self._text(items[0]) != self._text(items[1])


def _holds(condition: object, defines: dict[str, str], where: str) -> bool:
    assert isinstance(condition, Tree)
    try:
        return _Condition(defines).transform(condition)
    except VisitError as error:
        raise PreprocessorError(f"{where}: {error.orig_exc}") from None


def _expand(line: str, defines: dict[str, str]) -> str:
    """Replace each `$(NAME)` by its value, again until none is left.

    A name nobody defined is left alone: comments mention them. In real text
    the parser then refuses the `$`.
    """
    at = 0
    while (start := line.find("$(", at)) >= 0:
        stop = line.find(")", start)
        value = defines.get(line[start + 2 : stop]) if stop >= 0 else None
        if value is None:
            at = start + 2
        else:
            line = line[:start] + value + line[stop + 1 :]
            at = start
    return line


def lines(folder: Traversable, name: str, defines: dict[str, str]) -> Iterator[Line]:
    """The lines of `name` and everything it includes, with conditionals resolved.

    An included file is looked for beside the file that includes it, and is known
    by its own name, as Ghidra's preprocessor has it.
    """
    # One entry per open conditional: is this branch live, has any branch been, is the
    # parent, has its `@else` been.
    stack: list[list[bool]] = []
    text = folder.joinpath(name).read_text(encoding="utf-8")
    for number, line in enumerate(text.split("\n"), 1):
        live = all(entry[0] for entry in stack)
        if not line.startswith("@"):
            if live:
                yield name, _expand(line, defines), number
            continue
        where = f"{name}:{number}"
        try:
            directive = _DIRECTIVES.parse(line)
        except LarkError as error:
            raise PreprocessorError(f"{where}: bad directive: {line.strip()}") from error
        word, items = directive.data, directive.children
        said = "@" + word.removesuffix("_")
        if word in ("elif_", "else_", "endif") and not stack:
            raise PreprocessorError(f"{where}: {said} with no @if before it")
        if word in ("elif_", "else_") and stack[-1][3]:
            raise PreprocessorError(f"{where}: {said} after the @else")
        if word in ("ifdef", "ifndef"):
            holds = (items[0] in defines) == (word == "ifdef")
            stack.append([holds, holds, live, False])
        elif word == "if_":
            holds = live and _holds(items[0], defines, where)
            stack.append([holds, holds, live, False])
        elif word == "elif_":
            entry = stack[-1]
            entry[0] = entry[2] and not entry[1] and _holds(items[0], defines, where)
            entry[1] = entry[1] or entry[0]
        elif word == "else_":
            stack[-1][0] = not stack[-1][1]
            stack[-1][3] = True
        elif word == "endif":
            stack.pop()
        elif not live:
            continue
        elif word == "define":
            value = items[1]
            defines[str(items[0])] = "" if value is None else str(value).strip('"')
        elif word == "undef":
            defines.pop(str(items[0]), None)
        elif word == "include":
            included = PurePosixPath(str(items[0])[1:-1])
            place = folder.joinpath(*included.parent.parts) if included.parent.parts else folder
            if not place.joinpath(included.name).is_file():
                raise PreprocessorError(f'{where}: the included file "{included}" is not there')
            yield from lines(place, included.name, defines)
