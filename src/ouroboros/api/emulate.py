"""`ouro emulate`, `ouro record` and `ouro debug`: a program run in the model, and what it did.

Nothing of the program runs on this machine: the engine interprets it, and a model of the
system it was made for answers what it asks.
"""

from __future__ import annotations

import argparse
import dataclasses
import difflib
import json
import sys
from collections.abc import Callable
from pathlib import Path

from ouroboros.analysis.session import Analysis
from ouroboros.api.command import opened, say
from ouroboros.emulation import both, keep, report
from ouroboros.emulation.debug import Debugger
from ouroboros.emulation.engine import REPEATS, Engine
from ouroboros.emulation.os import SYSTEMS
from ouroboros.emulation.os.process import Process

# The status of a command for a program there is no model of the system of.
NO_MODEL = 2


def commands(command: Callable[..., argparse.ArgumentParser]) -> None:
    """Adds the three to `ouro`, which makes a command of a name, what it runs and its help."""
    run = "interpret the program inside ouro and print what it does; never runs it"
    write = "run the program in the model once and write down what it did"
    replay = "replay the program in the model under commands, forwards and backwards"
    made = {
        name: command(name, handler, text)
        for name, handler, text in (
            ("emulate", emulate, run),
            ("record", record, write),
            ("debug", debug, replay),
        )
    }
    for one in made.values():
        one.add_argument("--steps", type=int, default=1_000_000, help="the most steps to take")
        one.add_argument(
            "--begin", help="start at this address or named function, not at the entry"
        )
        one.add_argument(
            "--argument", action="append", default=[], help="an argument for the program"
        )
    add = made["emulate"].add_argument
    add("--only", action="append", help="print only events of this kind")
    add("--keep", type=Path, help="keep the machine a little before the end, here")
    add("--resume", type=Path, help="go on from a machine --keep wrote")
    add("--json", action="store_true", help="print the events as JSON")
    add("--stix", action="store_true", help="print the indicators as a STIX bundle")
    add("--techniques", action="store_true", help="print ATT&CK techniques seen")
    add("--artefacts", type=Path, help="write the bytes the program made here")
    add(
        "--both",
        action="store_true",
        help="run again with the other answer to each environment check and print what differs",
    )
    add = made["record"].add_argument
    add("-o", "--output", type=Path, default=Path("trace.json"))
    add("--diff", type=Path, help="compare this run with a recorded one")
    add = made["debug"].add_argument
    add("--commands", type=Path, help="read commands from this file")
    add("--resume", type=Path, help="start from a machine --keep wrote")


def _loaded(analysis: Analysis, args: argparse.Namespace) -> tuple[Engine, Process, int] | None:
    """The program in the model, and where it begins; None where its system has no model."""
    system = SYSTEMS.get(str(analysis.program.meta("os")))
    # Windows programs reach the kernel through libraries, which are modelled by name,
    # so one can be run with no profile of its raw services.
    if system is None or (analysis.abi is None and system.system != "windows"):
        # ponytail: processes of the three systems only; bare-metal boards are a later layer.
        say("emulate: this program names no system there is a model of")
        return None
    engine = Engine(analysis)
    process = system(engine)
    begin: int = process.load((args.target.name, *args.argument))
    if args.begin is not None:
        # An address, or the name of a function (an export of a library).
        wanted = f"ordinal_{args.begin[1:]}" if args.begin.startswith("#") else args.begin
        named = analysis.program.symbol_named(wanted)
        begin = named.address if named else int(args.begin, 0)
    if getattr(args, "resume", None):
        begin = keep.read(engine, process, args.resume)
        say(f"emulate: going on from step {engine.cpu.steps}, as {args.resume.name} kept it")
    return engine, process, begin


def debug(args: argparse.Namespace) -> int:
    """Replay the program in the model under commands, forwards and backwards."""
    with opened(args) as analysis:
        loaded = _loaded(analysis, args)
        if loaded is None:
            return NO_MODEL
        _session(Debugger(*loaded, args.steps), args.commands)
    return 0


