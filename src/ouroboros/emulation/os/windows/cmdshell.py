"""`cmd.exe`, read and followed on the made-up machine.

When a program asks for a command line to be run, nothing is started; the line
is read here as `cmd.exe` reads it and followed on the made-up machine, so
that what the program would find afterwards is there: variables are put in
(`%TEMP%`, `%COMSPEC:~0,3%`), `if` is decided, `for` goes round, output is sent
to a file, a batch file the program wrote is read line by line, and each
command is said (`lolbins.report`) and given its effect (`lolbins.EFFECTS`, and
the commands `cmd` has of its own below). A PowerShell command and a script for
the script host go on to `scripts`.

Behaviour was checked against Wine's `programs/cmd` (`wcmdmain.c`, `builtins.c`,
`batch.c`) and its tests' `test_builtins.cmd`: what `&`, `&&` and `||` do with
the exit code, that an `if` or `for` with no parentheses takes the rest of the
line, how `%name:~start,length%` and `%name:old=new%` cut, and `for /f`'s
`tokens` and `delims`.

ponytail: `!name!` (delayed expansion), `set /a` arithmetic and `set /p` are not
read; a command's printed output is unknown, so a pipe passes nothing on,
`for /f` over a command goes round no times, and output sent to a file by a
program that is not `echo` or `type` makes an empty file. A line is followed for
at most `BUDGET` commands.
"""

from __future__ import annotations

import ntpath
import operator
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

from lark import Token, Transformer, Tree, v_args
from lark.exceptions import LarkError, UnexpectedToken
from lark.visitors import Interpreter

import ouroboros.emulation.os.windows.hide as hide
import ouroboros.emulation.os.windows.lolbins as lolbins
import ouroboros.emulation.os.windows.winfs as winfs
from ouroboros.core.grammar import compiled
from ouroboros.emulation.os.windows.kernel32 import STARTED, arguments_of
from ouroboros.emulation.os.windows.model import Windows

# A line as `cmd.exe` reads it. An argument is text, quoted text and characters after a
# caret with nothing between them; parentheses inside it must pair, so that the one that
# closes a group is not taken for text. A part in square brackets that is not there is
# None in the tree, so each rule's children are always in the same places.
#
# A word such as `if` is written as a plain literal: lark gives an argument that is
# exactly that word the word's own token where the grammar allows one, so `format` and
# `forfiles` stay arguments. The only regular expressions left are the ones lark's own
# syntax cannot say: "any character but these", and a look ahead.
GRAMMAR = r"""
    start: [sequence]
    sequence: SEP* statement (SEP+ statement)* SEP*
    ?statement: if_ | for_ | group | simple
    group: "(" [sequence] ")" redirect*
    if_: _IF [FOLD] [NOT] test statement [_ELSE statement]
    ?test: _EXIST ARG            -> exists
        | _DEFINED ARG           -> defined
        | _ERRORLEVEL ARG        -> errorlevel
        | ARG [COMPARE ARG]      -> compare
    for_: _FOR [SWITCH] [ARG] VARIABLE _IN "(" items ")" _DO statement
    items: ARG*
    simple: (ARG | redirect)+
    redirect: OUT ARG | _FROM ARG -> unread | DUP -> unread

    SEP: "&&" | "||" | "&" | "|" | "\n"
    _IF: "if"i
    FOLD: "/i"i
    NOT: "not"i
    _EXIST: "exist"i
    _DEFINED: "defined"i
    _ERRORLEVEL: "errorlevel"i
    _ELSE: "else"i
    _FOR: "for"i
    _IN.3: "in"i
    _DO.3: "do"i
    SWITCH.3: "/" ("d"i | "f"i | "l"i | "r"i)
    VARIABLE.3: "%" LETTER
    COMPARE.3: "==" | "equ"i | "neq"i | "lss"i | "leq"i | "gtr"i | "geq"i
    DUP.2: DIGIT? ">&" DIGIT
    OUT.2: DIGIT? ">" ">"?
    _FROM: "<"
    ARG: (_ESCAPED | _QUOTED | _BARE) (_ESCAPED | _QUOTED | _NESTED | _BARE)*
    _QUOTED: "\"" /[^"\n]/* "\""?
    _NESTED: "(" /[^()\n]/* ")"
    _BARE: /[^ \t\r\n"&|<>()^]/
    %import common (LETTER, DIGIT)
    %import ouro.CARET_ESCAPED -> _ESCAPED
    %import ouro.BLANK
    %ignore BLANK
"""
# An argument as the command gets it: a caret is gone and what follows it is kept, except
# inside quotes. The lexer does this to every argument as it is read.
_CARETS = compiled(
    r"""
    start: (ESCAPED | QUOTED | PLAIN)*
    PLAIN: /[^"^]/+ | "^"
    %import ouro.CARET_ESCAPED -> ESCAPED
    %import ouro.OPEN_QUOTED -> QUOTED
    """,
    lexer_callbacks={"ESCAPED": lambda token: token.update(value=token[1:])},
)


