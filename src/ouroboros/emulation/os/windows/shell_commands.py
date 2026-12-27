"""The commands `cmd.exe` has of its own: `set`, `cd`, `copy`, `call` and the others.

Each is given the session and the command, and gives what it prints (nothing, for most).
What follows a command's name is read by that command's grammar, whose rules are the
things it can be asked. `cmdshell` runs what is in `BUILTINS`, which is filled here. What
is not read is said there too.
"""

from __future__ import annotations

import ntpath
from dataclasses import replace
from functools import partial

from lark import Token, Transformer, Tree, v_args
from lark.exceptions import LarkError

import ouroboros.emulation.os.windows.lolbins as lolbins
import ouroboros.emulation.os.windows.winfs as winfs
from ouroboros.core.grammar import Grammar, Words
from ouroboros.emulation.os.windows.cmdshell import BUILTINS, follow_batch, follow_line, parameters
from ouroboros.emulation.os.windows.lolbins import Command
from ouroboros.emulation.os.windows.shell_line import DEPTH, END, Session, expand, text_of
from ouroboros.solver.expr import mask, signed

_UNREAD: Tree[Token] = Tree("unread", [])


def _asked(grammar: Grammar, text: str) -> Tree[Token]:
    """What a command's grammar makes of the text after its name: `unread` when it takes
    none of it."""
    try:
        return grammar.parse(text)
    except LarkError:
        return _UNREAD


# A number in 32 bits, which is what `set /a` reckons in.
def _int(value: int) -> int:
    return signed(value & mask(32), 32)


def _divided(top: int, bottom: int) -> int:
    """`top / bottom` as C divides whole numbers: towards nothing."""
    whole = abs(top) // abs(bottom)
    return whole if (top < 0) == (bottom < 0) else -whole


# The amount `set /a` reckons, written as C writes one: numbers, variables by their
# bare names, C's operators on whole numbers, each `op=`, and commas between amounts,
# of which the last is the answer. The two characters of a shift and the `=` of an
# `op=` may stand apart. An `op=` is one terminal, named for what it does before it
# assigns, so that a name is known for an assignment's by the one token after it.
_AMOUNT = Grammar(
    r"""
    start: amounts
    ?amounts: amount | amounts "," amount       -> last
    ?amount: ors
        | NAME "=" amount                       -> assigned
        | NAME _into amount                     -> into
    _into: TIMES | OVER | REST | PLUS | MINUS | LEFT | RIGHT | BOTH | UNLIKE | EITHER
    ?ors: xors | ors "|" xors                   -> either
    ?xors: ands | xors "^" ands                 -> unlike
    ?ands: shifts | ands "&" shifts             -> both
    ?shifts: sums | shifts _LEFT sums           -> left
        | shifts _RIGHT sums                    -> right
    ?sums: products | sums "+" products         -> plus
        | sums "-" products                     -> minus
    ?products: unary | products "*" unary       -> times
        | products "/" unary                    -> over
        | products "%" unary                    -> rest
    ?unary: atom | "+" unary
        | "-" unary                             -> negative
        | "~" unary                             -> inverted
        | "!" unary                             -> is_zero
    ?atom: C_HEX | C_OCTAL | C_DECIMAL
        | NAME                                  -> variable
        | "(" amounts ")"
    TIMES.2: "*" WS_INLINE? "="
    OVER.2: "/" WS_INLINE? "="
    REST.2: "%" WS_INLINE? "="
    PLUS.2: "+" WS_INLINE? "="
    MINUS.2: "-" WS_INLINE? "="
    LEFT.2: _LEFT WS_INLINE? "="
    RIGHT.2: _RIGHT WS_INLINE? "="
    BOTH.2: "&" WS_INLINE? "="
    UNLIKE.2: "^" WS_INLINE? "="
    EITHER.2: "|" WS_INLINE? "="
    _LEFT: "<" WS_INLINE? "<"
    _RIGHT: ">" WS_INLINE? ">"
    // A name is whatever stands between operators and begins with no digit.
    NAME: /[^ \t()!~\-*\/%+<>&^|=,0-9]/ /[^ \t()!~\-*\/%+<>&^|=,]/*
    %import common.WS_INLINE
    %import ouro (C_HEX, C_OCTAL, C_DECIMAL)
    %ignore WS_INLINE
    """
)
# A variable's value as `set /a` reads it, which is how C's `wcstol` reads a number at
# the start of a text: blanks, a sign, and the number in the base its beginning says.
# What follows the number is passed over.
_HELD = Grammar(
    r"""
    start: _WS? signed _REST?
    ?signed: number | "+" number | "-" number   -> negative
    ?number: C_HEX | C_OCTAL | C_DECIMAL
    _REST: /(.|\n)+/
    %import common.WS -> _WS
    %import ouro (C_HEX, C_OCTAL, C_DECIMAL)
    """
)


