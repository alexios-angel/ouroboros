#!/usr/bin/env -S uv run
"""Times fixed pieces of real work and compares them with a recorded baseline.

Each workload gives a digest of what it produced, so a run that is faster and
produces something else is reported as different, never as a speed-up.

    tools/bench.py                     every workload but the slow one
    tools/bench.py emulate lift        the ones named
    tools/bench.py --all --save tools/bench_baseline.json

A workload runs in a process of its own, with 3 GB of address space at most,
and is timed from inside, after the imports: what is measured is the work.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "tests" / "corpus"
BASELINE = ROOT / "tools" / "bench_baseline.json"
# No workload may hold more than this: the machine it was written on crashes under more.
ADDRESS_SPACE = 3_000_000 * 1024

# A measurement: how much was done (and of what), how long it took, and a digest of the output.
Measured = dict[str, Any]

LIFTED = (
    ("x86:LE:64:default", ("elf-x86_64.basic.static", "elf-x86_64.basic.O2")),
    ("AARCH64:LE:64:v8A", ("elf-aarch64.basic.O1", "elf-aarch64.data.O1", "elf-aarch64.wide.O1")),
)
DECOMPILED = (
    "elf-x86_64/basic.O0", "elf-x86_64/basic.O2", "elf-x86_64/data.O2", "elf-x86_64/wide.O2",
    "elf-x86_64/basic.stripped", "obf-x86_64/flatten.O1", "obf-x86_64/mba.O1", "obf-x86_64/vm.O1",
    "elf-aarch64/basic.O1", "elf-aarch64/wide.O1", "sym-elf-x86_64/table.O1",
    "mt-elf-x86_64/threads.O1", "os-elf-x86_64/rawsys.O1", "lib-elf-x86_64/calls.O1",
)  # fmt: skip
EMULATED = (
    "emu-elf-x86_64/fds.O1", "emu-elf-x86_64/pthreads.O1", "emu-macho-x86_64/fds.O1",
    "emu-macho-x86_64/pthreads.O1", "emu-macho-arm64/fds.O1", "emu-macho-arm64/pthreads.O1",
    "emu-pe-x86_64/poolwin.O1.exe", "emu-pe-x86_64/threadwin.O1.exe",
    "emu-pe-x86_64/walkwin.O1.exe", "emu-pe-x86_64/winapi.O1.exe", "emu-pe-x86_64/winfs.O1.exe",
    "emu-pe-x86_64/comset.O1.exe", "emu-pe-i386/poolwin.O1.exe", "emu-pe-i386/threadwin.O1.exe",
    "emu-pe-i386/walkwin.O1.exe",
)  # fmt: skip
LARGE = "elf-x86_64/basic.static"
# How many migrations of `db/schema.py` the baseline's project files had. What a later one
# adds is not part of what the baseline's digests cover, so a table or a column added since
# changes no digest.
BASELINE_SCHEMA = 9


def measured(units: int, unit: str, seconds: float, digest: Any) -> Measured:
    return {"units": units, "unit": unit, "seconds": seconds, "digest": digest.hexdigest()}


def lift() -> dict[str, Measured]:
    """Decode every instruction of the p-code goldens and lift it."""
    from ouroboros.sleigh.decoder import DecodeError, Decoder, Language
    from ouroboros.sleigh.specs import psla_path

    clock = time.perf_counter
    spent, count, digest = 0.0, 0, hashlib.sha256()
    for language_id, names in LIFTED:
        language = Language(language_id, psla_path(language_id, False))
        decoder, context = Decoder(language), language.default_context()
        for name in names:
            path = CORPUS / "golden" / "pcode" / f"{name}.jsonl.gz"
            with gzip.open(path, "rt", encoding="utf-8") as lines:
                rows = [json.loads(line) for line in lines]
            for row in rows:
                data = bytes.fromhex(row["b"]) + bytes(16)
                began = clock()
                try:
                    ops: object = decoder.decode(data, row["a"], context).pcode()
                except DecodeError as error:
                    ops = str(error)
                spent += clock() - began
                digest.update(repr(ops).encode())
            count += len(rows)
        language.close()
    return {"lift": measured(count, "instructions", spent, digest)}


def tables(program: Any, digest: Any) -> None:
    """Add every row of the project file to `digest`, in an order of its own: of each table
    the baseline's schema has, the columns it has."""
    from ouroboros.db.schema import MIGRATIONS

    schema = sqlite3.connect(":memory:")
    for migration in MIGRATIONS[:BASELINE_SCHEMA]:
        schema.executescript(migration)
    names = [
        name
        for (name,) in schema.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )
        if not name.startswith("sqlite_") and name != "worklist"
    ]
    for name in names:
        columns = ", ".join(row[1] for row in schema.execute(f"PRAGMA table_info({name})"))
        rows = [
            row for row in program.execute(f"SELECT {columns} FROM {name}") if row[0] != "binary"
        ]
        digest.update(f"{name} {len(rows)}\n".encode())
        for line in sorted(map(repr, rows)):
            digest.update(line.encode())