def bare(argument: str) -> str:
    return "".join(str(one) for one in _CARETS.parse(argument).children)


_PARSER = compiled(
    GRAMMAR,
    propagate_positions=True,
    lexer_callbacks={"ARG": lambda token: token.update(value=bare(token))},
)

# A line's variables. `_OPEN` is a percent sign that a name and a closing percent sign
# follow, so a lone `%` stays text. After the name may come `:~start,length` or
# `:old=new`. A batch file also has its own arguments (`%0` to `%9`, `%~dp0`, `%*`) and
# writes `%%` for one percent sign.
VARIABLES = r"""
    start: (plain | piece | swapped | numbered | every | DOUBLED | TEXT | PERCENT)*
    plain: _OPEN NAME _CLOSE
    piece: _OPEN NAME ":~" NUMBER ["," NUMBER] _CLOSE
    swapped: _OPEN NAME ":" OLD "=" [NEW] _CLOSE
    numbered: ARGUMENT [LETTERS] DIGIT
    every: "%*"
    _OPEN.3: /%(?=[^%\s&|<>=:~0-9*][^%\s&|<>]*%)/
    ARGUMENT.3: /%(?=[0-9])/ | /%~(?=[a-z]*[0-9])/i
    DOUBLED.4: "%%"
    NAME: /[^%\s&|<>=:~]+/
    OLD: /[^%=]/+
    NEW: /[^%]/+
    LETTERS: LETTER+
    TEXT: /[^%]/+
    PERCENT: "%"
    _CLOSE: "%"
    %import common (LETTER, DIGIT)
    %import ouro.NUMBER
"""
_VARIABLES = compiled(VARIABLES)
# The start of a command: its name, which ends at its closing quote or at the first space,
# and the rest. `echo.` and `echo(` are `echo`, and `cd..` is `cd ..`.
_HEAD = compiled(
    r"""
    start: (ECHO | CD | QUOTED | NAME) [REST]
    ECHO.2: "echo"i ("." | "(" | ":")
    CD.2: /cd(?=[.\\])/i
    NAME: /[^ \t"]/+
    %import ouro.OPEN_QUOTED -> QUOTED
    REST: /\S(.|\n)*/
    %import common.WS_INLINE
    %ignore WS_INLINE
    """,
    lexer_callbacks={
        "ECHO": lambda token: token.update(value="echo"),
        "QUOTED": lambda token: token.update(value=token.strip('"')),
    },
)

BUDGET, DEPTH, ROUNDS = 2000, 8, 256
WROTE = "command wrote a file"
# Commands of `cmd` that do nothing to the made-up machine.
QUIET = {"rem", "title", "color", "cls", "pause", "setlocal", "endlocal", "chcp", "break",
         "verify", "prompt", "path", "shift", "popd"}  # fmt: skip
BATCH = (".bat", ".cmd")
COMPARISONS: dict[str, Callable[[Any, Any], Any]] = {
    "==": operator.eq, "equ": operator.eq, "neq": operator.ne, "lss": operator.lt,
    "leq": operator.le, "gtr": operator.gt, "geq": operator.ge,
}  # fmt: skip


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
        text = written.strip('"').replace("/", "\\")
        if text[:1] == "\\" and text[1:2] != "\\":
            text = self.folder[:2] + text
        return ntpath.normpath(ntpath.join(self.folder, text))

    def inner(self) -> Session:
        return Session(self.os, dict(self.variables), self.folder, 0, self.depth + 1, self.left)