@v_args(inline=True)
class _Reckoned(Transformer[Token, int]):
    """The amount of `set /a`, reckoned as `cmd` does it: in 32 bits that wrap round,
    with a variable that is not set, or holds no number, counting as nothing. An
    assignment is made as it is met, so what is reckoned after it finds the new value.

    ponytail: a variable is read when its side of an operator is reckoned, left before
    right, where `cmd` reads it as the operator is applied. The two differ only when
    the right side assigns the variable the left side reads (`x + (x = 5)`)."""

    def __init__(self, variables: dict[str, str]) -> None:
        super().__init__()
        self.variables = variables

    def start(self, value: int) -> int:
        return value

    def C_HEX(self, token: Token) -> int:
        return _int(int(token, 16))

    def C_OCTAL(self, token: Token) -> int:
        return _int(int(token, 8))

    def C_DECIMAL(self, token: Token) -> int:
        return _int(int(token))

    def variable(self, name: Token) -> int:
        try:
            return self.transform(_HELD.parse(self.variables.get(name.upper(), "")))
        except LarkError:
            return 0

    def assigned(self, name: Token, value: int) -> int:
        self.variables[name.upper()] = str(value)
        return value

    def into(self, name: Token, does: Token, value: int) -> int:
        """`name += value` and its kin: what the terminal is named for is done to the
        variable as it now is, and the answer is assigned."""
        return self.assigned(name, getattr(self, does.type.lower())(self.variable(name), value))

    def last(self, first: int, second: int) -> int:
        return second

    def either(self, left: int, right: int) -> int:
        return left | right

    def unlike(self, left: int, right: int) -> int:
        return left ^ right

    def both(self, left: int, right: int) -> int:
        return left & right

    def left(self, value: int, places: int) -> int:
        """A shift by less than nothing, or by all the bits there are, leaves none."""
        return _int(value << places) if 0 <= places < 32 else 0

    def right(self, value: int, places: int) -> int:
        """The processor takes the count from its five lowest bits."""
        return value >> (places & 31)

    def plus(self, left: int, right: int) -> int:
        return _int(left + right)

    def minus(self, left: int, right: int) -> int:
        return _int(left - right)

    def times(self, left: int, right: int) -> int:
        return _int(left * right)

    def over(self, top: int, bottom: int) -> int:
        return _int(_divided(top, bottom))

    def rest(self, top: int, bottom: int) -> int:
        """What a division leaves, which has the sign of what was divided."""
        return _int(top - bottom * _divided(top, bottom))

    def negative(self, value: int) -> int:
        return _int(-value)

    def inverted(self, value: int) -> int:
        return ~value

    def is_zero(self, value: int) -> int:
        return int(not value)


def _reckoned(session: Session, amount: str) -> str:
    """`set /a`: the amount is reckoned and its assignments are made. Outside a batch
    file the answer is printed, with no new line after it. An amount `cmd` cannot read,
    or a division by nothing, sets the error level and ends the reckoning."""
    try:
        value = _Reckoned(session.variables).transform(_AMOUNT.parse(amount))
    except LarkError:
        session.level = 1
        return ""
    return "" if session.batch is not None else str(value)


# `set`: `name=value`, where the value is the rest of the line; in quotes, where the
# value ends at the last quote of the line; `name=` forgets the variable. After `/a`
# comes an amount to reckon, which `cmd` reads with every quote taken out.
_SET = Grammar(
    r"""
    ?start: _A [AMOUNT]                                 -> reckoned
        | _SWITCH _ANY?                                 -> unread
        | _QUOTE NAME _EQUALS [BEFORE] _LAST _ANY?      -> given
        | _QUOTE NAME _EQUALS [VALUE]                   -> given
        | NAME _EQUALS [VALUE]                          -> given
        | (_QUOTE? NAME)?                               -> shown
    _A.4: "/a"i
    AMOUNT: /(.|\n)+/
    _SWITCH.3: "/" LETTER
    _QUOTE.2: "\""
    NAME: /[^="]+/
    _EQUALS: "="
    BEFORE.2: /(.|\n)+(?="[^"]*\Z)/
    _LAST.2: /"(?=[^"]*\Z)/
    VALUE: /(.|\n)+/
    _ANY: /(.|\n)+/
    %import common.LETTER
    """,
    lexer_callbacks={"AMOUNT": lambda token: token.update(value=token.replace('"', ""))},
)


