"""The `ouro` command line.

Every command that does work keeps its progress in the project file, so a
command that is stopped, by Ctrl+C or by being killed, is carried on by
running it again or by `ouro resume`.
"""

from __future__ import annotations

import argparse
import code
import dataclasses
import difflib
import json
import sys
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from functools import cache
from pathlib import Path

from ouroboros import __version__
from ouroboros.analysis import similarity, superset
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.api import bsim, export, headless, pyghidra, pyghidra_command, sleigh, workspace
from ouroboros.api.export import function_texts, listing
from ouroboros.api.flat import FlatProgramAPI
from ouroboros.api.ghidra.objects import importable
from ouroboros.api.script import SHIPPED, Current, Headless, Script
from ouroboros.codegen import names
from ouroboros.core.interfaces import CodeEmitter, Frontend
from ouroboros.core.languages import LANGUAGES, Target
from ouroboros.core.registry import KINDS, PluginError, registry
from ouroboros.emulation import both, keep, report
from ouroboros.emulation.debug import Debugger
from ouroboros.emulation.engine import REPEATS, Engine
from ouroboros.emulation.os import SYSTEMS
from ouroboros.loaders.common import LoaderError, open_project, project_path
from ouroboros.passes.pipeline import PassPipeline, processes
from ouroboros.ui import tui

# The exit status of a command the user interrupted.
INTERRUPTED = 130


def _headless(words: Sequence[str], prog: str = "ouro headless") -> int:
    """`ouro headless`, whose scripts import PyGhidra's `pyghidra` as well."""
    return headless.main(words, prog, pyghidra.modules())


# Ghidra's programs, and PyGhidra's `pyghidra`, that `ouro` takes the command line of, as
# they spell it, when run as `ouro ghidra <program>` or under the program's own name.
GHIDRA = {
    "analyzeHeadless": _headless,
    "bsim": bsim.main,
    "sleigh": sleigh.main,
    "pyghidra": pyghidra_command.main,
    "pyghidraRun": pyghidra_command.launch,
}
# Ghidra's other programs, which `ouro` is not, and why.
NOT_GHIDRA = {
    "bsim_ctl": "it runs a PostgreSQL server for BSim; ouro starts no server, and its "
    "databases are files (ouro bsim createdatabase file:/<folder>/<name> <template>)",
    "svrAdmin": "it runs Ghidra's server; ouro opens no network service, and a project is a "
    "folder, shared as files are",
    "updateServerAllowList": "it runs Ghidra's server; ouro opens no network service",
    "GhidraGo": "it opens ghidra:// URLs of a Ghidra server; ouro opens no network service",
    "convertStorage": "it converts the storage of Ghidra's server; ouro opens no network service",
    "jshellRun": "ouro has no Java machine; ouro shell <program> is a Python console",
    "ghidraClean": "it tidies Ghidra's own install; ouro has none",
    "ghidraDebug": "it runs Ghidra's Java under a debugger; ouro has no Java machine",
    "buildGhidraJar": "ouro's one file is its zipapp (tools/build_zipapp.py)",
    "createPdbXmlFiles": "ouro reads PDB files itself",
}


@contextmanager
def opened(args: argparse.Namespace) -> Generator[Analysis]:
    """The analysis session of the command's target, its project made if need be."""
    # Loader settings; they are read only when the project file is made.
    options: dict[str, str | int] = {
        name: value
        for name in ("os_build", "language", "base", "entry")
        if (value := getattr(args, name, None)) is not None
    }
    program = open_project(
        args.target, getattr(args, "project", None), getattr(args, "loader", None), options
    )
    analysis = Analysis(program)
    try:
        yield analysis
    finally:
        analysis.close()
        program.close()


def say(text: str) -> None:
    """Progress goes to the error stream, so that output can be piped."""
    print(text, file=sys.stderr)


def printable(frontend: Frontend, emitter: str) -> None:
    """Refuse, by name, an output this kind of input cannot be printed as yet."""
    emitters = {name: registry.get("emitters", name) for name in registry.names("emitters")}
    if frontend.gives in emitters[emitter].reads:
        return
    can = [name for name, plugin in emitters.items() if frontend.gives in plugin.reads]
    raise PluginError(
        f"{frontend.name} code cannot be printed as {emitter} yet; "
        f"today it can be printed as: {', '.join(can)}"
    )


