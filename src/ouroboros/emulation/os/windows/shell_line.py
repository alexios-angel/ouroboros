"""What a line of `cmd.exe` says: its words and statements, by a grammar, and the variables
put into it.

`Session` is what the shell knows while it follows a line: the variables, the folder it is
in, the batch file it reads. Text is read here once; what the statements do is in
`cmdshell`, which also says what is not read.
"""

from __future__ import annotations

import ntpath
import operator
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from lark import Token, Transformer, v_args
from lark.exceptions import LarkError
from lark.tree import Meta

import ouroboros.emulation.os.windows.hide as hide
import ouroboros.emulation.os.windows.winfs as winfs
from ouroboros.core.grammar import Grammar
from ouroboros.emulation.os.windows.model import Windows

# A token's pieces put together again: a caret is gone and what follows it is kept, except
# inside quotes. `bared` keeps the quotes, as a command gets its arguments; `unquoted`
# takes them off, as the name of a file is meant.
_PIECES = Grammar(
    r"""
    bared: (ESCAPED | QUOTED | PLAIN | _LAST)*
    unquoted: (ESCAPED | _QUOTE INSIDE? _QUOTE? | PLAIN | _LAST)*
    PLAIN: /[^"^]/+
    // A caret with nothing after it, which `cmd` drops.
    _LAST: "^"
    _QUOTE: "\""
    INSIDE.2: /[^"]+/
    %import ouro.CARET_ESCAPED -> ESCAPED
    %import ouro.OPEN_QUOTED -> QUOTED
    """,
    start=["bared", "unquoted"],
    lexer_callbacks={"ESCAPED": lambda token: token.update(value=token[1:])},
)


def _pieces(start: str) -> Callable[[Token], Token]:
    return lambda token: token.update(value="".join(_PIECES.parse(token, start).children))


def _inside(token: Token) -> Token:
    return token.update(value=token[1:-1])