@v_args(inline=True)
class _Expand(Transformer[Token, str]):
    """A line with its variables put in, as `cmd` does before it reads the commands. One
    that is not set is left as written on a command line and is nothing in a batch file."""

    def __init__(self, session: Session) -> None:
        super().__init__()
        self.session = session

    def start(self, *parts: str) -> str:
        return "".join(parts)

    def _held(self, name: str, written: str, cut: Callable[[str], str] = str) -> str:
        value = self.session.variables.get(name.upper())
        if value is not None:
            return cut(value)
        return written if self.session.arguments is None else ""

    def plain(self, name: str) -> str:
        return self._held(name, f"%{name}%")

    def piece(self, name: str, start: str, count: str | None) -> str:
        def cut(value: str) -> str:
            first = int(start)
            first = max(len(value) + first, 0) if first < 0 else first
            if count is None:
                return value[first:]
            return value[first : len(value) + int(count) if int(count) < 0 else first + int(count)]

        return self._held(name, f"%{name}:~{start}{'' if count is None else ',' + count}%", cut)

    def swapped(self, name: str, old: str, new: str | None) -> str:
        # ponytail: the text to replace is matched as written; `cmd` ignores its case.
        written = f"%{name}:{old}={new or ''}%"
        return self._held(name, written, lambda value: value.replace(old, new or ""))

    def numbered(self, mark: str, letters: str | None, digit: str) -> str:
        """`%1`, and `%~dp0` and its kin: `d` and `p` the directory, `n` the name, `x` the
        extension; `~` alone only takes the quotes off."""
        held = self.session.arguments
        if held is None:
            return f"{mark}{letters or ''}{digit}"
        argument = "".join(held[int(digit) :][:1])
        how = (letters or "").lower()
        if "~" not in mark:
            return argument
        argument = argument.strip('"')
        if not how or "f" in how:
            return argument
        stem, extension = ntpath.splitext(ntpath.basename(argument))
        folder = ntpath.dirname(argument) + "\\" if set(how) & {"d", "p"} else ""
        return folder + (stem if "n" in how else "") + (extension if "x" in how else "")

    def every(self) -> str:
        held = self.session.arguments
        return "%*" if held is None else " ".join(held[1:])

    def DOUBLED(self, token: Token) -> str:
        return "%%" if self.session.arguments is None else "%"


def expand(session: Session, line: str) -> str:
    try:
        tree = _VARIABLES.parse(line)
    except LarkError:
        return line
    return _Expand(session).transform(tree)


def run(os: Windows, line: str) -> None:
    """Follow one command line a program asked to have started. It names one program and
    its arguments; only what `cmd /c` is given is read as `cmd` reads a line."""
    variables = {name.upper(): value for name, value in hide.ENVIRONMENT.items()}
    if line.strip():
        _command(Session(os, variables), line.strip())


def _line(session: Session, line: str, more: Iterator[str] | None = None) -> None:
    """Follow one line; a group left open takes further lines from `more`."""
    text = expand(session, line)
    while True:
        try:
            tree = _PARSER.parse(text)
            break
        except UnexpectedToken as error:
            following = next(more or iter(()), None) if error.token.type == "$END" else None
            if following is None:
                # Not a line this grammar takes apart: say what its commands are.
                lolbins.read(session.os, text)
                return
            text = f"{text}\n{expand(session, following)}"
        except LarkError:
            lolbins.read(session.os, text)
            return
    _Shell(session, text).visit(tree)


def _closed(statement: Tree[Token]) -> bool:
    """Whether an `if` or `for` ends where its own command ends: it has an `else`, or its
    command is in parentheses. One that does not takes the rest of the line."""
    if statement.data not in ("if_", "for_"):
        return True
    *_, body, last = statement.children
    grouped = isinstance(last, Tree) and last.data == "group"
    if statement.data == "for_":
        return grouped
    return last is not None or (isinstance(body, Tree) and body.data == "group")


