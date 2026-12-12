"""The `ouro` command line.

Every command that does work keeps its progress in the project file, so a
command that is stopped, by Ctrl+C or by being killed, is carried on by
running it again or by `ouro resume`.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path

from ouroboros import __version__
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import KINDS, registry
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import load_binary
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.ui import tui

SQLITE_MAGIC = b"SQLite format 3\0"
# The exit status of a command the user interrupted.
INTERRUPTED = 130


def project_path(target: Path, project: Path | None = None) -> Path:
    """Where the project of `target` is: itself if it is one, else beside the binary."""
    if project is not None:
        return project
    with target.open("rb") as handle:
        if handle.read(len(SQLITE_MAGIC)) == SQLITE_MAGIC:
            return target
    return target.with_name(target.name + ".ouro")


@contextmanager
def opened(args: argparse.Namespace) -> Generator[Analysis]:
    """The analysis session of the command's target, its project made if need be."""
    target: Path = args.target
    project = project_path(target, getattr(args, "project", None))
    if project.exists():
        program = ProgramDB(project)
    else:
        program = load_binary(target, project, getattr(args, "loader", None))
    analysis = Analysis(program)
    try:
        yield analysis
    finally:
        analysis.close()
        program.close()


def say(text: str) -> None:
    """Progress goes to the error stream, so that output can be piped."""
    print(text, file=sys.stderr)


def pipeline_of(analysis: Analysis, settings: Path | None) -> PassPipeline:
    """The pipeline a file names, or the one this project was last decompiled with."""
    program = analysis.program
    if settings is not None:
        pipeline = PassPipeline.from_file(settings)
    else:
        stored = program.meta("pipeline")
        pipeline = PassPipeline(**json.loads(stored)) if stored else PassPipeline()
        pipeline.passes = tuple(pipeline.passes)
    program.set_meta(
        "pipeline",
        json.dumps(
            {
                "passes": pipeline.passes,
                "options": pipeline.options,
                "debug": pipeline.debug,
                "emitter": pipeline.emitter,
            }
        ),
    )
    program.commit()
    return pipeline


def analyse(analysis: Analysis) -> None:
    scheduler = Scheduler(analysis)
    done = scheduler.run()
    say(f"analysis: {done} items done, {scheduler.pending()} left")


def decompile(analysis: Analysis, pipeline: PassPipeline) -> None:
    done = failed = 0
    for _entry, result in pipeline.work(analysis):
        done += 1
        failed += isinstance(result, Exception)
    say(f"decompile: {done} functions done, {failed} failed, {pipeline.pending(analysis)} left")


def listing(analysis: Analysis, emitter: str, only: str | None = None) -> str:
    """The stored output of every function, in address order."""
    program = analysis.program
    failures = dict(
        program.execute("SELECT function, error FROM decompile_state WHERE error IS NOT NULL")
    )
    parts = []
    for function in program.functions():
        if function.thunk or (only and only not in (function.name, f"{function.entry:#x}")):
            continue
        text = program.output(function.entry, emitter)
        if function.entry in failures:
            text = f"/* {function.name}: not decompiled: {failures[function.entry]} */\n"
        if text is not None:
            parts.append(text.rstrip("\n") + "\n")
    return "\n".join(parts)


def _analyze(args: argparse.Namespace) -> int:
    with opened(args) as analysis:
        analyse(analysis)
    return 0


def _decompile(args: argparse.Namespace) -> int:
    with opened(args) as analysis:
        analyse(analysis)
        pipeline = pipeline_of(analysis, args.passes)
        say(f"decompile: {pipeline.enqueue(analysis)} functions queued")
        decompile(analysis, pipeline)
        text = listing(analysis, pipeline.emitter, args.function)
    if args.output is None:
        sys.stdout.write(text)
    else:
        args.output.write_text(text, encoding="utf-8")
    return 0


def _resume(args: argparse.Namespace) -> int:
    with opened(args) as analysis:
        analyse(analysis)
        decompile(analysis, pipeline_of(analysis, None))
    return 0


def _status(args: argparse.Namespace) -> int:
    with opened(args) as analysis:
        program = analysis.program
        count = lambda sql: program.execute(sql).fetchone()[0]  # noqa: E731
        print(f"analysis: {count('SELECT count(*) FROM worklist')} items left")
        done = count("SELECT count(*) FROM decompile_state WHERE error IS NULL")
        left = count("SELECT count(*) FROM decompile_queue")
        failed = program.execute(
            "SELECT function, error FROM decompile_state WHERE error IS NOT NULL ORDER BY 1"
        ).fetchall()
        print(f"decompile: {done} functions done, {left} left, {len(failed)} failed")
        for entry, error in failed:
            function = program.function_at(entry)
            print(f"  {function.name if function else hex(entry)}: {error}")
    return 0


def _tui(args: argparse.Namespace) -> int:
    with opened(args) as analysis:
        return tui.run(analysis.program)


def _plugins_list(args: argparse.Namespace) -> int:
    for kind in KINDS:
        for name in registry.names(kind):
            print(f"{kind}\t{name}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ouro", description=__doc__)
    parser.add_argument("--version", action="version", version=f"ouro {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, run: object, text: str) -> argparse.ArgumentParser:
        made = commands.add_parser(name, help=text, description=text)
        made.add_argument("target", type=Path, help="a binary, or its .ouro project file")
        made.add_argument("--project", type=Path, help="the project file, if not beside the binary")
        made.set_defaults(run=run)
        return made

    analyze = command("analyze", _analyze, "load a binary and run the analyzers over it")
    analyze.add_argument("--loader", help="the loader to use instead of the one that fits best")
    made = command("decompile", _decompile, "decompile what is new or changed, and print the C")
    made.add_argument("--function", help="print only this function, by name or 0x address")
    made.add_argument("--passes", type=Path, help="a TOML file naming the passes and options")
    made.add_argument("-o", "--output", type=Path, help="write the text here instead of printing")
    command("resume", _resume, "carry on with analysis and decompilation that was stopped")
    command("status", _status, "print what is done, what is left and what failed")
    command("tui", _tui, "browse functions, disassembly and C in the terminal")

    plugins = commands.add_parser("plugins", help="inspect installed plugins")
    plugin_commands = plugins.add_subparsers(dest="plugins_command", required=True)
    listed = plugin_commands.add_parser("list", help="print every plugin as kind and name")
    listed.set_defaults(run=_plugins_list)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result: int = args.run(args)
    except KeyboardInterrupt:
        say("stopped; `ouro resume` carries on from here")
        return INTERRUPTED
    except (OSError, ValueError) as error:
        say(f"ouro: {error}")
        return 1
    return result


if __name__ == "__main__":
    sys.exit(main())
