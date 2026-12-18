"""`ouro sleigh`, after Ghidra's `sleigh`: compiles SLEIGH source into a `.sla` file.

It takes Ghidra's command line as Ghidra writes it,

    sleigh [options...] [<infile.slaspec> [<outfile.sla>] | -a <directory-path>]

and each option spelled out as well (`--define`). What it writes is what Ghidra's
compiler writes, element for element; the compressed bytes can differ, as two builds of
zlib differ. The exit status is Ghidra's: 0 when the file is written, 1 for a command
line it cannot take, 2 for errors in the source, 3 when the input cannot be read or the
output written, and 5 for an error in a directive; with `-a`, minus the number of files
that failed. Ghidra's options that only ask for more warnings are taken, and a line on
standard error says which warnings are not given; DEVIATIONS.md lists them.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import deque
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import NoReturn

from ouroboros.sleigh.packed import write
from ouroboros.sleigh.slaspec.errors import PreprocessorError, SleighError

USAGE = "%(prog)s [options...] [<infile.slaspec> [<outfile.sla>] | -a <directory-path>]"
# The exit status of a run the user interrupted.
INTERRUPTED = 130
# Options files read for one command line, past which one is taken to read itself.
MOST_OPTIONS_FILES = 100
# Ghidra's options that ask for warnings `ouro` does not give: letter, long name, and
# what the warnings would be about.
NOT_LOOKED_FOR = (
    ("u", "--unnecessary-pcode", "unnecessary p-code operations"),
    ("l", "--report-conflicts", "patterns that cannot be told apart"),
    ("t", "--dead-temporaries", "temporaries written and never read"),
    ("c", "--collision-warnings", "constructors whose operands collide"),
    ("f", "--unused-fields", "token fields nothing uses"),
)


class CommandLineError(ValueError):
    """A command line that cannot be taken; Ghidra's compiler stops with status 1 too."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise CommandLineError(message)


def parser(prog: str) -> argparse.ArgumentParser:
    made = _Parser(
        prog=prog,
        usage=USAGE,
        allow_abbrev=False,
        description="Compile SLEIGH source into the .sla file Ghidra reads, as Ghidra's "
        "sleigh does. Each option is taken as Ghidra spells it, or spelled out.",
    )
    add = made.add_argument
    add("input", nargs="?", type=Path, metavar="infile.slaspec", help="the source to compile")
    add(
        "output",
        nargs="?",
        type=Path,
        metavar="outfile.sla",
        help="where to write it; beside the source and named after it when left out",
    )
    add("-a", "--all", type=Path, metavar="DIRECTORY", help="compile every .slaspec under it")
    add(
        "-D",
        "--define",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="define a macro before the source begins; may be given again",
    )
    add("-i", "--options-file", metavar="FILE", help="read more options from a file, one a line")
    add(
        "-s",
        "--case-sensitive",
        action="store_true",
        help="two registers whose names differ only in case are not an error",
    )
    add(
        "-e",
        "--enforce-local",
        action="store_true",
        help="a temporary made without `local` is an error",
    )
    for letter, name, what in NOT_LOOKED_FOR:
        add(
            f"-{letter}",
            name,
            action="store_true",
            dest=f"warn_{letter}",
            help=f"taken; {what} are not looked for",
        )
    add(
        "-n",
        "--nop-warnings",
        action="store_true",
        help="name each constructor that does nothing, not only how many there are",
    )
    add("-x", "--parser-debug", action="store_true", help="taken; the parser prints nothing more")
    # Ghidra's two options that `ouro` refuses, each with its reason.
    add("-y", "--xml", action="store_true", help=argparse.SUPPRESS)
    add("-d", "--module", action="append", default=[], help=argparse.SUPPRESS)
    return made


def expanded(argv: Sequence[str]) -> list[str]:
    """The command line with each `-i <file>` replaced by the options the file holds.

    As Ghidra's compiler reads it, an option a line, with blank lines and lines that
    begin with `#` left out.
    """
    words = list(argv)
    done: list[str] = []
    read = 0
    while words:
        word = words.pop(0)
        if word not in ("-i", "--options-file"):
            done.append(word)
            continue
        if not words:
            raise CommandLineError(f"{word}: name the file of options")
        path = Path(words.pop(0)).absolute()
        read += 1
        if read > MOST_OPTIONS_FILES:
            raise CommandLineError(f"{word}: {path} leads to options files without end")
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as error:
            raise CommandLineError(f"{word}: cannot read {path}: {error.strerror}") from None
        lines = (line.strip() for line in text.splitlines())
        words[:0] = [line for line in lines if line and not line.startswith("#")]
    return done


def named(source: Path, output: Path | None) -> tuple[Path, Path]:
    """The source and output files as Ghidra's compiler names them.

    `.slaspec` is added to a source without it, and `.sla` to an output without it; with
    no output, it is the source's name with `.sla` in place of `.slaspec`.
    """
    source = source.absolute()
    base = source.name
    if base.lower().endswith(".slaspec"):
        base = base[: -len(".slaspec")]
    else:
        source = source.with_name(source.name + ".slaspec")
    if output is None:
        return source, source.with_name(base + ".sla")
    output = output.absolute()
    if not output.name.lower().endswith(".sla"):
        output = output.with_name(output.name + ".sla")
    return source, output