class _Shell(Interpreter[Token, Any]):
    """Follows the tree of one line on the made-up machine."""

    def __init__(self, session: Session, text: str) -> None:
        self.session, self.text = session, text
        # Where the line ends for an `if` or `for` that takes the rest of it, and whether
        # the `if` being decided ignores case.
        self.end: int | None = None
        self.fold = False

    def sequence(self, tree: Tree[Token]) -> None:
        session, joined = self.session, "&"
        for index, child in enumerate(tree.children):
            if session.over or session.jump is not None:
                return
            if isinstance(child, Token):
                joined = str(child)
                continue
            if (joined == "&&" and session.level) or (joined == "||" and not session.level):
                continue
            takes_rest = index + 1 < len(tree.children) and not _closed(child)
            self.end = tree.meta.end_pos if takes_rest else None
            held = self.visit(child)
            if takes_rest and (child.data == "for_" or held is False):
                return

    def group(self, tree: Tree[Token]) -> None:
        _, *redirects = self.visit_children(tree)
        self._send(redirects, None)

    @v_args(inline=True)
    def if_(
        self,
        fold: Token | None,
        negated: Token | None,
        test: Tree[Token],
        body: Tree[Token],
        otherwise: Tree[Token] | None,
    ) -> bool:
        """Follow the side that holds; false when neither was there to follow."""
        self.fold = fold is not None
        chosen = body if bool(self.visit(test)) != (negated is not None) else otherwise
        if chosen is not None:
            self.visit(chosen)
        return chosen is not None

    @v_args(inline=True)
    def exists(self, path: str) -> bool:
        full = self.session.path(path)
        return bool(winfs.kind(self.session.os, full) or winfs.matching(self.session.os, full))

    @v_args(inline=True)
    def defined(self, name: str) -> bool:
        return name.upper() in self.session.variables

    @v_args(inline=True)
    def errorlevel(self, number: str) -> bool:
        return number.lstrip("-").isdigit() and self.session.level >= int(number)

    @v_args(inline=True)
    def compare(self, left: str, how: str | None, right: str | None) -> bool:
        """`==` and the worded comparisons: numbers when both are, else text."""
        if how is None:
            # `"a"=="b"` with no spaces is one argument.
            left, how, right = left.partition("==")
        how, right = how.lower(), right or ""
        if how not in COMPARISONS:
            return False
        if how != "==":
            try:
                return bool(COMPARISONS[how](int(left, 0), int(right, 0)))
            except ValueError:
                pass
        if self.fold:
            left, right = left.lower(), right.lower()
        return bool(COMPARISONS[how](left, right))

    @v_args(inline=True)
    def for_(
        self,
        switch: Token | None,
        options: Token | None,
        variable: Token,
        items: Tree[Token],
        body: Tree[Token],
    ) -> None:
        """`for`, over a list, over numbers (`/l`), over directories (`/d`) or over the
        lines of a file (`/f`). Each round is the command read again with the variable
        put in."""
        session = self.session
        command = self.text[body.meta.start_pos : self.end or body.meta.end_pos]
        how, said = str(switch or "").lower(), str(options or "").strip('"').lower()
        for value in _values(session, how, said, [str(one) for one in items.children])[:ROUNDS]:
            if session.over or session.jump is not None:
                return
            _line(session, command.replace(str(variable), value))

    def simple(self, tree: Tree[Token]) -> None:
        session = self.session
        if session.left[0] <= 0:
            if session.left[0] == 0:
                note = f"no more than {BUDGET} commands of one line are followed"
                session.os.engine.emit(lolbins.KIND, note)
            session.left[0] = -1
            return
        session.left[0] -= 1
        words = [one for one in tree.children if isinstance(one, Token)]
        redirects = [self.visit(one) for one in tree.children if isinstance(one, Tree)]
        # The command's text without what sends its output away, spaces as written.
        command = "".join(str(one) for one in words[:1]).lstrip("@")
        for before, word in pairwise(words):
            gap = self.text[before.end_pos : word.start_pos]
            command += (gap if gap.strip() == "" else " ") + word
        if redirects and words and lolbins.name_of(words[0]) == "cmd":
            # What `cmd /c text > file` sends away is what the text prints, so the
            # inner line is read with the redirection as its own.
            _command(session, self.text[words[0].start_pos : tree.meta.end_pos])
            return
        self._send(redirects, _command(session, command) if command else None)

    @v_args(inline=True)
    def redirect(self, how: str, target: str) -> tuple[str, str]:
        return str(how), str(target)

    def unread(self, tree: Tree[Token]) -> None:
        return None

    def _send(self, redirects: list[tuple[str, str] | None], output: str | None) -> None:
        """Send a command's output to the file it names. Only `echo` and `type` have
        output here; any other command's file is made empty."""
        session = self.session
        for how, target in (one for one in redirects if one is not None):
            full = session.path(target)
            if how[0] in "23456789" or ntpath.basename(full).lower() in ("nul", "con"):
                continue
            data = (output or "").encode("cp1252", "replace")
            winfs.write_path(session.os, full, data, append=how.endswith(">>"))
            session.os.engine.emit(WROTE, f"{full}: {len(data)} bytes more, sent by a command")