def _set(session: Session, command: Command) -> str | None:
    match _asked(_SET, command.rest):
        case Tree("reckoned", [Token() as amount]):
            return _reckoned(session, amount)
        case Tree("reckoned"):
            return _reckoned(session, "")
        case Tree("given", [Token() as name, None]):
            session.variables.pop(name.upper(), None)
        case Tree("given", [Token() as name, value]):
            session.variables[name.upper()] = str(value)
    return None


# `shift`, and `shift /n` for the arguments from the `n`th on.
_SHIFT = Grammar(
    r"""
    start: _BEFORE? ["/" PLACE _ANY?]
    PLACE: "0".."8"
    _BEFORE: /[^\/]+/
    _ANY: /(.|\n)+/
    """
)


def _shift(session: Session, command: Command) -> None:
    """`shift`: each argument of the batch file takes the place before it, from the
    place asked for on. `%*` stays as it was."""
    held = session.arguments
    match _asked(_SHIFT, command.rest):
        case Tree("unread"):
            session.level = 1
        case Tree("start", [Token() as place]) if held is not None:
            del held[int(place) : int(place) + 1]
        case Tree("start") if held is not None:
            del held[:1]


# `cd`, `chdir` and `pushd`: the directory is the rest of the line, quoted or not.
_CD = Grammar(
    r"""
    start: (_D _GAP?)? [directory]
    ?directory: (_QUOTE QUOTED _QUOTE? | TEXT) _GAP?
    _D.2: "/d"i /(?=[ \t"]|\Z)/
    _QUOTE: "\""
    QUOTED: /[^"]+/
    TEXT: /[^ \t"]((.|\n)*[^ \t])?/
    %import ouro.BLANK -> _GAP
    """
)


def _cd(session: Session, command: Command) -> str | None:
    match _asked(_CD, command.rest):
        case Tree("start", [None]):
            return f"{session.folder}\r\n"
        case Tree("start", [Token() as written]):
            full = session.path(written)
            # A drive's root is there whether or not the made-up disk lists it.
            there = winfs.kind(session.os, full) == winfs.DIRECTORY or ntpath.dirname(full) == full
            session.level = 0 if there else 1
            if there:
                session.folder = full
    return None


def _pushd(session: Session, command: Command) -> None:
    """`pushd`: as `cd`, but with no directory it prints nothing."""
    _cd(session, command)


# The files a command of `cmd` is given, among its switches.
_FILES = Words(
    r"""
    start: (S | _SWITCH | WORD)*
    S.3: "/s"i Z
    _SWITCH.2: "/" /[^\x00]/* Z
    """
)


def _files(command: Command) -> list[Token]:
    return [one for one in _FILES.read(command.arguments).children if one.type == "WORD"]


def delete_files(session: Session, written: str) -> None:
    """Delete the files `written` names; a directory named means every file in it."""
    os, full = session.os, session.path(written)
    if winfs.kind(os, full) == winfs.DIRECTORY:
        full = ntpath.join(full, "*")
    for one in winfs.matching(os, full):
        winfs.delete_path(os, one)


def copy_files(
    session: Session, source: str, target: str | None = None, move: bool = False
) -> bool:
    """Copy or move the files `source` names to `target`, or into it when it is a
    directory; with no target, into the directory the session is in."""
    os = session.os
    into = session.folder if target is None else session.path(target)
    found = winfs.matching(os, session.path(source))
    for one in found:
        inside = winfs.kind(os, into) == winfs.DIRECTORY
        winfs.copy_path(os, one, ntpath.join(into, ntpath.basename(one)) if inside else into, move)
    return bool(found)


def rename_file(session: Session, old: str, new: str) -> bool:
    full = session.path(old)
    return winfs.copy_path(session.os, full, ntpath.join(ntpath.dirname(full), new), move=True)


def make_folder(session: Session, written: str) -> None:
    """Make a directory and every directory on the way to it, as `md` does."""
    full = session.path(written)
    while ntpath.dirname(full) != full and not winfs.kind(session.os, full):
        session.os.store.folders.add(full.lower())
        full = ntpath.dirname(full)


def remove_folder(session: Session, written: str, deep: bool = False) -> None:
    """Remove a directory; with `deep`, what it holds as well."""
    store = session.os.store
    low = session.path(written).lower()
    if deep:
        under = low + "\\"
        for one in [one for one in store.files if one.startswith(under)]:
            winfs.delete_path(session.os, one)
        store.folders -= {one for one in store.folders if one.startswith(under)}
    store.folders.discard(low)


def _del(session: Session, command: Command) -> None:
    for word in _files(command):
        delete_files(session, word)


def _copy(session: Session, command: Command, move: bool = False) -> None:
    match _files(command):
        case [source, *target]:
            session.level = 0 if copy_files(session, source, *target[:1], move=move) else 1


