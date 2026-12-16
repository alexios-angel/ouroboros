import gzip
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from ouroboros.abi.profiles import conventions, profile_for
from ouroboros.analysis.patterns import byte_pattern, function_starts, read_pattern
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.emulation.vm import BUDGET, STOPPED, VM
from ouroboros.loaders.common import load_binary
from ouroboros.sleigh.language import Language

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
        assert gcc.default.integer_result == "RAX"
        assert "RBX" in gcc.default.unaffected and "RBX" not in gcc.default.killed_by_call
        windows = conventions(language, "windows")
        assert windows.default.integer_arguments == ("RCX", "RDX", "R8", "R9")
        assert windows.default.stack_arguments == 40
        assert "__chkstk" in windows.call_fixups["alloca_probe"]
    finally:
        language.close()


def test_profile_follows_the_target_not_the_host() -> None:
    linux = profile_for(X64, "linux")
    windows = profile_for(X64, "windows")
    assert linux is not None and windows is not None
    assert (linux.name, linux.compiler, linux.syscall_name(1)) == ("sysv-amd64", "gcc", "write")
    assert (windows.name, windows.compiler) == ("windows-x64", "windows")
    arm = profile_for("AARCH64:LE:64:v8A", "macos")
    assert arm is not None and arm.syscall_number == "x16"
    assert profile_for(X64, "plan9") is None