def sources(folder: Path) -> Iterator[Path]:
    """Every `.slaspec` file under `folder`, in the order Ghidra's compiler takes them: a
    folder's own files by name, then its folders by name, breadth first."""
    waiting = deque([folder])
    seen: set[Path] = set()
    while waiting:
        here = waiting.popleft()
        if here.resolve() in seen:
            continue
        seen.add(here.resolve())
        entries = sorted(here.iterdir(), key=lambda entry: entry.name)
        waiting.extend(entry for entry in entries if entry.is_dir())
        yield from (e for e in entries if e.name.endswith(".slaspec") and e.is_file())


def say(text: str) -> None:
    print(text, file=sys.stderr)


def compile_one(source: Path, output: Path, args: argparse.Namespace) -> int:
    """Compile `source` into `output`; the status Ghidra's compiler gives the same file."""
    # Imported here: the SLEIGH compiler is large and only this command needs it.
    from ouroboros.sleigh.slaspec.compiler import compile_specification
    from ouroboros.sleigh.slaspec.emit import events

    if not source.is_file():
        say(f'input file "{source}" is not there')
        say("Unrecoverable error(s), halting compilation")
        return 3
    defines = {name: value for name, _, value in (text.partition("=") for text in args.define)}
    try:
        spec = compile_specification(
            source.parent, source.name, defines, args.case_sensitive, args.enforce_local
        )
    except PreprocessorError as error:
        say(str(error))
        say("Errors during preprocessing, halting compilation")
        return 5
    except SleighError as error:
        say(str(error))
        say("No output produced")
        return 2
    except (OSError, UnicodeDecodeError) as error:
        say(f"cannot read the source of {source}: {error}")
        say("Unrecoverable error(s), halting compilation")
        return 3
    if spec.nops:
        for place in spec.nops if args.nop_warnings else ():
            say(f"NOP detected at {place}")
        say(f"{len(spec.nops)} NOP constructors found")
        if not args.nop_warnings:
            say("Use -n switch to list each individually")
    # Written beside where it goes and then moved there, so a run that stops leaves
    # nothing half written.
    temporary = output.with_name(f".{output.name}.{os.getpid()}.part")
    try:
        stream = temporary.open("wb")
    except OSError as error:
        say(f"cannot write {output}: {error.strerror}")
        return 3
    try:
        with stream:
            write(stream, events(spec))
        temporary.replace(output)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return 0


def compile_all(folder: Path, args: argparse.Namespace) -> int:
    """Compile every `.slaspec` under `folder` beside itself, reporting as Ghidra does."""
    compiled = 0
    failed: list[str] = []
    for source in sources(folder):
        print(f"Compiling {source}:", flush=True)
        output = source.with_name(source.name.replace(".slaspec", ".sla"))
        status = compile_one(source, output, args)
        print(flush=True)
        if status:
            failed.append(str(source))
        else:
            compiled += 1
    print(f"{compiled} languages successfully compiled")
    for path in sorted(failed):
        print(f"{path} failed to compile")
    if failed:
        print(f"{len(failed)} languages total failed to compile")
    return -len(failed)


def checked(args: argparse.Namespace) -> argparse.Namespace:
    """`args`, once what Ghidra's compiler would refuse, and what `ouro` refuses, is not in it."""
    if args.xml:
        raise CommandLineError("-y: the XML debug form is not written here; the .sla is")
    if args.module:
        module = args.module[0]
        raise CommandLineError(
            f"-d{module}: Ghidra's modules are not here; give the folder as -D{module}=<path>"
        )
    for text in args.define:
        if "=" not in text:
            raise CommandLineError(f"-D{text}: a macro is defined as NAME=VALUE")
    if args.all is not None:
        if args.input is not None:
            extra = [str(word) for word in (args.input, args.output) if word is not None]
            raise CommandLineError(f"too many parameters with -a: {' '.join(extra)}")
        args.all = args.all.absolute()
        if not args.all.is_dir():
            raise CommandLineError(f"{args.all} is not a directory")
    elif args.input is None:
        raise CommandLineError("name the .slaspec file to compile, or a folder with -a")
    return args


def main(argv: Sequence[str], prog: str = "ouro sleigh") -> int:
    made = parser(prog)
    if not argv:
        made.print_help()
        return 2
    try:
        args = checked(made.parse_args(expanded(argv)))
    except CommandLineError as problem:
        say(f"{prog}: {problem}")
        return 1
    for letter, _, what in NOT_LOOKED_FOR:
        if getattr(args, f"warn_{letter}"):
            say(f"{prog}: -{letter}: {what} are not looked for")
    if args.parser_debug:
        say(f"{prog}: -x: the parser prints nothing more")
    try:
        if args.all is not None:
            return compile_all(args.all, args)
        return compile_one(*named(args.input, args.output), args)
    except KeyboardInterrupt:
        say(f"{prog}: stopped; the file being compiled was not written")
        return INTERRUPTED