def _rename(session: Session, command: Command) -> None:
    match _files(command):
        case [old, new]:
            session.level = 0 if rename_file(session, old, new) else 1


def _mkdir(session: Session, command: Command) -> None:
    for word in _files(command):
        make_folder(session, word)


def _rmdir(session: Session, command: Command) -> None:
    asked = _FILES.read(command.arguments).children
    deep = any(one.type == "S" for one in asked)
    for word in (one for one in asked if one.type == "WORD"):
        remove_folder(session, word, deep)


def _type(session: Session, command: Command) -> str:
    os = session.os
    found = [one for word in _files(command) for one in winfs.matching(os, session.path(word))]
    session.level = 0 if found else 1
    return "".join(text_of(os, one) for one in found)


# `goto label`, with or without its colon; `goto :eof` ends the batch file.
_GOTO = Grammar(
    r"""
    ?start: _EOF _JUNK? -> end | _COLON? NAME _JUNK? -> label
    _EOF.2: ":eof"i /(?=[ \t,;=]|\Z)/
    _COLON: ":"
    // The name ends where a label's does, and what follows it is passed over.
    NAME: /[^ \t:<>|&]+/
    _JUNK: /(.|\n)+/
    """
)


def _goto(session: Session, command: Command) -> None:
    match _asked(_GOTO, command.rest):
        case Tree("end"):
            session.jump = END
        case Tree("label", [Token() as name]):
            session.jump = name.lower()


# `exit [/b] [code]`.
_EXIT = Grammar(
    r"""
    start: _B? [CODE] _ANY?
    _B.2: "/b"i
    CODE.2: "-"? INT
    _ANY: /[^ \t](.|\n)*/
    %import common.INT
    %import ouro.BLANK
    %ignore BLANK
    """
)


def _exit(session: Session, command: Command) -> None:
    session.over = True
    match _asked(_EXIT, command.rest):
        case Tree("start", [Token() as code]):
            session.level = int(code)


def _start(session: Session, command: Command) -> str:
    """`start`: the command line it is given, followed as a program started on its own.
    What that prints is seen here only when it shares this console (`/b`)."""
    asked = lolbins.start_of(command.rest)
    if not asked.line or session.depth >= DEPTH:
        return ""
    inner = session.inner()
    if asked.folder is not None:
        inner.folder = session.path(asked.folder)
    printed = follow_line(inner, asked.line)
    return printed if asked.background else ""


# `call`: a label of this batch file with the arguments for it, or a command. The
# label is the beginning of the first word, as far as `goto` takes one; what is
# written after that word is all the arguments.
_CALL = Grammar(
    r"""
    ?start: _COLON NAME _JUNK? _GAP? [TAIL] -> label | LINE -> line
    _COLON.2: ":"
    NAME: /[^ \t,;=:<>|&]+/
    _JUNK.2: /[:<>|&][^ \t,;=]*/
    TAIL: /[^ \t](.|\n)*/
    LINE: /[^:](.|\n)*/
    %import common.WS_INLINE -> _GAP
    """
)


def _call(session: Session, command: Command) -> str:
    """`call`: a command, followed by this same `cmd`; or a label of the batch file, whose
    lines are followed from there as a batch file with arguments of its own, in the same
    directory and with the same variables, until it ends or leaves (`goto :eof`,
    `exit /b`). What follows `call` has its variables put in a second time before
    it is read."""
    if session.depth >= DEPTH:
        return ""
    match _asked(_CALL, expand(session, command.rest)):
        case Tree("line"):
            # `follow_line` puts the variables in, which is that second time.
            return follow_line(session, command.rest)
        case Tree("label", [Token() as name, tail]) if session.batch is not None:
            place = session.batch.after(name.lower(), session.at)
            if place is None:
                session.level = 1
                return ""
            every = str(tail or "")
            arguments = [f":{name}", *parameters(every)]
            inner = replace(
                session, depth=session.depth + 1, arguments=arguments, every=every, at=place
            )
            printed = follow_batch(inner)
            session.folder, session.level = inner.folder, inner.level
            return printed
    return ""


BUILTINS.update({
    "set": _set, "cd": _cd, "chdir": _cd, "pushd": _pushd,
    "del": _del, "erase": _del, "copy": _copy, "xcopy": _copy, "move": partial(_copy, move=True),
    "ren": _rename, "rename": _rename, "md": _mkdir, "mkdir": _mkdir, "rd": _rmdir,
    "rmdir": _rmdir, "type": _type, "goto": _goto, "exit": _exit, "start": _start,
    "call": _call, "shift": _shift,
})  # fmt: skip