_BARED, _UNQUOTED = _pieces("bared"), _pieces("unquoted")
# A line as `cmd.exe` reads it. Statements are joined, from the loosest to the tightest,
# by `&` or a new line, `||`, `&&` and `|`. The command of an `if` or a `for` is the rest
# of its line (`line`), and so is what follows `else`, which goes with the nearest `if`.
# After a command's name `else` is one more argument (`ARG` is tried before it), so it is
# a word of its own only where no argument can stand: after a closing parenthesis.
# What stands where is told by its token: `ARG` is an argument as the command gets it,
# `FILE` a file's name, `WILD` a pattern for files in a loop's set, `LEFT` the left side of a
# comparison; a part in square brackets that is not there is None in the tree.
#
# Blanks part the words of a line and are passed over, except after a command's name:
# there each run of them is a token (`GAP`), because a command is given the text after
# its name as it was written. `echo` is a rule of its own, since which blank it drops and
# whether `on` is a word or a setting are `echo`'s alone.
#
# A word such as `if` is written as a plain literal: lark gives a word that is exactly
# that literal the literal's own token where the grammar allows one, so `format` and
# `forfiles` stay names. A regular expression stands only where lark's syntax cannot say
# it: "any character but these", and a look ahead.
_STATEMENTS = r"""
    start: [sequence]
    sequence: _gap? either (_gap either)* _gap?
    line: either (_AMP either)* _AMP?
    _gap: (_AMP | _NL)+
    ?either: both (_OR both)*
    ?both: pipeline (_AND pipeline)*
    ?pipeline: statement (_PIPE statement)*
    ?statement: _AT* (group | if_ | for_ | simple | remark)
    // `rem` and all that follows it on its line, whatever that is.
    remark: _REM
    group: redirect{NAME}* "(" [sequence] ")" redirect{_ELSE}*
    if_: _IF [FOLD] [NOT] test line [_ELSE line]
    ?test: _EXIST FILE                                  -> exists
        | _DEFINED ARG                                  -> defined
        | _ERRORLEVEL NUMBER                            -> errorlevel
        | LEFT _SAME ARG                                -> same
        | LEFT (EQU | NEQ | LSS | LEQ | GTR | GEQ) ARG  -> ordered
    // The members of a loop's set are parted by blanks, commas, semicolons, equals
    // signs and new lines. One with `*` or `?` in it, in quotes or not, is a pattern for
    // files, and any other is a word that stands as it is written.
    ?for_: _FOR VARIABLE _IN "(" members ")" body                                   -> each
        | _FOR _L VARIABLE _IN "(" _part* WORD _part* WORD _part* WORD _part* ")" body  -> counted
        | _FOR _F [ARG] VARIABLE _IN "(" source ")" body                            -> lines
        | _FOR _D VARIABLE _IN "(" members ")" body                                 -> folders
        | _FOR _R [FILE] VARIABLE _IN "(" (_part | MEMBER)* ")" body                -> deep
    members: (_part | WILD | WORD)*
    _part: _BREAK | _NL
    ?source: DOUBLE -> double | SINGLE -> single | BACK -> back | FILE+ -> files
    body: _DO line
    ?simple: redirect{NAME}* head (GAP | ARG | redirect{ARG})*                          -> command
        | redirect{NAME}* (ECHO | ECHO_MARK) (GAP | ARG | ON | OFF | redirect{ARG})*    -> echo
        | redirect{NAME}+                                                               -> sent
    head: CD | _QUOTE [QUOTED] _QUOTE? | PATH | NAME
    // Where output is sent. The word that may follow a file's name is a command's name
    // before a command, an argument after one and `else` after a group, so the rule is
    // made once for each place, named by that word: a rule of its own is what tells
    // lark which of the three it is reading.
    ?redirect{next}: _OUT FILE                  -> write
        | _APPEND FILE                          -> append
        | (_OUT | _APPEND) (_NUL | _CON)        -> dropped
        | (_ERR | _FROM) FILE                   -> unread
        | _DUP                                  -> unread

    _AND: "&&"
    _OR: "||"
    _PIPE: "|"
    _AMP: "&"
    _NL: "\n"
    _AT.4: "@"
    _IF: "if"i
    FOLD: "/i"i
    NOT: "not"i
    _EXIST: "exist"i
    _DEFINED: "defined"i
    _ERRORLEVEL: "errorlevel"i
    _ELSE: "else"i
    _FOR: "for"i
    _IN: "in"i
    _DO: "do"i
    _L.3: "/l"i
    _F.3: "/f"i
    _D.3: "/d"i
    _R.3: "/r"i
    // Any character that can be seen may name a loop's variable.
    VARIABLE.3: "%" "!".."~"
    _REM.5: "rem"i /(?=[ \t\n]|$)[^\n]*/
    _SAME: "=="
    EQU: "equ"i
    NEQ: "neq"i
    LSS: "lss"i
    LEQ: "leq"i
    GTR: "gtr"i
    GEQ: "geq"i
    _BREAK: ("," | ";" | "=")+
    _DUP.4: DIGIT? ">&" DIGIT
    _APPEND.3: "1"? ">>"
    _OUT.3: "1"? ">"
    _ERR.3: /[02-9]>>?/
    _FROM.3: "0"? "<"
    _NUL: "nul"i
    _CON: "con"i

    // `echo.` and its kin print what follows as it stands, and `cd..` is `cd ..`.
    ECHO_MARK.3: "echo"i ("." | "(" | ":" | ";" | "/")
    ECHO: "echo"i
    ON.1: "on"i
    OFF.1: "off"i
    GAP.2: BLANK
    CD.3: /cd(?=[.\\])/i
    _QUOTE.2: "\""
    QUOTED.2: /[^"\n]+/
    PATH.2: (LETTER ":" | "." | "\\" | "/") (_ESCAPED | _BARE)*
    NAME: (_ESCAPED | /[^ \t\r\n"&|<>()^\/]/)+

    // What `for /f` reads: a text, a command or files, told by its quotes.
    DOUBLE.2: "\"" /[^"\n]/* "\"" /(?=[ \t]*\))/
    SINGLE.2: "'" /[^'\n]/* "'" /(?=[ \t]*\))/
    BACK.2: "`" /[^`\n]/* "`" /(?=[ \t]*\))/
    // A member of a loop's set: `_SOME` is a piece of one with `*` or `?` in it, and
        // `_NONE` a piece that has neither (quoted text only when its quotes are closed, so
        // that an open quote is not taken for the start of a pattern that follows it).
    WILD.2: _NONE* _SOME _PART*
    WORD.1: _PART+
    MEMBER: _PART+
    _SOME: "*" | "?" | "\"" /[^"\n*?]*[*?][^"\n]*/ "\""?
    _NONE: _ESCAPED | "\"" /[^"\n*?]*/ "\"" | _NESTED | /[^ \t\r\n"&|<>()^,;=*?]/
    _PART: _ESCAPED | _QUOTED | _NESTED | /[^ \t\r\n"&|<>()^,;=]/
    ARG.1: _PIECE+
    FILE: _PIECE+
    LEFT: (_ESCAPED | _QUOTED | _NESTED | /[^ \t\r\n"&|<>()^=]/ | /=(?!=)/)+
    // Parentheses inside an argument must pair, so that the one that closes a group is
    // not taken for text.
    _PIECE: _ESCAPED | _QUOTED | _NESTED | _BARE | "("
    _QUOTED: "\"" /[^"\n]/* "\""?
    _NESTED: "(" /[^()\n]/* ")"
    _BARE: /[^ \t\r\n"&|<>()^]/
    %import common (LETTER, DIGIT)
    %import ouro.CARET_ESCAPED -> _ESCAPED
    %import ouro (NUMBER, BLANK)
    %ignore BLANK
"""
LINE = Grammar(
    _STATEMENTS,
    lexer_callbacks={
        "ARG": _BARED, "LEFT": _BARED, "NAME": _BARED, "PATH": _BARED,
        "FILE": _UNQUOTED, "WILD": _UNQUOTED, "MEMBER": _UNQUOTED, "WORD": _BARED,
        "DOUBLE": _inside, "SINGLE": _inside, "BACK": _inside,
        "VARIABLE": lambda token: token.update(value=token[1:]),
    },
)  # fmt: skip


