import gzip
import json
from collections.abc import Iterator
from contextlib import closing, contextmanager
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ouroboros.abi.profiles import conventions, profile_for
from ouroboros.analysis import flow
from ouroboros.analysis.disassembler import Disassembler, data_references, flow_of
from ouroboros.analysis.objects import object_at
from ouroboros.analysis.patterns import byte_pattern, function_starts, read_pattern
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.emulation.vm import BUDGET, STOPPED, VM
from ouroboros.loaders.common import load_binary
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.sleigh.decoder import DecodeError
from ouroboros.sleigh.language import Language
from ouroboros.sleigh.types import Varnode

CORPUS = Path(__file__).resolve().parents[1] / "corpus"
X64 = "x86:LE:64:default"
BINARIES = ["basic.O0", "basic.O2", "data.O0", "data.O2", "wide.O0", "wide.O2"]


@contextmanager
def analysed(
    tmp_path: Path, binary: Path, limit: int | None = None, **options: str | int
) -> Iterator[Analysis]:
    project = tmp_path / "p.ouro"
    if not project.exists():
        load_binary(binary, project, options=options or None).close()
    with ProgramDB(project, binary) as program:
        analysis = Analysis(program)
        try:
            Scheduler(analysis).run(limit)
            yield analysis
        finally:
            analysis.close()


def code(tmp_path: Path, data: bytes) -> Path:
    path = tmp_path / "code.bin"
    path.write_bytes(data)
    return path


def golden(name: str) -> dict[int, str]:
    path = CORPUS / "golden" / "pcode" / f"elf-x86_64.{name}.jsonl.gz"
    with gzip.open(path, "rt") as lines:
        return {row["a"]: row["t"] for row in map(json.loads, lines)}


def test_pattern_notation() -> None:
    pattern = byte_pattern("0x4883c4 ....1000 0xc3")
    assert pattern.size == 5 and pattern.at(b"\x48\x83\xc4\x18\xc3", 0)
    assert not pattern.at(b"\x48\x83\xc4\x19\xc3", 0), "the low bits are fixed"
    assert byte_pattern("0xe9........").at(b"\xe9\n\x00\xff\x01", 0)
    assert list(pattern.offsets(b"\x00\x48\x83\xc4\x18\xc3\x48\x83\xc4\x28\xc3")) == [1, 6]
    assert list(byte_pattern("....0101").offsets(b"\x05\x06\x15")) == [0, 2], "no fixed byte"
    with pytest.raises(ValueError, match="byte pattern"):
        byte_pattern("0x4")
    with pytest.raises(ValueError, match="byte pattern"):
        byte_pattern("0x48 zz")
    # A star says where the start is; what stands before it has to precede it.
    lead, start = read_pattern("0x909090 * 0x4883ec")
    assert lead is not None and lead.size == 3 and start.at(b"\x48\x83\xec", 0)


def test_function_start_needs_what_comes_before() -> None:
    starts = function_starts(X64, "gcc")
    # The files are read once for a language and compiler.
    assert function_starts(X64, "gcc") is starts
    assert function_starts(X64, "default") is not starts
    prologue = bytes.fromhex("554889e5")
    assert starts.find(b"\xc3\x90" + prologue + bytes(8)) == [2]
    unknown = b"\x01\x02" + prologue + bytes(8)
    assert starts.find(unknown) == [], "not after a return or padding"
    assert starts.find(unknown, 0, lambda at: True) == [2], "but fine after known code"


@pytest.mark.parametrize("name", BINARIES)
def test_instructions_found_are_the_ones_ghidra_finds(tmp_path: Path, name: str) -> None:
    expected = golden(name)
    with analysed(tmp_path, CORPUS / "elf-x86_64" / name) as analysis:
        found = {row.address: row.text for row in analysis.program.instructions()}
        assert Scheduler(analysis).pending() == 0
    assert set(found) <= set(expected), "nothing decoded that is not code"
    # Ghidra also decodes the padding after a stub's jump, which nothing reaches.
    missing = {expected[address].split()[0] for address in set(expected) - set(found)}
    assert missing <= {"NOP"}
    assert len(found) > 200