def large() -> dict[str, Measured]:
    """Analyse a statically linked program, then decompile every function of it."""
    from ouroboros.analysis.scheduler import Scheduler
    from ouroboros.analysis.session import Analysis
    from ouroboros.loaders.common import load_binary
    from ouroboros.passes.pipeline import PassPipeline

    clock = time.perf_counter
    with tempfile.TemporaryDirectory() as scratch:
        began = clock()
        program = load_binary(CORPUS / LARGE, Path(scratch) / "p.ouro")
        analysis = Analysis(program)
        items = Scheduler(analysis).run()
        analysed = clock() - began
        found = hashlib.sha256()
        tables(program, found)
        pipeline = PassPipeline()
        began = clock()
        texts = [
            f"{entry:#x} {result if isinstance(result, str) else type(result).__name__}"
            for entry, result in pipeline.run(analysis)
        ]
        program.commit()
        decompiled = clock() - began
        printed = hashlib.sha256("\n".join(sorted(texts)).encode())
        analysis.close()
        program.close()
    return {
        "analyze": measured(items, "items", analysed, found),
        "decompile-large": measured(len(texts), "functions", decompiled, printed),
    }


def decompile() -> dict[str, Measured]:
    """`ouro decompile` of small programs, each from nothing: load, analyse, decompile, print."""
    from ouroboros.__main__ import main as ouro
    from ouroboros.db.program import ProgramDB

    clock = time.perf_counter
    spent, count, digest = 0.0, 0, hashlib.sha256()
    for name in DECOMPILED:
        with tempfile.TemporaryDirectory() as scratch:
            project, out = Path(scratch) / "p.ouro", Path(scratch) / "out.c"
            began = clock()
            command = ["decompile", str(CORPUS / name), "--project", str(project)]
            status = ouro([*command, "-o", str(out)])
            spent += clock() - began
            if status:
                raise SystemExit(f"decompile of {name} gave status {status}")
            digest.update(out.read_bytes())
            with ProgramDB(project) as program:
                count += program.execute("SELECT count(*) FROM decompiled").fetchone()[0]
    return {"decompile": measured(count, "functions", spent, digest)}


def emulate() -> dict[str, Measured]:
    """Run fixture programs in the emulator to their end."""
    from ouroboros.analysis.session import Analysis
    from ouroboros.emulation.engine import Engine
    from ouroboros.emulation.os import SYSTEMS
    from ouroboros.loaders.common import load_binary

    clock = time.perf_counter
    spent, count, digest = 0.0, 0, hashlib.sha256()
    for name in EMULATED:
        with tempfile.TemporaryDirectory() as scratch:
            program = load_binary(CORPUS / name, Path(scratch) / "p.ouro")
            analysis = Analysis(program)
            engine = Engine(analysis)
            entry = SYSTEMS[str(program.meta("os"))](engine).load((Path(name).name,))
            began = clock()
            reason = engine.start(entry, steps=2_000_000)
            spent += clock() - began
            count += engine.cpu.steps
            machine(engine, reason, digest)
            analysis.close()
            program.close()
    return {"emulate": measured(count, "steps", spent, digest)}


def machine(engine: Any, reason: str, digest: Any) -> None:
    """Add what a run left behind to `digest`: events, registers, memory and who wrote it."""
    cpu, language = engine.cpu, engine.analysis.language
    digest.update(f"{reason} {cpu.steps} {cpu.pc:#x}\n".encode())
    for event in engine.events:
        digest.update(repr((event.step, event.address, event.kind, event.detail)).encode())
        digest.update(event.technique.encode())
    digest.update(repr(sorted(engine.repeats.items())).encode())
    names = [name for (name,) in language._db.execute("SELECT name FROM registers ORDER BY name")]
    digest.update(repr([(name, engine.reg_read(name)) for name in names]).encode())
    regions = [(r.start, r.size, r.permissions, r.name) for r in engine.memory.regions]
    digest.update(repr(regions).encode())
    for number in sorted(engine.memory.pages):
        digest.update(number.to_bytes(8, "little") + bytes(engine.memory.pages[number]))
    digest.update(repr(sorted(cpu.unknown)).encode())
    digest.update(repr([(address, cpu.written[address]) for address in cpu.written]).encode())


