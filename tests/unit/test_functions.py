"""Functions as a script for Ghidra makes and reads them (`api/flat.py`, `api/ghidra/objects.py`):
what Ghidra's own goldens cannot show, as no script of Ghidra's can make it happen."""

from __future__ import annotations

from pathlib import Path

from tests.support import CORPUS, DATA_BASE

from ouroboros.api.flat import FlatProgramAPI
from ouroboros.api.ghidra.functions import Function
from ouroboros.api.ghidra.program import Program
from ouroboros.api.ghidra.symbols import SourceType
from ouroboros.loaders.common import load_binary


def loaded(folder: Path, code: bytes) -> Path:
    """`code` loaded raw at `DATA_BASE` as x86-64."""
    binary = folder / "code.bin"
    binary.write_bytes(code)
    project = folder / "code.ouro"
    options: dict[str, str | int] = {"language": "x86:LE:64:default", "base": DATA_BASE}
    load_binary(binary, project, "raw", options).close()
    return project


def function(api: FlatProgramAPI, address: int) -> Function:
    """The function at `address` as a script for Ghidra sees it."""
    found = api.getFunctionAt(address)
    assert found is not None
    return Function(found, Program(api.currentProgram))


# At 0, `jmp rax`; at 8 and at 0x10, `mov eax, n; ret`; at 0x18, `call 8`; at 0x20, `call rax`.
JUMPS = bytes.fromhex(
    "ffe0cccccccccccc b801000000c3cccc b802000000c3cccc e8ebffffffcccccc ffd0cccccccccccc"
)


def test_a_computed_jump_with_one_target_is_a_thunk_and_with_two_is_not(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path, JUMPS)) as api:
        for offset in (0, 8, 0x10):
            assert api.disassemble(DATA_BASE + offset)
        api.createFunction(DATA_BASE + 8, "one")
        api.createFunction(DATA_BASE + 0x10, "two")
        # Where a computed jump goes is what references say, as in Ghidra.
        api.createMemoryReference(DATA_BASE, DATA_BASE + 8, "jump")
        api.createFunction(DATA_BASE)
        jump = function(api, DATA_BASE)
        assert jump.isThunk() and jump.getName() == "one"
        api.createMemoryReference(DATA_BASE, DATA_BASE + 0x10, "jump")
        assert not jump.isThunk() and jump.getName() == f"FUN_{DATA_BASE:08x}"


def test_a_call_that_does_not_come_back_passes_control_on(tmp_path: Path):
    with FlatProgramAPI(loaded(tmp_path, JUMPS)) as api:
        for offset in (0x18, 0x20):
            assert api.disassemble(DATA_BASE + offset)
        api.createMemoryReference(DATA_BASE + 0x20, DATA_BASE + 8, "call")
        # A call comes back, so it is no thunk.
        assert api.passes_to(DATA_BASE + 0x18) is None
        assert api.passes_to(DATA_BASE + 0x20) is None
        # No x86 instruction calls and does not come back, as some processors' do; rows say
        # these two do.
        api.program.execute(
            "UPDATE instructions SET fallthrough = 0 WHERE address IN (?, ?)",
            (DATA_BASE + 0x18, DATA_BASE + 0x20),
        )
        assert api.passes_to(DATA_BASE + 0x18) == DATA_BASE + 8
        assert api.passes_to(DATA_BASE + 0x20) == DATA_BASE + 8


def test_control_passes_where_a_jump_goes_and_only_if_it_is_taken(tmp_path: Path):
    # At 0, `jmp 8`; at 8, `jmp 0x10`; at 0x10, `mov eax, 1; ret`.
    code = bytes.fromhex("e903000000cccccc e903000000cccccc b801000000c3")
    with FlatProgramAPI(loaded(tmp_path, code)) as api:
        assert api.disassemble(DATA_BASE)
        # The tail call the analysis notes from the start of a chain of trampolines to its end
        # is not where the first jump goes.
        api.program.add_xref(DATA_BASE, DATA_BASE + 0x10, "tailcall")
        assert api.passes_to(DATA_BASE) == DATA_BASE + 8
        # No x86 jump that goes to one place is conditional, as some processors' are; a row
        # says this one is, and a jump that may not be taken passes control on nowhere.
        api.program.execute("UPDATE instructions SET flow = 'bj' WHERE address = ?", (DATA_BASE,))
        assert api.passes_to(DATA_BASE) is None


