#!/usr/bin/env -S uv run
"""Run every gate that decides whether Ouroboros is done, and print a summary.

Exits 0 only when all six gates pass with at least one case each. The last
line is then `OURO CHECK: ALL PASS`.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MEMORY_LIMIT_MIB = 512


@dataclass(slots=True)
class Gate:
    name: str
    cases: int = 0
    failed: list[str] = field(default_factory=list)
    expected_failures: int = 0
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
            # A plain skip is neither a case nor a failure.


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
    pytest_gate(gate, "tests/unit")
    # The Ink viewer is a separate bun project; it is checked where bun exists.
    bun = shutil.which("bun")
    if bun is not None:
        command_gate(gate, "tui types", bun, "run", "--cwd", "tui", "typecheck")
        command_gate(gate, "tui tests", bun, "test", "--cwd", "tui")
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


def zipapp() -> Gate:
    """Build the single-file program and run the decompile gate through it."""
    gate = Gate("zipapp")
    script = ROOT / "tools" / "build_zipapp.py"
    if not script.exists():
        gate.note = "no zipapp build yet"
        return gate
    with tempfile.TemporaryDirectory() as scratch:
        target = Path(scratch) / "ouro.pyz"
        built = run(sys.executable, str(script), "--output", str(target))
        if built.returncode != 0:
            gate.cases = 1
            gate.failed.append(f"build failed: {built.stderr.strip()[-300:]}")
            return gate
        pytest_gate(gate, "tests/decompile", env={"OURO_ZIPAPP": str(target)})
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


GATES = {
    "pcode": pcode,
    "decompile": decompile,
    "quality": quality,
    "architecture": architecture,
    "memory": memory,
    "zipapp": zipapp,
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gates", nargs="*", choices=[*GATES, []], help="default: all of them")
    args = parser.parse_args()
    results = [GATES[name]() for name in (args.gates or GATES)]
    for gate in results:
        state = "PASS" if gate.ok else "FAIL"
        note = f"  ({gate.note})" if gate.note else ""
        print(f"{gate.name:<13}{state}  {gate.cases - len(gate.failed)}/{gate.cases} cases{note}")
        for name in gate.failed:
            print(f"    failed: {name}")
    print(f"expected failures: {sum(gate.expected_failures for gate in results)}")
    print(readability())
    print(structure())
    complete = len(results) == len(GATES) and all(gate.ok for gate in results)
    print("OURO CHECK: ALL PASS" if complete else "OURO CHECK: NOT DONE")
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
