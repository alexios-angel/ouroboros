"""Programs that reach the operating system without its library."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from tests.support import CORPUS, analysed
from tests.unit.test_reals import back, function

from ouroboros.__main__ import main as ouro
from ouroboros.abi import syscalls
from ouroboros.abi.profiles import profile_for
from ouroboros.analysis.environment import DECIDED
from ouroboros.analysis.syscalls import MODE_SWITCH, RAW_CALL, UNKNOWN_SERVICE
from ouroboros.core import native
from ouroboros.db.program import ProgramDB
from ouroboros.dialects.pcode import CallOtherOp, ConstOp, ReturnOp
from ouroboros.loaders.common import load_binary
from ouroboros.passes.pcode.system import (
    BLOCK,
    ENVIRONMENT,
    FIXED,
    TRAP,
    WRITTEN,
    describe,
    name_traps,
)
from ouroboros.passes.pipeline import PassPipeline

X64 = "x86:LE:64:default"


def decompiled(tmp_path: Path, binary: str, *names: str) -> tuple[dict[str, str], list]:
    """The C of the named functions, and every finding of the program."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    with analysed(tmp_path, CORPUS / binary) as analysis:
        program = analysis.program
        pipeline = PassPipeline(debug=True)
        found = {}
        for name in names:
            function = program.function_named(name)
            assert function is not None, name
            found[name] = pipeline.decompile(analysis, function.entry)
        return found, [(kind, detail) for _, kind, detail in program.findings()]


def body(text: str) -> list[str]:
    """The statements of a function, without its declarations."""
    lines = [line.strip() for line in text.splitlines()[2:-1]]
    return [line for line in lines if line and not line.startswith(("uint", "int"))]


def test_raw_system_calls_are_named(tmp_path: Path) -> None:
    for binary in ("os-elf-x86_64/rawsys.O1", "os-elf-aarch64/rawsys.O1"):
        text, findings = decompiled(tmp_path / binary, binary, "say", "my_pid", "no_such_service")
        assert "local_1 = write(1, (void *)param_1, param_2);" in body(text["say"]), binary
        assert "local_1 = getpid();" in body(text["my_pid"]), binary
        # A number nobody knows is asked for as it is, and reported.
        assert "local_1 = syscall(499);" in body(text["no_such_service"]), binary
        kinds = [kind for kind, _ in findings]
        assert kinds.count(RAW_CALL) == 2 and kinds.count(UNKNOWN_SERVICE) == 1, binary
        assert (UNKNOWN_SERVICE, "service (0x1f3)") in findings


def test_thread_pointer_is_named(tmp_path: Path) -> None:
    for binary in ("os-elf-x86_64/rawsys.O1", "os-elf-aarch64/rawsys.O1"):
        text, findings = decompiled(tmp_path / binary, binary, "thread_block")
        pointer = "return (uint64_t)__builtin_thread_pointer();"
        assert body(text["thread_block"]) == [pointer], binary
        assert BLOCK in [kind for kind, _ in findings]


