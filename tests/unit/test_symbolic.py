"""Following instructions with formulas in place of numbers."""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from tests.support import CORPUS, analysed

from ouroboros.emulation.vm import RETURNED, VM
from ouroboros.sleigh.types import (
    BRANCH,
    BRANCHIND,
    CALL,
    CALLIND,
    CBRANCH,
    CONST_SPACE,
    RETURN,
)
from ouroboros.solver import expr as E
from ouroboros.solver.solve import SAT, UNSAT, check
from ouroboros.symbolic.call import call, inputs_for
from ouroboros.symbolic.engine import execute
from ouroboros.symbolic.state import State
from ouroboros.symbolic.vpc import find_vpc, recover

FLOW = {BRANCH, CBRANCH, BRANCHIND, CALL, CALLIND, RETURN}
FOLDERS = ("sym-elf-x86_64", "sym-elf-aarch64")
AGREE = (
    "elf-x86_64/basic.O0",
    "elf-x86_64/data.O2",
    "elf-x86_64/wide.O2",
    "elf-aarch64/basic.O1",
    "sym-elf-x86_64/gate.O1",
    "mt-elf-aarch64/atomic.O1",
)


@pytest.mark.parametrize("binary", AGREE)
def test_engine_agrees_with_the_emulator(binary: str, tmp_path: Path) -> None:
    # Every instruction, on numbers: both must leave the same in every place written.
    with analysed(tmp_path, CORPUS / binary) as analysis:
        program, language = analysis.program, analysis.language
        ram = language.default_space.index
        rng = random.Random(1)
        compared = 0
        addresses = program.execute("SELECT address FROM instructions ORDER BY address").fetchall()
        for (address,) in addresses:
            _, ops = analysis.pcode(address)
            vm, state = VM(analysis), State(analysis)
            for op in ops:
                if op.opcode in FLOW:
                    break
                for varnode in op.inputs:
                    if varnode.space in (CONST_SPACE, ram) or vm.value(varnode) is not None:
                        continue
                    if language.spaces[varnode.space].name == "unique":
                        continue
                    number = rng.getrandbits(8 * varnode.size)
                    vm.assign(varnode, number)
                    state.assign(varnode, E.const(number, 8 * varnode.size))
                vm.execute(op)
                execute(state, op)
                out = op.output
                if out is None or out.space == ram or (want := vm.value(out)) is None:
                    continue
                got = state.value(out)
                assert got.is_const and got.const == want, (hex(address), op, hex(want), got)
                compared += 1
        assert compared > 200, compared


def returned(analysis, entry: int, arguments: list[int]) -> int:
    """What the emulator says the function gives back for these arguments."""
    convention = analysis.conventions.default
    vm = VM(analysis)
    for name, value in zip(convention.integer_arguments, arguments, strict=False):
        vm.set_register(name, value)
    assert vm.run(entry) == RETURNED
    return vm.get_register(convention.integer_result) & 0xFFFFFFFF


@pytest.mark.parametrize("folder", FOLDERS)
def test_the_solver_finds_the_inputs_a_path_needs(folder: str, tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / folder / "gate.O1") as analysis:
        gate = analysis.program.function_named("gate").entry
        found = inputs_for(analysis, gate, 1)
        assert found is not None
        answer, loose = found
        assert answer.status == SAT and not loose
        x, y = (value & 0xFFFFFFFF for _, value in sorted(answer.model.items(), reverse=True))
        if folder.endswith("aarch64"):
            x, y = answer.model["w0"], answer.model["w1"]
        assert (x * 3 + y) & 0xFFFFFFFF == 1000 and y < x and x ^ y == 0x148
        # The emulator, given those numbers, takes that path.
        assert returned(analysis, gate, [x, y]) == 1
        assert returned(analysis, gate, [x + 1, y]) == 0


@pytest.mark.parametrize("folder", FOLDERS)
def test_a_return_no_input_reaches_is_proved_dead(folder: str, tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / folder / "gate.O1") as analysis:
        never = analysis.program.function_named("never").entry
        assert inputs_for(analysis, never, 99) is None
        assert inputs_for(analysis, never, 2) is not None
        assert inputs_for(analysis, never, 3) is not None