def pipeline_of(
    analysis: Analysis,
    settings: Path | None,
    emitter: str | None = None,
    to: str | None = None,
    level: str = "",
) -> PassPipeline:
    """The pipeline a file names, or the one this project was last decompiled with,
    pointed at what is to be printed, and kept in the project for the next run."""
    pipeline = chosen_pipeline(analysis, settings)
    aimed(pipeline, emitter, to)
    raised(pipeline, level)
    printable(registry.get("frontends", analysis.frontend), pipeline.emitter)
    analysis.program.set_meta("pipeline", json.dumps(dataclasses.asdict(pipeline)))
    analysis.program.commit()
    return pipeline


def chosen_pipeline(analysis: Analysis, settings: Path | None) -> PassPipeline:
    """The pipeline a file names, or the one this project was last decompiled with."""
    if settings is not None:
        return PassPipeline.from_file(settings)
    stored = analysis.program.meta("pipeline")
    # A program that has never been decompiled gets what its front end prefers.
    frontend = registry.get("frontends", analysis.frontend)
    pipeline = (
        PassPipeline(**json.loads(stored))
        if stored
        else PassPipeline(passes=frontend.passes, emitter=frontend.emitter)
    )
    pipeline.passes = tuple(pipeline.passes)
    return pipeline


def aimed(pipeline: PassPipeline, emitter: str | None, to: str | None) -> None:
    """Point a pipeline at a language and perhaps a version of it (`to`), or at an
    emitter by its name."""
    if to is not None:
        # A language and perhaps a version of it: `rust`, `c23`, `c++:20`.
        try:
            target = Target.parse(to)
        except ValueError as problem:
            raise PluginError(str(problem)) from None
        printer = emitter_of(target.language)
        if printer is None:
            raise PluginError(f"printing {target.language} is planned and not built yet")
        emitter = printer.name
        default = LANGUAGES[target.language].default
        pipeline.version = "" if target.version == default else target.version
    if emitter is not None:
        registry.get("emitters", emitter)
        if emitter != pipeline.emitter and to is None:
            pipeline.version = ""
        pipeline.emitter = emitter


def emitter_of(language: str, level: str = "") -> CodeEmitter | None:
    """The emitter that prints a language from a function raised as far as `level`."""
    printers = registry.all("emitters")
    return next((one for one in printers if (one.language, one.level) == (language, level)), None)


def raised(pipeline: PassPipeline, level: str) -> None:
    """With `level` (`high`, or `abstract` for the abstractions of the dialect `cs` as
    well), print the same language from the syntax tree of C's family."""
    if not level:
        return
    printer = emitter_of(registry.get("emitters", pipeline.emitter).language, level)
    if printer is None:
        can = {one.language.capitalize() for one in registry.all("emitters") if one.level == level}
        raise PluginError(f"--{level} prints {' or '.join(sorted(can))}, not {pipeline.emitter}")
    pipeline.emitter = printer.name


def analyse(analysis: Analysis) -> None:
    scheduler = Scheduler(analysis)
    done = scheduler.run()
    say(f"analysis: {done} items done, {scheduler.pending()} left")


def jobs_of(args: argparse.Namespace) -> int:
    """How many processes to decompile with: what `-j` says, checked against free memory."""
    return processes(getattr(args, "jobs", 1))


def decompile(analysis: Analysis, pipeline: PassPipeline, jobs: int = 1) -> None:
    done, failed = export.decompile_queued(analysis, pipeline, jobs)
    say(f"decompile: {done} functions done, {failed} failed, {pipeline.pending(analysis)} left")


def _analyze(args: argparse.Namespace) -> int:
    with opened(args) as analysis:
        analyse(analysis)
        if args.superset:
            superset.run(analysis, args.stack_depths, say)
    return 0


def _link(args: argparse.Namespace) -> int:
    """Write the workspace file of several project files."""
    found = workspace.link([project_path(target, None) for target in args.targets])
    workspace.write(args.output, found)
    say(f"link: {len(found['links'])} links between {len(args.targets)} programs")  # ty: ignore[invalid-argument-type]
    return 0


def _number(text: str) -> int:
    return int(text, 0)


