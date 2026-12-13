"""Dataflow over the p-code of one function, and slices."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from tests.support import CORPUS, analysed

from ouroboros.__main__ import main as ouro
from ouroboros.analysis.dataflow.defs import Definitions
from ouroboros.analysis.dataflow.graph import function_graph
from ouroboros.analysis.dataflow.values import Values
from ouroboros.analysis.slice import Slicer

BINARIES = ("elf-x86_64/basic.O0", "elf-x86_64/basic.O2", "elf-aarch64/basic.O1")


@pytest.mark.parametrize("binary", BINARIES)
def test_stack_pointer_is_known_throughout(binary: str, tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / binary) as analysis:
        program = analysis.program
        for name in ("gcd", "fib", "classify", "sum_to", "collatz", "main"):
            graph = function_graph(analysis, program.function_named(name).entry)
            values = Values(analysis, graph)
            reached = {label[0] for label in values.before}
            assert reached, name
            assert all(values.stack_offset(address) is not None for address in reached), name
            # Every way out leaves the stack where a return expects it.
            ends = {values.stack_offset(label[0]) for label in graph.exits}
            assert len(ends) <= 2, (name, ends)


def test_loops_and_branches_of_known_functions(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "elf-x86_64/basic.O0") as analysis:
        program = analysis.program
        loops = {
            name: len(function_graph(analysis, program.function_named(name).entry).loops())
            for name in ("gcd", "sum_to", "classify", "fib")
        }
        assert loops == {"gcd": 1, "sum_to": 1, "classify": 0, "fib": 0}
        graph = function_graph(analysis, program.function_named("gcd").entry)
        body = next(iter(graph.loops().values()))
        control = graph.control_dependence()
        # What is in the loop runs or not as the loop's test decides.
        test = max(label for label in body if len(graph.nodes[label].successors) == 2)
        assert all(test in control[label] for label in body if label[0] < test[0])


def test_a_constant_passed_to_a_call_is_known(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "mt-elf-x86_64/threads.O1") as analysis:
        program = analysis.program
        main = program.function_named("main").entry
        values = Values(analysis, function_graph(analysis, main))
        sites = [
            source
            for (source,) in program.execute(
                "SELECT source FROM xrefs WHERE kind = 'call' AND source IN"
                " (SELECT address FROM instructions WHERE address >= ?) ORDER BY source",
                (main,),
            )
        ]
        fourth = [values.constant(site, "RCX") for site in sites]
        # The two thread starts pass 1000 and 2000 as the thread's argument.
        assert 1000 in fourth and 2000 in fourth


def test_slices_of_a_loop(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    binary = tmp_path / "basic"
    shutil.copy(CORPUS / "elf-x86_64/basic.O0", binary)
    assert ouro(["analyze", str(binary)]) == 0
    with analysed(tmp_path, binary) as analysis:
        gcd = analysis.program.function_named("gcd").entry
        rows = list(
            analysis.program.execute(
                "SELECT address, text FROM instructions WHERE address >= ? ORDER BY address", (gcd,)
            )
        )
        ret = next(address for address, text in rows if text == "RET")
        texts = dict(rows)
    capsys.readouterr()
    assert ouro(["slice", str(binary), hex(ret), "--register", "RAX"]) == 0
    lines = [line.split("  ", 1)[1] for line in capsys.readouterr().out.splitlines()]
    # The result depends on the whole loop, and on nothing that only moves the stack back.
    assert lines == [
        "PUSH RBP",
        "MOV RBP,RSP",
        "MOV dword ptr [RBP + -0x14],EDI",
        "MOV dword ptr [RBP + -0x18],ESI",
        "MOV EAX,dword ptr [RBP + -0x14]",
        "MOV EDX,0x0",
        "DIV dword ptr [RBP + -0x18]",
        "MOV dword ptr [RBP + -0x4],EDX",
        "MOV EAX,dword ptr [RBP + -0x18]",
        "MOV dword ptr [RBP + -0x14],EAX",
        "MOV EAX,dword ptr [RBP + -0x4]",
        "MOV dword ptr [RBP + -0x18],EAX",
        "CMP dword ptr [RBP + -0x18],0x0",
        "JNZ 0x101179",
        "MOV EAX,dword ptr [RBP + -0x14]",
    ]
    assert texts[ret] == "RET"


@pytest.mark.parametrize("binary", BINARIES)
def test_backward_and_forward_slices_agree(binary: str, tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / binary) as analysis:
        for name in ("gcd", "collatz"):
            slicer = Slicer(analysis, analysis.program.function_named(name).entry)
            addresses = sorted({label[0] for label in slicer.graph.nodes})
            forward = {address: set(slicer.forward(address)) for address in addresses}
            for address in addresses:
                for other in slicer.backward(address):
                    assert address in forward[other], (name, hex(other), hex(address))


def test_what_is_live_at_entry_is_what_the_function_reads(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "elf-x86_64/basic.O2") as analysis:
        language = analysis.language
        graph = function_graph(analysis, analysis.program.function_named("gcd").entry)
        definitions = Definitions(analysis, graph)
        live = definitions.live_out()
        # Live into the entry: found by one more step back through the entry node.
        entry = graph.nodes[graph.entry]
        needed = set(live.get(graph.entry, frozenset()))
        for index in reversed(range(len(entry.ops))):
            needed.difference_update(definitions.writes[entry.point(index)])
            needed.update(definitions.reads[entry.point(index)])

        def cells(register: str) -> set:
            space, offset, size = language.register(register)
            return {(space, offset + index) for index in range(size)}

        assert cells("EDI") <= needed and cells("ESI") <= needed
        assert not cells("RBX") & needed and not cells("R12") & needed