# The characters of a variable's name. It begins with no digit and no `*`, which are a
# batch file's arguments.
_NAMED = r"[^%\s&|<>=:~0-9*][^%\s&|<>=:~]*"
# A line's variables. A percent sign begins a variable only when a whole reference follows
# it, of the kind its terminal says: a name; a name and `:~start` or `:~start,length`; a
# name and `:old=new`, or `:*old=new` for everything up to the first `old`. Any other
# percent sign is `PERCENT`. A batch file also has its own arguments (`%0` to `%9`,
# `%~dp0`, `%*`) and writes `%%` for one percent sign.
VARIABLES = rf"""
    start: (plain | piece | part | swapped | leading | argument | modified | every
        | DOUBLED | TEXT | PERCENT)*
    plain: _OPEN NAME _CLOSE
    piece: _SLICED NAME ":~" [NUMBER] _CLOSE
    part: _SLICED NAME ":~" [NUMBER] "," [NUMBER] _CLOSE
    swapped: _SWAPPED NAME ":" OLD "=" [NEW] _CLOSE
    leading: _SWAPPED NAME ":*" OLD "=" [NEW] _CLOSE
    argument: _ARGUMENT DIGIT
    modified: _MODIFIED (F | D | P | N | X | OTHER)* DIGIT
    every: "%*"
    _OPEN.3: /%(?={_NAMED}%)/
    _SLICED.3: /%(?={_NAMED}:~(-?\d+)?(,(-?\d+)?)?%)/
    _SWAPPED.3: /%(?={_NAMED}:(\*[^%=]+|[^%=*][^%=]*)=[^%]*%)/
    _ARGUMENT.3: /%(?=[0-9])/
    _MODIFIED.3: /%~(?=[a-z]*[0-9])/i
    DOUBLED.4: "%%"
    NAME: /[^%\s&|<>=:~]+/
    OLD: /[^%=]/+
    NEW: /[^%]/+
    F.2: "f"i
    D.2: "d"i
    P.2: "p"i
    N.2: "n"i
    X.2: "x"i
    OTHER: LETTER
    TEXT: /[^%]/+
    PERCENT: "%"
    _CLOSE: "%"
    %import common (LETTER, DIGIT)
    %import ouro.NUMBER
"""
_VARIABLES = Grammar(VARIABLES, propagate_positions=True)


