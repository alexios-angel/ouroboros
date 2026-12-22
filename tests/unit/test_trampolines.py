"""Functions that only pass control on: found, followed to the end, and reported.

The fixtures are stubs written out in assembly so that each has one fixed
shape, and a retpoline build. Nothing here is run: each stub is followed in
the bounded emulator.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.support import CORPUS, analysed

from ouroboros.__main__ import main
from ouroboros.analysis.flow import function_containing
from ouroboros.analysis.session import Analysis
from ouroboros.analysis.trampolines import DETOUR, RING, TRAMPOLINE, Hop, classify
from ouroboros.db.schema import MIGRATIONS

STUBS = CORPUS / "tramp-elf-x86_64" / "stubs.O1"
RETPOLINE = CORPUS / "tramp-elf-x86_64" / "retpoline.O1"


def entry_of(analysis: Analysis, name: str) -> int:
    function = analysis.program.function_named(name)
    assert function is not None, name
    return function.entry


def findings(analysis: Analysis, kind: str) -> dict[int, str]:
    rows = analysis.program.execute("SELECT address, detail FROM findings WHERE kind = ?", (kind,))
    return dict(rows.fetchall())


def decompiled(binary: Path, scratch: Path, *options: str) -> str:
    out = scratch / "out.c"
    project = str(scratch / f"{binary.name}.ouro")
    assert main(["decompile", str(binary), "--project", project, "-o", str(out), *options]) == 0
    return out.read_text()


def test_the_table_has_one_migration() -> None:
    assert sum("trampolines" in migration for migration in MIGRATIONS) == 1


@pytest.mark.parametrize(
    ("name", "kind"),
    [("slot_triple", "jump"), ("mov_stub", "computed"), ("push_stub", "pushed")],
)
def test_each_shape_of_stub_is_found(name: str, kind: str, tmp_path: Path) -> None:
    with analysed(tmp_path, STUBS) as analysis:
        triple = entry_of(analysis, "triple")
        assert classify(analysis, entry_of(analysis, name)) == Hop(kind, triple)


def test_a_stub_that_changes_an_argument_is_a_function(tmp_path: Path) -> None:
    with analysed(tmp_path, STUBS) as analysis:
        entry = entry_of(analysis, "shift_stub")
        assert classify(analysis, entry) is None
        assert analysis.program.trampoline_at(entry) is None
        # A real function is not one either.
        assert classify(analysis, entry_of(analysis, "main")) is None


def test_the_final_target_is_stored_in_the_thunk_column(tmp_path: Path) -> None:
    with analysed(tmp_path, STUBS) as analysis:
        program = analysis.program
        triple = entry_of(analysis, "triple")
        for name in ("mov_stub", "push_stub"):
            function = program.function_named(name)
            assert function is not None and function.thunk == "triple"
            hop = program.trampoline_at(function.entry)
            assert hop is not None and hop.final == triple
            assert json.loads(hop.chain) == [function.entry, triple]
            assert program.call_target(function.entry) == triple


def test_a_chain_of_two_is_followed_to_the_end(tmp_path: Path) -> None:
    with analysed(tmp_path, STUBS) as analysis:
        program = analysis.program
        triple, middle = entry_of(analysis, "triple"), entry_of(analysis, "mov_stub")
        # The stub with no name of its own that jumps to `mov_stub`.
        (first,) = (
            entry
            for (entry,) in program.execute(
                "SELECT entry FROM trampolines WHERE target = ?", (middle,)
            )
        )
        hop = program.trampoline_at(first)
        assert hop is not None and hop.kind == "jump"
        assert json.loads(hop.chain) == [first, middle, triple]
        assert hop.final == triple
        function = program.function_at(first)
        assert function is not None and function.thunk == "triple"


def test_a_named_jump_stub_stays_a_function_and_is_reported(tmp_path: Path) -> None:
    with analysed(tmp_path, STUBS) as analysis:
        program = analysis.program
        entry = entry_of(analysis, "slot_triple")
        function = program.function_at(entry)
        assert function is not None and function.thunk is None
        assert program.call_target(entry) == entry
        assert "kept as a function" in findings(analysis, TRAMPOLINE)[entry]


def test_a_ring_is_reported_and_stops(tmp_path: Path) -> None:
    with analysed(tmp_path, STUBS) as analysis:
        program = analysis.program
        a, b = entry_of(analysis, "ring_a"), entry_of(analysis, "ring_b")
        found = findings(analysis, RING)
        assert found == {a: "goes round: ring_a -> ring_b", b: "goes round: ring_b -> ring_a"}
        for entry in (a, b):
            hop = program.trampoline_at(entry)
            function = program.function_at(entry)
            assert hop is not None and hop.final is None
            assert function is not None and function.thunk is None
            assert program.call_target(entry) == entry


def test_a_detour_is_a_finding_with_its_target(tmp_path: Path) -> None:
    with analysed(tmp_path, STUBS) as analysis:
        program = analysis.program
        entry = entry_of(analysis, "detoured")
        landing = program.symbol_named("landing")
        assert landing is not None
        segment = program.segment_at(landing.address)
        assert segment is not None and segment.writable
        assert findings(analysis, DETOUR) == {entry: f"starts with a jump to {landing.address:#x}"}
        assert classify(analysis, entry) == Hop("detour", landing.address)
        function = program.function_at(entry)
        assert function is not None and function.thunk is None


def test_a_retpoline_is_a_jump_through_the_callers_register(tmp_path: Path) -> None:
    with analysed(tmp_path, RETPOLINE) as analysis:
        program = analysis.program
        entry = entry_of(analysis, "__x86_indirect_thunk_rax")
        assert classify(analysis, entry) == Hop("retpoline", None, "RAX")
        hop = program.trampoline_at(entry)
        assert hop is not None and (hop.final, hop.register) == (None, "RAX")
        assert findings(analysis, TRAMPOLINE)[entry] == "retpoline: passes control on through RAX"


def test_the_code_after_a_call_of_a_retpoline_is_kept(tmp_path: Path) -> None:
    with analysed(tmp_path, RETPOLINE) as analysis:
        program = analysis.program
        entry = entry_of(analysis, "__x86_indirect_thunk_rax")
        for name in ("__x86_indirect_thunk_rax", "apply", "main"):
            function = program.function_named(name)
            assert function is not None and not function.noreturn, name
        # The piece of itself a retpoline calls is no function.
        (inside,) = [xref.target for xref in program.xrefs_from(entry) if xref.kind == "call"]
        assert program.function_at(inside) is None
        assert function_containing(analysis, inside) == entry
    assert "(uint32_t)local_1 + 1" in decompiled(RETPOLINE, tmp_path)


def test_a_call_of_memory_nobody_took_for_a_function_goes_through_its_address(
    tmp_path: Path,
) -> None:
    text = decompiled(STUBS, tmp_path)
    assert "uint8_t landing[16];" in text
    assert "((uint64_t (*)(void))landing)();" in text


def test_a_call_of_a_trampoline_prints_as_a_call_of_its_target(tmp_path: Path) -> None:
    text = decompiled(STUBS, tmp_path)
    body = text[text.index(" main(") :]
    # Three stubs and the chain end at `triple`, one at `square`.
    assert body.count("= triple(param_1);") == 3
    assert body.count("= square(param_1);") == 1
    assert "= slot_triple(param_1);" in body and "= shift_stub(" in body
    for hidden in ("mov_stub", "push_stub"):
        assert hidden not in text


def test_a_call_of_a_retpoline_prints_as_a_call_through_the_pointer(tmp_path: Path) -> None:
    text = decompiled(RETPOLINE, tmp_path)
    assert "((uint64_t (*)(uint64_t))param_1)((uint64_t)param_2);" in text
    assert "__x86_indirect_thunk_rax" not in text


def test_thunks_are_printed_one_line_each_when_asked(tmp_path: Path) -> None:
    text = decompiled(STUBS, tmp_path, "--thunks")
    lines = [line for line in text.splitlines() if " trampoline at " in line]
    lines += [
        line
        for line in decompiled(RETPOLINE, tmp_path, "--thunks").splitlines()
        if " trampoline at " in line
    ]
    # Each is a comment: what is called is where they go.
    assert all(line.startswith("/* ") and line.endswith(" */") for line in lines)
    said = {
        line[3:-3].partition(" trampoline at ")[0] + line[3:-3].partition(":")[2] for line in lines
    }
    assert {
        "computed void mov_stub(void) { triple(); }",
        "pushed void push_stub(void) { triple(); }",
        "import extern __printf_chk();",
        "retpoline void __x86_indirect_thunk_rax(void) { (*RAX)(); }",
    } <= said


def test_a_plain_program_hides_nothing_new(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.O2") as analysis:
        program = analysis.program
        seen_through = program.execute(
            "SELECT count(*) FROM trampolines WHERE kind != 'import' AND final IS NOT NULL"
        ).fetchone()
        assert seen_through == (0,)
        imports = {name for _, name, _ in program.imports()}
        assert {f.thunk for f in program.functions() if f.thunk} <= imports