def _values(session: Session, switch: str, options: str, items: list[str]) -> list[str]:
    os = session.os
    if switch == "/l":
        try:
            start, step, stop = (int(one) for one in " ".join(items).replace(",", " ").split())
        except ValueError:
            return []
        return [str(one) for one in range(start, stop + (1 if step > 0 else -1), step or 1)]
    if switch == "/f":
        if len(items) == 1 and items[0][:1] == '"' and "usebackq" not in options:
            lines = [items[0].strip('"')]
        elif len(items) == 1 and items[0][:1] in "'`":
            # A command's output is not known: the command is followed, the loop is not.
            _line(session.inner(), " ".join(items).strip("'`"))
            return []
        else:
            lines = []
            for item in items:
                full = session.path(item)
                low = full.lower()
                data = winfs.read_at(os, low, 0, winfs.size_of(os, low))
                lines += data.decode("cp1252", "replace").splitlines()
        # `tokens=2` takes the second word, `tokens=*` the line; `delims=` says what
        # parts words, and nothing after it means the line is one word.
        said = dict(one.partition("=")[::2] for one in options.split())
        which = said.get("tokens", "1").split(",")[0]
        if which.startswith("*") or said.get("delims") == "":
            return [line for line in lines if line.strip() and line[:1] != ";"]
        parts = str.maketrans(dict.fromkeys(said.get("delims", " \t"), " "))
        index = int(which.rstrip("*")) - 1 if which.rstrip("*").isdigit() else 0
        rows = [line.translate(parts).split() for line in lines if line[:1] != ";"]
        return [row[index] for row in rows if len(row) > index]
    values = []
    for item in items:
        if "*" in item or "?" in item or switch in ("/d", "/r"):
            found = winfs.matching(os, session.path(item), folders=switch == "/d")
            values += [ntpath.basename(one) if switch != "/r" else one for one in found]
        else:
            values.append(item)
    return values


def follow(session: Session, command: str) -> None:
    """Follow a command another reader found (a script's, PowerShell's), one level in."""
    if session.depth < DEPTH and command.strip():
        _command(session.inner(), command.strip())


def _command(session: Session, command: str) -> str | None:
    """Follow one command as written, and give what it prints when that is known."""
    os = session.os
    first, rest = (str(one or "") for one in _HEAD.parse(command).children)
    command = f"{first} {rest}" if first.lower() in ("echo", "cd") else command
    name = lolbins.name_of(first)
    arguments = arguments_of(command)[1:]
    own = BUILTINS.get(name)
    known = own is not None or name in lolbins.PROGRAMS or name in QUIET
    batch = session.path(first) if first.lower().endswith(BATCH) else None
    if batch is None and not known:
        batch = _batch_at(session, first)
    if batch is not None:
        _batch(session, batch, arguments)
    elif own is not None:
        lolbins.report(os, name, arguments, rest)
        return own(session, arguments, rest)
    elif name not in QUIET:
        _program(session, name, command, arguments, rest)
    return None


def _batch_at(session: Session, first: str) -> str | None:
    """The batch file a command names, when the made-up disk holds one."""
    full = session.path(first)
    for one in (full, *(full + extension for extension in BATCH)):
        if one.lower().endswith(BATCH) and winfs.kind(session.os, one) == winfs.ARCHIVE:
            return one
    return None