def test_every_path_of_a_bounded_loop_is_one_formula(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "sym-elf-x86_64/gate.O1") as analysis:
        entry = analysis.program.function_named("low_bits").entry
        ways = call(analysis, entry)
        for value in (0, 1, 0xFF, 0x1234_5678):
            model = {"EDI": value, "RDI": value}
            taken = [
                E.evaluate([E.extract(result, 0, 32)], model)[0]
                for state, result in ways
                if all(E.evaluate(state.path, model))
            ]
            assert taken == [(value & 0xFF).bit_count()], hex(value)
        # No path gives back more than eight.
        for state, result in ways:
            over = E.ult(E.const(8, 32), E.extract(result, 0, 32))
            assert check([*state.path, over]).status == UNSAT


def test_a_fork_costs_only_what_it_writes(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "sym-elf-x86_64/gate.O1") as analysis:
        first = State(analysis)
        first.set_register("RAX", 7)
        second = first.fork()
        second.set_register("RAX", 9)
        assert first.get_register("RAX").const == 7 and second.get_register("RAX").const == 9
        assert second.get_register("RBX") is second.get_register("RBX")
        slot = E.add(second.get_register("RSP"), E.const(-8, 64))
        second.write_memory(slot, E.const(0x1122, 16))
        assert second.read_memory(slot, 2).const == 0x1122
        assert not first._memory, "the parent is untouched"


LIBRARY = ["lib-elf-x86_64", "lib-elf-aarch64"]


def _results(tmp_path: Path, folder: str, name: str) -> list[tuple[State, E.Expr]]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    with analysed(tmp_path, CORPUS / folder / "calls.O1") as analysis:
        return call(analysis, analysis.program.symbol_named(name).address)


@pytest.mark.parametrize("folder", LIBRARY)
def test_library_summaries_give_the_values_the_functions_would(tmp_path: Path, folder: str) -> None:
    for name, wanted in (("length", 5), ("fresh", 3)):
        [(_, result)] = _results(tmp_path / name, folder, name)
        assert E.extract(result, 0, 32).const == wanted, name


@pytest.mark.parametrize("folder", LIBRARY)
def test_bytes_copied_by_a_summary_can_be_solved_for(tmp_path: Path, folder: str) -> None:
    [(state, result)] = _results(tmp_path, folder, "copied")
    low = E.extract(result, 0, 32)
    # The first and the fourth byte of the argument, added; the eighth stays zero.
    assert check([*state.path, E.eq(low, E.const(0x1FE, 32))]).status == SAT
    assert check([*state.path, E.eq(low, E.const(0x1FF, 32))]).status == UNSAT


@pytest.mark.parametrize("folder", LIBRARY)
def test_a_path_into_exit_does_not_return(tmp_path: Path, folder: str) -> None:
    returned = _results(tmp_path, folder, "stops")
    assert returned
    for state, result in returned:
        seven = E.eq(E.extract(result, 0, 32), E.const(7, 32))
        assert check([*state.path, seven]).status == UNSAT


def test_comparing_memory_is_zero_only_for_equal_bytes(tmp_path: Path) -> None:
    from ouroboros.symbolic.summaries import SUMMARIES

    with analysed(tmp_path, CORPUS / "lib-elf-x86_64" / "calls.O1") as analysis:
        state = State(analysis)
        a, b = E.var("a", 64), E.var("b", 64)
        state.write_memory(a, E.var("x", 16))
        state.write_memory(b, E.const(0x1234, 16))
        result = SUMMARIES["memcmp"].model(state, [a, b, E.const(2, 64)])
        assert result is not None
        same = check([E.eq(result, E.const(0, 32))])
        assert same.status == SAT and same.model["x"] == 0x1234