def _slice(args: argparse.Namespace) -> int:
    """Print the instructions a value depends on, or that depend on it."""
    from ouroboros.analysis.slice import Slicer

    with opened(args) as analysis:
        program = analysis.program
        row = program.execute(
            "SELECT function FROM blocks WHERE start <= ? AND ? < stop ORDER BY start DESC LIMIT 1",
            (args.address, args.address),
        ).fetchone()
        if row is None:
            print(f"slice: {args.address:#x} is in no function", file=sys.stderr)
            return 1
        slicer = Slicer(analysis, row[0])
        if args.forward:
            found = slicer.forward(args.address)
        else:
            found = slicer.backward(args.address, args.register)
        for address in found:
            line = next(iter(program.instructions(address, address + 1)))
            print(f"{address:08x}  {line.text}")
    return 0


def _profile(args: argparse.Namespace) -> int:
    """Print what each block of a function costs symbolic execution, dearest first."""
    from ouroboros.symbolic.call import call
    from ouroboros.symbolic.cost import Profile

    with opened(args) as analysis:
        analyse(analysis)
        program = analysis.program
        function = program.function_named(args.function)
        if function is None and args.function.startswith("0x"):
            function = program.function_at(int(args.function, 16))
        if function is None:
            print(f"profile: no function {args.function}", file=sys.stderr)
            return 1
        profile = Profile()
        call(analysis, function.entry, profile=profile)
        print("block     entered operations weight queries   cost")
        for block in profile.costliest()[: args.top]:
            print(
                f"{block.address:08x} {block.entered:7} {block.operations:10} {block.weight:6}"
                f" {block.queries:7} {block.cost:6}"
            )
        print(f"total cost {profile.total}")
    return 0


def _unpack(args: argparse.Namespace) -> int:
    """Recover code the program unpacks into itself at run time, and show it."""
    from ouroboros.analysis.unpack import unpack_all

    with opened(args) as analysis:
        analyse(analysis)
        recovered = unpack_all(analysis)
        analysis.program.commit()
        if not recovered:
            say("nothing unpacked")
            return 0
        for piece in recovered:
            say(
                f"unpacked {len(piece.data)} bytes at {piece.address:#x},"
                f" written by {piece.writer:#x}: {piece.name}"
            )
        # The recovered code was queued for disassembly; do that, then decompile.
        analyse(analysis)
        pipeline = pipeline_of(analysis, None)
        pipeline.enqueue(analysis)
        decompile(analysis, pipeline, jobs_of(args))
        # The recovered functions alone, unless one function or everything is asked for.
        wanted = [None] if args.all else [args.function] if args.function else None
        if wanted is None:
            wanted = [piece.name for piece in recovered]
        text = "\n".join(
            listing(analysis, pipeline.emitter, only, None, pipeline.version) for only in wanted
        )
    if args.output is None:
        sys.stdout.write(text)
    else:
        args.output.write_text(text, encoding="utf-8")
    return 0


def _report(args: argparse.Namespace) -> int:
    """Print what the analysis found that a reader should know about."""
    if args.target.suffix == ".json":
        print("\n".join(workspace.describe(args.target)))
        return 0
    with opened(args) as analysis:
        program = analysis.program
        for address, kind, detail in program.findings():
            print(f"{address:#010x}  {kind}: {detail}")
    return 0