BUDGET, DEPTH, ROUNDS = 2000, 8, 256
WROTE = "command wrote a file"
# Commands of `cmd` that do nothing to the made-up machine.
QUIET = {"rem", "title", "color", "cls", "pause", "setlocal", "endlocal", "chcp", "break",
         "verify", "prompt", "path", "popd"}  # fmt: skip
BATCH = (".bat", ".cmd")
# The worded comparisons of `if`, by their tokens.
ORDERS: dict[str, Callable[[Any, Any], bool]] = {
    "EQU": operator.eq, "NEQ": operator.ne, "LSS": operator.lt,
    "LEQ": operator.le, "GTR": operator.gt, "GEQ": operator.ge,
}  # fmt: skip
# Where a command's output is sent: a file and whether it is added to, or nowhere.
Sent = tuple[str | None, bool]
# The label a `goto :eof` asks for, which no batch file can hold.
END = ""


@dataclass(frozen=True)
class Batch:
    """A batch file as its command lines and, for each label, the places of the lines
    that follow one of that name."""

    lines: list[str]
    labels: dict[str, list[int]]

    def after(self, label: str, place: int) -> int | None:
        """Where a label sends from a place: to the nearest one of that name further on,
        or else to the first one of the file, which is how `cmd` looks for it."""
        places = self.labels.get(label, [])
        return next((one for one in places if one >= place), next(iter(places), None))


@dataclass
class Session:
    """One `cmd.exe` as it goes through its lines."""

    os: Windows
    variables: dict[str, str]
    folder: str = hide.HOME
    level: int = 0
    depth: int = 0
    left: list[int] = field(default_factory=lambda: [BUDGET])
    # A batch file's arguments by their numbers and all of them as they were written,
    # its lines, the place of its next line, the label a `goto` asked for, and
    # whether it is over.
    arguments: list[str] | None = None
    every: str = ""
    batch: Batch | None = None
    at: int = 0
    jump: str | None = None
    over: bool = False

    def path(self, written: str) -> str:
        """The full path a command means by `written`."""
        return ntpath.normpath(ntpath.join(self.folder, written))

    def inner(self) -> Session:
        return Session(self.os, dict(self.variables), self.folder, 0, self.depth + 1, self.left)


def text_of(os: Windows, full: str) -> str:
    """A file of the made-up disk as text."""
    low = full.lower()
    return winfs.read_at(os, low, 0, winfs.size_of(os, low)).decode("cp1252", "replace")


# Variables `cmd` makes up when one is asked for that nobody has set.
DYNAMIC: dict[str, Callable[[Session], str]] = {
    "CD": lambda session: session.folder,
    "ERRORLEVEL": lambda session: str(session.level),
}


def modified(session: Session, value: str, asked: set[str]) -> str:
    """`%~dp0`, `%~nxi` and their kin: the value without its quotes, and of the file it
    names `F` the full path, `D` the drive, `P` the directory, `N` the name and `X` the
    extension."""
    plain = value.strip('"')
    if not asked & {"F", "D", "P", "N", "X"}:
        return plain
    full = session.path(plain)
    if "F" in asked:
        return full
    drive, path = ntpath.splitdrive(full)
    folder, base = ntpath.split(path)
    stem, extension = ntpath.splitext(base)
    parts = {"D": drive, "P": ntpath.join(folder, ""), "N": stem, "X": extension}
    return "".join(part for letter, part in parts.items() if letter in asked)