@pytest.mark.parametrize(
    ("binary", "name"),
    [("elf-x86_64/basic.O0", "classify"), ("sym-elf-x86_64/table.O1", "masked")],
)
def test_a_symbolic_walk_lists_a_jump_tables_targets(
    tmp_path: Path, binary: str, name: str
) -> None:
    from ouroboros.symbolic.call import jump_targets

    with analysed(tmp_path, CORPUS / binary) as analysis:
        program = analysis.program
        entry = program.symbol_named(name).address
        rows = program.execute(
            "SELECT address FROM instructions WHERE flow = 'J' AND address BETWEEN ? AND ?",
            (entry, entry + 200),
        ).fetchall()
        tables = 0
        for (address,) in rows:
            known = sorted(x.target for x in program.xrefs_from(address) if x.kind == "jump")
            if len(known) > 1:
                assert jump_targets(analysis, entry, address) == known
                tables += 1
        assert tables == 1


def test_the_flat_api_calls_a_function_without_running_it(tmp_path: Path) -> None:
    import shutil

    from ouroboros.__main__ import main
    from ouroboros.api.flat import FlatProgramAPI

    target = tmp_path / "calls"
    shutil.copy(CORPUS / "lib-elf-x86_64" / "calls.O1", target)
    assert main(["analyze", str(target)]) == 0
    with FlatProgramAPI(f"{target}.ouro") as api:
        assert api.callFunction(api.getFunction("length")) == 5
        assert api.callFunction(api.getFunction("copied"), 0x7F000001) == 0x80
        # Which path `stops` takes hangs on its argument.
        assert api.callFunction(api.getFunction("stops")) is None


def _explore(analysis, entry, techniques=(), select=None, steps=10_000):
    """Run the exploration manager over the function at `entry`, like call() does
    but with the techniques and selection order a test wants."""
    from ouroboros.symbolic.engine import Engine
    from ouroboros.symbolic.explore import Manager, newest
    from ouroboros.symbolic.summaries import Summaries

    start = State(analysis)
    start.pc = entry
    engine = Engine()
    engine.on_call = Summaries()
    return Manager(engine, start, techniques, select or newest).run(steps)


def _returned_paths(manager):
    from ouroboros.symbolic.explore import RETURNED

    return [tuple(state.history) for state in manager.stashes[RETURNED]]


def test_following_a_recorded_trace_keeps_only_that_path(tmp_path: Path) -> None:
    from ouroboros.symbolic.explore import follow_trace

    with analysed(tmp_path, CORPUS / "sym-elf-x86_64/gate.O1") as analysis:
        gate = analysis.program.function_named("gate").entry
        paths = _returned_paths(_explore(analysis, gate))
        assert len(paths) > 1, "the fixture must fork for this test to mean anything"
        trace = paths[0]
        stayed = _explore(analysis, gate, [follow_trace(trace)])
        # Only the lineage that walks the whole trace reaches a return.
        assert _returned_paths(stayed) == [trace]


def test_a_slice_cuts_every_block_outside_it(tmp_path: Path) -> None:
    from ouroboros.symbolic.explore import slice_only

    with analysed(tmp_path, CORPUS / "sym-elf-x86_64/gate.O1") as analysis:
        gate = analysis.program.function_named("gate").entry
        allowed = set(_returned_paths(_explore(analysis, gate))[0])
        manager = _explore(analysis, gate, [slice_only(allowed)])
        for stash in manager.stashes.values():
            for state in stash:
                assert set(state.history) <= allowed
        assert _returned_paths(manager), "the sliced path still reaches a return"


def test_random_order_repeats_and_finds_the_same_paths(tmp_path: Path) -> None:
    from ouroboros.symbolic.explore import random_order

    with analysed(tmp_path, CORPUS / "sym-elf-x86_64/gate.O1") as analysis:
        gate = analysis.program.function_named("gate").entry
        depth = set(_returned_paths(_explore(analysis, gate)))
        once = _returned_paths(_explore(analysis, gate, select=random_order(7)))
        twice = _returned_paths(_explore(analysis, gate, select=random_order(7)))
        assert once == twice, "a fixed seed repeats bit for bit"
        assert set(once) == depth, "order does not change which paths are found"