def _emulate(args: argparse.Namespace) -> int:
    """Interpret the program inside `ouro` and print what it did. Nothing runs on this machine."""
    with opened(args) as analysis:
        system = SYSTEMS.get(str(analysis.program.meta("os")))
        # Windows programs reach the kernel through libraries, which are modelled by name,
        # so one can be run with no profile of its raw services.
        if system is None or (analysis.abi is None and system.system != "windows"):
            # ponytail: processes of the three systems only; bare-metal boards are a later layer.
            say("emulate: this program names no system there is a model of")
            return 2
        engine = Engine(analysis)
        process = system(engine)
        entry = process.load((args.target.name, *args.argument))
        begin: int = entry
        if args.begin is not None:
            # An address, or the name of a function (an export of a library).
            wanted = args.begin
            named = analysis.program.symbol_named(
                f"ordinal_{wanted[1:]}" if wanted.startswith("#") else wanted
            )
            begin = named.address if named else int(args.begin, 0)
        if getattr(args, "resume", None):
            begin = keep.read(engine, process, args.resume)
            say(f"emulate: going on from step {engine.cpu.steps}, as {args.resume.name} kept it")
        if getattr(args, "keep", None):
            keep.watch(engine)
        if args.run is _debug:
            return _session(Debugger(engine, process, begin, args.steps), args.commands)
        reason = engine.start(begin, steps=args.steps)
        if args.run is _record:
            lines = [f"{event.kind}: {event.detail}" for event in engine.events]
            if args.diff:
                # Two runs side by side: what one did that the other did not.
                old = json.loads(args.diff.read_text())["events"]
                print(
                    "\n".join(difflib.unified_diff(old, lines, "recorded", "this run", lineterm=""))
                )
                return 0
            trace = {"arguments": args.argument, "steps": engine.cpu.steps, "events": lines}
            args.output.write_text(json.dumps(trace, indent=1))
            say(
                f"record: {len(lines)} events in {engine.cpu.steps} steps, stopped because {reason}"
            )
            return 0
        if args.stix:
            print(json.dumps(report.stix(engine.events), indent=1))
            return 0
        events = [event for event in engine.events if not args.only or event.kind in args.only]
        if args.json:
            print(json.dumps([dataclasses.asdict(event) for event in events], indent=1))
            return 0
        for event in events:
            label = f"  [{event.technique}]" if event.technique else ""
            print(f"{event.step:>8}  {event.address:#010x}  {event.kind}: {event.detail}{label}")
        for (address, kind, detail), seen in engine.repeats.items():
            if seen > REPEATS and (not args.only or kind in args.only):
                said = f"{kind}: {detail}  (the first {REPEATS} are above)"
                print(f"{seen:>8} times  {address:#010x}  {said}")
        say(f"emulate: {engine.cpu.steps} steps, stopped because {reason}")
        if args.keep:
            at = keep.write(engine, process, args.keep)
            say(
                "emulate: no moment of this run could be kept"
                if at is None
                else f"emulate: kept the machine as it was at step {at} in {args.keep}"
            )
        if args.techniques:
            for technique, count, example in report.techniques(engine.events):
                print(f"{technique:<10} {count:>4}  {example}")
        if args.artefacts:
            for made in report.artefacts(engine, args.artefacts):
                say(f"emulate: wrote {made['file']} ({made['size']} bytes from {made['region']})")
        if args.both:
            for difference in both.both(engine, process, args.steps):
                print(f"asked: {difference.question}")
                for answer, lines in (
                    (difference.usual, difference.only_usual),
                    (difference.other, difference.only_other),
                ):
                    print(f"  only when told {answer}:" + ("" if lines else " nothing"))
                    for line in lines:
                        print(f"    {line}")
    return 0


def _session(debugger: Debugger, commands: Path | None) -> int:
    """Read debugger commands from a file, or from the terminal until `quit` or its end."""
    print(debugger.where(1))
    for line in sys.stdin if commands is None else commands.read_text().splitlines():
        if line.strip() in ("quit", "q"):
            break
        if commands is not None:
            print(f"(ouro) {line.strip()}")
        print(debugger.command(line))
    return 0


def _record(args: argparse.Namespace) -> int:
    """Run the program in the model once and keep what it did, to compare a later run with."""
    return _emulate(args)


def _debug(args: argparse.Namespace) -> int:
    """Replay the program in the model under commands, forwards and backwards."""
    return _emulate(args)


def _describe(args: argparse.Namespace) -> int:
    """Print what an address is: its segment, nearest symbol, function and contents."""
    with opened(args) as analysis:
        program = analysis.program
        symbol = None if args.place.startswith("0x") else program.symbol_named(args.place)
        if symbol is None and not args.place.startswith("0x"):
            print(f"ouro: no symbol named {args.place}", file=sys.stderr)
            return 1
        address = _number(args.place) if symbol is None else symbol.address
        print(f"{address:#010x}")
        print("\n".join(f"  {line}" for line in program.describe(address)))
    return 0


def _sketched(target: Path) -> list[similarity.Sketched]:
    """Every function of a program as its similarity views see it, sketched where it was not."""
    with opened(argparse.Namespace(target=target)) as analysis:
        analyse(analysis)
        made = similarity.sketch_all(analysis)
        if made:
            say(f"{target.name}: {made} functions sketched")
        return list(similarity.stored(analysis.program))