@pytest.mark.parametrize(
    ("language", "system", "code", "read"),
    [
        (X64, "linux", "e80a000000 64488b0425f8ffffff c3 c3", "tls_0"),
        (
            "AARCH64:LE:64:v8A",
            "linux",
            "fd7bbfa9 05000094 40d03bd5 000840f9 fd7bc1a8 c0035fd6 c0035fd6",
            "tls_0",
        ),
        (X64, "windows", "e80a000000 65488b042530000000 c3 c3", "(uint64_t)NtCurrentTeb()"),
    ],
)
def test_a_call_leaves_the_running_threads_data_where_it_is(
    language: str,
    system: str,
    code: str,
    read: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binary = tmp_path / "code.bin"
    binary.write_bytes(bytes.fromhex(code))
    options: dict[str, str | int] = {"language": language, "base": 0x1000, "os": system}
    load_binary(binary, tmp_path / "code.bin.ouro", loader="raw", options=options).close()
    with analysed(tmp_path, binary) as analysis:
        analysis.program.set_meta("tls_size", 8)
        texts = [PassPipeline(debug=True).decompile(analysis, 0x1000)]
        monkeypatch.setattr(native, "twin", lambda name: None)
        texts.append(PassPipeline(debug=True).decompile(analysis, 0x1000))
    assert [body(text)[-1] for text in texts] == [f"return {read};"] * 2


def test_windows_blocks_and_shared_page(tmp_path: Path) -> None:
    names = ("process_block", "image_base", "my_process_id", "major_version")
    text, findings = decompiled(tmp_path, "os-pe-x86_64/winblock.O1.exe", *names)
    assert body(text["process_block"]) == ["return (uint64_t)NtCurrentPeb();"]
    assert body(text["image_base"]) == ["return NtCurrentPeb()->ImageBaseAddress;"]
    assert body(text["my_process_id"]) == ["return NtCurrentTeb()->ClientId.UniqueProcess;"]
    assert body(text["major_version"]) == ["return SharedUserData->NtMajorVersion;"]
    assert (BLOCK, "TEB.ProcessEnvironmentBlock") in findings, "a documented field is not marked"
    assert (BLOCK, "PEB.ImageBaseAddress (undocumented)") in findings
    assert (FIXED, "KUSER_SHARED_DATA.NtMajorVersion (undocumented)") in findings


def test_findings_follow_the_function(tmp_path: Path) -> None:
    """Doing a function over replaces what it found instead of adding to it."""
    with analysed(tmp_path, CORPUS / "os-pe-x86_64/winblock.O1.exe") as analysis:
        program = analysis.program
        entry = program.function_named("image_base").entry  # ty: ignore[possibly-missing-attribute]
        pipeline = PassPipeline()
        pipeline.decompile(analysis, entry)
        once = list(program.findings())
        pipeline.decompile(analysis, entry)
        assert list(program.findings()) == once and len(once) >= 2


def test_report_command(tmp_path: Path, capsys) -> None:
    binary = tmp_path / "rawsys"
    shutil.copy(CORPUS / "os-elf-x86_64/rawsys.O1", binary)
    assert ouro(["decompile", str(binary), "-o", str(tmp_path / "out.c")]) == 0
    capsys.readouterr()
    assert ouro(["report", str(binary)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(line.endswith("raw system call: write (0x1)") for line in lines)
    assert any("tcbhead_t.tcb" in line for line in lines)
    assert lines == sorted(lines), "in address order"


def test_an_instruction_that_is_none_stops_the_program() -> None:
    """`ud2`: nothing is called, and nothing given back that anyone knows."""
    asked = '%h = "pcode.callother"() <{userop = "invalidInstructionException"}> : () -> i64\n'
    jump = '%r = "pcode.callind"(%h) : (i64) -> i64\n'
    region = function(asked + jump + back("rax", "r"))
    name_traps(region)
    trap, zero, end = list(region.walk())[-3:]
    assert isinstance(trap, CallOtherOp) and trap.userop.data == "__builtin_trap"
    assert isinstance(zero, ConstOp) and isinstance(end, ReturnOp)
    assert end.operands[1] is zero.result
    # What is done with the handler otherwise is not known, so it stays.
    other = function(asked + back("rax", "h"))
    name_traps(other)
    assert [op.userop.data for op in other.walk() if isinstance(op, CallOtherOp)] == [TRAP]


def test_service_tables() -> None:
    windows = profile_for(X64, "windows")
    assert windows is not None
    # Windows numbers hold for one build only.
    assert windows.syscall_name(0x18, "19045") == "NtAllocateVirtualMemory"
    assert windows.syscall_name(0x18) is None and windows.syscall_name(0x18, "7601") is None
    assert windows.syscall_arity("NtClose") == 1
    mac = profile_for(X64, "macos")
    assert mac is not None
    assert mac.syscall_name(0x2000004) == "write" and mac.syscall_note(0x2000004) == "BSD"
    assert mac.syscall_note(0x100001F) == "Mach trap"
    assert mac.syscall_note(0x3000003) == "machine-dependent"
    assert syscalls.xnu_class(0xFFFFFFFFFFFFFFE6, 64) == "Mach trap", "negative on AArch64"
    assert syscalls.xnu_class(4, 64) == "BSD"
    # Every service with a name has an argument count, so none loses its arguments.
    named = {
        *syscalls.LINUX_X86_64.values(),
        *syscalls.LINUX_AARCH64.values(),
        *syscalls.XNU_ARM64.values(),
        *(name for table in syscalls.WINDOWS_NT.values() for name in table.values()),
    }
    assert named <= syscalls.ARITY.keys(), sorted(named - syscalls.ARITY.keys())


def test_build_option_names_windows_services(tmp_path: Path) -> None:
    """mov r10, rcx; mov eax, 0x18; syscall; ret, as ntdll writes it."""
    blob = tmp_path / "stub.bin"
    blob.write_bytes(bytes.fromhex("4c8bd1 b818000000 0f05 c3"))
    for build, wanted in (("19045", "NtAllocateVirtualMemory("), ("", "syscall_0x18(")):
        options: dict[str, str | int] = {"language": X64, "os": "windows", "compiler": "windows"}
        if build:
            options["os_build"] = build
        project = tmp_path / f"stub{build}.ouro"
        load_binary(blob, project, "raw", options).close()
        with ProgramDB(project, blob) as program:
            from ouroboros.analysis.scheduler import Scheduler
            from ouroboros.analysis.session import Analysis

            analysis = Analysis(program)
            Scheduler(analysis).run()
            text = PassPipeline(debug=True).decompile(analysis, program.meta("entry"))
            kinds = [kind for _, kind, _ in program.findings()]
            analysis.close()
        assert wanted in text, text
        assert kinds == [RAW_CALL if build else UNKNOWN_SERVICE]


def test_far_jump_is_reported(tmp_path: Path) -> None:
    """jmp far [rax] leaves for another code segment, which may be another mode."""
    blob = tmp_path / "far.bin"
    blob.write_bytes(bytes.fromhex("ff28"))
    project = tmp_path / "far.bin.ouro"
    load_binary(blob, project, "raw", {"language": X64, "os": "linux"}).close()
    with analysed(tmp_path, blob) as analysis:
        found = [(kind, detail) for _, kind, detail in analysis.program.findings()]
    assert [kind for kind, _ in found] == [MODE_SWITCH], found


def test_writes_to_the_process_block_are_named_and_reported(tmp_path: Path) -> None:
    names = ("set_session", "base_by_call", "set_heap_by_call")
    text, findings = decompiled(tmp_path, "os-pe-x86_64/pebwrite.O1.exe", *names)
    # Through the thread register.
    assert "NtCurrentPeb()" in text["set_session"]
    assert "->SessionId = param_1;" in text["set_session"]
    # Through the system library: the pointer it gives back has the same fields.
    assert "RtlGetCurrentPeb()" in text["base_by_call"]
    assert "->ImageBaseAddress" in text["base_by_call"]
    assert "->ProcessHeap = param_1;" in text["set_heap_by_call"]
    written = [detail for kind, detail in findings if kind == WRITTEN]
    assert written == ["PEB.SessionId", "PEB.ProcessHeap (undocumented)"]
    read = [detail for kind, detail in findings if kind == BLOCK]
    assert "PEB.ImageBaseAddress (undocumented)" in read


def test_a_write_says_what_the_field_is_for() -> None:
    from ouroboros.abi.profiles import Windows64
    from ouroboros.dialects.pcode import ConstOp, LoadOp, StoreOp, int_type

    field = Windows64.structures["PEB"][0x02]
    address = ConstOp.of(0, 8).result
    store = StoreOp.build(operands=[address, ConstOp.of(0, 1).result])
    kind, detail = describe(store, "PEB", field, BLOCK)
    assert kind == WRITTEN
    assert detail.startswith("PEB.BeingDebugged = 0x0: ") and "debugger" in detail
    load = LoadOp.build(operands=[address], result_types=[int_type(1)])
    assert describe(load, "PEB", field, BLOCK) == (BLOCK, "PEB.BeingDebugged")
    # Every link of the module list and every shown string has its line.
    for structure in ("PEB_LDR_DATA", "LDR_DATA_TABLE_ENTRY", "RTL_USER_PROCESS_PARAMETERS"):
        assert all(f.written for f in Windows64.structures[structure].values()), structure


def _environment(tmp_path: Path, binary: str, *names: str) -> tuple[list[str], list[str]]:
    """The environment checks found in `binary`, and what an answer decides."""
    _, findings = decompiled(tmp_path, binary, *names)
    checks = [detail.split(" (")[0] for kind, detail in findings if kind == ENVIRONMENT]
    return checks, [detail for kind, detail in findings if kind == DECIDED]


def test_environment_checks_on_windows_are_found(tmp_path: Path) -> None:
    checks, decided = _environment(
        tmp_path, "env-pe-x86_64/envwin.O1.exe", "debug_flag", "build_number"
    )
    for wanted in (
        "debugger: calls IsDebuggerPresent",
        "debugger: reads PEB.BeingDebugged",
        "virtual machine: runs CPUID",
        "virtual machine: holds 'VBoxGuest'",
        "system version: reads KUSER_SHARED_DATA.NtBuildNumber",
        "timing: calls GetTickCount",
    ):
        assert wanted in checks, wanted
    # Only the function that branches on the answer is decided by it.
    assert decided == ["the path taken depends on IsDebuggerPresent"]


def test_environment_checks_on_linux_are_found(tmp_path: Path) -> None:
    checks, decided = _environment(tmp_path, "env-elf-x86_64/envlinux.O1", "tracer")
    assert "system version: calls uname" in checks
    assert "debugger: holds '/proc/self/status'" in checks
    assert "virtual machine: holds '/sys/class/dmi/id/sys_vendor'" in checks
    assert decided == ["the path taken depends on uname"]


def test_a_plain_program_asks_nothing(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.O2") as analysis:
        kinds = {kind for _, kind, _ in analysis.program.findings()}
        assert ENVIRONMENT not in kinds and DECIDED not in kinds


def test_both_sides_of_a_check_are_walked(tmp_path: Path) -> None:
    from ouroboros.symbolic.call import call

    with analysed(tmp_path, CORPUS / "env-pe-x86_64" / "envwin.O1.exe") as analysis:
        greeting = analysis.program.function_named("greeting")
        assert greeting is not None
        results = {result.const for _, result in call(analysis, greeting.entry)}
        assert len(results) == 2