def _session(debugger: Debugger, commands: Path | None) -> None:
    """Carry out the commands of a file, or of the terminal until `quit` or its end."""
    print(debugger.where(1))
    for line in commands.read_text().splitlines() if commands else sys.stdin:
        if line.strip() in ("quit", "q"):
            break
        if commands:
            print(f"(ouro) {line.strip()}")
        print(debugger.command(line))


def record(args: argparse.Namespace) -> int:
    """Run the program in the model once and keep what it did, to compare a later run with."""
    with opened(args) as analysis:
        loaded = _loaded(analysis, args)
        if loaded is None:
            return NO_MODEL
        engine, _, begin = loaded
        reason = engine.start(begin, steps=args.steps)
        lines = [f"{event.kind}: {event.detail}" for event in engine.events]
        if args.diff:
            # Two runs side by side: what one did that the other did not.
            old = json.loads(args.diff.read_text())["events"]
            print("\n".join(difflib.unified_diff(old, lines, "recorded", "this run", lineterm="")))
            return 0
        steps = engine.cpu.steps
        trace = {"arguments": args.argument, "steps": steps, "events": lines}
        args.output.write_text(json.dumps(trace, indent=1))
        say(f"record: {len(lines)} events in {steps} steps, stopped because {reason}")
    return 0


def emulate(args: argparse.Namespace) -> int:
    """Interpret the program inside `ouro` and print what it did. Nothing runs on this machine."""
    with opened(args) as analysis:
        loaded = _loaded(analysis, args)
        if loaded is None:
            return NO_MODEL
        engine, process, begin = loaded
        if args.keep:
            keep.watch(engine)
        reason = engine.start(begin, steps=args.steps)
        if args.stix:
            print(json.dumps(report.stix(engine.events), indent=1))
        elif args.json:
            wanted = [event for event in engine.events if not args.only or event.kind in args.only]
            print(json.dumps([dataclasses.asdict(event) for event in wanted], indent=1))
        else:
            _events(engine, args.only)
            say(f"emulate: {engine.cpu.steps} steps, stopped because {reason}")
            _asked_for(engine, process, args)
    return 0


def _events(engine: Engine, only: list[str] | None) -> None:
    """What the program did, a line for each event."""
    for event in engine.events:
        if not only or event.kind in only:
            label = f"  [{event.technique}]" if event.technique else ""
            print(f"{event.step:>8}  {event.address:#010x}  {event.kind}: {event.detail}{label}")
    for (address, kind, detail), seen in engine.repeats.items():
        if seen > REPEATS and (not only or kind in only):
            said = f"{kind}: {detail}  (the first {REPEATS} are above)"
            print(f"{seen:>8} times  {address:#010x}  {said}")


def _asked_for(engine: Engine, process: Process, args: argparse.Namespace) -> None:
    """What the command was asked for besides the events."""
    if args.keep:
        at = keep.write(engine, process, args.keep)
        kept = f"kept the machine as it was at step {at} in {args.keep}"
        say(f"emulate: {'no moment of this run could be kept' if at is None else kept}")
    if args.techniques:
        for technique, count, example in report.techniques(engine.events):
            print(f"{technique:<10} {count:>4}  {example}")
    if args.artefacts:
        for made in report.artefacts(engine, args.artefacts):
            say(f"emulate: wrote {made['file']} ({made['size']} bytes from {made['region']})")
    if args.both:
        for difference in both.both(engine, process, args.steps):
            print(f"asked: {difference.question}")
            _answered(difference.usual, difference.only_usual)
            _answered(difference.other, difference.only_other)


def _answered(answer: str, lines: list[str]) -> None:
    print(f"  only when told {answer}:" + ("" if lines else " nothing"))
    for line in lines:
        print(f"    {line}")
