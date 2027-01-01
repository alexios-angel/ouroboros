#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# ///
"""Measures how well `ouro` takes winners of the Obfuscated C Code Contest apart.

A winner is read by two routes: from its C source, and from the program gcc makes of it at
`-O0` and at `-O2`. What `ouro` writes passes when it compiles, does what the original does
with the same inputs, and has a lower cognitive complexity than the original, as clang-tidy
counts it for both.

The winners are other people's code under a licence of its own, so none of it is kept here:
they lie in a folder of the lab, `winner`, which is a clone of `ioccc-src/winner` made with

    gh repo clone ioccc-src/winner winner -- --depth 1 --filter=blob:none --sparse
    git sparse-checkout set --no-cone '/*/*/*.c' '/*/*/Makefile' '/*/*/*.inp*'

Their code runs only in a container that has no network and none of the machine's files. All
of it is compiled as of one moment, since a program may say when that was. What a winner does
with an input counts only where that is the same however it is built, even with every variable
it never sets filled, and is asked anew each time, since a program may say what time it is.

    ioccc.py survey              which winners can be tested, and what each does
    ioccc.py pick                choose the ones to measure: some to learn from, some held out
    ioccc.py run --set dev O0    take them apart by a route, and check what comes out

Of the winners held out only the totals are ever printed, so that no rule can be written
with one of them in mind.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import json
import os
import random
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
IMAGE = "docker.io/library/gcc:15"
# Where this file is in the container: as deep as it is in the repo.
HERE = "/home/lab/ouroboros/tools/corpus/ioccc.py"
ROUTES = ("source", "O0", "O2")
# How many are measured, how many of those are held out, and what they are drawn by.
CHOSEN, HELD_OUT, SEED = 30, 10, 2026
# At least this part of the ways a winner's tests can go has to be gone by its inputs.
COVERED = 0.5
EDITIONS = ("gnu17", "gnu89")
# How a winner is built.
BUILDS = {"O2": ["-O2"], "O0": ["-O0"], "filled": ["-O0", "-ftrivial-auto-var-init=pattern"]}
# When everything is compiled, in seconds since 1970, as gcc and clang are told it.
MOMENT = 1_000_000_000
SHOWN = 2_000

TEXT = """The quick brown fox jumps over the lazy dog, 12 times out of 345!
int main(void) { return 6 * 7; }
  a b c 1 2 3 -4 0x1F 3.5
(hello) [world] "quoted" 'x' + - * / %