def _similar(args: argparse.Namespace) -> int:
    """Print the functions most like one, with what each view said and how much it counted."""
    own = _sketched(args.target)
    wanted = [one for one in own if args.function in (one.name, f"{one.entry:#x}")]
    if not wanted:
        print(f"similar: no function {args.function}", file=sys.stderr)
        return 1
    others: list[Path] = []
    for path in args.others:
        # A workspace file names the project files of several programs.
        listed = json.loads(path.read_text(encoding="utf-8")) if path.suffix == ".json" else None
        others += [Path(project) for project in listed["projects"]] if listed else [path]
    pool = [one for one in own if one is not wanted[0]]
    pool += [one for path in others for one in _sketched(path)]
    for likeness, other in similarity.Index(pool).nearest(wanted[0], args.top):
        print(f"{likeness.score:.2f}  {other.project}:{other.name}  {likeness.explain()}")
    return 0


def _diff(args: argparse.Namespace) -> int:
    """Match two programs function by function: matched, changed, added and removed."""
    changes = similarity.diff(_sketched(args.old), _sketched(args.new))
    for change in changes:
        old = change.old.name if change.old else "-"
        new = change.new.name if change.new else "-"
        why = (
            f"  {change.likeness.score:.2f}  {change.likeness.explain()}" if change.likeness else ""
        )
        print(f"{change.kind:8} {old}  {new}{why}")
    counted = {kind: sum(change.kind == kind for change in changes) for kind in similarity.KINDS}
    say("diff: " + ", ".join(f"{count} {kind}" for kind, count in counted.items()))
    return 0


def _decompile(args: argparse.Namespace) -> int:
    with opened(args) as analysis:
        analyse(analysis)
        pipeline = pipeline_of(analysis, args.passes, args.emitter, args.to, args.level)
        say(f"decompile: {pipeline.enqueue(analysis)} functions queued")
        decompile(analysis, pipeline, jobs_of(args))
        naming = None
        if args.names is not None:
            # Names are replayed from the file; no suggester is asked here.
            texts = function_texts(analysis, pipeline.emitter)
            naming = names.decide(texts, names.read_sidecar(args.names))
        text = listing(
            analysis, pipeline.emitter, args.function, naming, pipeline.version, args.thunks
        )
    if args.output is None:
        sys.stdout.write(text)
    else:
        args.output.write_text(text, encoding="utf-8")
    return 0


def _export(args: argparse.Namespace) -> int:
    """Write the program out as C, its listing as text or HTML, JSON, SARIF or Intel HEX."""
    with opened(args) as analysis:
        analyse(analysis)
        pipeline = pipeline_of(analysis, None, "c") if args.format == "c" else None
        out = sys.stdout if args.output is None else args.output.open("w", encoding="utf-8")
        try:
            export.write(
                analysis,
                args.format,
                out,
                pipeline=pipeline,
                jobs=jobs_of(args),
                record_size=args.record_size,
            )
        finally:
            if out is not sys.stdout:
                out.close()
    return 0


def _agreed(analysis: Analysis, suggester: object, yes: bool) -> bool:
    """Whether the user lets this project's code go to a suggester that sends it away."""
    if not getattr(suggester, "remote", False):
        return True
    program = analysis.program
    name = getattr(suggester, "name", "")
    key = f"suggest_consent:{name}"
    if program.meta(key) == "yes":
        return True
    say(f"this sends each decompiled function of the program to the {name} service")
    if not yes:
        if not sys.stdin.isatty():
            return False
        if input("send them? [y/N] ").strip().lower() not in ("y", "yes"):
            return False
    program.set_meta(key, "yes")
    program.commit()
    return True


def _suggest(args: argparse.Namespace) -> int:
    with opened(args) as analysis:
        analyse(analysis)
        pipeline = pipeline_of(analysis, None)
        pipeline.enqueue(analysis)
        decompile(analysis, pipeline, jobs_of(args))
        program = analysis.program
        suggester = registry.get("suggesters", args.provider)
        if not _agreed(analysis, suggester, args.yes):
            say("suggest: nothing sent; pass --yes to allow it")
            return 1
        texts = function_texts(analysis, pipeline.emitter)
        have = {(s.function, s.model, s.prompt): s.hash for s in names.stored(program)}
        asked = 0
        for entry, text in texts.items():
            digest = names.content_hash(text)
            key = (entry, suggester.model, names.PROMPT_VERSION)
            asking = names.request(text)
            # A function already answered for this text, or with nothing to name, is skipped.
            if not asking["slots"] or have.get(key) == digest:
                continue
            answer = suggester.suggest(asking)
            names.store(
                program,
                names.Suggestion(entry, digest, suggester.model, names.PROMPT_VERSION, answer),
            )
            # One function, one transaction: a stopped run keeps what it was told.
            program.commit()
            asked += 1
        kept = names.stored(program)
        naming = names.decide(texts, kept)
        count = len(naming.globals) + sum(len(found) for found in naming.locals.values())
        say(f"suggest: {asked} functions asked, {count} names kept, {len(naming.dropped)} dropped")
        if args.export is not None:
            names.write_sidecar(args.export, kept)
    return 0


