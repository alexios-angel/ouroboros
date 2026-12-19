"""How alike two functions are, through several views, and why (CLAUDE.md section 17)."""

from __future__ import annotations

import copy
import os
import shutil
import subprocess
import sys
from pathlib import Path

from tests.support import CORPUS, analysed

from ouroboros.__main__ import main
from ouroboros.analysis import similarity
from ouroboros.analysis.packing import PACKED
from ouroboros.analysis.similarity import (
    Index,
    Sketched,
    compare,
    fuse,
    graph_labels,
    kind_label,
    minhash,
    rarity_weight,
    runs,
    sketch_all,
    sketch_likeness,
    stored,
    system_calls,
    tokens,
)
from ouroboros.core.interfaces import View
from ouroboros.core.registry import registry
from ouroboros.sleigh.types import OPCODE_NUMBERS, RawPcodeOp, Varnode

UNOPTIMISED = CORPUS / "elf-x86_64" / "basic.O0"
OPTIMISED = CORPUS / "elf-x86_64" / "basic.O2"
NOISY = CORPUS / "packing-elf-x86_64" / "noisy.O1"
REGISTER = 4


def _sketches(scratch: Path, binary: Path) -> list[Sketched]:
    with analysed(scratch, binary) as analysis:
        sketch_all(analysis)
        return list(stored(analysis.program))


def _op(name: str, *registers: int, constant: int | None = None) -> RawPcodeOp:
    inputs = [Varnode(REGISTER, register, 8) for register in registers]
    inputs += [] if constant is None else [Varnode(0, constant, 8)]
    return RawPcodeOp(OPCODE_NUMBERS[name], Varnode(REGISTER, 0, 8), tuple(inputs))


def test_a_function_is_most_similar_to_itself(tmp_path: Path) -> None:
    functions = _sketches(tmp_path, UNOPTIMISED)
    assert len(functions) > 10
    index = Index(functions)
    for function in functions:
        assert compare(function.views, function.views).score == 1.0
        best, _ = index.nearest(function, 1)[0]
        assert best.score == 1.0, function.name
    gcd = next(one for one in functions if one.name == "gcd")
    assert index.nearest(gcd, 1)[0][1] is gcd


def test_renamed_registers_and_reordered_blocks_leave_the_graph_view_equal() -> None:
    # A loop: the head tests, the body multiplies and calls, the exit returns.
    def blocks(first: int, second: int) -> list[list[RawPcodeOp]]:
        return [
            [_op("INT_ADD", first, constant=1), _op("CBRANCH", second)],
            [_op("INT_MULT", first, second), _op("CALL", constant=0x1000)],
            [_op("INT_XOR", first, first), _op("BRANCH", constant=0)],
            [_op("COPY", second), _op("RETURN", first)],
        ]

    edges = [(0, 1), (0, 3), (1, 2), (2, 0)]
    original = graph_labels([kind_label(block) for block in blocks(0x10, 0x18)], edges)
    # The same function with other registers, and its blocks stored in another order.
    order = [3, 1, 0, 2]
    renamed = blocks(0x40, 0x48)
    moved = [kind_label(renamed[old]) for old in order]
    place = {old: new for new, old in enumerate(order)}
    moved_edges = [(place[source], place[target]) for source, target in edges]
    assert graph_labels(moved, moved_edges) == original
    assert similarity.shared(original, graph_labels(moved, moved_edges)) == 1.0
    # A graph that really differs is told apart: the loop no longer goes back.
    assert graph_labels(moved, moved_edges[:-1]) != original


def test_operations_are_compared_by_kind_not_by_register() -> None:
    one = [_op("INT_ADD", 0x10, constant=4), _op("COPY", 0x10), _op("INT_MULT", 0x10, 0x18)]
    other = [_op("INT_ADD", 0x40, constant=9), _op("INT_MULT", 0x48, 0x40)]
    assert tokens(one) == tokens(other) == ["INT_ADDc", "INT_MULT"]
    assert tokens([_op("INT_ADD", 0x10, 0x18)]) == ["INT_ADD"], "a constant is told from a value"
    # One run of each length up to three; a run does not cross into the next block.
    assert sum(runs([["a", "b", "c"]]).values()) == 6
    assert sum(runs([["a", "b"], ["c"]]).values()) == 4


