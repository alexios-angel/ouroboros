"""`cmd.exe`, read and followed on the made-up machine.

When a program asks for a command line to be run, nothing is started; the line
is read here as `cmd.exe` reads it and followed on the made-up machine, so
that what the program would find afterwards is there: variables are put in
(`%TEMP%`, `%COMSPEC:~0,3%`), `if` is decided, `for` goes round, output is sent
to a file, a batch file the program wrote is read line by line, and each
command is said (`command.report`) and given its effect (`programs.EFFECTS`, and
the commands `cmd` has of its own in `builtins`). A PowerShell command and a
script for the script host go on to `scripts`. The grammar of a line is in `line`.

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
from dataclasses import dataclass
from itertools import islice
from typing import Any

from lark import Token, Transformer, Tree, v_args
from lark.exceptions import LarkError, UnexpectedToken
from lark.visitors import Interpreter

import ouroboros.emulation.os.windows.hide as hide
import ouroboros.emulation.os.windows.winfs as winfs
from ouroboros.core.grammar import Grammar
from ouroboros.emulation.os.windows.cmd.command import Command, cmd_line, command_of, read, report
from ouroboros.emulation.os.windows.cmd.line import (
    BATCH,
    BUDGET,
    DEPTH,
    END,
    LINE,
    ORDERS,
    QUIET,
    ROUNDS,
    WROTE,
    Batch,
    Sent,
    Session,
    expand,
    modified,
    text_of,
)
from ouroboros.emulation.os.windows.cmd.programs import EFFECTS
from ouroboros.emulation.os.windows.cmd.rules import KIND, PROGRAMS
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.os.windows.processes import STARTED


def run(os: Windows, line: str) -> None:
    """Follow one command line a program asked to have started. It names one program and
    its arguments; only what `cmd /c` is given is read as `cmd` reads a line."""
    command = command_of(line)
    if command.program:
        variables = {name.upper(): value for name, value in hide.ENVIRONMENT.items()}
        _command(Session(os, variables), command)


def _parsed(text: str) -> tuple[Tree[Token] | None, bool]:
    """A line taken apart, or None, and whether it only ended too early."""
    try:
        return LINE.parse(text), False
    except UnexpectedToken as error:
        return None, error.token.type == "$END"
    except LarkError:
        return None, False


def follow_line(session: Session, line: str, more: Iterator[str] | None = None) -> str:
    """Follow one line and give what it prints; a group left open takes further lines
    from `more`."""
    text = expand(session, line)
    tree, is_open = _parsed(text)
    while is_open and (following := next(more or iter(()), None)) is not None:
        text = f"{text}\n{expand(session, following)}"
        tree, is_open = _parsed(text)
    if tree is None:
        # Not a line this grammar takes apart: say what its commands are.
        read(session.os, text)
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
        return modified(self.session, value, set(modifiers.upper()))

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
            session.os.engine.emit(KIND, f"for /f {options}: options not read")
            return ""
        return self._rounds(variable, self.cut.rows(self.visit(source)), body)

    def _printed(self, command: str) -> str:
        return follow_line(self.session.inner(), command)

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
                self.session.os.engine.emit(KIND, note)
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
        report(session.os, command)
        return own(session, command) or ""
    if name in QUIET:
        return ""
    held = None if name in PROGRAMS else _batch_at(session, command.program)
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
    inner = cmd_line(command.rest)
    return follow_line(session.inner(), inner) if inner else ""


# What follows a command, and gives what it prints when that is known.
Follower = Callable[[Session, Command], "str | None"]
# The commands `cmd` has of its own. `builtins` puts them here.
BUILTINS: dict[str, Follower] = {}
# Programs that read what they are given as commands or as a script, each with its
# reader. `scripts` puts PowerShell and the script hosts here.
RUNNERS: dict[str, Follower] = {"cmd": _cmd}


def _program(session: Session, command: Command) -> str:
    """A program that is not `cmd`'s own: said, given its effect, and followed further
    when it is one that runs another command."""
    os = session.os
    if command.hidden:
        os.engine.emit("decoded command", repr(command.hidden), "T1027.010")
    report(os, command)
    session.level = 0
    printed: list[str] = []
    effect = EFFECTS.get(command.name)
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
        os.engine.emit(KIND, f"batch file {full}: not on the made-up disk, not read")
        return ""
    text = text_of(os, full)
    said = f"batch file {full}: {len(text.splitlines())} lines read"
    os.engine.emit(KIND, said, "T1059.003")
    batch = Batch([], {})
    for one in _BATCH.parse(text).children:
        match one:
            case Token():
                batch.lines.append(one)
            case Tree("label", [Token() as name]):
                batch.labels.setdefault(name.lower(), []).append(len(batch.lines))
    inner = session.inner()
    inner.arguments, inner.every, inner.batch = [full, *parameters(rest)], rest, batch
    printed = follow_batch(inner)
    session.level = inner.level
    return printed


def _goes_on(session: Session, batch: Batch) -> bool:
    """Go to the label a line jumped to, if it did, and say whether the file is still read."""
    if session.jump is None:
        return True
    label, session.jump = session.jump, None
    place = batch.after(label, session.at)
    if place is None:
        # The file is left; a label that is nowhere ends it too, as a failure.
        session.level = session.level if label == END else 1
        return False
    # Each jump is one of the commands a line may have, so a loop ends.
    session.left[0] -= 1
    session.at = place
    return True


def follow_batch(session: Session) -> str:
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
        printed.append(follow_line(session, line, following))
        session.at = len(lines) - sum(1 for _ in following)
        if not _goes_on(session, batch):
            break
    return "".join(printed)


STARTED.append(run)
