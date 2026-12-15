"""`cmd.exe`, read and followed on the made-up machine.

When a program asks for a command line to be run, nothing is started; the line
is read here as `cmd.exe` reads it and followed on the made-up machine, so
that what the program would find afterwards is there: variables are put in
(`%TEMP%`, `%COMSPEC:~0,3%`), `if` is decided, `for` goes round, output is sent
to a file, a batch file the program wrote is read line by line, and each
command is said (`lolbins.report`) and given its effect (`lolbins.EFFECTS`, and
the commands `cmd` has of its own below). A PowerShell command and a script for
the script host go on to `scripts`.

Every text is read once, by a grammar, and what a grammar gives is already
sorted out. The line grammar's rules are the kinds of statement, of test and of
`for`; a command's name, an argument, a file's name and a pattern are tokens of
their own kinds; each command of `cmd`'s own has a grammar for what follows its
name. The code goes by a rule's name or a token's type and does not look into
the text again.

Behaviour was checked against Wine's `programs/cmd` (`wcmdmain.c`, `builtins.c`,
`batch.c`) and its tests' `test_builtins.cmd`: that `|` binds before `&&`, `&&`
before `||` and `||` before `&`; that the command of an `if` or a `for` is the
rest of its line, and so is what follows `else`; that `else` is a word of its own
only where a command's arguments are over, which a closing parenthesis says, and
goes with the nearest `if`; how `%name:~start,length%` and `%name:old=new%` cut;
the options of `for /f` and which variables its `tokens` set; how `set /a`
reckons, and what `shift` and `%*` make of a batch file's arguments; that a loop's
variables are put in when its command is run, so a value is never read as part of
the line; which blanks a command keeps of those written after its name, and the
one that `echo` drops; and that `call :label` runs the lines after the label with
arguments of their own.

ponytail: `!name!` (delayed expansion) and `set /p` are not read. What a command
prints is known for `echo`, `type`, a bare `cd` and `set /a` only, so a pipe passes
nothing on and `for /f` over any other command goes round no times. A line `cmd`
would refuse is passed over and its batch file goes on,
where `cmd` would end the batch file. A loop inside a loop that names its
variable as the outer one does gets the outer one's value. `for /f` passes over
a line that begins with `;` unless `eol` says otherwise, as `for /?` says and
Wine does not. A file that other output than the printed one is sent to
(`2> file`) is not made, and `>&` is passed over. `exit` with no `/b` ends the
batch file it is in and not the `cmd` above it. `%RANDOM%`, `%DATE%` and `%TIME%`
are not made up. A line is followed for at most `BUDGET` commands.
"""

from __future__ import annotations

import ntpath
import operator
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import islice
from typing import Any

from lark import Token, Transformer, Tree, v_args
from lark.exceptions import LarkError, UnexpectedToken
from lark.tree import Meta
from lark.visitors import Interpreter