def test_switch_cases_are_reached_through_the_jump_table(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.O0") as analysis:
        program = analysis.program
        classify = program.function_named("classify")
        assert classify is not None
        (jump,) = [
            row.address
            for row in program.instructions(classify.entry, classify.entry + 0x200)
            if "J" in row.flow
        ]
        targets = {x.target for x in program.xrefs_from(jump)}
        assert len(targets) >= 4
        assert all(program.instruction_at(target) is not None for target in targets)


def test_functions_know_what_they_are(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.O0") as analysis:
        program = analysis.program
        entry = program.function_at(program.meta("entry"))
        assert entry is not None and entry.noreturn, "it ends in a call that does not come back"
        main = program.function_named("main")
        assert main is not None and not main.noreturn
        assert "printf" in {function.thunk for function in program.functions()}
        assert any("%" in text for _, _, text in program.strings())


@pytest.mark.parametrize("near", [1, 2, 3])
def test_a_function_read_in_pieces_is_the_function_read_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, near: int
) -> None:
    binary = CORPUS / "elf-x86_64" / "data.O0"

    def found(folder: Path) -> tuple[list[tuple[int, ...]], ...]:
        folder.mkdir()
        with analysed(folder, binary) as analysis:
            program = analysis.program
            return (
                program.execute("SELECT * FROM blocks ORDER BY start, function").fetchall(),
                program.execute("SELECT * FROM xrefs ORDER BY source, target, kind").fetchall(),
                [(f.entry, f.noreturn) for f in program.functions()],
            )

    whole = found(tmp_path / "whole")
    # Only the first few instructions of a function are read at once; the rest one by one.
    monkeypatch.setattr(flow, "NEAR", near)
    assert found(tmp_path / "pieces") == whole


def test_a_call_just_past_what_was_read_at_once_is_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # push rbx; call 0x100b; pop rbx; ret; then at 0x100b a jump to itself.
    data = bytes.fromhex("53 e805000000 5b c3 909090 ebfe")
    monkeypatch.setattr(flow, "NEAR", 1)
    with analysed(tmp_path, code(tmp_path, data), language=X64, base=0x1000) as analysis:
        program = analysis.program
        callee = program.function_at(0x100B)
        assert callee is not None and callee.noreturn
        caller = program.function_at(0x1000)
        assert caller is not None and caller.noreturn, "it calls what never comes back"


def test_what_leads_below_zero_is_no_part_of_the_program(tmp_path: Path) -> None:
    # A call and a jump, each 2 GiB down, so that they come to the highest addresses.
    data = bytes.fromhex("e800000080 e900000080")
    with analysed(tmp_path, code(tmp_path, data), language=X64, base=0x1000) as analysis:
        program = analysis.program
        assert [row.address for row in program.instructions()] == [0x1000, 0x1005]
        noted = {xref.target for xref in program.xrefs_within(0x1000, 0x100A)}
        assert noted == {0x1005}, "only where the call comes back to"
        found = {detail for address, _, detail in program.findings() if address == 0x1000}
        assert "calls 0xffffffff80001005, where the file maps nothing" in found
        assert "0xffffffff80001005)()" in PassPipeline().decompile(analysis, 0x1000)


def test_an_instruction_decoded_again_has_what_changed_since(tmp_path: Path) -> None:
    # mov rbx, rax; then no-ops.
    binary = code(tmp_path, bytes.fromhex("4889c3") + b"\x90" * 13)
    project = tmp_path / "p.ouro"
    load_binary(binary, project, options={"language": X64, "base": 0x1000}).close()
    with ProgramDB(project, binary) as program:
        analysis = Analysis(program)
        try:

            def length(address: int = 0x1000) -> int:
                return analysis.pcode(address)[0]

            assert (length(), length(0x1001)) == (3, 2)
            program.add_patch(0x1000, b"\x90")
            assert length() == 1, "a patch"
            program.rollback()
            assert length() == 3, "a patch taken back"
            program.add_recovered(0x1000, b"\x90", 0, 0)
            assert length() == 1, "code the program unpacked"
            program.rollback()
            # A segment from the next byte on, over the first: no-ops from there.
            assert length(0x1001) == 2
            program.add_segment("over", 0x1001, 15, 3, 13)
            assert (length(), length(0x1001)) == (3, 1), "a segment"
            program.rollback()
            assert length(0x1001) == 2
            # In 32-bit mode the first byte is an instruction of its own.
            assert length() == 3
            for name, value in (("longMode", 0), ("addrsize", 1), ("opsize", 1)):
                analysis.contexts.set(0x1000, *analysis.language.context_mask(name, value))
            assert length() == 1, "another mode"
        finally:
            analysis.close()


def test_a_run_of_decoding_stops_where_an_earlier_one_began(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = code(tmp_path, bytes.fromhex("909090c3"))
    project = tmp_path / "p.ouro"
    load_binary(binary, project, options={"language": X64, "base": 0x1000}).close()
    with ProgramDB(project, binary) as program:
        analysis = Analysis(program)
        try:
            Disassembler().run(analysis, 0x1002)
            decoded: list[int] = []
            decode = Analysis.decode

            def counted(self: Analysis, address: int) -> object:
                decoded.append(address)
                return decode(self, address)

            monkeypatch.setattr(Analysis, "decode", counted)
            Disassembler().run(analysis, 0x1000)
            assert decoded == [0x1000, 0x1001], "what was decoded is not decoded again"
            assert [row.address for row in program.instructions()] == [
                0x1000, 0x1001, 0x1002, 0x1003
            ]  # fmt: skip
        finally:
            analysis.close()


def test_each_kind_of_flow_and_what_is_data(tmp_path: Path) -> None:
    # mov [0x1010], eax; call rax; call [0x100e]; jmp rax; ret; call 0x1010
    data = bytes.fromhex("89050a000000 ffd0 ff1500000000 ffe0 c3 e8faffffff")
    binary = code(tmp_path, data + bytes(16))
    project = tmp_path / "p.ouro"
    load_binary(binary, project, options={"language": X64, "base": 0x1000}).close()
    with ProgramDB(project, binary) as program:
        analysis = Analysis(program)
        try:
            ram = analysis.language.default_space.index
            flows, references = [], {}
            for address in (0x1000, 0x1006, 0x1008, 0x100E, 0x1010, 0x1011):
                ops = analysis.pcode(address)[1]
                flow = flow_of(ops, ram)
                flows.append((flow.kind, flow.fallthrough))
                references[address] = data_references(ops, analysis)
            assert flows == [
                ("", True), ("C", True), ("C", True), ("J", False), ("r", False), ("c", True)
            ]  # fmt: skip
            assert references[0x1000] == {0x1010}, "a value written straight to an address"
            assert 0x1010 not in references[0x1011], "where a call goes is not data"
        finally:
            analysis.close()


def test_stopped_analysis_carries_on_where_it_was(tmp_path: Path) -> None:
    binary = CORPUS / "elf-x86_64" / "data.O2"
    (tmp_path / "whole").mkdir()
    with analysed(tmp_path / "whole", binary) as analysis:
        whole = [(row.address, row.text) for row in analysis.program.instructions()]
        functions = [(f.entry, f.name, f.noreturn) for f in analysis.program.functions()]
    with analysed(tmp_path, binary, limit=25) as analysis:
        assert Scheduler(analysis).pending() > 0
        assert len(list(analysis.program.instructions())) < len(whole)
    with analysed(tmp_path, binary) as analysis:
        program = analysis.program
        assert [(row.address, row.text) for row in program.instructions()] == whole
        assert [(f.entry, f.name, f.noreturn) for f in program.functions()] == functions


def test_functions_are_found_without_symbols(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.stripped") as analysis:
        program = analysis.program
        names = {function.name for function in program.functions()}
        assert {"main", "_init", "deregister_tm_clones", "frame_dummy"} <= names
        main = program.function_named("main")
        assert main is not None and program.instruction_at(main.entry) is not None


# mov eax, 60; xor edi, edi; syscall; ret
EXIT = bytes.fromhex("b83c000000 31ff 0f05 c3")


def test_raw_system_call_is_named(tmp_path: Path) -> None:
    options = {"language": X64, "base": 0x1000, "os": "linux", "compiler": "gcc"}
    with analysed(tmp_path, code(tmp_path, EXIT), **options) as analysis:
        assert analysis.abi is not None and analysis.abi.name == "sysv-amd64"
        assert analysis.program.comment_at(0x1007, "syscall") == "exit (60)"


def test_machine_runs_copies_and_stops(tmp_path: Path) -> None:
    # The same, then a jump to itself.
    data = EXIT[:-1] + b"\xeb\xfe"
    with analysed(tmp_path, code(tmp_path, data), language=X64, base=0x1000) as analysis:
        vm = VM(analysis)
        seen: list[int] = []
        vm.pre.append(lambda machine, address: seen.append(address))
        assert vm.run(0x1000, {0x1007}) == STOPPED
        assert (vm.pc, vm.get_register("RAX"), vm.get_register("EDI")) == (0x1007, 60, 0)
        assert seen == [0x1000, 0x1005], "the hook runs before each instruction that runs"
        assert vm.get_register("RBX") is None, "never set, so not known"

        child = vm.fork()
        child.set_register("RAX", 1)
        child.write_memory(0x9000, 4, 0x11223344)
        assert (vm.get_register("RAX"), child.get_register("RAX")) == (60, 1)
        assert vm.read_memory(0x9000, 4) is None
        assert child.read_memory(0x9001, 2) == 0x2233
        assert child.read_memory(0x1000, 2) is None, "a raw file's bytes may change as it runs"
        child.trust_writable = True
        assert child.read_memory(0x1000, 2) == 0x3CB8, "the program's own bytes"

        vm.pre.clear()
        vm.budget = 200
        assert vm.run(0x1009) == BUDGET


def test_calling_conventions_come_from_the_compiler_spec() -> None:
    language = Language(X64)
    try:
        gcc = conventions(language, "gcc")
        assert gcc.stack_pointer == "RSP"
        assert gcc.default.integer_arguments == ("RDI", "RSI", "RDX", "RCX", "R8", "R9")
        assert (gcc.default.integer_result, gcc.default.second_result) == ("RAX", "RDX")
        assert "RBX" in gcc.default.unaffected and "RBX" not in gcc.default.killed_by_call
        windows = conventions(language, "windows")
        assert windows.default.integer_arguments == ("RCX", "RDX", "R8", "R9")
        assert windows.default.stack_arguments == 40 and windows.default.second_result is None
        assert "__chkstk" in windows.call_fixups["alloca_probe"]
        # The processor's own file says that string instructions go upwards.
        assert gcc.entered == windows.entered == {"DF": 0}
    finally:
        language.close()
    arm = Language("AARCH64:LE:64:v8A")
    try:
        found = conventions(arm, "default")
        assert (found.default.second_result, found.entered) == ("x1", {})
    finally:
        arm.close()
    # On 32-bit x86 the first register is one piece of a pair.
    small = Language("x86:LE:32:default")
    try:
        assert conventions(small, "gcc").default.second_result == "EDX"
    finally:
        small.close()


@pytest.mark.parametrize(
    ("first", "wanted"),
    [
        ("", "abort"),
        ("bf 05000000", None),  # mov edi, 5
        ("31ff", None),  # xor edi, edi
        ("b8 05000000", "abort"),  # mov eax, 5: no argument
        ("48893d 00200000", None),  # mov [rip + 0x2000], rdi
    ],
)
def test_a_stub_that_sets_an_argument_first_is_a_function(
    tmp_path: Path, first: str, wanted: str | None
) -> None:
    options: dict[str, str | int] = {"language": X64, "base": 0x1000, "compiler": "gcc"}
    data = bytes.fromhex(first) + bytes.fromhex("ff25 f2ff0000")  # jmp qword ptr [rip + 0xfff2]
    binary = code(tmp_path, data)
    load_binary(binary, tmp_path / "stub.ouro", options=options).close()
    with ProgramDB(tmp_path / "stub.ouro", binary) as program:
        program.add_import(0x1000 + len(data) + 0xFFF2, "abort")
        analysis = Analysis(program)
        try:
            assert flow.thunk_target(analysis, 0x1000) == wanted
        finally:
            analysis.close()


def test_an_import_is_looked_for_where_one_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options: dict[str, str | int] = {"language": X64, "base": 0x1000, "compiler": "gcc"}
    binary = code(tmp_path, bytes.fromhex("ff25 fa0f0000"))  # jmp qword ptr [rip + 0xffa]
    load_binary(binary, tmp_path / "p.ouro", options=options).close()
    with ProgramDB(tmp_path / "p.ouro", binary) as program, closing(Analysis(program)) as analysis:
        program.add_import(0x2000, "atoi")
        monkeypatch.setattr(ProgramDB, "imports", lambda _: pytest.fail("there can be many"))
        assert flow.thunk_target(analysis, 0x1000) == "atoi"
        vm = flow.ImportVM(analysis)
        vm.write_memory(0x2000, 8, 7)
        assert vm.read_memory(0x2000, 8) == 7, "what was put there since"


@pytest.mark.parametrize("named", [False, True])
def test_a_function_that_only_jumps_to_an_import_keeps_a_name_of_its_own(
    tmp_path: Path, named: bool
) -> None:
    options: dict[str, str | int] = {"language": X64, "base": 0x1000, "compiler": "gcc"}
    binary = code(tmp_path, bytes.fromhex("ff25 fa0f0000"))  # jmp qword ptr [rip + 0xffa]
    load_binary(binary, tmp_path / "p.ouro", options=options).close()
    with ProgramDB(tmp_path / "p.ouro", binary) as program:
        program.add_import(0x2000, "atoi")
        program.add_function(0x1000, "z")
        if named:
            program.add_symbol(0x1000, "z", "function")
    with analysed(tmp_path, binary) as analysis:
        function = analysis.program.function_at(0x1000)
        assert function is not None and function.name == ("z" if named else "atoi")


def test_profile_follows_the_target_not_the_host() -> None:
    linux = profile_for(X64, "linux")
    windows = profile_for(X64, "windows")
    assert linux is not None and windows is not None
    assert (linux.name, linux.compiler, linux.syscall_name(1)) == ("sysv-amd64", "gcc", "write")
    assert (windows.name, windows.compiler) == ("windows-x64", "windows")
    arm = profile_for("AARCH64:LE:64:v8A", "macos")
    assert arm is not None and arm.syscall_number == "x16"
    assert profile_for(X64, "plan9") is None


READ, TAKEN, GARBLED, CALLED = range(4)
AN_OBJECT, A_FUNCTION, A_MARKER = ("table", "object"), ("f", "function"), ("$d", "marker")
# What a program of the addresses 0xFC0 to 0x10C0 knows of them, as symbols with the bytes each
# is long and as references with how each is made, and where its objects then begin.
LAYOUTS: dict[str, tuple[dict[int, tuple[Any, int]], dict[int, int], list[int]]] = {
    "nothing known": ({}, {}, [0xFC0]),
    "a symbol with a size": ({0x1010: (AN_OBJECT, 0x20)}, {}, [0xFC0, 0x1010, 0x1030]),
    "one with none runs on": ({0x1010: (AN_OBJECT, 0)}, {}, [0xFC0, 0x1010]),
    "a symbol ends what is before it": (
        {0x1010: (AN_OBJECT, 0), 0x1040: (AN_OBJECT, 0)}, {}, [0xFC0, 0x1010, 0x1040],
    ),
    "a function holds no data": ({0xFC0: (A_FUNCTION, 0x80)}, {0x1010: READ}, [0xFC0, 0x1010]),
    "a function's address taken": (
        {0xFC0: (A_FUNCTION, 0x80)}, {0xFC0: TAKEN, 0x1010: READ}, [0xFC0, 0x1010],
    ),
    "a marker is no name": ({0x1010: (A_MARKER, 0)}, {}, [0xFC0]),
    "a marker in a symbol's bytes": (
        {0x1010: (AN_OBJECT, 0x20), 0x1018: (A_MARKER, 0)}, {}, [0xFC0, 0x1010, 0x1030],
    ),
    "each address read": ({}, {0x1010: READ, 0x1014: READ}, [0xFC0, 0x1010, 0x1014]),
    "an array walked": (
        {}, {0x1010: TAKEN, 0x1014: READ, 0x1018: READ, 0x1040: TAKEN}, [0xFC0, 0x1010, 0x1040],
    ),
    "the first walked too": ({}, {0xFC0: TAKEN, 0x1014: READ}, [0xFC0]),
    "code that reads as nothing": ({}, {0x1010: GARBLED, 0x1014: READ}, [0xFC0, 0x1010]),
    "a call is no reference to data": ({}, {0x1010: CALLED, 0x1014: READ}, [0xFC0, 0x1010, 0x1014]),
    "a page's start": ({}, {0x1000: READ, 0x1010: READ}, [0xFC0, 0x1000, 0x1010]),
    "half of an address in two steps": ({}, {0x1000: READ, 0x1010: READ}, [0xFC0, 0x1010]),
}  # fmt: skip


def put_in(program: ProgramDB, symbols: dict[int, tuple[Any, int]], made: dict[int, int]) -> None:
    program.add_segment("data", 0xFC0, 0x100, 0, 0)
    for address, ((name, kind), size) in symbols.items():
        program.add_symbol(address, name, kind, size)
        if kind == "function":
            program.add_function(address, name)
    for address, how in made.items():
        # The code is of no matter here, so each reference is made from where it leads.
        program.add_xref(address, address, "call" if how == CALLED else "data")


@pytest.mark.parametrize("writable", [False, True])
def test_a_text_that_ends_another_begins_no_object(writable: bool, tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "p.ouro") as program:
        program.set_meta("language", X64)
        program.add_segment("data", 0x1000, 0x40, 0, 0, writable=writable)
        program.add_patch(0x1000, b"\0\0\0\0i%s1G0\0%d\0")
        for address in (0x1004, 0x1007, 0x100B):
            program.add_xref(address, address, "data")
        ram = SimpleNamespace(default_space=SimpleNamespace(index=1))
        taken = (4, [(1, None, (Varnode(0, at, 8),)) for at in (0x1004, 0x1007, 0x100B)])
        analysis: Any = SimpleNamespace(
            program=program, laid_out={}, language=ram, pcode=lambda _: taken
        )
        found = {object_at(analysis, address) for address in range(0x1000, 0x1040)}
        starts = sorted(whole.address for whole in found if whole is not None)
        assert starts == [0x1000, 0x1004, *([0x1007] if writable else []), 0x100B]


@pytest.mark.parametrize("case", LAYOUTS)
def test_an_object_runs_to_the_next_thing_the_file_or_the_code_knows(
    case: str, tmp_path: Path
) -> None:
    symbols, made, wanted = LAYOUTS[case]

    def pcode(source: int) -> tuple[int, list[tuple[int, None, tuple[Varnode, ...]]]]:
        if made[source] == GARBLED:
            raise DecodeError("no instruction")
        place = Varnode(1 if made[source] == READ else 0, source, 8)
        return 4, [(1, None, (place, Varnode(0, 4, 8)))]

    with ProgramDB(tmp_path / "p.ouro") as program:
        program.set_meta("language", "AARCH64:LE:64:v8A" if "two steps" in case else X64)
        put_in(program, symbols, made)
        ram = SimpleNamespace(default_space=SimpleNamespace(index=1))
        analysis: Any = SimpleNamespace(program=program, laid_out={}, language=ram, pcode=pcode)
        found = {object_at(analysis, address) for address in range(0xFC0, 0x10C0)}
        ends = sorted((whole.address, whole.stop) for whole in found if whole is not None)
        assert ends == list(pairwise([*wanted, 0x10C0]))


# Programs whose data is laid out in every way there is: named by symbols, by the code alone,
# and by code that makes an address in two steps.
LAID_OUT = [
    "elf-x86_64/data.O0",
    "elf-x86_64/basic.stripped",
    "elf-aarch64/data.O1",
    "libs-elf-x86_64/levels.O1",
]


def lie_end_to_end(analysis: Analysis, start: int, stop: int) -> None:
    """Every address from `start` to `stop` is in one object, and none is between two."""
    while start < stop:
        whole = object_at(analysis, start)
        assert whole is not None and whole.address == start and whole.size > 0
        within = range(start, whole.stop, max(1, whole.size // 7))
        assert {object_at(analysis, address) for address in within} == {whole}
        start = whole.stop


@pytest.mark.parametrize("name", LAID_OUT)
def test_every_address_is_in_one_object(name: str, tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / name) as analysis:
        program = analysis.program
        for segment in program.segments():
            lie_end_to_end(analysis, segment.start, segment.stop)
        for symbol in [s for s in program.symbols() if s.kind == "object" and s.size]:
            whole = object_at(analysis, symbol.address)
            assert whole is not None and symbol.size and whole.size >= symbol.size
        assert object_at(analysis, 0) is None