def _program(session: Session, name: str, command: str, arguments: list[str], rest: str) -> None:
    """A program that is not `cmd`'s own: said, given its effect, and read further when it
    is one that runs another command."""
    os = session.os
    text = rest
    hidden = lolbins._encoded([name, *arguments]) if name in ("powershell", "pwsh") else None
    if hidden is not None:
        os.engine.emit("decoded command", repr(hidden), "T1027.010")
        text = hidden
    lolbins.report(os, name, arguments, text)
    effect = lolbins.EFFECTS.get(name)
    session.level = effect(os, arguments, session.path) if effect is not None else 0
    if session.depth >= DEPTH:
        return
    flags = lolbins.given(arguments)
    if name == "cmd" and (inner := lolbins._inner(command)):
        _line(session.inner(), inner)
    elif name in ("start", "call"):
        while rest[:1] in ('"', "/") and name == "start":
            rest = rest.partition('" ' if rest[0] == '"' else " ")[2].lstrip()
        if rest[:1] != ":":
            _line(session if name == "call" else session.inner(), rest)
    elif name == "forfiles" and "/c" in flags:
        # `forfiles /p folder /m mask /c "command"`: once for each file, `@file` and
        # `@path` put in.
        folder = session.path(flags.get("/p", "."))
        for full in winfs.matching(os, f"{folder}\\{flags.get('/m', '*')}")[:ROUNDS]:
            base = ntpath.basename(full)
            _line(
                session.inner(),
                flags["/c"].replace("@file", f'"{base}"').replace("@path", f'"{full}"'),
            )
    elif name == "pcalua" and "-a" in flags:
        _line(session.inner(), f"{flags['-a']} {flags.get('-c', '')}")
    elif name == "wmic" and {"process", "call", "create"} <= lolbins.tokens(arguments):
        at = [one.lower() for one in arguments].index("create")
        _line(session.inner(), " ".join(arguments[at + 1 :]))
    elif name in SCRIPTS:
        SCRIPTS[name](session, arguments, text)


# Readers of PowerShell and script-host text, put here by `scripts`.
SCRIPTS: dict[str, Callable[[Session, list[str], str], None]] = {}


def _batch(session: Session, full: str, arguments: list[str]) -> None:
    """A batch file of the made-up disk, followed line by line."""
    os = session.os
    low = full.lower()
    if session.depth >= DEPTH or winfs.kind(os, full) != winfs.ARCHIVE:
        os.engine.emit(lolbins.KIND, f"batch file {full}: not on the made-up disk, not read")
        return
    lines = (
        winfs.read_at(os, low, 0, winfs.size_of(os, low)).decode("cp1252", "replace").splitlines()
    )
    os.engine.emit(lolbins.KIND, f"batch file {full}: {len(lines)} lines read", "T1059.003")
    labels = {
        line.strip()[1:].split()[0].lower(): index
        for index, line in enumerate(lines)
        if line.strip()[:1] == ":" and line.strip()[1:2] not in (":", "")
    }
    inner = session.inner()
    inner.arguments = [full, *arguments]
    index = 0
    while index < len(lines) and not inner.over and inner.left[0] > 0:
        line = lines[index].strip()
        index += 1
        if not line or line[0] == ":":
            continue
        # A group left open goes on over the next lines, which are then done with.
        following = iter(lines[index:])
        _line(inner, line, following)
        index = len(lines) - sum(1 for _ in following)
        if inner.jump is not None:
            label, inner.jump = inner.jump, None
            if label == "eof" or label not in labels:
                break
            # Each jump is one of the commands a line may have, so a loop ends.
            inner.left[0] -= 1
            index = labels[label] + 1
    session.level = inner.level


# The commands `cmd` has of its own: each is given the session, the arguments and the text
# after its name, and gives what it prints (nothing, for most).
Builtin = Callable[[Session, list[str], str], "str | None"]


def _echo(session: Session, arguments: list[str], rest: str) -> str | None:
    return None if rest.lower() in ("off", "on") else f"{rest}\r\n"


