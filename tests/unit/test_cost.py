"""What symbolic execution of a block costs, counted the same way on every run."""

from __future__ import annotations

from pathlib import Path

from tests.support import CORPUS, analysed

from ouroboros.__main__ import main
from ouroboros.sleigh.types import OPCODE_NUMBERS
from ouroboros.symbolic.call import call
from ouroboros.symbolic.cost import QUERY, WEIGHT, Profile

GATE = CORPUS / "sym-elf-x86_64" / "gate.O1"


def _profile(tmp_path: Path, name: str) -> Profile:
    with analysed(tmp_path, GATE) as analysis:
        function = analysis.program.function_named(name)
        assert function is not None
        profile = Profile()
        call(analysis, function.entry, profile=profile)
    return profile


def test_a_multiply_costs_more_than_a_copy() -> None:
    assert WEIGHT[OPCODE_NUMBERS["INT_MULT"]] > WEIGHT.get(OPCODE_NUMBERS["COPY"], 1)
    assert WEIGHT[OPCODE_NUMBERS["STORE"]] > WEIGHT[OPCODE_NUMBERS["LOAD"]]


def test_counts_add_up_and_repeat(tmp_path: Path) -> None:
    first = _profile(tmp_path, "gate")
    again = _profile(tmp_path, "gate")
    rows = [(b.address, b.entered, b.operations, b.weight, b.queries) for b in first.costliest()]
    assert rows == [
        (b.address, b.entered, b.operations, b.weight, b.queries) for b in again.costliest()
    ]
    assert first.total == sum(b.weight + QUERY * b.queries for b in first.blocks.values()) > 0
    # The tests on the inputs are where the solver is asked.
    assert sum(b.queries for b in first.blocks.values()) >= 2
    costs = [b.cost for b in first.costliest()]
    assert costs == sorted(costs, reverse=True)


def test_a_loop_body_is_the_dearest_block(tmp_path: Path) -> None:
    profile = _profile(tmp_path, "low_bits")
    dearest = profile.costliest()[0]
    assert dearest.entered == 8
    assert dearest.cost > profile.total // 2


def test_profile_command(tmp_path: Path, capsys) -> None:
    project = str(tmp_path / "p.ouro")
    assert main(["profile", str(GATE), "gate", "--project", project, "--top", "2"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["block", "entered", "operations", "weight", "queries", "cost"]
    assert len(lines) == 4 and lines[-1].startswith("total cost ")
    assert main(["profile", str(GATE), "no_such", "--project", project]) == 1
