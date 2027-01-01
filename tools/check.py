#!/usr/bin/env -S uv run
"""Run every gate that decides whether Ouroboros is done, and print a summary.

Exits 0 only when all six gates pass with at least one case each. The last
line is then `OURO CHECK: ALL PASS`.

With `--wide DIR` it runs no gate: it tries `ouro` on the samples that
tools/corpus/fetch_samples.py fetched and reports what it made of each.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MEMORY_LIMIT_MIB = 512
CRATES = ("--workspace", "--locked")
UV = os.environ.get("UV", "uv")


@dataclass(slots=True)
class Gate:
    name: str
    cases: int = 0
    failed: list[str] = field(default_factory=list)
    expected_failures: int = 0
    # The reasons tests were left out for, with how many each kept from running.
    skipped: Counter[str] = field(default_factory=Counter)
    note: str = ""

    @property
    def ok(self) -> bool:
        return self.cases > 0 and not self.failed


def run(*command: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True, env={**os.environ, **(env or {})}
    )


def pytest_gate(gate: Gate, directory: str, env: dict[str, str] | None = None) -> None:
    """Add the tests under `directory` to `gate`."""
    if not any((ROOT / directory).rglob("test_*.py")):
        gate.note = gate.note or f"no tests in {directory} yet"
        return
    with tempfile.TemporaryDirectory() as scratch:
        report = Path(scratch) / "junit.xml"
        result = run(
            sys.executable, "-m", "pytest", directory, "-q", "-p", "no:cacheprovider",
            f"--junitxml={report}", env=env,
        )  # fmt: skip
        if not report.exists():
            gate.failed.append(f"pytest {directory} did not run: {result.stdout[-400:]}")
            return
        for case in ET.parse(report).iter("testcase"):
            name = f"{case.get('classname')}::{case.get('name')}"
            skipped = case.find("skipped")
            if case.find("failure") is not None or case.find("error") is not None:
                gate.cases += 1
                gate.failed.append(name)
            elif skipped is None:
                gate.cases += 1
            elif skipped.get("type") == "pytest.xfail":
                gate.expected_failures += 1
            else:
                gate.skipped[skipped.get("message") or "no reason given"] += 1


def command_gate(gate: Gate, label: str, *command: str) -> None:
    gate.cases += 1
    result = run(*command)
    if result.returncode != 0:
        tail = (result.stdout + result.stderr).strip().splitlines()[-1:]
        gate.failed.append(f"{label}: {' '.join(tail)}")


def quality() -> Gate:
    gate = Gate("quality")
    command_gate(gate, "ruff check", sys.executable, "-m", "ruff", "check")
    command_gate(gate, "ruff format", sys.executable, "-m", "ruff", "format", "--check")
    command_gate(gate, "ty check", sys.executable, "-m", "ty", "check")
    command_gate(gate, "maintainability", sys.executable, "tools/maintain.py")
    pytest_gate(gate, "tests/unit")
    # No other test has Z3: each would ask it what Zorn gives up on, and then no longer show what
    # `ouro` does for somebody who has only Zorn.
    asking = ("--with", "z3-solver", "pytest", "-q", "tests/unit/test_solver.py")
    command_gate(gate, "Z3 and Zorn", UV, "run", "--locked", *asking)
    # The Ink viewer is a separate bun project; it is checked where bun exists.
    bun = shutil.which("bun")
    if bun is not None:
        command_gate(gate, "tui types", bun, "run", "--cwd", "tui", "typecheck")
        command_gate(gate, "tui tests", bun, "test", "--cwd", "tui")
    strict = ("--", "--deny", "warnings")
    command_gate(gate, "rustfmt", "cargo", "fmt", "--all", "--check")
    command_gate(gate, "clippy", "cargo", "clippy", *CRATES, "--all-targets", *strict)
    command_gate(gate, "cargo test", "cargo", "test", *CRATES)
    return gate


def pcode() -> Gate:
    gate = Gate("pcode")
    pytest_gate(gate, "tests/pcode")
    return gate


def decompile() -> Gate:
    gate = Gate("decompile")
    pytest_gate(gate, "tests/decompile")
    return gate


def architecture() -> Gate:
    gate = Gate("architecture")
    pytest_gate(gate, "tests/architecture")
    return gate


def memory() -> Gate:
    """Peak memory of one corpus run, measured in a child process."""
    gate = Gate("memory")
    script = ROOT / "tools" / "corpus_run.py"
    if not script.exists():
        gate.note = "no corpus run yet"
        return gate
    result = run(sys.executable, str(script), "--report-peak")
    gate.cases = 1
    peak = None
    for line in result.stdout.splitlines():
        if line.startswith("peak_mib="):
            peak = float(line.removeprefix("peak_mib="))
    if result.returncode != 0 or peak is None:
        gate.failed.append(f"corpus run failed: {result.stderr.strip()[-300:]}")
    else:
        gate.note = f"peak {peak:.0f} MiB, limit {MEMORY_LIMIT_MIB} MiB"
        if peak >= MEMORY_LIMIT_MIB:
            gate.failed.append(gate.note)
    return gate


def wheel() -> Gate:
    """Build the wheel, install it in an empty environment and run the decompile gate there."""
    gate = Gate("wheel")
    with tempfile.TemporaryDirectory() as scratch:
        environment = Path(scratch) / "env"
        python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        command_gate(gate, "build", UV, "build", "--wheel", "--out-dir", scratch)
        command_gate(gate, "environment", UV, "venv", "--python", sys.executable, str(environment))
        wheels = [str(path) for path in Path(scratch).glob("*.whl")]
        command_gate(gate, "install", UV, "pip", "install", "--python", str(python), *wheels)
        if not gate.failed:
            pytest_gate(gate, "tests/decompile", env={"OURO_INSTALLED": str(python)})
    return gate


CAST = re.compile(r"\((?:u?int\d+_t|(?:unsigned )?__int128|code)(?: \*)?\)")
TEMPORARY = re.compile(r"^ +\S.* local_\d+;$", re.MULTILINE)
FIELD_DEREF = re.compile(r"\*\((?:u?int\d+_t|(?:unsigned )?__int128|code) \*\)\(")
BARE_COPY = re.compile(r"^ +local_\d+ = local_\d+;$", re.MULTILINE)
ARTIFACT_READ = re.compile(r"\bin_[A-Z][A-Z0-9]*\b")
LOOP_KINDS = (
    ("for", re.compile(r"\bfor \(")),
    ("while", re.compile(r"^\s*while \(", re.MULTILINE)),
    ("do", re.compile(r"^\s*do \{", re.MULTILINE)),
)


def readability() -> str:
    """Counts over the decompile goldens, per 100 lines. Reported, not gated."""
    text = "".join(p.read_text() for p in sorted((ROOT / "tests/corpus/golden/c").glob("*.c")))
    lines = max(1, text.count("\n"))
    counts = {
        "gotos": len(re.findall(r"\bgoto\b", text)),
        "casts": len(CAST.findall(text)),
        "temporaries": len(TEMPORARY.findall(text)),
        "field derefs": len(FIELD_DEREF.findall(text)),
        "copies": len(BARE_COPY.findall(text)),
        "artifact reads": len(ARTIFACT_READ.findall(text)),
    }
    per = ", ".join(f"{name} {100 * count / lines:.1f}" for name, count in counts.items())
    loops = ", ".join(f"{kind} {len(pat.findall(text))}" for kind, pat in LOOP_KINDS)
    return f"readability per 100 lines of {lines}: {per}\nloops (count): {loops}"


def structure() -> str:
    """Complexity of the same goldens `readability` reads. Reported, not gated."""
    from ouroboros.codegen import complexity

    text = "".join(p.read_text() for p in sorted((ROOT / "tests/corpus/golden/c").glob("*.c")))
    return complexity.summary(text)


WIDE = ROOT / "tests/corpus/wide"
WIDE_SECONDS = {"analyze": 120, "decompile": 240}
WIDE_COUNTS = {
    "functions": "SELECT count(*) FROM functions",
    "decompiled": "SELECT count(DISTINCT function) FROM decompiled",
    "failed": "SELECT count(*) FROM decompile_state WHERE error IS NOT NULL",
    "findings": "SELECT count(*) FROM findings",
}
WIDE_FAILURES = "SELECT error, count(*) FROM decompile_state WHERE error IS NOT NULL GROUP BY error"


def try_sample(sample: Path, project: Path) -> str:
    """Analyse then decompile one sample, each in a child with a time limit; say how it went."""
    for step, seconds in WIDE_SECONDS.items():
        command = [sys.executable, "-I", "-m", "ouroboros", step, str(sample)]
        command += ["--project", str(project), *(["-o", os.devnull] if step == "decompile" else [])]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=seconds)
        except subprocess.TimeoutExpired:
            return f"{step} stopped after {seconds} s"
        if result.returncode:
            said = (result.stderr or result.stdout).strip().splitlines() or ["no message"]
            return f"{step}: {said[-1][:100]}"
    return ""


def wide(projects: Path) -> int:
    """Try `ouro` on every fetched sample and print what it made of each. Reported, not gated.

    The samples are only read. Their project files are kept in `projects`, so a second run
    redoes nothing that finished and a failure can be looked at afterwards.
    """
    samples = sorted(path for path in WIDE.rglob("*") if path.is_file())
    if not samples:
        print("no samples: run tools/corpus/fetch_samples.py first")
        return 1
    projects.mkdir(parents=True, exist_ok=True)
    totals: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    print("".join(f"{name:>11}" for name in WIDE_COUNTS) + "  sample")
    for sample in samples:
        name = sample.relative_to(WIDE)
        project = projects / f"{'.'.join(name.parts)}.ouro"
        outcome = try_sample(sample, project)
        counts = dict.fromkeys(WIDE_COUNTS, 0)
        if project.exists():
            with closing(sqlite3.connect(project)) as made:
                counts = {key: made.execute(sql).fetchone()[0] for key, sql in WIDE_COUNTS.items()}
                for error, count in made.execute(WIDE_FAILURES):
                    reasons[re.sub(r"0x[0-9a-f]+|\d+", "N", error)] += count
        totals.update(counts, samples=1, stopped=bool(outcome), loaded=project.exists())
        note = f"  << {outcome}" if outcome else ""
        print("".join(f"{counts[key]:>11}" for key in WIDE_COUNTS) + f"  {name}{note}", flush=True)
    print(
        f"wide: {totals['samples']} samples, {totals['loaded']} loaded, {totals['stopped']} "
        f"stopped early; {totals['functions']} functions, {totals['decompiled']} decompiled, "
        f"{totals['failed']} failed; {totals['findings']} findings"
    )
    for reason, count in reasons.most_common(12):
        print(f"{count:>7} failed with: {reason[:110]}")
    return 0


def left_out(results: list[Gate]) -> str:
    """The tests that were skipped: they have shown nothing, and are no cases of their gates."""
    reasons = sum((gate.skipped for gate in results), Counter[str]())
    lines = [f"    {count} {why}" for why, count in reasons.most_common()]
    return "\n".join([f"skipped: {reasons.total()}", *lines])


GATES = {
    "pcode": pcode,
    "decompile": decompile,
    "quality": quality,
    "architecture": architecture,
    "memory": memory,
    "wheel": wheel,
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gates", nargs="*", choices=[*GATES, []], help="default: all of them")
    parser.add_argument(
        "--wide",
        metavar="DIR",
        type=Path,
        help="instead of the gates, try ouro on the samples tools/corpus/fetch_samples.py "
        "fetched, keeping their project files in DIR",
    )
    args = parser.parse_args()
    if args.wide:
        return wide(args.wide)
    results = [GATES[name]() for name in (args.gates or GATES)]
    for gate in results:
        state = "PASS" if gate.ok else "FAIL"
        note = f"  ({gate.note})" if gate.note else ""
        print(f"{gate.name:<13}{state}  {gate.cases - len(gate.failed)}/{gate.cases} cases{note}")
        for name in gate.failed:
            print(f"    failed: {name}")
    print(f"expected failures: {sum(gate.expected_failures for gate in results)}")
    print(left_out(results))
    print(readability())
    print(structure())
    complete = len(results) == len(GATES) and all(gate.ok for gate in results)
    print("OURO CHECK: ALL PASS" if complete else "OURO CHECK: NOT DONE")
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