def test_a_function_taken_away_takes_every_thunk_of_it(tmp_path: Path):
    # At 0, `mov eax, 1; ret`; at 8 and at 0x10, `jmp 0`.
    code = bytes.fromhex("b801000000c3cccc e9f3ffffffcccccc e9ebffffff")
    with FlatProgramAPI(loaded(tmp_path, code)) as api:
        for offset in (0, 8, 0x10):
            assert api.disassemble(DATA_BASE + offset)
        api.createFunction(DATA_BASE, "helper")
        api.createFunction(DATA_BASE + 8)
        api.createFunction(DATA_BASE + 0x10)
        # Every thunk of it goes too. Ghidra 12.2 takes only the first it finds, though its
        # code says it means to take them all.
        api.removeFunction(api.getFunctionAt(DATA_BASE))
        assert api.getFunctionAt(DATA_BASE) is None
        assert api.getFunctionAt(DATA_BASE + 8) is None
        assert api.getFunctionAt(DATA_BASE + 0x10) is None


def test_a_ring_of_jumps_is_named_and_followed_to_an_end(tmp_path: Path):
    # At 0, a jump to 8; at 8, a jump to 0.
    with FlatProgramAPI(loaded(tmp_path, bytes.fromhex("e903000000cccccc e9f3ffffff"))) as api:
        assert api.disassemble(DATA_BASE)
        api.createFunction(DATA_BASE)
        first, second = function(api, DATA_BASE), function(api, DATA_BASE + 8)
        assert first.getName() == f"thunk_FUN_{DATA_BASE + 8:08x}"
        assert second.getName() == f"thunk_FUN_{DATA_BASE:08x}"
        assert first.getThunkedFunction(True) == second
        assert second.getThunkedFunction(True) == first


def test_a_thunk_ouros_analysis_named_is_one_by_that_name(tmp_path: Path):
    code = bytes.fromhex("b801000000c3cccc b802000000c3")
    with FlatProgramAPI(loaded(tmp_path, code)) as api:
        for offset in (0, 8):
            assert api.disassemble(DATA_BASE + offset)
        api.createFunction(DATA_BASE, "target")
        api.createFunction(DATA_BASE + 8, "puts")
        # A trampoline made of more than a jump, and an import stub, which goes by the name of
        # the import it reaches and is no thunk of itself.
        api.program.set_function(DATA_BASE + 8, thunk="target")
        api.program.commit()
        trampoline = function(api, DATA_BASE + 8)
        assert trampoline.isThunk() and trampoline.getThunkedFunction(False) == function(
            api, DATA_BASE
        )
        api.program.set_function(DATA_BASE + 8, thunk="puts")
        api.program.commit()
        assert trampoline.isThunk() and trampoline.getThunkedFunction(False) is None


def test_a_call_a_script_decoded_becomes_a_function_when_the_analysis_runs(tmp_path: Path):
    # At 0, `call 8; ret`; at 8, `mov eax, 1; ret`.
    with FlatProgramAPI(loaded(tmp_path, bytes.fromhex("e803000000c3cccc b801000000c3"))) as api:
        assert api.disassemble(DATA_BASE)
        assert api.getInstructionAt(DATA_BASE + 8) is not None
        assert api.getFunctionAt(DATA_BASE + 8) is None
        api.analyzeChanges()
        called = api.getFunctionAt(DATA_BASE + 8)
        # It is analysed too, so its body is known.
        assert called is not None and api.getFunctionContaining(DATA_BASE + 0xD) == called


def test_a_java_method_is_taken_away_without_asking_a_processor(tmp_path: Path):
    project = tmp_path / "shapes.ouro"
    load_binary(CORPUS / "bytecode" / "Shapes.class", project).close()
    with FlatProgramAPI(project) as api:
        gcd = api.getFunction("Shapes.gcd")
        assert gcd is not None
        api.removeFunction(gcd)
        assert api.getFunction("Shapes.gcd") is None
        assert api.getFunction("Shapes.main") is not None


def test_a_function_is_one_thing_of_one_program_whatever_its_name(tmp_path: Path):
    # In Ghidra a function is one object of its program: it equals only itself, and a set
    # that holds it still does after it is renamed.
    code = bytes.fromhex("b801000000c3")
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    with (
        FlatProgramAPI(loaded(tmp_path / "one", code)) as one,
        FlatProgramAPI(loaded(tmp_path / "two", code)) as two,
    ):
        for api in (one, two):
            assert api.disassemble(DATA_BASE)
            api.createFunction(DATA_BASE)
        mine = function(one, DATA_BASE)
        assert mine == function(one, DATA_BASE) and mine != function(two, DATA_BASE)
        seen = {mine}
        mine.setName("renamed", SourceType.USER_DEFINED)
        assert mine in seen and mine != "renamed"