import ouroboros.emulation.os.windows.hide as hide
import ouroboros.emulation.os.windows.lolbins as lolbins
import ouroboros.emulation.os.windows.winfs as winfs
from ouroboros.core.grammar import Grammar, Words
from ouroboros.emulation.os.windows.kernel32 import STARTED
from ouroboros.emulation.os.windows.lolbins import Command
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.solver.expr import mask, signed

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
LINE = r"""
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
_LINE = Grammar(
    LINE,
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


def _modified(session: Session, value: str, asked: set[str]) -> str:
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
        return _modified(self.session, argument, {one.type for one in letters})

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


def run(os: Windows, line: str) -> None:
    """Follow one command line a program asked to have started. It names one program and
    its arguments; only what `cmd /c` is given is read as `cmd` reads a line."""
    command = lolbins.command_of(line)
    if command.program:
        variables = {name.upper(): value for name, value in hide.ENVIRONMENT.items()}
        _command(Session(os, variables), command)


def _line(session: Session, line: str, more: Iterator[str] | None = None) -> str:
    """Follow one line and give what it prints; a group left open takes further lines
    from `more`."""
    text = expand(session, line)
    while True:
        try:
            tree = _LINE.parse(text)
            break
        except UnexpectedToken as error:
            following = next(more or iter(()), None) if error.token.type == "$END" else None
            if following is None:
                # Not a line this grammar takes apart: say what its commands are.
                lolbins.read(session.os, text)
                return ""
            text = f"{text}\n{expand(session, following)}"
        except LarkError:
            lolbins.read(session.os, text)
            return ""
    return _Shell(session).visit(tree)


# The lines of a text that `for /f` goes over.
_ROWS = Grammar(
    r"""
    start: (LINE | _NL)*
    LINE: /[^\r\n]+/
    _NL: CR LF | CR | LF
    %import common (CR, LF)
    """
)


@dataclass(frozen=True)
class Cut:
    """How `for /f` cuts its lines: the words of a line that its variables get in turn
    (the first word is nothing), whether one more variable gets the line from the next
    word on, how many variables it sets in all, what parts the words, how many lines it
    passes over first, the character that begins a line to pass over, and whether its
    source is written the `usebackq` way."""

    words: tuple[int, ...] = (0,)
    rest: bool = False
    count: int = 1
    delims: str = " \t"
    skip: int = 0
    eol: str = ";"
    backquoted: bool = False

    def rows(self, text: str) -> Iterator[list[str]]:
        """What the loop's variables are, in turn, for each line of `text` it takes: a
        line whose first variable is nothing, or begins with `eol`, is passed over."""
        # What parts the words is known only now, so finding them is a search and not a
        # grammar's work: a word is a run of characters that are not among `delims`.
        word = re.compile(f"[^{re.escape(self.delims)}]+" if self.delims else ".+")
        after = max(self.words, default=-1) + 1
        for line in islice(_ROWS.parse(text).children, self.skip, None):
            found = list(word.finditer(line))
            values = [found[index].group() for index in self.words if index < len(found)]
            if self.rest and after < len(found):
                values.append(line[found[after].start() :])
            values += [""] * (self.count - len(values))
            if values[0] and not values[0].startswith(self.eol):
                yield values


Asked = dict[str, Any]


@v_args(inline=True)
class _CutAs(Transformer[Token, Cut]):
    def start(self, *told: Asked) -> Cut:
        asked: Asked = {}
        for one in told:
            asked |= one
        return Cut(**asked)

    def one(self, index: Token) -> range:
        return range(int(index) - 1, int(index))

    def through(self, first: Token, last: Token) -> range:
        return range(int(first) - 1, int(last))

    def spans(self, *spans: range) -> list[int]:
        return [index for span in spans for index in span]

    def tokens(self, spans: list[int] | None, star: Token | None) -> Asked:
        """`tokens=2,4-6*`: the words asked for are taken in their order in the line
        whatever the order they were written in, and one written twice counts once but
        still sets a variable (to nothing) and makes the `*` mean nothing."""
        listed = spans or []
        words = tuple(sorted(set(listed))) if listed or star else (0,)
        return {
            "words": words,
            "rest": star is not None and len(words) == len(listed),
            "count": max(len(listed) + (star is not None), 1),
        }

    def delims(self, held: Token | None) -> Asked:
        return {"delims": str(held or "")}

    def backquoted(self) -> Asked:
        return {"backquoted": True}

    def eol(self, character: Token) -> Asked:
        return {"eol": str(character)}

    def skip(self, number: Token) -> Asked:
        return {"skip": int(number, {"HEX": 16, "OCTAL": 8}.get(number.type, 10))}


# The options of `for /f`, in their quotes and parted by blanks: `tokens=2,4-6*` names
# the words its variables get and whether one more gets the rest of the line; `delims=`
# says what parts words, up to the next blank, and a blank that is the last character of
# the options is one of them, and nothing after it means the line is one word; `skip=`
# is a count of lines in any of C's three ways of writing a number; `eol=` is one
# character. A word may be numbered up to 31, and an option that is none of these is
# refused, as `cmd` does.
_CUT = Grammar(
    r"""
    start: _QUOTE? _GAP? (told (_GAP told)*)? _GAP? _QUOTE?
    ?told: _TOKENS [spans] [STAR]               -> tokens
        | _DELIMS [SET]                         -> delims
        | _USEBACKQ                             -> backquoted
        | _EOL CHARACTER                        -> eol
        | _SKIP (HEX | OCTAL | DECIMAL)         -> skip
    spans: span (_COMMA span)* _COMMA?
    ?span: INDEX            -> one
        | INDEX "-" INDEX   -> through
    _TOKENS.2: "tokens="i
    _COMMA: ","
    STAR: "*"
    INDEX: "+"? "0"* ("3" "0".."1" | "1".."2" DIGIT | "1".."9")
    _DELIMS.2: "delims="i
    SET.3: /(?<==)([^ \t"]+([ \t](?="?\Z))?|[ \t](?="?\Z))/
    _USEBACKQ.2: "usebackq"i
    _EOL.2: "eol="i
    CHARACTER.3: /(?<==)[^ \t]/
    _SKIP.2: "skip="i
    HEX.2: "0x"i HEXDIGIT+
    OCTAL.2: "0" "0".."7"+
    DECIMAL: "0" | "1".."9" DIGIT*
    _QUOTE: "\""
    %import common (DIGIT, HEXDIGIT)
    %import ouro.BLANK -> _GAP
    """,
    transformer=_CutAs(),
)


class _Bound(Transformer[Token, Tree[Token]]):
    """A loop's command for one round: wherever a token of it names one of the loop's
    variables (`%i`, or `%~nxi` for a part of the path it is) the round's value stands.
    `cmd` puts the values in when the command is run and not when the line is read, so a
    value is never taken for a part of the line."""

    def __init__(self, session: Session, values: dict[str, str]) -> None:
        super().__init__()
        self.session, self.values = session, values
        # Which names there are is known only now, so finding them is a search.
        names = "".join(map(re.escape, values))
        self.named = re.compile(f"%(~[a-zA-Z]*)?([{names}])")

    def _put(self, found: re.Match[str]) -> str:
        modifiers, name = found.groups()
        value = self.values[name]
        if modifiers is None:
            return value
        return _modified(self.session, value, set(modifiers.upper()))

    def __default_token__(self, token: Token) -> Token:
        return token.update(value=self.named.sub(self._put, token))

    def VARIABLE(self, token: Token) -> Token:
        """The variable an inner loop names is its own."""
        return token


def _whole(written: str) -> int:
    """A bound of `for /l`: what is no number counts as nothing."""
    try:
        return int(written)
    except ValueError:
        return 0


def _always(level: int) -> bool:
    return True


def _trees(tree: Tree[Token]) -> Iterator[Tree[Token]]:
    """The rules straight under a rule, without its tokens and the places left empty."""
    return (one for one in tree.children if isinstance(one, Tree))


class _Shell(Interpreter[Token, Any]):
    """Follows the tree of one line on the made-up machine. What a statement's rule
    gives is the text the statement prints."""

    def __init__(self, session: Session) -> None:
        self.session = session
        # Whether the `if` being decided ignores case, and how the `for /f` being
        # followed cuts its lines.
        self.fold = False
        self.cut = Cut()

    @v_args(inline=True)
    def start(self, sequence: Tree[Token] | None) -> str:
        return "" if sequence is None else self.visit(sequence)

    def _chain(self, tree: Tree[Token], goes_on: Callable[[int], bool]) -> str:
        """Follow a rule's statements in turn, for as long as `goes_on` says so of the
        exit code and the batch file neither ended nor jumped."""
        session = self.session
        printed: list[str] = []
        for one in _trees(tree):
            ended = session.over or session.jump is not None
            if printed and (ended or not goes_on(session.level)):
                break
            printed.append(self.visit(one))
        return "".join(printed)

    def sequence(self, tree: Tree[Token]) -> str:
        return self._chain(tree, _always)

    line = sequence

    def either(self, tree: Tree[Token]) -> str:
        return self._chain(tree, bool)

    def both(self, tree: Tree[Token]) -> str:
        return self._chain(tree, operator.not_)

    def pipeline(self, tree: Tree[Token]) -> str:
        """Commands joined by `|`: what each prints goes into the next, and what that one
        makes of it is not known, so only the last one's own output is left."""
        *before, last = _trees(tree)
        for one in before:
            self.visit(one)
        return self.visit(last)

    def group(self, tree: Tree[Token]) -> str:
        """Commands in parentheses: what they print together is sent where the group's
        own redirections say."""
        printed, sent = "", []
        for one in _trees(tree):
            if one.data == "sequence":
                printed = self.visit(one)
            else:
                sent.append(self.visit(one))
        return self._sent(printed, sent)

    @v_args(inline=True)
    def if_(
        self,
        fold: Token | None,
        negated: Token | None,
        test: Tree[Token],
        then: Tree[Token],
        otherwise: Tree[Token] | None,
    ) -> str:
        self.fold = fold is not None
        if bool(self.visit(test)) != (negated is not None):
            return self.visit(then)
        return "" if otherwise is None else self.visit(otherwise)

    @v_args(inline=True)
    def exists(self, written: Token) -> bool:
        os, full = self.session.os, self.session.path(written)
        return bool(winfs.kind(os, full) or winfs.matching(os, full))

    @v_args(inline=True)
    def defined(self, name: Token) -> bool:
        return name.upper() in self.session.variables

    @v_args(inline=True)
    def errorlevel(self, number: Token) -> bool:
        return self.session.level >= int(number)

    def _folded(self, text: str) -> str:
        return text.lower() if self.fold else str(text)

    @v_args(inline=True)
    def same(self, left: Token, right: Token) -> bool:
        return self._folded(left) == self._folded(right)

    @v_args(inline=True)
    def ordered(self, left: Token, order: Token, right: Token) -> bool:
        """`equ`, `lss` and the like: of numbers when both sides are, else of text."""
        holds = ORDERS[order.type]
        try:
            return holds(int(left, 0), int(right, 0))
        except ValueError:
            return holds(self._folded(left), self._folded(right))

    def _rounds(self, first: Token, rows: Iterable[Iterable[str]], body: Tree[Token]) -> str:
        """Follow a `for`'s command once for each row of values: the loop's variable is
        a row's first value, and the characters that come after its name are the names
        of the others."""
        session = self.session
        (line,) = _trees(body)
        printed: list[str] = []
        for values in islice(rows, ROUNDS):
            if session.over or session.jump is not None:
                break
            # A variable's name is a character, and the last one there is is `~`.
            names = map(chr, range(ord(first), ord("~") + 1))
            bound = _Bound(session, dict(zip(names, values, strict=False)))
            printed.append(self.visit(bound.transform(line)))
        return "".join(printed)

    def remark(self, tree: Tree[Token]) -> str:
        return ""

    def _members(self, members: Tree[Token], folders: bool = False) -> Iterator[tuple[str]]:
        """The members of a loop's set, one to a round: a word as it is written, and for
        a pattern each file it names (each directory, for `for /d`)."""
        session = self.session
        for item in members.scan_values(lambda one: True):
            if item.type != "WILD":
                yield (str(item),)
                continue
            # A found name gets the directory its pattern was written with, which for
            # `cmd` is what stands before the last backslash and not before a slash.
            folder = item.rpartition("\\")[0]
            for one in winfs.matching(session.os, session.path(item), folders=folders):
                yield (ntpath.join(folder, ntpath.basename(one)),)

    @v_args(inline=True)
    def each(self, variable: Token, members: Tree[Token], body: Tree[Token]) -> str:
        """`for %i in (a b *.txt)`: each word, and each file a pattern names."""
        return self._rounds(variable, self._members(members), body)

    @v_args(inline=True)
    def counted(self, variable: Token, start: Token, step: Token, stop: Token, body: Any) -> str:
        """`for /l %i in (start,step,stop)`."""
        first, by, last = map(_whole, (start, step, stop))
        # ponytail: a step of nothing gives no rounds; `cmd` goes round for ever when the
        # start is not past the end, which here would only spend the commands a line may have.
        numbers = range(first, last + (1 if by > 0 else -1), by or 1)
        return self._rounds(variable, zip(map(str, numbers), strict=True), body)

    @v_args(inline=True)
    def folders(self, variable: Token, members: Tree[Token], body: Tree[Token]) -> str:
        """`for /d`: each word, and each directory a pattern names."""
        return self._rounds(variable, self._members(members, folders=True), body)

    @v_args(inline=True)
    def deep(self, root: Token | None, variable: Token, *rest: Any) -> str:
        """`for /r [root]`: the files each pattern names, by their full paths."""
        # ponytail: the files of the directory itself, not of those under it.
        session = self.session
        *patterns, body = rest
        folder = session.path(root or "")
        found = (
            one
            for pattern in patterns
            for one in winfs.matching(session.os, ntpath.join(folder, pattern))
        )
        return self._rounds(variable, zip(found, strict=True), body)

    @v_args(inline=True)
    def lines(self, options: Token | None, variable: Token, source: Any, body: Any) -> str:
        """`for /f`: the lines of files, of a text, or of what a command prints. With
        options that are not read the loop is not followed, as `cmd` refuses it."""
        session = self.session
        try:
            self.cut = _CUT.parse(options or "")
        except LarkError:
            session.level = 1
            session.os.engine.emit(lolbins.KIND, f"for /f {options}: options not read")
            return ""
        return self._rounds(variable, self.cut.rows(self.visit(source)), body)

    def _printed(self, command: str) -> str:
        return _line(self.session.inner(), command)

    @v_args(inline=True)
    def double(self, text: Token) -> str:
        return self.files(text) if self.cut.backquoted else str(text)

    @v_args(inline=True)
    def single(self, text: Token) -> str:
        return str(text) if self.cut.backquoted else self._printed(text)

    @v_args(inline=True)
    def back(self, text: Token) -> str:
        return self._printed(text)

    @v_args(inline=True)
    def files(self, *written: str) -> str:
        session = self.session
        return "\n".join(text_of(session.os, session.path(one)) for one in written)

    def _spent(self) -> bool:
        """Whether the line has had all the commands it may; one more is counted if not."""
        left = self.session.left
        if left[0] <= 0:
            if left[0] == 0:
                note = f"no more than {BUDGET} commands of one line are followed"
                self.session.os.engine.emit(lolbins.KIND, note)
            left[0] = -1
            return True
        left[0] -= 1
        return False

    def _parts(self, tree: Tree[Token]) -> tuple[list[Token], list[Token], list[Sent | None]]:
        """A command as the token that names it, the tokens after that as written, and
        where its output is sent."""
        named: list[Token] = []
        after: list[Token] = []
        sent: list[Sent | None] = []
        for one in tree.children:
            match one:
                case Token("ECHO" | "ECHO_MARK"):
                    named.append(one)
                case Token():
                    after.append(one)
                case Tree("head", [name]):
                    named.append(Token("NAME", str(name or "")))
                case Tree():
                    sent.append(self.visit(one))
        return named, after, sent

    def command(self, tree: Tree[Token]) -> str:
        """One command: its name, the text after it as written but for the blanks that
        part the two (what sends its output away is not part of it), and where its
        output goes."""
        if self._spent():
            return ""
        (name,), after, sent = self._parts(tree)
        match after:
            case [Token("GAP"), *rest]:
                after = rest
        printed = _command(self.session, Command(name, "".join(after))) if name else ""
        return self._sent(printed, sent)

    def echo(self, tree: Tree[Token]) -> str:
        """`echo`: after a mark (`echo.`) all that follows is printed as it stands.
        Without one the blank that parts `echo` from its text is not printed, `on` or
        `off` alone sets whether commands are shown, and nothing at all asks which."""
        if self._spent():
            return ""
        (name,), after, sent = self._parts(tree)
        text = "".join(after)
        match [one.type for one in after if one.type != "GAP"]:
            case _ if name.type == "ECHO_MARK":
                printed = f"{text}\r\n"
            case []:
                printed = "ECHO is on.\r\n"
            case ["ON" | "OFF"]:
                printed = ""
            case _:
                printed = f"{text[after[0].type == 'GAP' :]}\r\n"
        self.session.level = 0
        return self._sent(printed, sent)

    def sent(self, tree: Tree[Token]) -> str:
        """Output sent away with no command to make any: the files are made empty."""
        return self._sent("", self.visit_children(tree))

    @v_args(inline=True)
    def write(self, target: Token) -> Sent:
        return str(target), False

    @v_args(inline=True)
    def append(self, target: Token) -> Sent:
        return str(target), True

    def dropped(self, tree: Tree[Token]) -> Sent:
        return None, False

    def unread(self, tree: Tree[Token]) -> None:
        return None

    def _sent(self, printed: str, sent: list[Sent | None]) -> str:
        """Send what a command printed where its last redirection says (`cmd` does not
        even make the file of an earlier one), and give what is left for whoever else
        reads the command's output: nothing, once it was sent anywhere."""
        session = self.session
        taken = [one for one in sent if one is not None]
        for target, added in taken[-1:]:
            if target is not None:
                full = session.path(target)
                data = printed.encode("cp1252", "replace")
                winfs.write_path(session.os, full, data, append=added)
                said = f"{full}: {len(data)} bytes more, sent by a command"
                session.os.engine.emit(WROTE, said)
        return "" if taken else printed


def follow(session: Session, command: Command) -> str:
    """Follow a command another reader found (a program's, a script's), one level in."""
    if session.depth < DEPTH and command.program:
        return _command(session.inner(), command)
    return ""


def _command(session: Session, command: Command) -> str:
    """Follow one command, and give what it prints when that is known."""
    name = command.name
    own = BUILTINS.get(name)
    if command.extension in BATCH:
        return _batch(session, session.path(command.program), command.rest)
    if own is not None:
        lolbins.report(session.os, command)
        return own(session, command) or ""
    if name in QUIET:
        return ""
    held = None if name in lolbins.PROGRAMS else _batch_at(session, command.program)
    if held is not None:
        return _batch(session, held, command.rest)
    return _program(session, command)


def _batch_at(session: Session, written: str) -> str | None:
    """The batch file a command names without its extension, when the made-up disk holds
    one."""
    full = session.path(written)
    named = (full + extension for extension in BATCH)
    return next((one for one in named if winfs.kind(session.os, one) == winfs.ARCHIVE), None)


def _cmd(session: Session, command: Command) -> str:
    """`cmd /c line`: the line, followed by a `cmd` of its own."""
    inner = lolbins.cmd_line(command.rest)
    return _line(session.inner(), inner) if inner else ""


# Programs that read what they are given as commands or as a script, each with its
# reader. `scripts` puts PowerShell and the script hosts here.
RUNNERS: dict[str, Callable[[Session, Command], str | None]] = {"cmd": _cmd}


def _program(session: Session, command: Command) -> str:
    """A program that is not `cmd`'s own: said, given its effect, and followed further
    when it is one that runs another command."""
    os = session.os
    if command.hidden:
        os.engine.emit("decoded command", repr(command.hidden), "T1027.010")
    lolbins.report(os, command)
    session.level = 0
    printed: list[str] = []
    effect = lolbins.EFFECTS.get(command.name)
    if effect is not None:
        program = effect(os, session.path)
        session.level = program.run(command)
        printed += [follow(session, one) for one in program.started]
    runner = RUNNERS.get(command.name)
    if runner is not None and session.depth < DEPTH:
        printed.append(runner(session, command) or "")
    return "".join(printed)


# A batch file as its command lines and its labels. A line that begins with a colon is a
# label, or with two colons (or a colon and nothing) a comment. A label's name ends at a
# blank, a colon or a character that sends output somewhere or joins commands.
_BATCH = Grammar(
    r"""
    start: (label | LINE | _COMMENT | _NL)*
    label: _COLON NAME _JUNK?
    // A label may follow `@`, as a command may.
    _COLON.3: ("@" BLANK?)* ":" /(?=[ \t]*[^ \t\r\n:<>|&])/
    _COMMENT.2: ":" /[^\r\n]*/
    NAME: /[^ \t\r\n:<>|&]+/
    _JUNK.2: /[^\r\n]+/
    LINE: /[^ \t\r\n:][^\r\n]*/
    _NL: "\n"
    %import ouro.BLANK
    %ignore BLANK
    """
)


# A batch file's parameters are the words after its name as they are written: parted at
# blanks, commas, semicolons and equals signs, a quoted stretch keeping its word together
# and its quotes.
_PARAMETERS = Grammar(
    r"""
    start: PARAMETER*
    PARAMETER: (_QUOTED | /[^ \t,;="]/)+
    _QUOTED: "\"" /[^"]*/ "\""?
    %ignore /[ \t,;=]+/
    """
)


def parameters(rest: str) -> list[str]:
    return [str(one) for one in _PARAMETERS.parse(rest).children]


def _batch(session: Session, full: str, rest: str) -> str:
    """A batch file of the made-up disk, followed line by line. `rest` is what was
    written after its name."""
    os = session.os
    if session.depth >= DEPTH or winfs.kind(os, full) != winfs.ARCHIVE:
        os.engine.emit(lolbins.KIND, f"batch file {full}: not on the made-up disk, not read")
        return ""
    text = text_of(os, full)
    said = f"batch file {full}: {len(text.splitlines())} lines read"
    os.engine.emit(lolbins.KIND, said, "T1059.003")
    batch = Batch([], {})
    for one in _BATCH.parse(text).children:
        match one:
            case Token():
                batch.lines.append(one)
            case Tree("label", [Token() as name]):
                batch.labels.setdefault(name.lower(), []).append(len(batch.lines))
    inner = session.inner()
    inner.arguments, inner.every, inner.batch = [full, *parameters(rest)], rest, batch
    printed = _lines(inner)
    session.level = inner.level
    return printed


def _lines(session: Session) -> str:
    """The lines of a session's batch file from the place it is at, until they are over,
    the file is left, or the line's commands are spent."""
    batch = session.batch
    if batch is None:
        return ""
    lines = batch.lines
    printed: list[str] = []
    while session.at < len(lines) and not session.over and session.left[0] > 0:
        line, session.at = lines[session.at], session.at + 1
        # A group left open goes on over the next lines, which are then done with.
        following = iter(lines[session.at :])
        printed.append(_line(session, line, following))
        session.at = len(lines) - sum(1 for _ in following)
        if session.jump is not None:
            label, session.jump = session.jump, None
            place = batch.after(label, session.at)
            if place is None:
                # The file is left; a label that is nowhere ends it too, as a failure.
                session.level = session.level if label == END else 1
                break
            # Each jump is one of the commands a line may have, so a loop ends.
            session.left[0] -= 1
            session.at = place
    return "".join(printed)


# The commands `cmd` has of its own. Each is given the session and the command, and gives
# what it prints (nothing, for most). What follows a command's name is read by that
# command's grammar, whose rules are the things it can be asked.
Builtin = Callable[[Session, Command], "str | None"]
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
    printed = _line(inner, asked.line)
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
            # `_line` puts the variables in, which is that second time.
            return _line(session, command.rest)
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
            printed = _lines(inner)
            session.folder, session.level = inner.folder, inner.level
            return printed
    return ""


BUILTINS: dict[str, Builtin] = {
    "set": _set, "cd": _cd, "chdir": _cd, "pushd": _pushd,
    "del": _del, "erase": _del, "copy": _copy, "xcopy": _copy, "move": partial(_copy, move=True),
    "ren": _rename, "rename": _rename, "md": _mkdir, "mkdir": _mkdir, "rd": _rmdir,
    "rmdir": _rmdir, "type": _type, "goto": _goto, "exit": _exit, "start": _start,
    "call": _call, "shift": _shift,
}  # fmt: skip

STARTED.append(run)