9 8 7 6 5
last line without a friend
"""
# What each winner is given: its arguments, and what it reads. `prog.c` is its own source. One
# that does nothing sure with any of these reads the samples that come with it instead.
INPUTS: dict[str, tuple[list[str], str | None]] = {
    "nothing": ([], ""),
    "text": ([], TEXT),
    "itself": ([], None),
    "number": (["7"], ""),
    "numbers": (["12", "5", "3"], TEXT),
    "word": (["hello"], TEXT),
    "words": (["the", "quick brown", "fox"], ""),
    "file": (["prog.c"], ""),
}


# In the container


def limited(seconds: int) -> Callable[[], None]:
    """What a process sets for itself before a program begins in it."""

    def limit() -> None:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
        resource.setrlimit(resource.RLIMIT_FSIZE, (4 << 20, 4 << 20))
        resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))

    return limit


def given(folder: Path, name: str) -> tuple[list[str], bytes]:
    """The arguments a winner has with an input, and what it reads."""
    if name not in INPUTS:
        return [], (folder / "samples" / name).read_bytes()
    arguments, text = INPUTS[name]
    return arguments, (folder / "prog.c").read_bytes() if text is None else text.encode()


def ran(folder: Path, program: Path, name: str, seconds: int) -> list[Any] | None:
    """What a program does with an input: what it writes to each of its two outputs, and how
    it ends. None when it takes too long, writes too much or is stopped by a signal."""
    arguments, read = given(folder, name)
    with tempfile.TemporaryDirectory() as place:
        where = Path(place)
        shutil.copy(program, where / "prog")
        shutil.copy(folder / "prog.c", where / "prog.c")
        (where / ".in").write_bytes(read)
        code = ended(where, arguments, seconds)
        told = [(where / kind).read_bytes().decode("latin-1") for kind in (".out", ".err")]
    return None if code < 0 else [*told, code]


def ended(where: Path, arguments: Sequence[str], seconds: int) -> int:
    """How the program in a folder ends: below zero where it was stopped."""
    with (
        (where / ".in").open("rb") as source,
        (where / ".out").open("wb") as out,
        (where / ".err").open("wb") as errors,
    ):
        process = started(
            ["./prog", *arguments],
            cwd=where,
            stdin=source,
            stdout=out,
            stderr=errors,
            env={"PATH": "/usr/bin:/bin", "LANG": "C", "TERM": "dumb", "HOME": str(where)},
            preexec_fn=limited(seconds),
            start_new_session=True,
        )
        try:
            return process.wait(seconds)
        except subprocess.TimeoutExpired:
            return -signal.SIGKILL
        finally:
            stop(process.pid)
            process.wait()


def started(line: Sequence[str], tries: int = 100, **how: Any) -> subprocess.Popen[Any]:
    """Start a program whose file was just written. A thread that starts another one right then
    leaves that with the file open for writing, and so busy, until it runs its own."""
    try:
        return subprocess.Popen(line, **how)
    except OSError as error:
        if error.errno != errno.ETXTBSY or not tries:
            raise
    time.sleep(0.05)
    return started(line, tries - 1, **how)


def stop(group: int) -> None:
    """End a program and whatever it started."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(group, signal.SIGKILL)


