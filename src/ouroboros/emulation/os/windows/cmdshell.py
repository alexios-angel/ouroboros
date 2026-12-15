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
and `for /f`'s `tokens` and `delims`.

ponytail: `!name!` (delayed expansion), `set /a` arithmetic and `set /p` are not
read. What a command prints is known for `echo`, `type` and a bare `cd` only, so
a pipe passes nothing on and `for /f` over any other command goes round no
times. A line `cmd` would refuse is passed over and its batch file goes on,
where `cmd` would end the batch file. A `for` variable is put into its command
as text and the command read again, so a value that holds `&` is read as two
commands, which `cmd` would not do. `echo` prints its text without the blanks
before and after it, which `cmd` keeps. A file that other output than the
printed one is sent to (`2> file`) is not made, and `>&` is passed over.
`%RANDOM%`, `%DATE%` and `%TIME%` are not made up. A line is followed for at
most `BUDGET` commands.
"""

from __future__ import annotations

import ntpath
import operator
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from functools import partial
from itertools import groupby, islice, pairwise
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
from ouroboros.emulation.os.windows.lolbins import Command, Told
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
# `FILE` a file's name and `PATTERN` one with `*` or `?` in it, `LEFT` the left side of a
# comparison; a part in square brackets that is not there is None in the tree.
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
    ?statement: _AT* (group | if_ | for_ | simple)
    group: redirect{NAME}* "(" [sequence] ")" redirect{_ELSE}*
    if_: _IF [FOLD] [NOT] test line [_ELSE line]
    ?test: _EXIST FILE                                  -> exists
        | _DEFINED ARG                                  -> defined
        | _ERRORLEVEL NUMBER                            -> errorlevel
        | LEFT _SAME ARG                                -> same
        | LEFT (EQU | NEQ | LSS | LEQ | GTR | GEQ) ARG  -> ordered
    ?for_: _FOR VARIABLE _IN "(" (PATTERN | ARG)* ")" body                          -> each
        | _FOR _L VARIABLE _IN "(" NUMBER _COMMA? NUMBER _COMMA? NUMBER ")" body    -> counted
        | _FOR _F [ARG] VARIABLE _IN "(" source ")" body                            -> lines
        | _FOR _D VARIABLE _IN "(" FILE* ")" body                                   -> folders
        | _FOR _R [FILE] VARIABLE _IN "(" FILE* ")" body                            -> deep
    ?source: DOUBLE -> double | SINGLE -> single | BACK -> back | FILE+ -> files
    body: _DO line
    ?simple: redirect{NAME}* head (ARG | redirect{ARG})*    -> command
        | redirect{NAME}+                                   -> sent
    head: ECHO_MARK | CD | _QUOTE [QUOTED] _QUOTE? | PATH | NAME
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
    VARIABLE.3: "%" LETTER
    _SAME: "=="
    EQU: "equ"i
    NEQ: "neq"i
    LSS: "lss"i
    LEQ: "leq"i
    GTR: "gtr"i
    GEQ: "geq"i
    _COMMA: ","
    _DUP.4: DIGIT? ">&" DIGIT
    _APPEND.3: "1"? ">>"
    _OUT.3: "1"? ">"
    _ERR.3: /[02-9]>>?/
    _FROM.3: "0"? "<"
    _NUL: "nul"i
    _CON: "con"i

    // `echo.` and its kin print what follows as it stands, and `cd..` is `cd ..`.
    ECHO_MARK.3: "echo"i ("." | "(" | ":" | "/")
    CD.3: /cd(?=[.\\])/i
    _QUOTE.2: "\""
    QUOTED.2: /[^"\n]+/
    PATH.2: (LETTER ":" | "." | "\\" | "/") (_ESCAPED | _BARE)*
    NAME: (_ESCAPED | /[^ \t\r\n"&|<>()^\/]/)+

    // What `for /f` reads: a text, a command or files, told by its quotes.
    DOUBLE.2: "\"" /[^"\n]/* "\"" /(?=[ \t]*\))/
    SINGLE.2: "'" /[^'\n]/* "'" /(?=[ \t]*\))/
    BACK.2: "`" /[^`\n]/* "`" /(?=[ \t]*\))/
    PATTERN.2: _PIECE* ("*" | "?") _PIECE*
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
    propagate_positions=True,
    lexer_callbacks={
        "ARG": _BARED, "LEFT": _BARED, "NAME": _BARED, "PATH": _BARED,
        "FILE": _UNQUOTED, "PATTERN": _UNQUOTED,
        "DOUBLE": _inside, "SINGLE": _inside, "BACK": _inside,
        "ECHO_MARK": lambda token: token.update(value="echo."),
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
         "verify", "prompt", "path", "shift", "popd"}  # fmt: skip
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


@dataclass
class Session:
    """One `cmd.exe` as it goes through its lines."""

    os: Windows
    variables: dict[str, str]
    folder: str = hide.HOME
    level: int = 0
    depth: int = 0
    left: list[int] = field(default_factory=lambda: [BUDGET])
    # A batch file's arguments, the label a `goto` asked for, and whether it is over.
    arguments: list[str] | None = None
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
        """`%~dp0` and its kin: `d` and `p` the directory, `n` the name, `x` the
        extension, `f` or no letter the whole argument."""
        *letters, digit = parts
        held = self.session.arguments
        if held is None:
            return self._written(meta)
        argument = "".join(held[int(digit) :][:1])
        asked = {one.type for one in letters}
        if not asked or "F" in asked:
            return argument
        stem, extension = ntpath.splitext(ntpath.basename(argument))
        folder = ntpath.dirname(argument) + "\\" if asked & {"D", "P"} else ""
        return folder + (stem if "N" in asked else "") + (extension if "X" in asked else "")

    def every(self, meta: Meta) -> str:
        held = self.session.arguments
        return "%*" if held is None else " ".join(held[1:])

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
    return _Shell(session, text).visit(tree)


# The lines of a text that `for /f` goes over: not an empty one, and not one that begins
# with `;`.
_ROWS = Grammar(
    r"""
    start: (_SKIPPED | LINE | _NL)*
    _SKIPPED.2: ";" /[^\r\n]*/ | (" " | "\t")+ /(?=[\r\n]|\Z)/
    LINE: /[^\r\n]+/
    _NL: CR LF | CR | LF
    %import common (CR, LF)
    """
)


@dataclass(frozen=True)
class Cut:
    """How `for /f` cuts its lines: which word of a line the variable gets (none: the
    whole line), what parts the words, and whether its source is written the `usebackq`
    way."""

    index: int | None = 0
    delims: str = " \t"
    backquoted: bool = False

    def values(self, text: str) -> list[str]:
        """What the variable is in turn, for the lines of `text`."""
        lines = _ROWS.parse(text).children
        if self.index is None or not self.delims:
            return [str(line) for line in lines]
        # What parts the words is known only now, so this cut is not a grammar's: a
        # word is a run of characters that are not among `delims`.
        parts = self.delims.__contains__
        rows = (
            ["".join(run) for parted, run in groupby(line, parts) if not parted] for line in lines
        )
        return [row[self.index] for row in rows if len(row) > self.index]


@v_args(inline=True)
class _CutAs(Transformer[Token, Cut]):
    def start(self, *told: Told) -> Cut:
        return Cut(**dict(told))

    def whole(self) -> Told:
        return "index", None

    def index(self, number: Token) -> Told:
        return "index", int(number) - 1

    def delims(self, held: Token | None) -> Told:
        return "delims", str(held or "")

    def backquoted(self) -> Told:
        return "backquoted", True


# The options of `for /f`, in their quotes: `tokens=2` takes the second word and
# `tokens=*` the line; `delims=` says what parts words, up to the next blank, or with the
# blanks when they end the options; nothing after it means the line is one word.
_CUT = Grammar(
    r"""
    start: _QUOTE? (told | _OTHER)* _QUOTE?
    ?told: _TOKENS _STAR        -> whole
        | _TOKENS FIRST _MORE?  -> index
        | _DELIMS [SET]         -> delims
        | _USEBACKQ             -> backquoted
    _TOKENS.2: "tokens="i
    _STAR: "*"
    FIRST: /[1-9]/ DIGIT*
    _MORE: /[,*\-][^ \t"]*/
    _DELIMS.2: "delims="i
    SET.3: /(?<==)([^ \t"]+[ \t]*(?=")|[^ \t"]+|[ \t]+(?="))/
    _USEBACKQ.2: "usebackq"i
    _OTHER: /[^ \t"]+/
    _QUOTE: "\""
    %import common.DIGIT
    %import ouro.BLANK
    %ignore BLANK
    """,
    transformer=_CutAs(),
)


def _always(level: int) -> bool:
    return True


def _trees(tree: Tree[Token]) -> Iterator[Tree[Token]]:
    """The rules straight under a rule, without its tokens and the places left empty."""
    return (one for one in tree.children if isinstance(one, Tree))


class _Shell(Interpreter[Token, Any]):
    """Follows the tree of one line on the made-up machine. What a statement's rule
    gives is the text the statement prints."""

    def __init__(self, session: Session, text: str) -> None:
        self.session, self.text = session, text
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

    def _rounds(self, variable: Token, values: Iterable[str], body: Tree[Token]) -> str:
        """Follow a `for`'s command once for each value, read again with the variable put
        in as text."""
        session = self.session
        (line,) = _trees(body)
        command = self.text[line.meta.start_pos : line.meta.end_pos]
        printed: list[str] = []
        for value in islice(values, ROUNDS):
            if session.over or session.jump is not None:
                break
            printed.append(_line(session, command.replace(variable, value)))
        return "".join(printed)

    @v_args(inline=True)
    def each(self, variable: Token, *rest: Any) -> str:
        """`for %i in (a b *.txt)`: each word, and each file a pattern names."""
        session = self.session
        *items, body = rest
        values: list[str] = []
        for item in items:
            if item.type == "PATTERN":
                found = winfs.matching(session.os, session.path(item))
                values += [ntpath.basename(one) for one in found]
            else:
                values.append(str(item))
        return self._rounds(variable, values, body)

    @v_args(inline=True)
    def counted(self, variable: Token, start: Token, step: Token, stop: Token, body: Any) -> str:
        """`for /l %i in (start,step,stop)`."""
        first, by, last = int(start), int(step), int(stop)
        numbers = range(first, last + (1 if by > 0 else -1), by or 1)
        return self._rounds(variable, map(str, numbers), body)

    @v_args(inline=True)
    def folders(self, variable: Token, *rest: Any) -> str:
        """`for /d`: the directories each pattern names."""
        session = self.session
        *patterns, body = rest
        found = (
            ntpath.basename(one)
            for pattern in patterns
            for one in winfs.matching(session.os, session.path(pattern), folders=True)
        )
        return self._rounds(variable, found, body)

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
        return self._rounds(variable, found, body)

    @v_args(inline=True)
    def lines(self, options: Token | None, variable: Token, source: Any, body: Any) -> str:
        """`for /f`: the lines of files, of a text, or of what a command prints."""
        try:
            self.cut = _CUT.parse(options or "")
        except LarkError:
            self.cut = Cut()
        cut = self.cut
        return self._rounds(variable, cut.values(self.visit(source)), body)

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

    def command(self, tree: Tree[Token]) -> str:
        """One command: its name, the text after it as the command gets it (the blanks
        between its arguments as written, and one where output was sent away between
        two), and where its output goes."""
        session = self.session
        if session.left[0] <= 0:
            if session.left[0] == 0:
                note = f"no more than {BUDGET} commands of one line are followed"
                session.os.engine.emit(lolbins.KIND, note)
            session.left[0] = -1
            return ""
        session.left[0] -= 1
        program, rest, sent = "", "", []
        for before, one in pairwise([None, *tree.children]):
            match one:
                case Token():
                    between = isinstance(before, Token)
                    gap = self.text[before.end_pos : one.start_pos] if between else " "
                    rest += (gap if rest else "") + one
                case Tree("head", [name]):
                    program = str(name or "")
                case Tree():
                    sent.append(self.visit(one))
        printed = _command(session, Command(program, rest)) if program else ""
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
        return _batch(session, session.path(command.program), command.arguments)
    if own is not None:
        lolbins.report(session.os, command)
        return own(session, command) or ""
    if name in QUIET:
        return ""
    held = None if name in lolbins.PROGRAMS else _batch_at(session, command.program)
    if held is not None:
        return _batch(session, held, command.arguments)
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
# label, or with two colons (or a colon and nothing) a comment.
_BATCH = Grammar(
    r"""
    start: (label | LINE | _COMMENT | _NL)*
    label: _COLON NAME _JUNK?
    _COLON.3: ":" /(?=[ \t]*[^ \t\r\n:])/
    _COMMENT.2: ":" /[^\r\n]*/
    NAME: /[^ \t\r\n:]+/
    _JUNK.2: /[^\r\n]+/
    LINE: /[^ \t\r\n:][^\r\n]*/
    _NL: "\n"
    %import ouro.BLANK
    %ignore BLANK
    """
)


def _batch(session: Session, full: str, arguments: list[str]) -> str:
    """A batch file of the made-up disk, followed line by line."""
    os = session.os
    if session.depth >= DEPTH or winfs.kind(os, full) != winfs.ARCHIVE:
        os.engine.emit(lolbins.KIND, f"batch file {full}: not on the made-up disk, not read")
        return ""
    text = text_of(os, full)
    said = f"batch file {full}: {len(text.splitlines())} lines read"
    os.engine.emit(lolbins.KIND, said, "T1059.003")
    # Each label with the place of the command line that follows it.
    lines: list[str] = []
    labels: dict[str, int] = {}
    for one in _BATCH.parse(text).children:
        if isinstance(one, Token):
            lines.append(one)
        else:
            labels[one.children[0].lower()] = len(lines)
    inner = session.inner()
    inner.arguments = [full, *arguments]
    printed: list[str] = []
    index = 0
    while index < len(lines) and not inner.over and inner.left[0] > 0:
        # A group left open goes on over the next lines, which are then done with.
        following = iter(lines[index + 1 :])
        printed.append(_line(inner, lines[index], following))
        index = len(lines) - sum(1 for _ in following)
        if inner.jump is not None:
            label, inner.jump = inner.jump, None
            if label not in labels:
                break
            # Each jump is one of the commands a line may have, so a loop ends.
            inner.left[0] -= 1
            index = labels[label]
    session.level = inner.level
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


# `echo`: `on` and `off` set whether commands are shown, anything else is printed.
_ECHO = Grammar(
    r"""
    ?start: (_ON | _OFF) -> state | TEXT -> said | -> asked
    _ON: "on"i
    _OFF: "off"i
    TEXT: /(.|\n)+/
    """
)


def _echo(session: Session, command: Command) -> str | None:
    match _asked(_ECHO, command.rest):
        case Tree("said", [text]):
            return f"{text}\r\n"
        case Tree("asked"):
            return "ECHO is on.\r\n"
    return None


def _echo_all(session: Session, command: Command) -> str | None:
    """`echo.`, `echo(` and `echo:` print what follows whatever it is, and an empty line
    for nothing."""
    return f"{command.rest}\r\n"


# `set`: `name=value`, where the value is the rest of the line; in quotes, where the
# value ends at the last quote of the line; `name=` forgets the variable.
_SET = Grammar(
    r"""
    ?start: _SWITCH _ANY?                               -> unread
        | _QUOTE NAME _EQUALS [BEFORE] _LAST _ANY?      -> given
        | _QUOTE NAME _EQUALS [VALUE]                   -> given
        | NAME _EQUALS [VALUE]                          -> given
        | (_QUOTE? NAME)?                               -> shown
    _SWITCH.3: "/" LETTER
    _QUOTE.2: "\""
    NAME: /[^="]+/
    _EQUALS: "="
    BEFORE.2: /(.|\n)+(?="[^"]*\Z)/
    _LAST.2: /"(?=[^"]*\Z)/
    VALUE: /(.|\n)+/
    _ANY: /(.|\n)+/
    %import common.LETTER
    """
)


def _set(session: Session, command: Command) -> None:
    match _asked(_SET, command.rest):
        case Tree("given", [Token() as name, None]):
            session.variables.pop(name.upper(), None)
        case Tree("given", [Token() as name, value]):
            session.variables[name.upper()] = str(value)


# `cd`, `chdir` and `pushd`: the directory is the rest of the line, quoted or not.
_CD = Grammar(
    r"""
    start: (_D _GAP?)? [_QUOTE QUOTED _QUOTE? | TEXT]
    _D.2: "/d"i /(?=[ \t"]|\Z)/
    _QUOTE: "\""
    QUOTED: /[^"]+/
    TEXT: /[^ \t"](.|\n)*/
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
    ?start: _EOF -> end | _COLON? NAME -> label
    _EOF.2: ":eof"i /(?=[ \t]|\Z)/
    _COLON: ":"
    NAME: /[^ \t:]+/
    %ignore /[ \t](.|\n)*/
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


# `call`: a label of this batch file, or a command.
_CALL = Grammar(
    r"""
    ?start: _COLON _ANY? -> label | LINE -> line
    _COLON.2: ":"
    _ANY: /(.|\n)+/
    LINE: /[^:](.|\n)*/
    """
)


def _call(session: Session, command: Command) -> str:
    """`call`: the command, followed by this same `cmd`."""
    # ponytail: `call :label` is not followed; do it when a sample's batch file needs it.
    match _asked(_CALL, command.rest):
        case Tree("line", [Token() as line]) if session.depth < DEPTH:
            return _line(session, line)
    return ""


BUILTINS: dict[str, Builtin] = {
    "echo": _echo, "echo.": _echo_all, "set": _set, "cd": _cd, "chdir": _cd, "pushd": _pushd,
    "del": _del, "erase": _del, "copy": _copy, "xcopy": _copy, "move": partial(_copy, move=True),
    "ren": _rename, "rename": _rename, "md": _mkdir, "mkdir": _mkdir, "rd": _rmdir,
    "rmdir": _rmdir, "type": _type, "goto": _goto, "exit": _exit, "start": _start,
    "call": _call,
}  # fmt: skip

STARTED.append(run)