def _set(session: Session, arguments: list[str], rest: str) -> str | None:
    name, equals, value = rest.strip('"').partition("=")
    if equals and name[:1] != "/":
        if value:
            session.variables[name.strip().upper()] = value
        else:
            session.variables.pop(name.strip().upper(), None)
    return None


def _cd(session: Session, arguments: list[str], rest: str) -> str | None:
    words = [one for one in arguments if one.lower() != "/d"]
    if words:
        full = session.path(" ".join(words))
        if winfs.kind(session.os, full) == winfs.DIRECTORY or len(full.rstrip("\\")) == 2:
            session.folder, session.level = full, 0
        else:
            session.level = 1
    return None


def _plain(arguments: list[str]) -> list[str]:
    """A command's arguments without its switches."""
    return [one for one in arguments if one[:1] != "/"]


def _del(session: Session, arguments: list[str], rest: str) -> str | None:
    os = session.os
    for word in _plain(arguments):
        full = session.path(word)
        # A directory named means every file in it.
        full = f"{full}\\*" if winfs.kind(os, full) == winfs.DIRECTORY else full
        for one in winfs.matching(os, full):
            winfs.delete_path(os, one)
    return None


def _copy(session: Session, arguments: list[str], rest: str, move: bool = False) -> str | None:
    os = session.os
    words = _plain(arguments)
    if not words:
        return None
    target = session.path(words[1]) if len(words) > 1 else session.folder
    found = winfs.matching(os, session.path(words[0]))
    for one in found:
        into = winfs.kind(os, target) == winfs.DIRECTORY
        winfs.copy_path(os, one, f"{target}\\{ntpath.basename(one)}" if into else target, move)
    session.level = 0 if found else 1
    return None


def _rename(session: Session, arguments: list[str], rest: str) -> str | None:
    words = _plain(arguments)
    if len(words) == 2:
        old = session.path(words[0])
        new = f"{ntpath.dirname(old)}\\{words[1]}"
        session.level = 0 if winfs.copy_path(session.os, old, new, move=True) else 1
    return None


def _mkdir(session: Session, arguments: list[str], rest: str) -> str | None:
    for word in _plain(arguments):
        # Every directory on the way is made, as `md` makes them.
        full = session.path(word)
        while len(full) > 3 and not winfs.kind(session.os, full):
            session.os.store.folders.add(full.lower())
            full = ntpath.dirname(full)
    return None


def _rmdir(session: Session, arguments: list[str], rest: str) -> str | None:
    os = session.os
    deep = any(one.lower() == "/s" for one in arguments)
    for word in _plain(arguments):
        low = session.path(word).lower()
        if deep:
            for one in [one for one in os.store.files if one.startswith(low + "\\")]:
                winfs.delete_path(os, one)
            os.store.folders -= {one for one in os.store.folders if one.startswith(low + "\\")}
        os.store.folders.discard(low)
    return None


def _type(session: Session, arguments: list[str], rest: str) -> str | None:
    os = session.os
    out = []
    for word in _plain(arguments):
        for one in winfs.matching(os, session.path(word)):
            out.append(winfs.read_at(os, one.lower(), 0, winfs.size_of(os, one.lower())))
    session.level = 0 if out else 1
    return b"".join(out).decode("cp1252", "replace")


def _goto(session: Session, arguments: list[str], rest: str) -> str | None:
    session.jump = rest.strip().lstrip(":").lower().split(" ")[0]
    return None


def _exit(session: Session, arguments: list[str], rest: str) -> str | None:
    session.over = True
    numbers = [one for one in arguments if one.lstrip("-").isdigit()]
    session.level = int(numbers[0]) if numbers else session.level
    return None


BUILTINS: dict[str, Builtin] = {
    "echo": _echo, "set": _set, "cd": _cd, "chdir": _cd, "pushd": _cd, "del": _del,
    "erase": _del, "copy": _copy, "xcopy": _copy, "ren": _rename, "rename": _rename,
    "move": lambda session, arguments, rest: _copy(session, arguments, rest, move=True),
    "md": _mkdir, "mkdir": _mkdir, "rd": _rmdir, "rmdir": _rmdir, "type": _type,
    "goto": _goto, "exit": _exit,
}  # fmt: skip

STARTED.append(run)