def built(folder: Path, source: str, to: str, flags: Iterable[str]) -> str:
    """Compile a file. Gives what the compiler said against it, or nothing."""
    line = ["gcc", "-w", *flags, "-o", str(folder / to), str(folder / source), "-lm"]
    try:
        done = subprocess.run(line, cwd=folder, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return "the compiler takes too long"
    return done.stderr[:SHOWN] or "no reason given" if done.returncode else ""


def covered(folder: Path, edition: str, names: Iterable[str]) -> float:
    """How many of the ways a winner's tests can go its inputs go, of 1."""
    with tempfile.TemporaryDirectory() as place:
        where = Path(place)
        shutil.copy(folder / "prog.c", where / "prog.c")
        flags = [f"-std={edition}", "-fpermissive", "-O0", "--coverage"]
        if built(where, "prog.c", "covered", flags):
            return 0.0
        for name in names:
            ran(folder, where / "covered", name, 20)
        told = subprocess.run(
            ["gcov", "-b", "--json-format", "--stdout", "covered-prog.gcda"],
            cwd=where, capture_output=True, text=True, timeout=60,
        )  # fmt: skip
        if told.returncode or not told.stdout.strip():
            return 0.0
        found = json.loads(told.stdout.splitlines()[0])
    ways = [
        way["count"]
        for file in found["files"]
        for line in file["lines"]
        for way in line["branches"]
        if not way["throw"]
    ]
    return sum(1 for count in ways if count) / len(ways) if ways else 1.0


def steady(runs: Sequence[list[Any] | None]) -> list[Any] | None:
    """What a program does each time, where what it leaves open, such as how `main` ends
    without a `return`, is None. None for all of it where the output is not the same each
    time, or there is none."""
    told = [one for one in runs if one is not None]
    if len(told) < len(runs) or not told[0][0] or len({one[0] for one in told}) > 1:
        return None
    return [parts[0] if len(set(parts)) == 1 else None for parts in zip(*told, strict=True)]


def behaviour(folder: Path, name: str) -> list[Any] | None:
    """What a winner does with an input now, however it is built."""
    return steady([ran(folder, folder / f"prog.{build}", name, 10) for build in BUILDS])


def sure(folder: Path, names: Iterable[str]) -> dict[str, list[Any]]:
    """What a winner does with each input that it soon ends on, where that is the same once
    the clock has moved on."""
    quick = [name for name in names if ran(folder, folder / "prog.O2", name, 3)]
    first = {name: behaviour(folder, name) for name in quick}
    time.sleep(1.1)
    found = {name: steady([first[name], behaviour(folder, name)]) for name in quick}
    return {name: told for name, told in found.items() if told is not None}


def surveyed(folder: Path) -> dict[str, Any]:
    """Whether a winner can be tested, and what it does with each input that counts."""
    for edition in EDITIONS:
        flags = [f"-std={edition}", "-fpermissive"]
        if not any(built(folder, "prog.c", f"prog.{b}", [*flags, *BUILDS[b]]) for b in BUILDS):
            break
    else:
        return {"why": "gcc does not compile it"}
    does = sure(folder, INPUTS) or sure(
        folder, sorted(p.name for p in (folder / "samples").iterdir())
    )
    if not does:
        return {"why": "it writes nothing that is the same each time"}
    share = covered(folder, edition, does)
    why = "" if share >= COVERED else "its inputs try too little of it"
    return {"why": why, "edition": edition, "covered": round(share, 3), "does": does}


def unlike(wanted: Sequence[Any], got: Sequence[Any]) -> str:
    """The first of what a program does that is not as wanted, or nothing."""
    for what, value, other in zip(("output", "errors", "exit"), wanted, got, strict=True):
        if value is not None and other != value:
            return f"{what}: {str(value)[:SHOWN]!r} is {str(other)[:SHOWN]!r}"
    return ""


def compared(folder: Path, program: Path, name: str) -> str:
    """What a program does with an input that the winner does not do now, or nothing."""
    wanted, got = behaviour(folder, name), ran(folder, program, name, 20)
    if wanted is None:
        return "the winner is not sure itself"
    return "it does not end well" if got is None else unlike(wanted, got)


def checked(folder: Path, route: str) -> dict[str, Any]:
    """Whether what `ouro` wrote compiles, and does what the winner does."""
    known = json.loads((folder / "facts.json").read_text()).get("does")
    why = built(folder, f"{route}/out.c", f"{route}/back", ["-O1", *FLAGS])
    if why:
        return {"compiles": False, "why": why}
    if not known:
        return {"compiles": True, "same": False, "why": "nothing is known of the winner"}
    back = folder / route / "back"
    for name in known:
        # Asked again where it is not alike: the clock may have moved on in between.
        why = compared(folder, back, name) and compared(folder, back, name)
        if why:
            return {"compiles": True, "same": False, "why": f"{name}: {why}"}
    return {"compiles": True, "same": True, "why": ""}


FLAGS = ("-fno-strict-overflow", "-fno-strict-aliasing")


def inside(route: str, names: list[str]) -> None:
    """The part of this that the container runs."""

    def one(name: str) -> None:
        folder = Path("/work") / name
        if route == "survey":
            (folder / "facts.json").write_text(json.dumps(surveyed(folder)))
        else:
            (folder / route / "verdict.json").write_text(json.dumps(checked(folder, route)))

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(one, names))


# On the machine


def in_container(lab: Path, route: str, names: list[str]) -> None:
    line = [
        "podman", "run", "--rm", "--network=none", "--read-only", "--cap-drop=all",
        "--security-opt=no-new-privileges", "--memory=3g", "--pids-limit=512",
        "--tmpfs=/tmp:rw,exec,size=1g", "--log-driver=none",
        f"--volume={lab / 'work'}:/work:rw", f"--volume={Path(__file__).resolve()}:{HERE}:ro",
        IMAGE, "python3", HERE, "inside", route, *names,
    ]  # fmt: skip
    done = subprocess.run(line, stderr=subprocess.PIPE, text=True)
    if done.returncode:
        sys.exit(done.stderr[-SHOWN:])