def test_unique_first_repeats_and_finds_the_same_paths(tmp_path: Path) -> None:
    from ouroboros.symbolic.explore import unique_first

    with analysed(tmp_path, CORPUS / "sym-elf-x86_64/gate.O1") as analysis:
        gate = analysis.program.function_named("gate").entry
        depth = set(_returned_paths(_explore(analysis, gate)))
        once = _returned_paths(_explore(analysis, gate, select=unique_first()))
        twice = _returned_paths(_explore(analysis, gate, select=unique_first()))
        assert once == twice and set(once) == depth


# The bytecode programs of the virtualization fixture (tests/corpus/src/obf/vm.c):
# where each instruction starts, and the edges between instructions.
VIRTUAL = {
    "gcd": (
        [0, 3, 6, 9, 12, 15, 17],
        {(0, 3), (0, 17), (3, 6), (6, 9), (9, 12), (12, 15), (15, 0)},
    ),
    "steps": ([0, 3, 6, 9, 12, 15, 18], {(0, 3), (3, 6), (6, 9), (9, 12), (12, 15), (15, 18)}),
    "triple": (
        [0, 3, 6, 9, 12, 15, 18, 20],
        {(0, 3), (3, 6), (6, 9), (9, 12), (9, 20), (12, 15), (15, 18), (18, 9)},
    ),
}


def virtual_edges(analysis, name: str, **options) -> set[tuple[int, int]]:
    """The moves of the virtual program counter in `virt_<name>`, as offsets into its bytecode."""
    program = analysis.program
    entry = program.function_named(f"virt_{name}").entry
    code = program.symbol_named(f"code_{name}").address
    flat = recover(analysis, entry, find_vpc(analysis, entry), **options)
    assert flat.complete
    return {(a - code, b - code) for a, b in flat.virtual()}


@pytest.mark.parametrize("name", VIRTUAL)
def test_a_virtualized_function_gives_back_its_own_control_flow(name: str, tmp_path: Path) -> None:
    # Where the counter sits in a register, its moves are the bytecode's edges exactly.
    with analysed(tmp_path, CORPUS / "obf-x86_64/vm.O1") as analysis:
        assert virtual_edges(analysis, name) == VIRTUAL[name][1]


@pytest.mark.parametrize("name", VIRTUAL)
def test_virtual_control_flow_has_the_plain_functions_shape(name: str, tmp_path: Path) -> None:
    # Unoptimised, the counter sits on the stack and moves inside an instruction
    # too, so the graph is finer; every instruction is still reached, and edges
    # less blocks (the count of independent loops and branches) equals the plain
    # function's own.
    with analysed(tmp_path, CORPUS / "obf-x86_64/vm.O0") as analysis:
        edges = virtual_edges(analysis, name)
        reached = {offset for edge in edges for offset in edge}
        assert set(VIRTUAL[name][0]) <= reached
        plain = recover(analysis, analysis.program.function_named(f"plain_{name}").entry)
        assert plain.complete and plain.vpc is None
        assert len(edges) - len(reached) == len(plain.edges) - len(plain.nodes)


def test_without_the_virtual_counter_only_the_interpreter_shows(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "obf-x86_64/vm.O1") as analysis:
        entry = analysis.program.function_named("virt_gcd").entry
        # A plain function has no counter to find.
        assert find_vpc(analysis, analysis.program.function_named("plain_gcd").entry) is None
        blind = recover(analysis, entry)
        sighted = recover(analysis, entry, find_vpc(analysis, entry))
        # The dispatcher is one block then, every instruction's state meets in
        # it, and where it jumps next is no longer known.
        assert not blind.complete and sighted.complete
        assert not blind.virtual() and len(blind.nodes) < len(sighted.nodes)


def test_without_symbolization_a_counted_loop_never_ends(tmp_path: Path) -> None:
    # The loop count is a number, so its test goes one way until it is made an unknown.
    with analysed(tmp_path, CORPUS / "obf-x86_64/vm.O1") as analysis:
        edges = virtual_edges(analysis, "triple", symbolize=False)
        assert (9, 20) not in edges and (18, 9) in edges