WORKLOADS: dict[str, Callable[[], dict[str, Measured]]] = {
    "lift": lift,
    "decompile": decompile,
    "emulate": emulate,
    "large": large,
}
# Twelve minutes and more before anything was made faster, so it runs only when asked for.
SLOW = {"large"}
# Which workload gives each measurement.
GIVES = {"lift": "lift", "decompile": "decompile", "emulate": "emulate"} | dict.fromkeys(
    ("analyze", "decompile-large"), "large"
)


def child(name: str) -> int:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (ADDRESS_SPACE, ADDRESS_SPACE))
    except ImportError:
        pass  # Windows has no `resource`; the caller's own limit stands.
    sys.path.insert(0, str(ROOT))
    print(json.dumps(WORKLOADS[name]()))
    return 0


def run(name: str, repeats: int) -> dict[str, Measured]:
    """The best of `repeats` runs of a workload. Its output must be the same every time."""
    best: dict[str, Measured] = {}
    for _ in range(repeats):
        done = subprocess.run(
            [sys.executable, __file__, "--child", name], capture_output=True, text=True, cwd=ROOT
        )
        if done.returncode:
            raise SystemExit(f"{name} failed:\n{done.stderr[-2000:]}")
        for key, got in json.loads(done.stdout.splitlines()[-1]).items():
            kept = best.setdefault(key, got)
            if kept["digest"] != got["digest"]:
                raise SystemExit(f"{key} gave two different outputs in two runs")
            if got["seconds"] < kept["seconds"]:
                best[key] = got
    return best


def about() -> dict[str, str]:
    from ouroboros.core import native
    from ouroboros.solver import native as solver

    compiled = ["solver"] if solver.library() is not None else []
    compiled += [name for name in native.TWINS if native.twin(name) is not None]
    commit = subprocess.run(
        ["git", "describe", "--always", "--dirty"], capture_output=True, text=True, cwd=ROOT
    ).stdout.strip()
    return {
        "commit": commit,
        "date": time.strftime("%Y-%m-%d"),
        "python": platform.python_version(),
        "machine": f"{platform.machine()}, {os.cpu_count()} cores",
        # What ran as compiled code. OURO_PURE in the environment leaves it at none.
        "compiled": ", ".join(compiled) or "none",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "workloads", nargs="*", help=f"of {', '.join(WORKLOADS)}; default: the quick"
    )
    parser.add_argument("--all", action="store_true", help="the slow workload as well")
    parser.add_argument("--repeat", type=int, default=3, help="runs of each quick workload")
    parser.add_argument("--save", type=Path, help="write the measurements here, as a baseline is")
    parser.add_argument("--against", type=Path, default=BASELINE, help="the baseline file")
    parser.add_argument("--child", choices=list(WORKLOADS), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        return child(args.child)
    if unknown := set(args.workloads) - set(WORKLOADS):
        parser.error(f"no workload is called {', '.join(sorted(unknown))}")
    chosen = args.workloads or [name for name in WORKLOADS if args.all or name not in SLOW]
    results: dict[str, Measured] = {}
    for name in chosen:
        results |= run(name, 1 if name in SLOW else args.repeat)
    record = {"about": about(), "results": results}
    print(f"compiled modules in use: {record['about']['compiled']}")
    if args.save:
        args.save.write_text(json.dumps(record, indent=1) + "\n")
    baseline = json.loads(args.against.read_text()) if args.against.exists() else None
    before = {} if baseline is None else baseline["results"]
    heading = ("workload", "work", "seconds", "a second", "before", "faster")
    print("{:16} {:>22} {:>9} {:>12} {:>9} {:>8}".format(*heading))
    gains: list[float] = []
    for key, got in results.items():
        rate = got["units"] / got["seconds"]
        work = f"{got['units']} {got['unit']}"
        line = f"{key:16} {work:>22} {got['seconds']:>9.2f} {rate:>12,.0f}"
        old = before.get(key)
        if old is None:
            print(line)
            continue
        gain = old["seconds"] / got["seconds"]
        same = old["digest"] == got["digest"] and old["units"] == got["units"]
        line += f" {old['seconds']:>9.2f} {gain:>7.1f}x"
        print(line if same else f"{line}  OUTPUT DIFFERS FROM THE BASELINE")
        gains.append(gain if same else 0.0)
    if baseline is not None and gains:
        wrong = sum(1 for gain in gains if not gain)
        about_it = baseline["about"]
        print(f"baseline: {about_it['commit']} of {about_it['date']}, Python {about_it['python']}")
        if wrong:
            print(f"{wrong} of {len(gains)} measurements gave other output than the baseline")
            return 1
        mean = math.exp(sum(map(math.log, gains)) / len(gains))
        total = sum(before[key]["seconds"] for key in results if key in before) / sum(
            got["seconds"] for key, got in results.items() if key in before
        )
        print(f"geometric mean {mean:.1f}x, least {min(gains):.1f}x, all together {total:.1f}x")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