def test_a_sketch_estimates_the_shared_weight_and_rare_runs_count_more() -> None:
    ours = dict.fromkeys(range(0, 300), 1)
    theirs = dict.fromkeys(range(100, 400), 1)
    # Half of what either holds is held by both.
    assert abs(sketch_likeness(minhash(ours), minhash(theirs)) - 0.5) < 0.2
    assert sketch_likeness(minhash(ours), minhash(ours)) == 1.0
    assert sketch_likeness(minhash(ours), minhash(dict.fromkeys(range(900, 999), 1))) < 0.1
    assert rarity_weight(holders=16, functions=16) == 1
    assert rarity_weight(holders=1, functions=16) == similarity.RAREST
    # Sharing a rare run makes two functions more alike than sharing a common one.
    rare = sketch_likeness(minhash({1: 4, 2: 1}), minhash({1: 4, 3: 1}))
    common = sketch_likeness(minhash({1: 1, 2: 4}), minhash({1: 1, 3: 4}))
    assert rare > common


def test_sketches_repeat_in_another_process() -> None:
    script = (
        "from ouroboros.analysis.similarity import graph_labels, minhash;"
        "print(minhash({7: 2, 9: 1})[:4], sorted(graph_labels(['c', 'j'], [(0, 1)]).items()))"
    )
    seen = {
        subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2")
    }
    assert len(seen) == 1 and seen != {""}


def test_system_calls_are_a_set_and_ordered_pairs() -> None:
    found = system_calls(["open", "__read_chk", "close"], ["mmap"])
    assert found == ["close", "mmap", "open", "open>read", "read", "read>close"]


def test_weights_follow_trust_and_every_result_says_them() -> None:
    trust = {"opcode": 0.25, "bytes": 0.5, "system": 0.0}
    result = fuse({"opcode": 0.2, "bytes": 0.8, "system": 1.0}, trust)
    assert [round(weight, 6) for weight in result.weights.values()] == [0.333333, 0.666667, 0.0]
    assert abs(result.score - (0.2 / 3 + 0.8 * 2 / 3)) < 1e-9
    assert result.explain() == "opcode 0.20 x 0.33  bytes 0.80 x 0.67  system 1.00 x 0.00"
    assert fuse({"opcode": 1.0}, {"opcode": 0.0}).score == 0.0, "no trust, no score"


def test_a_packed_file_moves_weight_to_the_byte_and_system_views(tmp_path: Path) -> None:
    with analysed(tmp_path, NOISY) as analysis:
        assert analysis.program.meta("packing") == PACKED
        sketch_all(analysis)
        functions = list(stored(analysis.program))
    calling = next(one for one in functions if one.views["system"]["calls"])
    assert calling.views["opcode"]["packed"] and calling.views["graph"]["packed"]
    # The same function as it would be seen in a file that is not packed.
    plain = copy.deepcopy(calling.views)
    plain["opcode"]["packed"] = plain["graph"]["packed"] = False
    packed = compare(calling.views, calling.views).weights
    unpacked = compare(plain, plain).weights
    assert abs(sum(packed.values()) - 1) < 1e-9 and abs(sum(unpacked.values()) - 1) < 1e-9
    assert packed["bytes"] > unpacked["bytes"]
    assert packed["system"] > unpacked["system"]
    assert packed["opcode"] < unpacked["opcode"]
    assert packed["graph"] < unpacked["graph"]


def test_a_function_that_calls_nothing_gives_the_system_view_no_weight(tmp_path: Path) -> None:
    functions = {one.name: one for one in _sketches(tmp_path, UNOPTIMISED)}
    assert functions["gcd"].views["system"]["calls"] == []
    assert "printf" in functions["main"].views["system"]["calls"]
    assert compare(functions["gcd"].views, functions["main"].views).weights["system"] == 0.0
    assert compare(functions["main"].views, functions["main"].views).weights["system"] > 0.0


def test_bytes_of_two_processors_are_not_compared(tmp_path: Path) -> None:
    other = _sketches(tmp_path, CORPUS / "elf-aarch64" / "basic.O1")
    ours = _sketches(tmp_path, UNOPTIMISED)
    assert compare(ours[0].views, other[0].views).weights["bytes"] == 0.0