def _place(value: str, start: Token | None) -> int:
    """Where `:~start` begins in `value`: counted from its end when negative."""
    first = int(start or 0)
    return max(len(value) + first, 0) if first < 0 else first


@v_args(inline=True, meta=True)
class _Expand(Transformer[Token, str]):
    """A line with its variables put in, as `cmd` does before it reads the commands. One
    that is not set is left as written on a command line and is nothing in a batch file."""

    def __init__(self, session: Session, line: str) -> None:
        super().__init__()
        self.session, self.line = session, line

    def start(self, meta: Meta, *parts: str) -> str:
        return "".join(parts)

    def _written(self, meta: Meta) -> str:
        return self.line[meta.start_pos : meta.end_pos]

    def _held(self, meta: Meta, name: str, cut: Callable[[str], str] = str) -> str:
        session, key = self.session, name.upper()
        value = session.variables.get(key)
        if value is None and key in DYNAMIC:
            value = DYNAMIC[key](session)
        if value is not None:
            return cut(value)
        return self._written(meta) if session.arguments is None else ""

    def plain(self, meta: Meta, name: Token) -> str:
        return self._held(meta, name)

    def piece(self, meta: Meta, name: Token, start: Token | None) -> str:
        """`%name:~start%`: the value from `start` on."""
        return self._held(meta, name, lambda value: value[_place(value, start) :])

    def part(self, meta: Meta, name: Token, start: Token | None, count: Token | None) -> str:
        """`%name:~start,count%`: `count` characters, or all but the last `-count`."""

        def cut(value: str) -> str:
            first, size = _place(value, start), int(count or 0)
            return value[first : len(value) + size if size < 0 else first + size]

        return self._held(meta, name, cut)

    # The text to replace is known only when the line is read, and `cmd` finds it whatever
    # its case, which is a search and not a grammar's work.
    def swapped(self, meta: Meta, name: Token, old: Token, new: Token | None) -> str:
        """`%name:old=new%`: every `old` is `new`."""
        find = re.compile(re.escape(old), re.IGNORECASE)
        return self._held(meta, name, lambda value: find.sub(lambda _: new or "", value))

    def leading(self, meta: Meta, name: Token, old: Token, new: Token | None) -> str:
        """`%name:*old=new%`: the value up to its first `old`, and that `old`, is `new`."""
        find = re.compile(".*?" + re.escape(old), re.IGNORECASE | re.DOTALL)
        return self._held(meta, name, lambda value: find.sub(lambda _: new or "", value, 1))

    def argument(self, meta: Meta, digit: Token) -> str:
        """`%1`: a batch file's argument, and text as written anywhere else."""
        held = self.session.arguments
        return self._written(meta) if held is None else "".join(held[int(digit) :][:1])

    def modified(self, meta: Meta, *parts: Token) -> str:
        """`%~dp0` and its kin: a batch file's argument, or a part of the path it is."""
        *letters, digit = parts
        held = self.session.arguments
        if held is None:
            return self._written(meta)
        argument = "".join(held[int(digit) :][:1])
        return modified(self.session, argument, {one.type for one in letters})

    def every(self, meta: Meta) -> str:
        """`%*`: all the batch file was given, as it was written."""
        session = self.session
        return "%*" if session.arguments is None else session.every

    def DOUBLED(self, token: Token) -> str:
        return "%%" if self.session.arguments is None else "%"

    def PERCENT(self, token: Token) -> str:
        """A percent sign that begins no variable: text on a command line, and dropped
        in a batch file."""
        return "%" if self.session.arguments is None else ""


def expand(session: Session, line: str) -> str:
    try:
        tree = _VARIABLES.parse(line)
    except LarkError:
        return line
    return _Expand(session, line).transform(tree)
