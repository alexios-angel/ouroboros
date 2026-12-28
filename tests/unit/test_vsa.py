"""Value sets: what a register or memory cell can hold, without following paths."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.support import CORPUS, analysed

from ouroboros import _ouro
from ouroboros.analysis.dataflow.graph import function_graph
from ouroboros.analysis.vsa import Known, jump_targets
from ouroboros.passes.pipeline import PassPipeline

TABLE = CORPUS / "sym-elf-x86_64" / "table.O1"


def test_a_stack_address_stays_a_stack_address(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.O0") as analysis:
        entry = analysis.program.symbol_named("gcd").address
        graph, known = function_graph(analysis, entry), Known(analysis)
        nodes = [(label, node.ops, node.successors) for label, node in graph.nodes.items()]
        _, before = _ouro.value_sets(nodes, graph.entry, known, states=True)
        assert before and None not in before
        # The last of what is told of a set is whether it is of stack addresses.
        assert all(dict(values)[known.sp][-1] is True for values, *_ in before)


@pytest.mark.parametrize(
    "binary",
    ["elf-x86_64/basic.O0", "os-pe-x86_64/winblock.O1.exe"],
)
def test_jump_targets_agree_with_the_emulating_analyzer(tmp_path: Path, binary: str) -> None:
    with analysed(tmp_path, CORPUS / binary) as analysis:
        program = analysis.program
        rows = program.execute(
            "SELECT i.address, b.function FROM instructions i JOIN blocks b"
            " ON b.start <= i.address AND i.address < b.stop WHERE i.flow = 'J'"
        ).fetchall()
        agreed = 0
        for address, function in rows:
            known = sorted(x.target for x in program.xrefs_from(address) if x.kind == "jump")
            got = jump_targets(analysis, function_graph(analysis, function))
            if address in got:
                # Whatever value sets resolve must be what the emulator found.
                assert got[address] == known, hex(address)
                agreed += 1
        assert agreed


def test_a_mask_bounds_a_jump_table(tmp_path: Path) -> None:
    with analysed(tmp_path, TABLE) as analysis:
        program = analysis.program
        entry = program.symbol_named("masked").address
        jumps = [
            sorted(x.target for x in program.xrefs_from(row[0]) if x.kind == "jump")
            for row in program.execute(
                "SELECT address FROM instructions WHERE flow = 'J' AND address BETWEEN ? AND ?",
                (entry, entry + 64),
            )
        ]
        assert [len(targets) for targets in jumps] == [8]


def test_the_masked_table_prints_as_a_switch(tmp_path: Path) -> None:
    with analysed(tmp_path, TABLE) as analysis:
        entry = analysis.program.symbol_named("masked").address
        text = PassPipeline(debug=True).decompile(analysis, entry)
    assert "switch (param_1 & 0x7)" in text and "goto" not in text
    assert text.count("case ") == 7 and "default:" in text