def test_gcd_of_the_optimised_build_is_found_in_the_unoptimised_one(tmp_path: Path) -> None:
    gcd = next(one for one in _sketches(tmp_path, OPTIMISED) if one.name == "gcd")
    likeness, found = Index(_sketches(tmp_path, UNOPTIMISED)).nearest(gcd, 1)[0]
    assert found.name == "gcd"
    assert set(likeness.scores) == set(likeness.weights) == {"opcode", "graph", "system", "bytes"}


def test_sketches_are_stored_once_and_made_again_only_for_changed_code(tmp_path: Path) -> None:
    with analysed(tmp_path, UNOPTIMISED) as analysis:
        program = analysis.program
        count = len(similarity.sketched_functions(program))
        assert sketch_all(analysis) == count
        assert sketch_all(analysis) == 0, "a second run does no work"
        gcd = program.function_named("gcd")
        assert gcd is not None
        program.execute("UPDATE sketches SET fingerprint = 'old' WHERE function = ?", (gcd.entry,))
        assert sketch_all(analysis) == 1
        thunks = program.execute(
            "SELECT count(*) FROM sketches WHERE function IN"
            " (SELECT entry FROM functions WHERE thunk IS NOT NULL)"
        ).fetchone()
        assert thunks == (0,), "a thunk has no code of its own to compare"


def test_the_index_finds_candidates_by_bands_and_falls_back_when_they_are_few() -> None:
    def function(entry: int, sketch: list[int]) -> Sketched:
        return Sketched("p", entry, f"f{entry}", {"opcode": {"sketch": sketch}})

    near = [function(at, [7] * 60 + [at] * 4) for at in range(similarity.FEW_CANDIDATES)]
    far = [function(100 + at, [100 + at] * similarity.SLOTS) for at in range(20)]
    bare = list(similarity.minhash({}))
    empty = [function(200 + at, bare) for at in range(similarity.FEW_CANDIDATES)]
    index = Index(near + far + empty)
    assert index.candidates(near[0]) == near, "only those that share a band"
    everything = near + far + empty
    assert index.candidates(far[0]) == everything, "too few share one, so all are compared"
    assert index.candidates(empty[0]) == everything, "slots nothing filled are no likeness"


def test_every_built_in_view_is_a_plugin_and_a_missing_view_is_left_out() -> None:
    assert registry.names("views") == ["bytes", "graph", "opcode", "system"]
    assert all(isinstance(view, View) for view in registry.all("views"))
    system = {"system": {"calls": ["read"]}}
    result = compare(system, {**system, "learned": [0.5]})
    assert result.weights == {"system": 1.0} and result.score == 1.0


def test_similar_and_diff_print_each_view_with_its_weight(tmp_path: Path, capsys) -> None:
    old = Path(shutil.copy(UNOPTIMISED, tmp_path / "old"))
    new = Path(shutil.copy(OPTIMISED, tmp_path / "new"))
    assert main(["similar", str(new), "gcd", "--with", str(old), "--top", "3"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3
    assert "old.ouro:gcd  opcode 0." in lines[0] and " bytes 0." in lines[0]
    assert main(["similar", str(new), "no_such_function"]) == 1
    capsys.readouterr()

    assert main(["diff", str(old), str(old)]) == 0
    same = capsys.readouterr()
    assert all(line.startswith("matched ") for line in same.out.splitlines())
    assert ", 0 changed, 0 added, 0 removed" in same.err

    # A function that kept its name is paired by it, across processors too.
    arm = Path(shutil.copy(CORPUS / "elf-aarch64" / "basic.O1", tmp_path / "arm"))
    assert main(["diff", str(new), str(arm)]) == 0
    across = capsys.readouterr().out.splitlines()
    assert any(line.split()[:3] == ["changed", "gcd", "gcd"] for line in across)
    assert not any(line.split()[:2] == ["removed", "gcd"] for line in across)

    assert main(["diff", str(old), str(new)]) == 0
    out = capsys.readouterr().out
    assert "changed  gcd  gcd  0." in out
    kinds = {line.split()[0] for line in out.splitlines()}
    assert kinds <= set(similarity.KINDS) and {"matched", "changed"} <= kinds
    # A word of judgement is never printed: the tool says how alike, and why.
    assert not any(word in out.lower() for word in ("malicious", "malware", "family"))