def _resume(args: argparse.Namespace) -> int:
    with opened(args) as analysis:
        analyse(analysis)
        decompile(analysis, pipeline_of(analysis, None), jobs_of(args))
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


def _shell(args: argparse.Namespace) -> int:
    """Python's own console on the program, with the names a script of `ouro headless` has."""
    with opened(args) as analysis:
        analyse(analysis)
        # A script the console runs finds PyGhidra's modules where the console found them.
        scripts = Headless(script_paths=[Path.home() / "ouro_scripts", SHIPPED])
        shell = Script(scripts, Current(FlatProgramAPI(analysis)), Path("shell"), ())
        banner = f"ouro shell on {analysis.program.path.name}: Ghidra's script names, in Python"
        try:
            with importable(pyghidra.modules()):
                code.interact(banner=banner, local=shell.namespace(), exitmsg="")
        finally:
            shell.release()
    return 0


def _plugins_list(args: argparse.Namespace) -> int:
    for kind in KINDS:
        for name in registry.names(kind):
            print(f"{kind}\t{name}")
    return 0


def _languages(args: argparse.Namespace) -> int:
    """Print what can be read, what can be printed, and which pairs work today."""
    emitters = {name: registry.get("emitters", name) for name in registry.names("emitters")}
    print("reads:")
    for name in registry.names("frontends"):
        frontend = registry.get("frontends", name)
        can = [emitter for emitter, plugin in emitters.items() if frontend.gives in plugin.reads]
        print(f"  {name:8} {frontend.model.memory}")
        print(f"  {'':8} prints as: {', '.join(can)}")
    print("prints (--to):")
    for language in LANGUAGES.values():
        versions = " ".join(
            f"[{version}]" if version == language.default else version
            for version in language.versions
        )
        built = "" if emitter_of(language.name) else "   (planned, not built)"
        print(f"  {language.name:8} {versions}{built}")
    return 0