def main_files(lab: Path) -> dict[str, Path]:
    """The source of each winner, by its name: the year and a word."""
    found = {}
    for path in sorted((lab / "winner").glob("[12][0-9][0-9][0-9]/*/*.c")):
        if path.stem in ("prog", path.parent.name):
            found[f"{path.parent.parent.name}-{path.parent.name}"] = path
    return found


def parsed(source: Path) -> str:
    """The edition of C clang reads a file as, or nothing."""
    for edition in EDITIONS:
        line = ["clang", "-fsyntax-only", "-w", f"-std={edition}", str(source)]
        if not subprocess.run(line, capture_output=True).returncode:
            return edition
    return ""


def complexity(source: Path, flags: Iterable[str]) -> int | None:
    """The cognitive complexity of a file's functions together, as clang-tidy counts it."""
    check = "readability-function-cognitive-complexity"
    options = {f"{check}.Threshold": 0, f"{check}.DescribeBasicIncrements": False}
    config = {"Checks": f"-*,{check}", "CheckOptions": options}
    line = ["clang-tidy", "--quiet", f"--config={json.dumps(config)}", str(source), "--", "-w"]
    told = subprocess.run([*line, *flags], capture_output=True, text=True)
    if "error:" in told.stdout + told.stderr:
        return None
    said = [line.partition("has cognitive complexity of ")[2] for line in told.stdout.splitlines()]
    return sum(int(score.split()[0]) for score in said if score)


def facts_of(folder: Path, edition: str) -> dict[str, Any]:
    """What the container found out about a winner, with its complexity, which is kept there
    too."""
    if not edition:
        return {"why": "clang does not read it"}
    where = folder / "facts.json"
    facts = json.loads(where.read_text())
    facts["complexity"] = complexity(folder / "prog.c", [f"-std={edition}"])
    where.write_text(json.dumps(facts))
    return facts


def brought(source: Path, folder: Path) -> None:
    """Copy a winner to a folder the container sees, with the samples that come with it."""
    (folder / "samples").mkdir(parents=True, exist_ok=True)
    shutil.copy(source, folder / "prog.c")
    for sample in source.parent.glob("*.inp*"):
        shutil.copy(sample, folder / "samples")


def survey(lab: Path) -> None:
    sources = main_files(lab)
    for name, path in sources.items():
        brought(path, lab / "work" / name)
    with ThreadPoolExecutor(8) as pool:
        told = pool.map(lambda name: parsed(lab / "work" / name / "prog.c"), sources)
        read = dict(zip(sources, told, strict=True))
    in_container(lab, "survey", [name for name in sources if read[name]])
    found = {name: facts_of(lab / "work" / name, read[name]) for name in sources}
    fit = {name: facts["complexity"] for name, facts in found.items() if not facts["why"]}
    (lab / "fit.json").write_text(json.dumps(fit, indent=1))
    reasons = Counter(facts["why"] or "it can be tested" for facts in found.values())
    print("\n".join(f"{count:4} {why}" for why, count in reasons.most_common()))


def pick(lab: Path) -> None:
    """Draw the winners to measure, by a fixed seed from all that can be tested. One that
    scores 0 as it was written is left out: nothing is simpler."""
    known = json.loads((lab / "fit.json").read_text())
    fit = sorted(name for name, score in known.items() if score)
    drawn = random.Random(SEED).sample(fit, CHOSEN)
    sets = {"dev": drawn[HELD_OUT:], "held": drawn[:HELD_OUT]}
    sets["pool"] = [name for name in fit if name not in drawn]
    (lab / "sets.json").write_text(json.dumps(sets, indent=1))
    print(f"{len(sets['held'])} held out; {len(sets['pool'])} left over to learn more from")
    print("to learn from:", *sorted(sets["dev"]))


def taken_apart(lab: Path, repo: Path, name: str, route: str) -> None:
    """Have `ouro` write a winner anew, by one route."""
    folder = lab / "work" / name
    to = folder / route
    shutil.rmtree(to, ignore_errors=True)
    to.mkdir()
    source = to / ("prog.c" if route == "source" else "prog")
    shutil.copy(folder / ("prog.c" if route == "source" else f"prog.{route}"), source)
    line = [
        "systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=1500M", "-p", "MemorySwapMax=0",
        # What `uv` started outlives it when it is stopped, and this ends them all.
        "-p", "RuntimeMaxSec=590", "uv", "run", "-q", "--project", str(repo),
        "ouro", "decompile", str(source), "--abstract", "-o", str(to / "out.c"),
    ]  # fmt: skip
    begun = time.monotonic()
    try:
        done = subprocess.run(line, capture_output=True, text=True, timeout=600)
        said = done.stdout + done.stderr
    except subprocess.TimeoutExpired:
        said = "it takes too long"
    (to / "log").write_text(f"{said}\n{time.monotonic() - begun:.1f} seconds\n")


def judged(lab: Path, name: str, route: str) -> dict[str, Any]:
    """What a winner's new text came to: how far it got, and its complexity by the side of
    the original's."""
    folder = lab / "work" / name
    was = json.loads((folder / "facts.json").read_text())["complexity"]
    where = folder / route / "verdict.json"
    found = json.loads(where.read_text()) if where.exists() else {"why": "nothing is written"}
    now = complexity(folder / route / "out.c", []) if found.get("compiles") else None
    lower = now is not None and was is not None and now < was
    passed = bool(found.get("same")) and lower
    return found | {"was": was, "now": now, "lower": lower, "passed": passed}


def run(lab: Path, repo: Path, routes: list[str], names: list[str], held: bool) -> None:
    for route in routes:
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(lambda name, on=route: taken_apart(lab, repo, name, on), names))
        written = [name for name in names if (lab / "work" / name / route / "out.c").exists()]
        in_container(lab, route, written)
        told = {name: judged(lab, name, route) for name in names}
        (lab / f"result.{route}.{'held' if held else 'open'}.json").write_text(json.dumps(told))
        show(route, told, held)


def show(route: str, told: dict[str, dict[str, Any]], held: bool) -> None:
    """One line of totals, and for the winners that may be looked at a line each."""
    for name, one in sorted(told.items()) if not held else ():
        steps = "".join(
            letter if one.get(key) else "-"
            for letter, key in zip("CSL", ("compiles", "same", "lower"), strict=True)
        )
        print(f"{steps} {name:24} {one['was']!s:>5} {one['now']!s:>5}  {one['why'][:90]!r}")
    totals = [
        sum(1 for one in told.values() if one.get(key))
        for key in ("compiles", "same", "lower", "passed")
    ]
    compiles, same, lower, passed = totals
    who = "held out" if held else "open"
    print(
        f"{route} ({who}): {passed} of {len(told)} pass;"
        f" {compiles} compile, {same} do the same, {lower} are simpler"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--lab", type=Path, default=Path(), help="the folder `winner` lies in")
    parser.add_argument("--repo", type=Path, default=REPO, help="the tree `ouro` is run from")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("survey")
    commands.add_parser("pick")
    runs = commands.add_parser("run")
    runs.add_argument("--set", choices=("dev", "held", "pool"), default="dev")
    runs.add_argument("--only", help="only winners with this in their name")
    runs.add_argument("routes", nargs="*", default=list(ROUTES))
    within = commands.add_parser("inside")
    within.add_argument("route")
    within.add_argument("names", nargs="*")
    asked = parser.parse_args()
    os.environ["SOURCE_DATE_EPOCH"] = str(MOMENT)
    if asked.command == "inside":
        inside(asked.route, asked.names)
    elif asked.command == "survey":
        survey(asked.lab)
    elif asked.command == "pick":
        pick(asked.lab)
    else:
        names = json.loads((asked.lab / "sets.json").read_text())[asked.set]
        held = asked.set == "held"
        if held and asked.only:
            sys.exit("a winner that is held out is not run by itself")
        chosen = [name for name in names if (asked.only or "") in name]
        run(asked.lab, asked.repo, asked.routes, chosen, held)


if __name__ == "__main__":
    main()