# The same for every command line, so one serves a process that runs several.
@cache
def decompile_options(made: argparse.ArgumentParser) -> None:
    made.add_argument("--function", help="print only this function, by name or 0x address")
    made.add_argument("--passes", type=Path, help="a TOML file naming the passes and options")
    made.add_argument("--emitter", help="the emitter plugin to print with, by name")
    made.add_argument(
        "--to",
        help="the language to print, and perhaps a version: c, c23, c++:20, rust:2021 "
        "(see `ouro languages`)",
    )
    made.add_argument(
        "--high",
        action="store_const",
        const="high",
        dest="level",
        default="",
        help="raise the C to its syntax tree and make it read better before printing "
        "(after VAST and rev.ng); with --to c++, as C++",
    )
    made.add_argument(
        "--abstract",
        action="store_const",
        const="abstract",
        dest="level",
        help="as --high, and write what the C works out by hand as the abstraction it "
        "is: min, max, abs, a rotation, a swap",
    )
    made.add_argument("-o", "--output", type=Path, help="write the text here instead of printing")
    made.add_argument(
        "--thunks",
        action="store_true",
        help="also print, one line each, the functions that only pass control on",
    )
    made.add_argument("--names", type=Path, help="a names file from `ouro suggest --export`")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ouro", description=__doc__)
    parser.add_argument("--version", action="version", version=f"ouro {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, run: object, text: str) -> argparse.ArgumentParser:
        made = commands.add_parser(name, help=text, description=text)
        made.add_argument("target", type=Path, help="a binary, or its .ouro project file")
        made.add_argument("--project", type=Path, help="the project file, if not beside the binary")
        made.add_argument(
            "-j",
            "--jobs",
            type=int,
            default=1,
            help="processes to decompile with; 0 means one for each core",
        )
        made.add_argument(
            "--os-build",
            help="the build of the system the program is for, where service numbers depend on it; "
            "read only when the project file is made",
        )
        made.add_argument(
            "--language",
            help="the processor of a file that does not name one (raw, Intel HEX, S-record), "
            "such as x86:LE:64:default",
        )
        made.add_argument(
            "--base",
            type=_number,
            help="where to place a raw file or a position-independent ELF file",
        )
        made.add_argument("--entry", type=_number, help="where a raw file's code starts")
        made.set_defaults(run=run)
        return made

    analyze = command("analyze", _analyze, "load a binary and run the analyzers over it")
    analyze.add_argument("--loader", help="the loader to use instead of the one that fits best")
    analyze.add_argument(
        "--superset",
        action="store_true",
        help="also decode at every byte offset of the code and judge the function starts by it; "
        "slow, and stored so that it is done once",
    )
    analyze.add_argument(
        "--stack-depths",
        type=int,
        default=superset.K,
        help="how many stack depths an offset keeps before the rest count as many",
    )
    made = command("decompile", _decompile, "decompile what is new or changed, and print the C")
    decompile_options(made)
    made = command("suggest", _suggest, "ask a suggester for better names, and store its answers")
    made.add_argument("--provider", default="rules", help="the suggester plugin to ask")
    made.add_argument("--yes", action="store_true", help="allow sending code to a remote service")
    made.add_argument("--export", type=Path, help="also write every stored answer to this file")
    command("resume", _resume, "carry on with analysis and decompilation that was stopped")
    sliced = command("slice", _slice, "print the instructions a value depends on")
    sliced.add_argument("address", type=_number, help="the instruction to slice from")
    sliced.add_argument("--register", help="follow only this register's value before it")
    sliced.add_argument(
        "--forward", action="store_true", help="what depends on it, not what it depends on"
    )
    made = command("profile", _profile, "print what each block costs symbolic execution")
    made.add_argument("function", help="the function, by name or 0x address")
    made.add_argument("--top", type=int, default=20, help="how many blocks to print")
    made = command("unpack", _unpack, "recover and show code the program unpacks at run time")
    made.add_argument("--function", help="print this function, by name or 0x address")
    made.add_argument(
        "--all", action="store_true", help="print every function, not only the recovered"
    )
    made.add_argument("-o", "--output", type=Path, help="write the C here instead of printing")
    made = command("describe", _describe, "print what is at an address or symbol")
    made.add_argument("place", help="a 0x address, or a symbol's name")
    made = command("similar", _similar, "list the functions most like one, and why")
    made.add_argument("function", help="the function, by name or 0x address")
    made.add_argument(
        "--with",
        dest="others",
        type=Path,
        action="append",
        default=[],
        help="another program to look in as well, or a workspace file; may be given again",
    )
    made.add_argument("--top", type=int, default=10, help="how many functions to print")
    command("report", _report, "print the findings: raw system calls, system structures reached")
    made = command(
        "emulate",
        _emulate,
        "interpret the program inside ouro and print what it does; never runs it",
    )
    made.add_argument("--steps", type=int, default=1_000_000, help="the most steps to take")
    made.add_argument("--begin", help="start at this address or named function, not at the entry")
    made.add_argument("--argument", action="append", default=[], help="an argument for the program")
    made.add_argument("--only", action="append", help="print only events of this kind")
    made.add_argument("--keep", type=Path, help="keep the machine a little before the end, here")
    made.add_argument("--resume", type=Path, help="go on from a machine --keep wrote")
    made.add_argument("--json", action="store_true", help="print the events as JSON")
    made.add_argument("--stix", action="store_true", help="print the indicators as a STIX bundle")
    made.add_argument("--techniques", action="store_true", help="print ATT&CK techniques seen")
    made.add_argument("--artefacts", type=Path, help="write the bytes the program made here")
    made.add_argument(
        "--both",
        action="store_true",
        help="run again with the other answer to each environment check and print what differs",
    )
    for name, handler, text in (
        ("record", _record, "run the program in the model once and write down what it did"),
        ("debug", _debug, "replay the program in the model under commands, forwards and backwards"),
    ):
        made = command(name, handler, text)
        made.add_argument("--steps", type=int, default=1_000_000, help="the most steps to take")
        made.add_argument(
            "--begin", help="start at this address or named function, not at the entry"
        )
        made.add_argument(
            "--argument", action="append", default=[], help="an argument for the program"
        )
        made.set_defaults(
            stix=False, only=None, json=False, techniques=False, artefacts=None, both=False
        )
        if handler is _record:
            made.add_argument("-o", "--output", type=Path, default=Path("trace.json"))
            made.add_argument("--diff", type=Path, help="compare this run with a recorded one")
        else:
            made.add_argument("--commands", type=Path, help="read commands from this file")
            made.add_argument("--resume", type=Path, help="start from a machine --keep wrote")
    command("status", _status, "print what is done, what is left and what failed")
    command("tui", _tui, "browse functions, disassembly and C in the terminal")
    command("shell", _shell, "Python's console on a program, with the names Ghidra's scripts use")
    made = command(
        "export",
        _export,
        "write the program out: C, the listing as text or HTML, everything as JSON, "
        "the findings as SARIF, or memory as Intel HEX",
    )
    made.add_argument("--format", required=True, choices=export.FORMATS)
    made.add_argument("-o", "--output", type=Path, help="write here instead of printing")
    made.add_argument(
        "--record-size", type=int, default=16, help="bytes in each Intel HEX record (1 to 255)"
    )

    linked = commands.add_parser("link", help="find the links between several analysed programs")
    linked.add_argument("targets", type=Path, nargs="+", help="binaries or their project files")
    linked.add_argument("-o", "--output", type=Path, required=True, help="the workspace file")
    linked.set_defaults(run=_link)

    text = "match two programs function by function: matched, changed, added and removed"
    differ = commands.add_parser("diff", help=text, description=text)
    differ.add_argument("old", type=Path, help="a binary, or its .ouro project file")
    differ.add_argument("new", type=Path, help="the program to compare it with")
    differ.set_defaults(run=_diff)

    # These four read their own command lines (`main` hands them over); they are here to
    # be listed.
    text = "import, analyse and run scripts on a project of programs, as analyzeHeadless does"
    commands.add_parser("headless", help=text, description=text, add_help=False)
    text = "compile SLEIGH source into the .sla file Ghidra reads, as Ghidra's sleigh does"
    commands.add_parser("sleigh", help=text, description=text, add_help=False)
    text = "keep and ask a database of function signatures, as Ghidra's bsim does"
    commands.add_parser("bsim", help=text, description=text, add_help=False)
    text = "run as one of Ghidra's programs, with its command line: " + ", ".join(GHIDRA)
    commands.add_parser("ghidra", help=text, description=text, add_help=False)
    text = "list the languages read and printed, their versions, and which pairs work"
    commands.add_parser("languages", help=text, description=text).set_defaults(run=_languages)
    plugins = commands.add_parser("plugins", help="inspect installed plugins")
    plugin_commands = plugins.add_subparsers(dest="plugins_command", required=True)
    listed = plugin_commands.add_parser("list", help="print every plugin as kind and name")
    listed.set_defaults(run=_plugins_list)
    return parser


def _ghidra(words: list[str]) -> int:
    """One of Ghidra's programs, by its name and with its own command line."""
    if words[:1] and words[0] in NOT_GHIDRA:
        say(f"ouro ghidra: {words[0]}: {NOT_GHIDRA[words[0]]}")
        return 2
    if not words or words[0] not in GHIDRA:
        say(f"ouro ghidra: name one of Ghidra's programs that ouro is: {', '.join(GHIDRA)}")
        return 0 if words[:1] in (["-h"], ["--help"]) else 2
    return GHIDRA[words[0]](words[1:], prog=words[0])


def main(argv: Sequence[str] | None = None) -> int:
    words = list(sys.argv[1:] if argv is None else argv)
    # Run under the name of one of Ghidra's programs (a link named analyzeHeadless), it is
    # that program.
    named = Path(sys.argv[0]).stem if argv is None else ""
    if named in GHIDRA:
        return GHIDRA[named](words, prog=named)
    if words[:1] == ["headless"]:
        return _headless(words[1:])
    if words[:1] == ["pyghidra"]:
        return pyghidra_command.main(words[1:])
    if words[:1] == ["sleigh"]:
        return sleigh.main(words[1:])
    if words[:1] == ["bsim"]:
        return bsim.main(words[1:])
    if words[:1] == ["ghidra"]:
        return _ghidra(words[1:])
    args = build_parser().parse_args(words)
    try:
        result: int = args.run(args)
    except KeyboardInterrupt:
        say("stopped; `ouro resume` carries on from here")
        return INTERRUPTED
    except (OSError, ValueError, PluginError, LoaderError) as error:
        say(f"ouro: {error}")
        return 1
    return result


if __name__ == "__main__":
    sys.exit(main())
