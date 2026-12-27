"""The emulator engine: memory, processor, hooks, snapshots, and Linux programs on it.

Every program here is a harmless fixture written for this repo; none is run on
the machine, only interpreted.
"""

from __future__ import annotations

import random
import shutil
from pathlib import Path

import pytest

from ouroboros.__main__ import main
from ouroboros.abi import syscalls
from ouroboros.analysis.session import Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.emulation import report
from ouroboros.emulation.both import both
from ouroboros.emulation.engine import CODE, WRITES, Engine
from ouroboros.emulation.memory import EXECUTE, READ, WRITE, Fault, Memory
from ouroboros.emulation.os import SYSTEMS, Process
from ouroboros.loaders.ape import unescaped
from ouroboros.loaders.common import LoaderError, load_binary

CORPUS = Path(__file__).parents[1] / "corpus"


def test_memory_refuses_what_a_region_does_not_allow() -> None:
    memory = Memory()
    memory.map(0x1000, 0x1000, READ, "constants", lambda address, size: b"\x07" * size)
    assert memory.read(0x1FFE, 2) == b"\x07\x07"
    with pytest.raises(Fault, match="write of protected"):
        memory.write(0x1000, b"x")
    with pytest.raises(Fault, match="read of unmapped"):
        memory.read(0x3000, 1)
    with pytest.raises(Fault, match="fetch of protected"):
        memory.read(0x1000, 1, EXECUTE)
    with pytest.raises(ValueError):
        memory.map(0x1800, 0x1000, READ, "overlap")


def test_memory_snapshot_keeps_what_was_there() -> None:
    memory = Memory()
    memory.map(0x1000, 0x2000, READ | WRITE, "data")
    memory.write(0x1FFE, b"abcd")  # across two pages
    saved = memory.snapshot()
    memory.write(0x1FFF, b"ZZ")
    assert memory.read(0x1FFE, 4) == b"aZZd"
    memory.restore(saved)
    assert memory.read(0x1FFE, 4) == b"abcd"


def test_memory_gives_what_reading_a_byte_at_a_time_would() -> None:
    """Reads and writes of every length, over regions that share a page and leave gaps and
    whose permissions change, against the plain rule: a byte is there when a region holds it
    and allows the access."""
    memory = Memory()
    rng = random.Random(20261215)
    filler = bytes(rng.randrange(256) for _ in range(0x4000))
    # A region of whole pages, two small ones in one page with a gap, and one nobody may write.
    for start, size, permissions in (
        (0x1000, 0x2000, READ | WRITE),
        (0x3010, 0x30, READ | WRITE),
        (0x3080, 0xF90, READ),
        (0x4010, 0x20, READ | WRITE | EXECUTE),
    ):
        memory.map(start, size, permissions, "", lambda at, count: filler[at - 0x1000 :][:count])
    allowed = {
        at: region.permissions
        for region in memory.regions
        for at in range(region.start, region.stop)
    }
    held = {at: filler[at - 0x1000] for at in allowed}
    stored: set[int] = set()

    def plain(address: int, size: int, access: int, short: bool, data: bytes | None) -> object:
        out = bytearray()
        for at in range(address, address + size):
            if not allowed.get(at, 0) & access:
                if short and out:
                    break
                # A write that may ignore permissions is still a write when nothing is there.
                return ("fault", access if data is None else WRITE, at, at in allowed)
            if data is None:
                out.append(held[at])
            else:
                held[at] = data[at - address]
                stored.add(at // 4096)
                out.append(0)
        return bytes(out) if data is None else None

    for _ in range(6000):
        if rng.random() < 0.02:
            # What was found readable or writable before must not outlive a change of mind.
            region = rng.choice(memory.regions)
            permissions = rng.choice((READ, READ | WRITE, WRITE, EXECUTE, READ | EXECUTE))
            memory.protect(region.start, permissions)
            allowed.update(dict.fromkeys(range(region.start, region.stop), permissions))
            continue
        address = rng.choice((0xFF0, 0x1000, 0x1FF8, 0x2FF0, 0x3008, 0x3038, 0x3078, 0x4008))
        address += rng.randrange(0x40)
        size = rng.choice((0, 1, 2, 4, 8, 16, 0x30, 0x1100))
        access = rng.choice((READ, READ, EXECUTE, 0xFF))
        short, force = rng.random() < 0.3, rng.random() < 0.2
        data = bytes(rng.randrange(256) for _ in range(size)) if rng.random() < 0.4 else None
        try:
            if data is None:
                got: object = memory.read(address, size, access, short=short)
            else:
                got = memory.write(address, data, force=force)
        except Fault as fault:
            got = ("fault", fault.access, fault.address, fault.mapped)
        if data is None:
            assert got == plain(address, size, access, short, None), (hex(address), size)
        else:
            assert got == plain(address, size, 0xFF if force else WRITE, False, data)
    for region in memory.regions:
        everything = memory.read(region.start, region.size, 0xFF)
        assert everything == bytes(held[at] for at in range(region.start, region.stop))
    # Only a page something was stored to is kept.
    assert set(memory.pages) == stored


def test_text_is_found_where_the_plain_rule_finds_it() -> None:
    """`text_at` and `wide_at` look at the first bytes before they read the rest; what
    they give is what reading it all and testing every byte gives."""

    class Nothing:
        language = None

    def text(data: bytes) -> str | None:
        found = data.split(b"\0", 1)[0]
        fine = all(32 <= byte < 127 or byte in b"\t\n\r" for byte in found)
        if len(found) < 2 or len(found) == len(data) or not fine:
            return None
        return found.decode("ascii")

    def wide(data: bytes) -> str | None:
        ends = (at for at in range(0, len(data) - 1, 2) if data[at : at + 2] == b"\0\0")
        end = next(ends, None)
        if end is None or end < 4:
            return None
        found = data[:end].decode("utf-16-le", "replace")
        return found if found.isprintable() and found.isascii() else None

    engine = Engine.__new__(Engine)
    engine.memory = Memory()
    rng = random.Random(20261215)
    # Bytes of every kind, and among them made-up text of both kinds: with blanks in it,
    # with and without the zero that ends it, and a zero as the very last byte.
    letters, pieces = b"ab ~\t\n\r\0\0\0\x7f\x80\x1f", []
    while sum(map(len, pieces)) < 0x1800:
        made = bytes(rng.choice(b"ab ~\t\x7f") for _ in range(rng.randrange(1, 6)))
        kind = rng.random()
        if kind < 0.5:
            pieces.append(bytes([rng.choice(letters)]))
        elif kind < 0.75:
            pieces.append(made + b"\0" * rng.randrange(2))
        else:
            pieces.append(made.decode("ascii").encode("utf-16-le") + b"\0" * rng.randrange(3))
    data = b"".join(pieces) + b"\0"
    engine.memory.map(0x7000, len(data), READ, "", lambda at, count: data[at - 0x7000 :][:count])
    seen = set()
    for at in range(len(data)):
        got = engine.text_at(0x7000 + at), engine.wide_at(0x7000 + at)
        assert got == (text(data[at : at + 256]), wide(data[at : at + 512])), at
        seen.update(kind for kind, found in zip(("text", "wide"), got, strict=True) if found)
    assert seen == {"text", "wide"}
    assert engine.text_at(None) is None and engine.wide_at(0x6FFF) is None


def machine(tmp_path: Path, binary: str) -> tuple[Engine, Process, int]:
    copy = tmp_path / Path(binary).name
    shutil.copy(CORPUS / binary, copy)
    assert main(["analyze", str(copy)]) == 0
    engine = Engine(Analysis(ProgramDB(tmp_path / (copy.name + ".ouro"))))
    system = SYSTEMS[engine.analysis.program.meta("os")](engine)
    return engine, system, system.load()


def told(engine: Engine, kind: str) -> list[str]:
    return [event.detail for event in engine.events if event.kind == kind]


@pytest.mark.parametrize(
    "binary",
    # The last is the first again in the shape of a portable executable: its ELF header
    # is spelled in a script, and the loader reads it from there.
    ["emu-elf-x86_64/decode.O1", "emu-elf-i386/decode.O1", "emu-elf-x86_64/decode.O1.ape"],
)
def test_a_decoded_string_is_reported(tmp_path: Path, binary: str) -> None:
    engine, _, entry = machine(tmp_path, binary)
    assert engine.start(entry, steps=20_000) == "the program exited with 0"
    assert told(engine, "system call")[0] == 'write(1, "hello from the table\\n", 0x15) = 0x15'
    (decoded,) = [event for event in engine.events if event.kind == "decoded text"]
    assert "'hello from the table'" in decoded.detail
    assert decoded.technique == "T1140"
    # The file holds the text nowhere, so only following the code finds it.
    assert b"hello from" not in (CORPUS / binary).read_bytes()


@pytest.mark.parametrize(
    "binary", ["unpack-elf-x86_64/selfdecode.O1", "unpack-elf-aarch64/selfdecode.O1"]
)
def test_code_the_program_wrote_is_followed_and_reported(tmp_path: Path, binary: str) -> None:
    engine, _, entry = machine(tmp_path, binary)
    # The hidden function adds 0x2a to main's first argument, which is 1.
    assert engine.start(entry, steps=20_000) == "main returned 0x2b"
    assert len(told(engine, "ran written memory")) == 1
    assert ".bss, which is not executable" in told(engine, "ran data")[0]


def test_strict_stops_where_hardware_would(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "unpack-elf-x86_64/selfdecode.O1")
    engine.strict = True
    assert engine.start(entry, steps=20_000).startswith("fetch of protected memory")


@pytest.mark.parametrize("binary", ["os-elf-x86_64/rawsys.O1", "os-elf-aarch64/rawsys.O1"])
def test_system_calls_are_answered_by_models(tmp_path: Path, binary: str) -> None:
    engine, _, entry = machine(tmp_path, binary)
    engine.start(entry, steps=20_000)
    calls = told(engine, "system call")
    assert calls[:3] == [
        'write(1, "hello\\n", 6) = 6',
        "getpid() = 0x3e8",
        "service 0x1f3: no name",
    ]


def test_a_run_repeats_and_a_snapshot_returns_to_it(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "emu-elf-x86_64/decode.O1")
    saved = engine.snapshot()
    engine.start(entry, steps=20_000)
    first = [(event.step, event.address, event.kind, event.detail) for event in engine.events]
    engine.restore(saved)
    engine.events.clear()
    engine.start(entry, steps=20_000)
    assert [(e.step, e.address, e.kind, e.detail) for e in engine.events] == first


def test_hooks_see_code_and_writes_and_can_be_removed(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "emu-elf-x86_64/decode.O1")
    seen: list[int] = []
    written: list[int] = []
    hook = engine.hook_add(CODE, lambda _engine, address: seen.append(address))
    engine.hook_add(WRITES, lambda _engine, address, _data: written.append(address))
    engine.start(entry, steps=40)
    assert seen[0] == entry and written
    engine.hook_del(hook)
    count = len(seen)
    engine.start(engine.cpu.pc, steps=40)
    assert len(seen) == count


@pytest.mark.parametrize(
    "binary",
    [
        "emu-elf-x86_64/cloneraw.O1",
        "emu-pe-x86_64/threadwin.O1.exe",
        "unpack-elf-x86_64/selfdecode.O1",
    ],
)
def test_the_engine_asked_before_every_instruction_runs_the_same(
    tmp_path: Path, binary: str
) -> None:
    """The engine is asked before an instruction only where a code hook may have something
    to say, and from the step a checkpoint or a thread's turn is due, which a hook may
    change. A hook that does nothing has it asked before every instruction, and must change
    nothing."""

    def run(everywhere: bool) -> tuple[object, ...]:
        engine, _, entry = machine(tmp_path, binary)

        def keep_from_here(engine: Engine, _address: int) -> None:
            engine.every = 997

        engine.hook_add(CODE, keep_from_here, entry, entry)
        if everywhere:
            engine.hook_add(CODE, lambda _engine, _address: None)
        why = engine.start(entry, steps=900_000)
        events = [(e.step, e.address, e.kind, e.detail) for e in engine.events]
        return why, engine.cpu.steps, events, [kept[:2] for kept in engine.checkpoints]

    assert run(everywhere=False) == run(everywhere=True)


def test_the_command_prints_the_timeline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = tmp_path / "decode"
    shutil.copy(CORPUS / "emu-elf-i386/decode.O1", copy)
    assert main(["emulate", str(copy), "--only", "decoded text"]) == 0
    assert "decoded text: " in capsys.readouterr().out


def test_a_windows_program_runs_from_its_entry_and_reads_its_blocks(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "os-pe-x86_64/winblock.O1.exe")
    # Its main adds one for each of: a process block, an image base, a process id, and a
    # major version of 6 or more, each read from the blocks with no library call.
    assert engine.start(entry, steps=50_000) == "the program exited with 4"
    assert any(call.startswith("_initterm(") for call in told(engine, "library call"))


@pytest.mark.parametrize("binary", ["macho-x86_64/basic.O1", "macho-arm64/basic.O1"])
def test_a_macos_program_starts_at_main(tmp_path: Path, binary: str) -> None:
    engine, _, entry = machine(tmp_path, binary)
    assert engine.start(entry, steps=50_000) == "main returned 0"
    assert "printf(...) = nobody knows (no model)" in told(engine, "library call")


def test_every_system_shares_one_process_model() -> None:
    assert set(SYSTEMS) == {"linux", "windows", "macos"}
    assert all(issubclass(system, Process) for system in SYSTEMS.values())


def test_decoded_text_names_the_code_that_stored_it(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "emu-elf-x86_64/decode.O1")
    engine.start(entry, steps=20_000)
    (line,) = told(engine, "decoded text")
    writer = int(line.rsplit(" ", 1)[1], 16)
    assert "stored by code at" in line
    assert engine.analysis.program.function_containing(writer) is not None


def test_rewind_goes_back_to_an_earlier_step(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "emu-elf-x86_64/decode.O1")
    engine.every = 100
    engine.start(entry, steps=20_000)
    end = engine.cpu.steps
    assert len(engine.checkpoints) > 3
    engine.rewind(end // 2)
    # Half-way through, the greeting is not yet written out; going forward again writes it.
    assert engine.cpu.steps <= end // 2 + 1
    assert not told(engine, "system call")
    engine.start(engine.cpu.pc, steps=20_000)
    assert told(engine, "system call")[0].startswith('write(1, "hello from the table')


def test_both_answers_to_a_check_show_what_it_decides(tmp_path: Path) -> None:
    engine, process, entry = machine(tmp_path, "emu-elf-x86_64/watched.O1")
    engine.start(entry, steps=5_000)
    before = list(engine.events)
    (difference,) = both(engine, process, 5_000)
    assert difference.question == "is a tracer attached (ptrace)"
    assert any("nobody is watching" in line for line in difference.only_usual)
    assert any("someone is watching" in line for line in difference.only_other)
    assert engine.events == before  # the first run's record is left as it was
    (asked,) = [event for event in before if event.kind == "environment check"]
    assert asked.technique == "T1497"


def test_artefacts_and_reports(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "unpack-elf-x86_64/selfdecode.O1")
    engine.start(entry, steps=20_000)
    listed = report.artefacts(engine, tmp_path / "made")
    (unpacked,) = [made for made in listed if made["ran"]]
    data = (tmp_path / "made" / str(unpacked["file"])).read_bytes()
    assert data[:4] == bytes.fromhex("8d472ac3")  # lea eax, [rdi+0x2a]; ret
    assert not (tmp_path / "made" / str(unpacked["file"])).stat().st_mode & 0o111
    assert [row[0] for row in report.techniques(engine.events)] == ["T1027.002"]
    bundle = report.stix(engine.events)
    assert bundle["type"] == "bundle" and bundle == report.stix(engine.events)


def test_a_windows_check_is_answered_as_an_unwatched_machine_and_both_ways(
    tmp_path: Path,
) -> None:
    engine, process, entry = machine(tmp_path, "env-pe-x86_64/envwin.O1.exe")
    assert engine.start(entry, steps=50_000) == "the program exited with 0"
    asked = told(engine, "environment check")
    assert "PEB.BeingDebugged: read 0" in asked
    assert "is a debugger attached (IsDebuggerPresent): told 0" in asked
    assert 'puts("no debugger") = 1' in told(engine, "library call")
    differences = both(engine, process, 50_000)
    assert any(
        any("a debugger is attached" in line for line in one.only_other) for one in differences
    )


def test_the_windows_loader_lists_name_the_program_and_its_libraries(tmp_path: Path) -> None:
    from ouroboros.emulation.os.windows import hide
    from ouroboros.emulation.os.windows import model as windows

    engine, process, _ = machine(tmp_path, "os-pe-x86_64/winblock.O1.exe")
    at = windows.LAYOUT[8]
    head = windows.LOADER + at["lists"]
    names, entry = [], int.from_bytes(engine.read(head, 8), "little")
    while entry != head:
        text = int.from_bytes(engine.read(entry + at["base_name"] + 8, 8), "little")
        names.append(engine.wide_at(text))
        entry = int.from_bytes(engine.read(entry, 8), "little")
    assert names[:3] == ["winblock.O1.exe", "ntdll.dll", "KERNEL32.DLL"]
    # A library asked for by name gets a base, and a function in it a gate that answers.
    assert process.module("user32.dll") == process.module("USER32")
    assert process.gate_for("IsDebuggerPresent") == process.gate_for("IsDebuggerPresent")
    # Every question in the table has the two answers, and the watched ones differ somewhere.
    assert all(len(pair) == 2 for pair in hide.ANSWERS.values())


def test_the_debugger_goes_forwards_and_backwards_to_the_same_moments(tmp_path: Path) -> None:
    from ouroboros.emulation.debug import Debugger

    engine, process, entry = machine(tmp_path, "emu-elf-x86_64/decode.O1")
    engine.start(entry, steps=20_000)
    stored = max(engine.cpu.written)
    whole = [(e.step, e.kind, e.detail) for e in engine.events]

    (tmp_path / "again").mkdir()
    engine, process, entry = machine(tmp_path / "again", "emu-elf-x86_64/decode.O1")
    debugger = Debugger(engine, process, entry, 20_000)
    debugger.command(f"watch {stored:#x}")
    first = debugger.command("continue")
    assert "stored to" in first and "stored by" in debugger.command(f"writes {stored:#x}")
    moment, registers = debugger.now, debugger.command("registers")
    # Going on and then back lands on the same machine.
    debugger.command("step 2")
    debugger.command("reverse-continue")
    assert (debugger.now, debugger.command("registers")) == (moment, registers)
    debugger.command("delete 1")
    assert debugger.command("continue").startswith("ended: the program exited")
    # The replay, with its trips into the past, did what the plain run did.
    assert [(e.step, e.kind, e.detail) for e in engine.events] == whole
    debugger.goto(moment)
    debugger.command("step 3")
    after = debugger.now
    debugger.command("reverse-step 3")
    assert debugger.now == moment
    debugger.command("goto " + str(after))
    assert debugger.now == after
    assert "stack" in debugger.command("maps") and "no such command" in debugger.command("fly")


def test_record_then_debug_from_a_file_of_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = tmp_path / "watched"
    shutil.copy(CORPUS / "emu-elf-x86_64/watched.O1", copy)
    trace = tmp_path / "trace.json"
    assert main(["record", str(copy), "-o", str(trace)]) == 0
    assert main(["record", str(copy), "--diff", str(trace)]) == 0
    assert capsys.readouterr().out.strip() == ""  # a run repeats: nothing differs
    commands = tmp_path / "commands"
    commands.write_text("catch environment check\ncontinue\nreverse-continue\n")
    assert main(["debug", str(copy), "--commands", str(commands)]) == 0
    out = capsys.readouterr().out
    assert "is a tracer attached (ptrace): told 0" in out and "at the start of the recording" in out


def test_windows_exceptions_reach_the_programs_own_handlers(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "emu-pe-x86_64/sehwin.O1.exe")
    assert engine.start(entry, steps=50_000) == "the program exited with 0"
    said = [call for call in told(engine, "library call") if call.startswith("puts(")]
    assert said == [
        'puts("caught what was raised") = 1',
        'puts("caught the breakpoint") = 1',
        'puts("caught the bad store") = 1',
    ]
    raised = [line.split(" at ")[0] for line in told(engine, "exception") if " at " in line]
    assert raised[0::2] == [
        "raised by the program (0xe0000001)",
        "breakpoint (0x80000003)",
        "access violation (0xc0000005)",
    ]


@pytest.mark.parametrize("target", ["macho-x86_64", "macho-arm64"])
def test_a_macos_program_makes_mach_traps_and_reads_the_shared_page(
    tmp_path: Path, target: str
) -> None:
    engine, _, entry = machine(tmp_path, f"emu-{target}/machtrap.O1")
    # It returns 0 only if it got a task port, a piece of memory and the page's first byte.
    assert engine.start(entry, steps=50_000) == "main returned 0"
    calls = told(engine, "system call")
    assert calls[0] == "task_self_trap() = 0x103"
    assert calls[1].startswith("_kernelrpc_mach_vm_allocate_trap(0x103, ")
    assert calls[2] == 'write(1, "asked the kernel\\n", 0x11) = 0x11'


def test_a_32_bit_windows_program_runs(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "emu-pe-i386/win32.O1.exe")
    # Its thread block is reached through another register, and the functions it calls
    # take their own arguments off the stack; a wrong count would lose the way back.
    assert engine.start(entry, steps=50_000) == "the program exited with 0"
    assert "PEB.BeingDebugged: read 0" in told(engine, "environment check")
    calls = told(engine, "library call")
    assert any(call.startswith('GetModuleHandleA("kernel32.dll") = ') for call in calls)
    assert 'puts("no debugger") = 1' in calls


@pytest.mark.parametrize("folder", ["emu-pe-x86_64", "emu-pe-i386"])
def test_windows_start_up_functions_answer_as_windows_does(tmp_path: Path, folder: str) -> None:
    # The program checks 25 answers itself (thread-local slots, the heap, text between
    # encodings, code pages, handles, its own name, the environment) and exits with the
    # number of the first that is wrong.
    engine, _, entry = machine(tmp_path, f"{folder}/winapi.O1.exe")
    assert engine.start(entry, steps=100_000) == "the program exited with 0"
    assert not [call for call in told(engine, "library call") if "nobody knows" in call]


@pytest.mark.parametrize("folder", ["emu-pe-x86_64", "emu-pe-i386"])
def test_windows_files_and_registry_live_in_the_model(tmp_path: Path, folder: str) -> None:
    # The program makes a file and a registry key, checks 26 answers itself and exits with
    # the number of the first that is wrong. Nothing it makes reaches the host.
    engine, _, entry = machine(tmp_path, f"{folder}/winfs.O1.exe")
    assert engine.start(entry, steps=100_000) == "the program exited with 0"
    calls = told(engine, "library call")
    assert not [call for call in calls if "nobody knows" in call]
    assert any(call.startswith("RegSetValueExA(") and call.endswith(" = 0") for call in calls)
    techniques = {event.technique for event in engine.events}
    assert {"T1012", "T1112", "T1070.004"} <= techniques
    assert "registry key: Software\\OuroFixture" in told(engine, "indicator")
    assert not list(tmp_path.rglob("ouro-fixture.txt"))


def test_a_vectored_handler_steps_over_a_breakpoint(tmp_path: Path) -> None:
    # The handler is asked before any frame's, moves the instruction pointer past the
    # breakpoint and leaves a number in a register; the run goes on as the context reads.
    engine, _, entry = machine(tmp_path, "emu-pe-x86_64/vehwin.O1.exe")
    assert engine.start(entry, steps=100_000) == "the program exited with 0"
    assert any(line.startswith("a handler said to go on at") for line in told(engine, "exception"))
    assert 'puts("the handler stepped over the breakpoint") = 1' in told(engine, "library call")


def test_the_processor_is_asked_about_and_both_answers_are_shown(tmp_path: Path) -> None:
    # CPUID and RDTSC are answered from data; the hypervisor bit is a question, and the
    # other answer takes the program down its other branch.
    engine, _, entry = machine(tmp_path, "emu-pe-x86_64/cpuwin.O1.exe")
    assert engine.start(entry, steps=100_000) == "the program exited with 0"
    assert 'puts("no hypervisor") = 1' in told(engine, "library call")
    assert "T1497.003" in {event.technique for event in engine.events}
    asked = [line for line in told(engine, "environment check") if "hypervisor" in line]
    assert asked == ["is a hypervisor present (CPUID): told 0"]


@pytest.mark.parametrize("folder", ["emu-pe-x86_64", "emu-pe-i386"])
def test_windows_answers_about_text_memory_and_the_date(tmp_path: Path, folder: str) -> None:
    # The fixture checks each answer itself and exits with the number of the first wrong one.
    engine, _, entry = machine(tmp_path, f"{folder}/textwin.O1.exe")
    assert engine.start(entry, steps=200_000) == "the program exited with 0"


@pytest.mark.parametrize("folder", ["emu-pe-x86_64", "emu-pe-i386"])
def test_a_program_finds_data_kept_in_its_own_resources(tmp_path: Path, folder: str) -> None:
    # The fixture checks each answer itself and exits with the number of the first wrong one.
    engine, _, entry = machine(tmp_path, f"{folder}/reswin.O1.exe")
    assert engine.start(entry, steps=200_000) == "the program exited with 0"


@pytest.mark.parametrize("folder", ["emu-pe-x86_64", "emu-pe-i386"])
def test_windows_formats_text_converts_dates_and_records_a_request(
    tmp_path: Path, folder: str
) -> None:
    # The fixture checks each answer itself and exits with the number of the first wrong one.
    engine, system, entry = machine(tmp_path, f"{folder}/netwin.O1.exe")
    assert engine.start(entry, steps=200_000) == "the program exited with 0"
    calls = told(engine, "library call")
    assert any(
        line.startswith("WinHttpConnect(") and '"example.com", 0x50' in line for line in calls
    )
    assert "T1071.001" in {event.technique for event in engine.events}
    assert "name: example.com" in told(engine, "indicator")
    # Told that nobody answers, the program gives up at the check after sending.
    (difference,) = both(engine, system, 200_000)
    assert any("exited with 9" in line for line in difference.only_other)


def test_a_portable_executable_holds_the_program_its_script_spells(tmp_path: Path) -> None:
    plain, portable = (
        load_binary(CORPUS / "emu-elf-x86_64" / name, tmp_path / (name + ".ouro"))
        for name in ("decode.O1", "decode.O1.ape")
    )
    assert portable.meta("loader") == "ape" and plain.meta("loader") == "elf"
    assert portable.meta("entry") == plain.meta("entry")
    shape = [
        [(s.name, s.start, s.size, s.file_size) for s in p.segments()] for p in (plain, portable)
    ]
    assert shape[0] == shape[1]
    # A processor the file holds no program for is refused, not guessed.
    with pytest.raises(LoaderError, match="holds no program"):
        load_binary(
            CORPUS / "emu-elf-x86_64" / "decode.O1.ape",
            tmp_path / "other.ouro",
            options={"language": "AARCH64:LE:64:v8A"},
        )


def test_octal_escapes_spell_bytes_one_to_three_digits_each() -> None:
    assert unescaped(rb"\177ELF\2\1\011x\0") == b"\x7fELF\x02\x01\tx\x00"
    # A backslash before anything else is itself, and a fourth digit is plain text.
    assert unescaped(rb"a\\b\8\1234" + b"\n\xff\\") == b"a\\\\b\\8S4\n\xff\\"


def test_the_harvested_numbers_agree_with_the_kernels() -> None:
    # Numbers any reference gives: the harvest read the packed columns the right way round.
    calls = syscalls.sysv()["calls"]
    assert calls["openat"] == {
        "linux": 257, "linux-arm64": 56, "macos": 463, "macos-class": 2,
        "freebsd": 499, "openbsd": 321, "netbsd": 468,
    }  # fmt: skip
    assert syscalls.LINUX_X86_64[0] == "read" and syscalls.LINUX_X86_64[59] == "execve"
    assert syscalls.BSD["freebsd"][477] == "mmap" and syscalls.BSD["openbsd"][49] == "mmap"


@pytest.mark.parametrize("folder", ["emu-pe-x86_64", "emu-pe-i386"])
def test_a_function_is_found_in_a_librarys_export_table(tmp_path: Path, folder: str) -> None:
    # The fixture reads kernel32's headers and export table in memory, takes the address
    # beside a name and calls it; the call is answered and said to have had no import.
    engine, _, entry = machine(tmp_path, f"{folder}/walkwin.O1.exe")
    assert engine.start(entry, steps=400_000) == "the program exited with 0"
    (found,) = [event for event in engine.events if event.kind == "resolved"]
    assert found.detail.startswith("GetCurrentProcessId, found in a library's export table")
    assert found.technique == "T1027.007"


@pytest.mark.parametrize("folder", ["emu-elf-x86_64", "emu-elf-i386"])
def test_a_connection_names_its_address_and_is_answered_both_ways(
    tmp_path: Path, folder: str
) -> None:
    engine, system, entry = machine(tmp_path, f"{folder}/netraw.O1")
    assert engine.start(entry, steps=20_000) == "the program exited with 0"
    calls = told(engine, "system call")
    assert any(line.startswith('connect(3, "192.0.2.1:80", 0x10) = 0') for line in calls)
    assert "T1095" in {event.technique for event in engine.events}
    assert 'write(1, "connected\\n", 0xa) = 0xa' in calls
    assert "address: 192.0.2.1:80" in told(engine, "indicator")
    (difference,) = both(engine, system, 20_000)
    assert any("nobody answered" in line for line in difference.only_other)


def test_c_string_searches_and_copies_answer_as_c_does(tmp_path: Path) -> None:
    from ouroboros.emulation.os.linux import SERVICES

    engine, system, _ = machine(tmp_path, "emu-elf-x86_64/netraw.O1")
    at = system.allocate(0x1000)
    engine.write(at, b"C:\\a\\b.exe\0")
    engine.write(at + 0x40, b"b.\0")

    def ask(name: str, *args: int) -> int | None:
        return system.functions[name][1](system, list(args))

    assert ask("strrchr", at, ord("\\")) == at + 4
    assert ask("strchr", at, ord("\\")) == at + 2
    assert ask("strchr", at, 0) == at + 10
    assert ask("strchr", at, ord("z")) == 0
    assert ask("strstr", at, at + 0x40) == at + 5
    assert ask("strcpy", at + 0x80, at + 0x40) == at + 0x80
    assert ask("strcat", at + 0x80, at + 0x40) == at + 0x80
    assert engine.text_at(at + 0x80) == "b.b."
    assert ask("strrchr", None, 1) is None
    assert ask("_mbsstr", at, at + 0x40) == at + 5
    engine.write(at + 0x200, "ab\0".encode("utf-16-le"))
    assert ask("wcscat", at + 0x200, at + 0x200) == at + 0x200
    assert engine.wide_at(at + 0x200) == "abab"
    assert ask("??2@YAPAXI@Z", 16) and ask("??3@YAXPAX@Z", at) == 0

    # The machine's own address is a made-up one, and its length is filled in.
    assert SERVICES["getsockname"](system, [3, at + 0x100, at + 0x120]) == 0
    assert engine.read(at + 0x100, 8) == b"\x02\x00\xc0\x00\xc0\x00\x02\x4d"
    assert engine.read(at + 0x120, 4) == (16).to_bytes(4, "little")


def test_a_printf_template_is_written_by_its_grammar() -> None:
    from ouroboros.abi.printf import render

    memory = {0x100: b"ab", 0x200: "wide".encode("utf-16-le")}

    def made(template: str, *values: int | None, word: int = 4, wide: bool = False) -> str | None:
        rest = iter(values)
        text = lambda at, unit: memory.get(at)  # noqa: E731
        return render(template, lambda: next(rest), text, word=word, windows=True, wide=wide)

    assert made("a%%b|%-5d|%04x|%c|%+d", 0xFFFFFFFB, 0x2F, ord("z"), 7) == "a%b|-5   |002f|z|+7"
    # A star is a number taken from the arguments, before the value itself.
    assert made("%*.*s|%ls|%S", 5, 1, 0x100, 0x200, 0x200) == "    a|wide|wide"
    assert made("%s|%hs", 0x200, 0x100, wide=True) == "wide|ab"
    # A 64-bit number is two arguments on a 32-bit machine and one on a 64-bit one.
    assert made("%I64d|%u", 0xFFFFFFFE, 0xFFFFFFFF, 9) == "-2|9"
    assert made("%lld|%p", (1 << 64) - 2, 0x1000, word=8) == "-2|0000000000001000"
    assert made("plain") == "plain" and made("") == ""
    # What the grammar does not know, or a value nobody knows, gives nothing: never a guess.
    assert made("%f", 1) is None and made("50%") is None and made("%d", None) is None


def test_a_printf_template_says_how_wide_each_argument_is_read() -> None:
    from ouroboros.abi.printf import REAL, takes

    # A star is an int, text and a pointer a word, and a long 32 bits on Windows.
    template = "%*.*s|%c|%%|%p|%ld|%zu|%-*d"
    assert takes(template, word=8, windows=False) == [32, 32, 64, 32, 64, 64, 64, 32, 32]
    assert takes(template, word=8, windows=True) == [32, 32, 64, 32, 64, 32, 64, 32, 32]
    # A 64-bit number is two arguments on a 32-bit machine, and a long one.
    assert takes("%lld|%lu|%hhd", word=4, windows=False) == [32, 32, 32, 32]
    assert takes("%f", word=8, windows=False) == [REAL]


def test_quoted_text_and_addresses_are_read_out_of_an_event_line() -> None:
    from ouroboros.emulation.observers import is_address, quoted

    assert quoted('connect(3, "192.0.2.1:80", 0x10) = 0') == ["192.0.2.1:80"]
    assert quoted('f("a\\"b", "") = "r"') == ['a\\"b', "", "r"] and quoted("none") == []
    assert is_address("8.8.8.8:53") and is_address("192.0.2.1")
    assert not any(map(is_address, ("1.2.3", "a.b.c.d", "1234.1.1.1", "1.1.1.1:")))


def test_winsock_answers_and_names_functions_imported_by_number(tmp_path: Path) -> None:
    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")

    def ask(name: str, *args: int) -> int | None:
        return system.functions[name][1](system, list(args))

    assert system.import_names[system.gate_for("WS2_32.dll_Ordinal_9")] == "htons"
    assert system.gate_for("WSOCK32.dll_Ordinal_4") == system.gate_for("connect")
    assert ask("htons", 80) == 0x5000 and ask("ntohl", 0x01020304) == 0x04030201
    at = system.allocate(0x1000)
    engine.write(at, b"192.0.2.1\0not.an.address\0")
    assert ask("inet_addr", at) == 0x010200C0 and ask("inet_addr", at + 10) == 0xFFFFFFFF
    assert engine.text_at(ask("inet_ntoa", 0x010200C0)) == "192.0.2.1"
    # An address is shown as the host and port it names, and a refusal sets Winsock's error.
    engine.write(at + 0x100, b"\x02\x00\x00\x50\xc0\x00\x02\x01" + bytes(8))
    assert system.shown("connect", [4, at + 0x100, 16])[1] == '"192.0.2.1:80"'
    assert ask("connect", 4, at + 0x100, 16) == 0 and ask("send", 4, at, 7, 0) == 7
    system.forced[("does anyone answer (connect)", 1)] = 1
    assert ask("connect", 4, at + 0x100, 16) == 0xFFFFFFFF and system.last_error == 10061
    assert system.techniques["connect"] == "T1095" and ask("recv", 4, at, 8, 0) == 0


@pytest.mark.parametrize("binary", ["elf-x86_64/basic.O0", "emu-pe-x86_64/netwin.O1.exe"])
def test_every_system_answers_the_c_library_alike(tmp_path: Path, binary: str) -> None:
    engine, system, _ = machine(tmp_path, binary)
    at = system.allocate(0x100)
    engine.write(at, b"192.0.2.1\0not.an.address\0")

    def ask(name: str, *args: int | None) -> int | None:
        return system.functions[name][1](system, list(args))

    assert ask("htons", 80) == 0x5000 and ask("ntohl", 0x01020304) == 0x04030201
    assert ask("inet_addr", at) == 0x010200C0
    # What is no address, and no text at all, are told apart from a place nobody knows.
    assert ask("inet_addr", at + 10) == ask("inet_addr", 0) == 0xFFFFFFFF
    assert ask("inet_addr", None) is None and ask("htonl", None) is None
    assert engine.text_at(ask("inet_ntoa", 0x010200C0)) == "192.0.2.1"
    assert ask("fflush", 0) == ask("signal", 2, 0) == ask("setvbuf", 1, 0, 2, 0) == 0


def test_a_linux_program_is_not_given_what_windows_answers(tmp_path: Path) -> None:
    linux, windows = SYSTEMS["linux"].functions, SYSTEMS["windows"].functions
    # Both have these names, and each means its own: Microsoft's `rand` gives other numbers.
    both = {"fopen", "time", "rand", "system", "connect", "gethostname"}
    assert both <= windows.keys() and not (both - {"gethostname"}) & linux.keys()
    assert linux["gethostname"] != windows["gethostname"] and linux["strlen"] == windows["strlen"]

    # What the program does next depends on whether a file is there, which has no model.
    engine, system, entry = machine(tmp_path, "env-elf-x86_64/envlinux.O1")
    assert engine.start(entry, steps=20_000) == "a branch depends on a value nobody knows"
    assert "fopen(...) = nobody knows (no model)" in told(engine, "library call")
    at = system.allocate(64)
    for room, name in ((64, "desktop-7f3k2q1"), (8, "desktop")):
        assert linux["gethostname"][1](system, [at, room]) == 0
        assert engine.text_at(at) == name


def test_c_comparisons_and_number_parsing_answer_as_c_does(tmp_path: Path) -> None:
    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    at = system.allocate(0x1000)

    def ask(name: str, *args: int) -> int | None:
        return system.functions[name][1](system, list(args))

    for place, text in ((0, "Kernel32"), (0x40, "kernel32"), (0x80, "kernel"), (0xC0, "é")):
        engine.write(at + place, (text + "\0").encode("utf-16-le"))
    less = 0xFFFFFFFF
    assert ask("wcscmp", at, at + 0x40) == less and ask("_wcsicmp", at, at + 0x40) == 0
    assert ask("lstrcmpiW", at, at + 0x80) == 1 and ask("_wcsnicmp", at, at + 0x80, 6) == 0
    # A wide string orders by character: é (0xe9) is above k although its second byte is zero.
    assert ask("wcscmp", at + 0xC0, at + 0x40) == 1 and ask("wcscmp", None, at) is None
    assert ask("CompareStringOrdinal", at, less, at + 0x40, less, 1) == 2
    assert ask("CompareStringOrdinal", at, less, at + 0x40, less, 0) == 1
    assert ask("CompareStringW", 0x400, 1, at, 6, at + 0x80, less) == 2
    assert ask("CompareStringW", 0x400, 0, at + 0x40, 8, at + 0x80, 6) == 3

    engine.write(at + 0x100, b"  -42x\0" + b"0x1F\0" + b"017\0" + b"zz\0")
    assert ask("atoi", at + 0x100) == (-42) & 0xFFFFFFFF
    assert ask("strtol", at + 0x107, at + 0x200, 0) == 31
    assert int.from_bytes(engine.read(at + 0x200, 8), "little") == at + 0x10B
    assert ask("strtoul", at + 0x10C, 0, 0) == 15 and ask("strtol", at + 0x10C, 0, 10) == 17
    # Nothing that is a number: zero, and the end is where the text began.
    assert ask("strtol", at + 0x110, at + 0x200, 10) == 0
    assert int.from_bytes(engine.read(at + 0x200, 8), "little") == at + 0x110
    engine.write(at + 0x300, "77\0".encode("utf-16-le"))
    assert ask("_wtoi", at + 0x300) == 77
    assert ask("WaitForSingleObject", 4, 1000) == 0 and ask("FindNextFileW", 4, at) == 0
    # No COM class exists on the made-up machine; the one asked for is on the record.
    engine.write(at + 0x400, bytes.fromhex("11f8904576a1d011891c00a0c9054129"))
    assert ask("CoCreateInstance", at + 0x400, 0, 1, at + 0x410, at + 0x420) == 0x80040154
    assert "{4590F811-A176-11D0-891C-00A0C9054129}" in told(engine, "object asked for")[0]
    assert system.last_error == 18


def test_a_command_line_is_split_as_windows_splits_it(tmp_path: Path) -> None:
    from ouroboros.emulation.os.windows.command_line import arguments_of

    # The cases are those Wine's shell32 tests state for CommandLineToArgvW.
    assert arguments_of('"a b" c  d') == ["a b", "c", "d"]
    assert arguments_of(r'p "a\\b" a\\b \"q\"') == ["p", r"a\\b", r"a\\b", '"q"']
    assert arguments_of(r'p "x\\" y "z\\\" w"') == ["p", "x\\", "y", 'z\\" w']
    assert arguments_of('p """q""" a""b') == ["p", '"q"', "ab"]
    assert arguments_of('"C:\\dir with space\\p.exe"x y ') == [
        "C:\\dir with space\\p.exe",
        "x",
        "y",
    ]
    assert arguments_of("p") == ["p"] and arguments_of("p   ") == ["p"]

    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    at = system.allocate(0x1000)
    engine.write(at, 'p.exe -x "two words"\0'.encode("utf-16-le"))
    array = system.functions["CommandLineToArgvW"][1](system, [at, at + 0x100])
    assert array and int.from_bytes(engine.read(at + 0x100, 4), "little") == 3
    places = [int.from_bytes(engine.read(array + 8 * i, 8), "little") for i in range(4)]
    assert [engine.wide_at(place) for place in places[:3]] == ["p.exe", "-x", "two words"]
    assert places[3] == 0


@pytest.mark.parametrize("folder", ["emu-pe-x86_64", "emu-pe-i386"])
def test_threads_take_turns_wait_for_each_other_and_repeat(tmp_path: Path, folder: str) -> None:
    engine, _system, entry = machine(tmp_path, f"{folder}/threadwin.O1.exe")
    # The machine is kept every so often, the first time while two threads share a lock.
    engine.every = 50_000
    assert engine.start(entry, steps=900_000) == "the program exited with 0"
    _taken, pc, kept = engine.checkpoints[1]
    seen = kept[5]
    threads = told(engine, "thread")
    assert threads[0].endswith("with 5, to run") and "ended with 0xc" in threads[1]
    assert any(line.endswith("with 0x1e, suspended") for line in threads)
    calls = told(engine, "library call")
    assert "WaitForSingleObject(7, 0xffffffff) = waits" in calls
    # The two counting threads took turns: had one run to its end before the other
    # began, it would have ended at about half the other's step.
    ends = [e.step for e in engine.events if e.kind == "thread" and "ended with 0" in e.detail]
    counters = [step for step in ends if step > 20_000]
    assert len(counters) == 2 and counters[0] > 0.8 * counters[1]
    # From the kept state the rest of the run is the same, event for event.
    first = [(e.step, e.kind, e.detail) for e in engine.events[seen:]]
    engine.restore(kept)
    assert engine.start(pc, steps=900_000) == "the program exited with 0"
    assert [(e.step, e.kind, e.detail) for e in engine.events[seen:]] == first


@pytest.mark.parametrize("folder", ["emu-pe-x86_64", "emu-pe-i386"])
def test_a_com_object_is_a_table_of_gates_and_wmi_is_recorded(tmp_path: Path, folder: str) -> None:
    engine, system, entry = machine(tmp_path, f"{folder}/comwin.O1.exe")
    assert engine.start(entry, steps=20_000) == "the program exited with 0"
    asked = told(engine, "object asked for")
    assert asked[0].endswith("told it is not there") and asked[1].endswith("(WbemLocator): made")
    assert told(engine, "wmi") == [
        "namespace ROOT\\CIMV2 opened",
        "query: SELECT Caption FROM Win32_OperatingSystem: told there is nothing",
    ]
    calls = told(engine, "library call")
    assert any(call.startswith("IEnumWbemClassObject::Next(") for call in calls)
    # Deleting shadow copies is recorded with its technique, and nothing is deleted.
    at = system.allocate(0x100)
    engine.write(at, "Win32_ShadowCopy.ID='x'\0".encode("utf-16-le"))
    system.import_names[0] = "IWbemServices::DeleteInstance"
    engine.at = 0
    assert (
        system.functions["IWbemServices::DeleteInstance"][1](system, [1, at, 0, 0, 0]) == 0x80041002
    )
    assert engine.events[-1].technique == "T1490" and "nothing done" in engine.events[-1].detail


@pytest.mark.parametrize("folder", ["emu-pe-x86_64", "emu-pe-i386"])
def test_what_a_program_sets_up_through_com_is_recorded(tmp_path: Path, folder: str) -> None:
    from ouroboros.emulation.os.windows import com

    engine, system, entry = machine(tmp_path, f"{folder}/comset.O1.exe")
    # The fixture checks interface identity, refusals and by-value arguments itself.
    assert engine.start(entry, steps=50_000) == "the program exited with 0"
    assert told(engine, "shortcut") == [
        "shortcut saved as ouro-fixture.lnk "
        '(Path="C:\\\\Windows\\\\notepad.exe", Arguments="readme.txt"): nothing written'
    ]
    task, gone = told(engine, "scheduled task")
    assert task.startswith("task ouro fixture registered (") and "notepad.exe" in task
    assert gone == "DeleteTask ouro fixture: nothing done, told it is not there"
    assert told(engine, "wmi")[-1] == (
        'ExecMethod Win32_Process Create (CommandLine="notepad.exe"): nothing done, told it worked'
    )
    assert sum(told(engine, "object asked for")[n].endswith("told it has none") for n in (1, 3))
    # Switching the firewall off, and adding a rule, carry the technique; neither is done.
    policy = com.made(system, "INetFwPolicy2")
    assert system.functions["INetFwPolicy2::put_FirewallEnabled"][1](system, [policy, 1, 0]) == 0
    assert (engine.events[-1].detail, engine.events[-1].technique) == (
        "switched off: nothing done, told it worked",
        "T1562.004",
    )
    rule = com.made(system, "INetFwRule")
    system.functions["INetFwRule::put_LocalPorts"][1](system, [rule, 4444])
    assert (
        system.functions["INetFwRules::Add"][1](system, [com.made(system, "INetFwRules"), rule])
        == 0
    )
    assert engine.events[-1].detail.startswith("rule added (LocalPorts=0x115c)")
    # Every table has its interface's whole line of methods, the first three first.
    assert [slot.name for slot in com._slots("IExecAction")][:7] == [
        "QueryInterface", "AddRef", "Release",
        "GetTypeInfoCount", "GetTypeInfo", "GetIDsOfNames", "Invoke",
    ]  # fmt: skip


@pytest.mark.parametrize("folder", ["emu-pe-x86_64", "emu-pe-i386"])
def test_sleeps_priorities_conditions_pool_work_and_fibers(tmp_path: Path, folder: str) -> None:
    engine, system, entry = machine(tmp_path, f"{folder}/poolwin.O1.exe")
    # The fixture checks each itself and exits with the number of the first that fails.
    assert engine.start(entry, steps=2_000_000) == "the program exited with 0"
    # The half second slept alone was skipped on the clock, not stepped through.
    assert system.threads.skipped >= 500_000 and engine.cpu.steps < 400_000
    threads = told(engine, "thread")
    assert sum("made for pool work" in line for line in threads) == 5
    assert any(line.startswith("fiber ") for line in threads)


@pytest.mark.parametrize(
    ("binary", "ends"),
    [
        ("emu-elf-x86_64/pthreads.O1", "main returned 0"),
        ("emu-macho-x86_64/pthreads.O1", "main returned 0"),
        ("emu-macho-arm64/pthreads.O1", "main returned 0"),
        ("emu-elf-x86_64/cloneraw.O1", "the program exited with 0"),
    ],
)
def test_posix_threads_and_a_raw_clone_run_on_the_scheduler(
    tmp_path: Path, binary: str, ends: str
) -> None:
    engine, _system, entry = machine(tmp_path, binary)
    assert engine.start(entry, steps=2_000_000) == ends
    threads = told(engine, "thread")
    joined = " ".join(threads)
    assert " made " in joined and "ended with" in joined
    if "cloneraw" in binary:
        calls = told(engine, "system call")
        assert "futex(0x407004, 0, 0, 0, 0, 0) = waits" in calls and "exit(0) = 0" in calls


@pytest.mark.parametrize("folder", ["emu-elf-x86_64", "emu-macho-x86_64", "emu-macho-arm64"])
def test_everything_is_a_descriptor_and_a_kept_machine_keeps_its_table(
    tmp_path: Path, folder: str
) -> None:
    engine, _system, entry = machine(tmp_path, f"{folder}/fds.O1")
    engine.every = 200_000
    assert engine.start(entry, steps=900_000) == "main returned 0"
    calls = told(engine, "library call")
    # A file, a pipe and a socket pair answer the same read and write.
    assert 'read(3, "world", 5) = 5' in calls
    assert any(line.startswith('recv(4, "ping"') for line in calls)
    # A read with nothing to take sets its thread aside until another writes.
    assert any(line.startswith("read(") and line.endswith("= waits") for line in calls)
    if "elf" in folder:
        assert any(line.startswith("epoll_wait(") and line.endswith("= waits") for line in calls)
        assert any("/proc/self/status" in line for line in told(engine, "environment check"))
    # From a kept machine, open files and half-read pipes included, the rest repeats.
    _taken, pc, kept = engine.checkpoints[-1]
    seen = kept[5]
    first = [(e.step, e.kind, e.detail) for e in engine.events[seen:]]
    engine.restore(kept)
    assert engine.start(pc, steps=900_000) == "main returned 0"
    assert [(e.step, e.kind, e.detail) for e in engine.events[seen:]] == first


def test_the_debugger_changes_the_model_and_runs_commands_at_a_stop(tmp_path: Path) -> None:
    from ouroboros.emulation.debug import Debugger

    engine, process, entry = machine(tmp_path, "env-pe-x86_64/envwin.O1.exe")
    debugger = Debugger(engine, process, entry, 50_000)
    main_at = engine.analysis.program.function_named("main").entry
    # A stop whose condition never holds is passed; one that holds runs its commands.
    debugger.command("break main if 1 == 2")
    debugger.command("break main if $RSP != 0")
    for line in ("commands 2", "registers RSP", "end"):
        assert debugger.command(line) == ""
    hit = debugger.command("continue")
    assert hit.startswith("stop 2: reached") and "RSP      0x" in hit
    # A register and memory are changed in the model.
    debugger.command("set RAX 5")
    assert debugger.command("registers RAX").endswith("0x5")
    debugger.command("write $RSP 41 42")
    assert debugger.command("x $RSP 2").endswith("41 42")
    # A function is told what a person chose, and an instruction is left out.
    moment = debugger.now
    assert "from step" in debugger.command("answer IsDebuggerPresent 1")
    debugger.command(f"skip {main_at:#x}")
    assert engine.gates[main_at](engine) > main_at
    assert debugger.command("break main if 1 ~ 2").startswith("break:")
    assert len(debugger.stops) == 2
    # Before the change was made it does not hold; going on makes it again.
    debugger.command("delete 2")
    debugger.goto(moment - 40)
    assert debugger.now < moment
    assert process.patched == {} and main_at not in engine.gates
    assert debugger.command("continue").startswith("ended:")
    assert "IsDebuggerPresent() = 1 (patched)" in told(engine, "library call")
    assert 'puts("no debugger") = 1' not in told(engine, "library call")
    assert len(debugger.command("patches").splitlines()) == 4


def test_random_bytes_asked_of_windows_are_the_models_own_and_said_so(tmp_path: Path) -> None:
    engine, process, _entry = machine(tmp_path, "env-pe-x86_64/envwin.O1.exe")
    at = process.allocate(64)
    _count, generate = process.functions["CryptGenRandom"]
    assert generate(process, [7, 16, at]) == 1 and generate(process, [7, 16, at + 16]) == 1
    first, second = engine.read(at, 16), engine.read(at + 16, 16)
    assert first != second and len(set(first)) > 8
    assert told(engine, "random")[0].startswith("16 bytes asked for")
    assert process.functions["BCryptGenRandom"][1](process, [0, at, 8, 0]) == 0


def test_the_windows_provider_computes_hashes_keys_and_ciphers(tmp_path: Path) -> None:
    import hashlib

    from ouroboros.emulation.os.windows import crypt

    # The published vectors for one block of AES-128 and AES-256, and for RC4.
    plain = bytes.fromhex("00112233445566778899aabbccddeeff")
    for size, wanted in (
        (16, "69c4e0d86a7b0430d8cdb78070b4c55a"),
        (32, "8ea2b7ca516745bfeafc49904b496089"),
    ):
        keys = crypt.schedule(bytes(range(size)))
        assert crypt.aes_block(keys, plain).hex() == wanted
        assert crypt.aes_block(keys, bytes.fromhex(wanted), True) == plain
    assert crypt.Key(crypt.RC4, b"Key").rc4(b"Plaintext").hex() == "bbf316e8d940af0ad3"

    engine, process, _entry = machine(tmp_path, "env-pe-x86_64/envwin.O1.exe")
    at = process.allocate(4096)
    out, size = at + 2048, at + 3072

    def call(name: str, *args: int) -> int | None:
        return process.functions[name][1](process, list(args))

    def handle() -> int:
        return int.from_bytes(engine.read(out, 8), "little")

    def sized(count: int) -> None:
        engine.write(size, count.to_bytes(4, "little"))

    # A hash, then a key derived from it: longer than the hash, so stretched.
    engine.write(at, b"abc")
    assert call("CryptCreateHash", 7, 0x8004, 0, 0, out) == 1
    digest = handle()
    assert call("CryptHashData", digest, at, 3, 0) == 1
    sized(64)
    assert call("CryptGetHashParam", digest, 2, at + 64, size, 0) == 1
    assert engine.read(at + 64, 20) == hashlib.sha1(b"abc").digest()
    assert call("CryptCreateHash", 7, 0x1234, 0, 0, out) == 0 and process.last_error == 0x80090008
    assert call("CryptDeriveKey", 7, 0x6610, digest, 0, out) == 1
    key = handle()
    padded = hashlib.sha1(b"abc").digest().ljust(64, b"\0")
    wanted = b"".join(hashlib.sha1(bytes(p ^ b for b in padded)).digest() for p in (0x36, 0x5C))
    assert process.store.crypto[key].material == wanted[:32]
    # Twenty bytes are enciphered to two blocks and come back as they were.
    message = b"twenty bytes of text"
    engine.write(at, message)
    sized(20)
    assert call("CryptEncrypt", key, 0, 1, 0, 0, size, 0) == 1
    assert int.from_bytes(engine.read(size, 4), "little") == 32
    sized(20)
    assert call("CryptEncrypt", key, 0, 1, 0, at, size, 16) == 0 and process.last_error == 234
    sized(20)
    assert call("CryptEncrypt", key, 0, 1, 0, at, size, 64) == 1
    assert engine.read(at, 20) != message and "T1486" in [e.technique for e in engine.events]
    assert call("CryptDecrypt", key, 0, 1, 0, at, size) == 1
    assert engine.read(at, 20) == message and int.from_bytes(engine.read(size, 4), "little") == 20
    # A session key leaves wrapped by an RSA key and comes back through its private half.
    assert call("CryptGenKey", 7, 1, 512 << 16, out) == 1
    pair = handle()
    sized(1024)
    assert call("CryptExportKey", key, pair, 1, 0, at, size) == 1
    length = int.from_bytes(engine.read(size, 4), "little")
    assert length == 12 + 64
    assert call("CryptImportKey", 7, at, length, pair, 0, out) == 1
    assert process.store.crypto[handle()].material == wanted[:32]
    sized(1024)
    assert call("CryptExportKey", pair, 0, 7, 0, at, size) == 1
    assert call("CryptImportKey", 7, at, 1024, 0, 0, out) == 1
    assert process.store.crypto[handle()].d == process.store.crypto[pair].d
    kinds = " ".join(told(engine, "key"))
    assert "derived from a sha1 hash" in kinds and "512-bit RSA, private" in kinds
    assert call("CryptDestroyKey", key) == 1 and call("CryptDecrypt", key, 0, 1, 0, at, size) == 0


@pytest.mark.parametrize(
    ("binary", "ends"),
    [
        ("emu-pe-x86_64/threadwin.O1.exe", "the program exited with 0"),
        ("emu-elf-x86_64/fds.O1", "main returned 0"),
    ],
)
def test_a_machine_kept_in_a_file_goes_on_to_the_same_end(
    tmp_path: Path, binary: str, ends: str
) -> None:
    from ouroboros.emulation import keep

    engine, _process, entry = machine(tmp_path, binary)
    assert engine.start(entry, steps=900_000) == ends
    whole = [(e.step, e.kind, e.detail) for e in engine.events]

    (tmp_path / "kept").mkdir()
    engine, process, entry = machine(tmp_path / "kept", binary)
    keep.watch(engine)
    engine.start(entry, steps=900_000)
    file = tmp_path / "machine"
    at = keep.write(engine, process, file)
    assert at is not None and 0 < at < engine.cpu.steps

    # Another process, loaded afresh as a later run would be, goes on from the file.
    (tmp_path / "later").mkdir()
    engine, process, _entry = machine(tmp_path / "later", binary)
    pc = keep.read(engine, process, file)
    assert engine.cpu.steps == at
    assert engine.start(pc, steps=900_000) == ends
    assert [(e.step, e.kind, e.detail) for e in engine.events] == whole
    # A file that names anything but this package's records is refused.
    import pickle

    file.write_bytes(pickle.dumps(print))
    with pytest.raises(pickle.UnpicklingError):
        keep.read(engine, process, file)


def test_the_made_up_windows_machine_has_one_fixed_drive(tmp_path: Path) -> None:
    engine, process, _entry = machine(tmp_path, "env-pe-x86_64/envwin.O1.exe")
    at = process.allocate(64)
    assert process.functions["GetLogicalDriveStringsW"][1](process, [2, at]) == 5
    assert process.functions["GetLogicalDriveStringsW"][1](process, [32, at]) == 4
    assert engine.read(at, 10) == "C:\\\0\0".encode("utf-16-le")
    assert process.functions["GetLogicalDrives"][1](process, []) == 4
    assert process.functions["GetDriveTypeW"][1](process, [at]) == 3
    engine.write(at, "Z:\\\0".encode("utf-16-le"))
    assert process.functions["GetDriveTypeW"][1](process, [at]) == 1


def test_completion_ports_extension_functions_and_module_handles(tmp_path: Path) -> None:
    from uuid import UUID

    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    at = system.allocate(0x1000)

    def ask(name: str, *args: int) -> int | None:
        return system.functions[name][1](system, list(args))

    def word(place: int) -> int:
        return int.from_bytes(engine.read(place, 8), "little")

    # A handle is given only for a library the process holds; asking loads nothing.
    engine.write(at, b"mscoree.dll\0kernel32.dll\0")
    before = dict(system.modules)
    assert ask("GetModuleHandleA", at) == 0 and system.last_error == 126
    assert ask("GetModuleHandleExA", 0, at, at + 0x40) == 0 and word(at + 0x40) == 0
    assert system.modules == before
    assert ask("GetModuleHandleA", at + 12) == system.modules["kernel32"]
    assert ask("GetModuleHandleExA", 0, at + 12, at + 0x40) == 1
    assert word(at + 0x40) == system.modules["kernel32"]

    # A port hands packets out oldest first, and an empty one answers that the time ran out.
    none = (1 << 64) - 1
    port = ask("CreateIoCompletionPort", none, 0, 0, 0)
    assert ask("PostQueuedCompletionStatus", port, 7, 0x11, 0x2000) == 1
    assert ask("PostQueuedCompletionStatus", port, 9, 0x22, 0x3000) == 1
    assert ask("GetQueuedCompletionStatus", port, at + 0x80, at + 0x88, at + 0x90, 0) == 1
    assert (word(at + 0x80) & 0xFFFFFFFF, word(at + 0x88), word(at + 0x90)) == (7, 0x11, 0x2000)
    assert ask("GetQueuedCompletionStatus", port, at + 0x80, at + 0x88, at + 0x90, 50) == 1
    assert word(at + 0x88) == 0x22
    assert ask("GetQueuedCompletionStatus", port, at + 0x80, at + 0x88, at + 0x90, 50) == 0
    assert system.last_error == 258 and word(at + 0x90) == 0
    assert ask("GetQueuedCompletionStatus", 0x9999, at, at, at, 0) == 0 and system.last_error == 6

    # ConnectEx is handed out by its identifier, and its answer arrives on the socket's port.
    socket = ask("WSASocketW", 2, 1, 6, 0, 0, 1)
    assert ask("CreateIoCompletionPort", socket, port, 0x77, 0) == port
    engine.write(at + 0x100, UUID("25a207b9-ddf3-4660-8ee9-76e58c74063e").bytes_le)
    control = (socket, 0xC8000006, at + 0x100, 16, at + 0x120, 8, at + 0x130, 0, 0)
    assert ask("WSAIoctl", *control) == 0
    assert system.import_names[word(at + 0x120)] == "ConnectEx"
    engine.write(at + 0x100, bytes(16))
    assert ask("WSAIoctl", *control) == 0xFFFFFFFF and system.last_error == 10045
    engine.write(at + 0x140, b"\x02\x00\x00\x50\xc0\x00\x02\x01" + bytes(8))
    system.forced[("does anyone answer (connect)", 0)] = 1
    assert ask("ConnectEx", socket, at + 0x140, 16, 0, 0, 0, 0x4000) == 0
    assert system.last_error == 997
    assert ask("GetQueuedCompletionStatus", port, at + 0x80, at + 0x88, at + 0x90, 0) == 0
    assert system.last_error == 1225 and (word(at + 0x88), word(at + 0x90)) == (0x77, 0x4000)
    assert ask("ConnectEx", socket, at + 0x140, 16, 0, 0, 0, 0x4000) == 0
    assert ask("GetQueuedCompletionStatusEx", port, at + 0x200, 4, at + 0x80, 0, 0) == 1
    assert (word(at + 0x200), word(at + 0x208), word(at + 0x210)) == (0x77, 0x4000, 0)


def test_a_snapshot_lists_an_ordinary_desktops_processes(tmp_path: Path) -> None:
    from ouroboros.emulation.os.windows import hide

    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    at = system.allocate(0x1000)

    def ask(name: str, *args: int) -> int | None:
        return system.functions[name][1](system, list(args))

    snapshot, names, ids = ask("CreateToolhelp32Snapshot", 2, 0), [], []
    found = ask("Process32FirstW", snapshot, at)
    while found:
        ids.append(int.from_bytes(engine.read(at + 8, 4), "little"))
        names.append(engine.read(at + 44, 520).decode("utf-16-le").split("\0")[0])
        found = ask("Process32NextW", snapshot, at)
    assert system.last_error == 18 and len(names) == len(hide.PROCESSES) + 1
    assert names[1] == "System" and "explorer.exe" in names and names[-1] == "netwin.O1.exe"
    assert ids[-1] == ask("GetCurrentProcessId") == hide.PID
    # The program's parent is the desktop shell, and no analysis tool is listed.
    assert int.from_bytes(engine.read(at + 32, 4), "little") == hide.SHELL
    assert not any(mark in name.lower() for name in names for mark in hide.MARKS)


def test_files_are_copied_moved_and_changed_through_a_handle(tmp_path: Path) -> None:
    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    at = system.allocate(0x1000)

    def ask(name: str, *args: int) -> int | None:
        return system.functions[name][1](system, list(args))

    for place, text in ((0, system.path), (0x200, "C:\\a.bin"), (0x400, "C:\\b.bin")):
        engine.write(at + place, (text + "\0").encode("utf-16-le"))
    assert ask("CopyFileW", at + 0x400, at + 0x200, 0) == 0 and system.last_error == 2
    assert ask("CopyFileW", at, at + 0x200, 1) == 1
    assert bytes(system.store.files["c:\\a.bin"][:2]) == b"MZ"
    assert ask("CopyFileW", at, at + 0x200, 1) == 0 and system.last_error == 80
    assert ask("MoveFileW", at + 0x200, at + 0x400) == 1
    assert "c:\\a.bin" not in system.store.files and "c:\\b.bin" in system.store.files
    # A stream renamed and the file marked for deletion through its handle are both told.
    handle = ask("CreateFileW", at + 0x400, 0x10000, 7, 0, 3, 0x80, 0)
    engine.write(at + 0x600, bytes(16) + (8).to_bytes(4, "little") + ":wtf".encode("utf-16-le"))
    assert ask("SetFileInformationByHandle", handle, 3, at + 0x600, 32) == 1
    engine.write(at + 0x700, b"\x01")
    assert ask("SetFileInformationByHandle", handle, 4, at + 0x700, 1) == 1
    assert told(engine, "file renamed") == ["c:\\b.bin to :wtf"]
    assert told(engine, "file deleted") and "c:\\b.bin" not in system.store.files
    assert ask("SetFileInformationByHandle", 0x9999, 4, at + 0x700, 1) == 0


def test_a_write_over_a_library_function_is_told_once(tmp_path: Path) -> None:
    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    gate = system.gate_for("AmsiScanBuffer", "amsi.dll")
    # As the processor stores: the patch lands, and the record names the function.
    for _ in range(2):
        engine.cpu.write_memory(gate, 1, 0xC3)
    assert told(engine, "library code written") == ["the first bytes of AmsiScanBuffer"]
    assert engine.events[-1].technique == "T1562.001" and engine.read(gate, 1) == b"\xc3"
    # A call of the function now runs what was written: mov eax, 0x80070057; ret.
    for place, byte in enumerate(bytes.fromhex("b857000780c3")):
        engine.cpu.write_memory(gate + place, 1, byte)
    from ouroboros.emulation.os.process import RETURNED

    system.enter(gate, [0, 0, 0, 0, 0, 0], RETURNED)
    assert engine.start(gate, steps=100).startswith("main returned")
    assert engine.reg_read("EAX") == 0x80070057
    assert told(engine, "library call")[-1].startswith("AmsiScanBuffer(...) runs the bytes")


@pytest.mark.parametrize("folder", ["emu-pe-x86_64", "emu-pe-i386"])
def test_a_library_is_attached_as_the_loader_does_and_an_export_is_called(
    tmp_path: Path, folder: str, capsys: pytest.CaptureFixture[str]
) -> None:
    engine, _, entry = machine(tmp_path, f"{folder}/dllwin.O1.dll")
    assert engine.start(entry, steps=2_000_000) == "main returned 1"
    assert any("dllwin-attached" in line for line in told(engine, "library call"))
    # Started at the export by name, with no attach before it.
    copy = tmp_path / "dllwin.O1.dll"
    assert main(["emulate", str(copy), "--begin", "answer", "--steps", "100000"]) == 0
    assert "main returned 7" in capsys.readouterr().err


def test_an_account_asked_for_is_recorded_and_none_is_made(tmp_path: Path) -> None:
    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    at = system.allocate(0x1000)
    for place, text in ((0x100, "helper"), (0x200, "Pa55"), (0x300, "Administrators")):
        engine.write(at + place, (text + "\0").encode("utf-16-le"))
    system.words(at, at + 0x100, at + 0x200)
    system.words(at + 0x40, at + 0x100)
    assert system.functions["NetUserAdd"][1](system, [0, 1, at, 0]) == 0
    assert (
        system.functions["NetLocalGroupAddMembers"][1](system, [0, at + 0x300, 3, at + 0x40, 1])
        == 0
    )
    assert told(engine, "account asked for") == [
        "user 'helper' with password 'Pa55'",
        "['helper'] into group 'Administrators'",
    ]
    assert [event.technique for event in engine.events[-2:]] == ["T1136.001", "T1098"]


def test_decoded_text_leaves_out_chance_bytes_and_what_the_model_gave(tmp_path: Path) -> None:
    import hashlib

    from ouroboros.emulation.observers import DecodedText
    from ouroboros.emulation.os.windows import hide

    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    at = system.allocate(0x2000)
    # A buffer of bytes with no meaning, holding short printable runs by chance and one
    # real line; and a copy of an environment line the model itself gave.
    noise = bytearray(hashlib.shake_256(b"fixture").digest(0x800))
    noise[0x100:0x105], noise[0x1FF], noise[0x105] = b"Ab3xZ", 0, 0
    planted = b"\0https://example.invalid/gate\0"
    noise[0x400 : 0x400 + len(planted)] = planted
    line = next(iter(sorted(system.given()))).encode()
    for place, data in ((at, bytes(noise)), (at + 0x1000, line + b"\0")):
        for index, byte in enumerate(data):
            engine.cpu.write_memory(place + index, 1, byte)
    DecodedText().finish(engine)
    lines = told(engine, "decoded text")
    assert any("https://example.invalid/gate" in text for text in lines)
    assert not any("Ab3xZ" in text or hide.USER in text for text in lines) and len(lines) < 4


def test_the_newer_crypto_interface_ciphers_and_hashes(tmp_path: Path) -> None:
    import hashlib

    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    at = system.allocate(0x1000)

    def ask(name: str, *args: int) -> int | None:
        return system.functions[name][1](system, list(args))

    def word(place: int, size: int = 8) -> int:
        return int.from_bytes(engine.read(place, size), "little")

    def wide(place: int, text: str) -> int:
        engine.write(at + place, (text + "\0").encode("utf-16-le"))
        return at + place

    # AES-128 in CBC: the block of FIPS-197 appendix C.1 with a zero IV, there and back.
    assert ask("BCryptOpenAlgorithmProvider", at, wide(0x40, "AES"), 0, 0) == 0
    aes = word(at)
    assert (
        ask(
            "BCryptSetProperty",
            aes,
            wide(0x80, "ChainingMode"),
            wide(0xC0, "ChainingModeGCM"),
            32,
            0,
        )
        == 0xC00000BB
    )
    assert ask("BCryptGetProperty", aes, wide(0x80, "ObjectLength"), at + 8, 4, at + 16, 0) == 0
    engine.write(at + 0x100, bytes(range(16)))
    assert ask("BCryptGenerateSymmetricKey", aes, at + 8, 0, 0, at + 0x100, 16, 0) == 0
    key = word(at + 8)
    plain = bytes.fromhex("00112233445566778899aabbccddeeff")
    engine.write(at + 0x200, plain)
    engine.write(at + 0x240, bytes(16))
    cipher = (key, at + 0x200, 16, 0, at + 0x240, 16, at + 0x280, 16, at + 16, 0)
    assert ask("BCryptEncrypt", *cipher) == 0
    assert engine.read(at + 0x280, 16).hex() == "69c4e0d86a7b0430d8cdb78070b4c55a"
    engine.write(at + 0x240, bytes(16))
    assert (
        ask("BCryptDecrypt", key, at + 0x280, 16, 0, at + 0x240, 16, at + 0x2C0, 16, at + 16, 0)
        == 0
    )
    assert engine.read(at + 0x2C0, 16) == plain and told(engine, "key") and told(engine, "cipher")
    assert ask("BCryptDecrypt", 0x9999, at, 16, 0, 0, 0, at, 16, at + 16, 0) == 0xC0000008

    assert ask("BCryptOpenAlgorithmProvider", at, wide(0x40, "SHA256"), 0, 0) == 0
    assert ask("BCryptCreateHash", word(at), at + 8, 0, 0, 0, 0, 0) == 0
    engine.write(at + 0x300, b"abc")
    assert ask("BCryptHashData", word(at + 8), at + 0x300, 3, 0) == 0
    assert ask("BCryptFinishHash", word(at + 8), at + 0x340, 32, 0) == 0
    assert engine.read(at + 0x340, 32) == hashlib.sha256(b"abc").digest()
    assert ask("BCryptOpenAlgorithmProvider", at, wide(0x40, "ECDH_P256"), 0, 0) == 0xC00000BB


def test_security_identifiers_are_built_named_and_asked_about(tmp_path: Path) -> None:
    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    at = system.allocate(0x1000)

    def ask(name: str, *args: int) -> int | None:
        return system.functions[name][1](system, list(args))

    engine.write(at, bytes([0, 0, 0, 0, 0, 5]))
    # As a compiler passes them: a byte and 32-bit values with other bits above them.
    junk = 0x2_0000_0000
    assert (
        ask("AllocateAndInitializeSid", at, 0x202, junk | 32, 544, junk, 0, 0, 0, 0, 0, at + 8) == 1
    )
    sid = int.from_bytes(engine.read(at + 8, 8), "little")
    system.put(at + 0x10, 64)
    system.put(at + 0x18, 64)
    assert (
        ask("LookupAccountSidW", 0, sid, at + 0x100, at + 0x10, at + 0x200, at + 0x18, at + 0x20)
        == 1
    )
    assert system.text(at + 0x100, True) == "Administrators"
    assert system.text(at + 0x200, True) == "BUILTIN"
    assert (
        ask("CheckTokenMembership", 0, sid, at + 0x28) == 1 and engine.read(at + 0x28, 1) == b"\0"
    )
    system.words(at + 0x40, sid)
    engine.write(at + 0x300, "Administrators\0".encode("utf-16-le"))
    assert ask("NetLocalGroupAddMembers", 0, at + 0x300, 0, at + 0x40, 1) == 0
    assert told(engine, "account asked for") == ["['S-1-5-32-544'] into group 'Administrators'"]


def test_a_list_linked_through_the_programs_memory(tmp_path: Path) -> None:
    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    at = system.allocate(0x100)

    def ask(name: str, *args: int) -> int | None:
        return system.functions[name][1](system, list(args))

    ask("InitializeSListHead", at)
    assert ask("InterlockedPushEntrySList", at, at + 0x20) == 0
    assert ask("InterlockedPushEntrySList", at, at + 0x40) == at + 0x20
    assert ask("QueryDepthSList", at) == 2
    assert ask("InterlockedPopEntrySList", at) == at + 0x40 and ask("QueryDepthSList", at) == 1
    assert ask("InterlockedPushEntrySList", at, at + 0x60) == at + 0x20
    engine.at = system.gate_for("InterlockedFlushSList")
    assert ask("InterlockedFlushSList", at) == at + 0x60 and ask("QueryDepthSList", at) == 0


def test_services_asked_for_are_recorded_and_none_is_made(tmp_path: Path) -> None:
    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    at = system.allocate(0x1000)
    for place, text in ((0x100, "Helper"), (0x200, "C:\\h.exe"), (0x300, "vss")):
        engine.write(at + place, (text + "\0").encode("utf-16-le"))

    def ask(name: str, *arguments: int) -> object:
        return system.functions[name][1](system, list(arguments))

    manager = ask("OpenSCManagerW", 0, 0, 0xF003F)
    assert isinstance(manager, int) and manager
    # A service nobody made is not there, and the error says so.
    assert ask("OpenServiceW", manager, at + 0x300, 0x20) == 0 and system.last_error == 1060
    made = ask(
        "CreateServiceW", manager, at + 0x100, 0, 0xF01FF, 0x10, 2, 1, at + 0x200, 0, 0, 0, 0, 0
    )
    assert isinstance(made, int) and made
    # Not running yet, so a stop is refused; then started, stopped and deleted.
    assert ask("ControlService", made, 1, at) == 0 and system.last_error == 1062
    assert ask("StartServiceW", made, 0, 0) == 1 and ask("StartServiceW", made, 0, 0) == 0
    assert system.last_error == 1056
    assert ask("QueryServiceStatusEx", made, 0, at, 36, at + 0x40) == 1
    assert int.from_bytes(engine.read(at + 4, 4), "little") == 4
    assert ask("ControlService", made, 1, at) == 1
    assert int.from_bytes(engine.read(at + 4, 4), "little") == 1
    assert ask("DeleteService", made) == 1 and ask("CloseServiceHandle", made) == 1
    assert ask("CloseServiceHandle", made) == 0 and system.last_error == 6
    assert ask("StartServiceCtrlDispatcherW", at) == 0 and system.last_error == 1063
    kinds = [event.kind for event in engine.events if event.kind.startswith("service")]
    assert kinds == [
        "service asked for",
        "service start asked for",
        "service stop asked for",
        "service deletion asked for",
    ]
    assert told(engine, "service asked for") == [
        "'Helper' running 'C:\\\\h.exe', started automatically"
    ]


def test_the_shells_folders_are_an_ordinary_desktops(tmp_path: Path) -> None:
    engine, system, _ = machine(tmp_path, "emu-pe-x86_64/netwin.O1.exe")
    at = system.allocate(0x400)
    # Roaming application data, asked for with the bit that says to make it.
    assert system.functions["SHGetFolderPathW"][1](system, [0, 0x801A, 0, 0, at]) == 0
    roaming = "C:\\Users\\m.keller\\AppData\\Roaming"
    assert engine.read(at, 2 * len(roaming) + 2).decode("utf-16-le") == roaming + "\0"
    assert system.functions["SHGetSpecialFolderPathA"][1](system, [0, at, 0x24, 0]) == 1
    assert engine.read(at, 11) == b"C:\\Windows\0"
    # A number no folder has.
    assert system.functions["SHGetFolderPathA"][1](system, [0, 0xF0, 0, 0, at]) == 0x80070057


def test_a_rex_byte_before_another_prefix_is_passed_over() -> None:
    """Padding seen in a real loader: `4c 66 90` is a no-operation three bytes long."""
    from ouroboros.emulation.cpu import _ignored

    assert _ignored(bytes.fromhex("4c6690")) == 1
    from ouroboros.emulation.cpu import _plain_nop

    assert _plain_nop(bytes.fromhex("4b0f1f00")) == bytes.fromhex("430f1f00")
    assert _plain_nop(bytes.fromhex("48895c2418")) == bytes.fromhex("48895c2418")
    assert _ignored(bytes.fromhex("4c4b434b48660f1f0400")) == 5
    # A REX byte directly before the operation code is the instruction's own.
    assert _ignored(bytes.fromhex("48895c2418")) == 0 and _ignored(b"\x90") == 0


def test_a_library_image_has_the_c_names_and_winsocks_own_numbers(tmp_path: Path) -> None:
    """What a program that walks an export table itself must find there."""
    import struct

    engine, system, _ = machine(tmp_path, "emu-pe-i386/comset.O1.exe")

    def table(base: int) -> tuple[list[int], dict[str, int]]:
        new = struct.unpack("<I", engine.read(base + 0x3C, 4))[0]
        at = base + struct.unpack("<I", engine.read(base + new + 0x18 + 96, 4))[0]
        count, functions, pointers, ordinals = struct.unpack("<I3I", engine.read(at + 24, 16))
        gates = list(struct.unpack(f"<{count}I", engine.read(base + functions, 4 * count)))
        places = struct.unpack(f"<{count}I", engine.read(base + pointers, 4 * count))
        slots = struct.unpack(f"<{count}H", engine.read(base + ordinals, 2 * count))
        names = [engine.read(base + place, 64).split(b"\0")[0].decode() for place in places]
        return gates, dict(zip(names, slots, strict=True))

    base = system.module("ws2_32")
    gates, slots = table(base)
    # Ordinal 115 is WSAStartup and 15 is ntohs, whatever the names' order.
    assert slots["WSAStartup"] == 114 and slots["ntohs"] == 14
    assert system.import_names[base + gates[114]] == "WSAStartup"
    assert sorted(slots.values()) == list(range(len(slots)))
    _, c = table(system.module("ntdll"))
    assert "_snwprintf" in c and "memcpy" in c and "NtClose" in c
    assert system.popped("_snwprintf", None) == 0


def test_no_moment_is_kept_after_a_call_with_no_model(tmp_path: Path) -> None:
    """A kept machine must not hold an answer that a model written later would change."""
    from ouroboros.emulation import keep

    engine, system, entry = machine(tmp_path, "emu-pe-i386/comset.O1.exe")
    keep.watch(engine)
    engine.every = 50
    engine.start(entry, steps=400)
    engine.held = engine.cpu.steps
    engine.start(engine.cpu.pc, steps=400)
    assert engine.checkpoints[-1][0] <= engine.held
    assert (keep.write(engine, system, tmp_path / "kept") or 0) <= engine.held


def test_the_record_of_who_stored_a_byte_is_a_table_a_page() -> None:
    from ouroboros.emulation.cpu import Writers

    writers = Writers()
    writers.note(0x1FFE, 4, 0x401000)  # across the end of a page
    writers.note(0x5000, 1, 0x402000)
    assert list(writers) == [0x1FFE, 0x1FFF, 0x2000, 0x2001, 0x5000]
    assert writers[0x2001] == 0x401000 and writers.get(0x2002) is None and 0x5000 in writers
    first = writers.held()
    writers.note(0x5001, 1, 0x403000)
    second = writers.held()
    # A page nothing stored to since is the same object in both, so a checkpoint is cheap.
    assert second[1] is first[1] and second[5] is not first[5]
    assert list(Writers(first)) == [0x1FFE, 0x1FFF, 0x2000, 0x2001, 0x5000]
    # A machine kept when the record was a dict of bytes is still read.
    assert Writers({0x10: 0x401000, 0x11: 0x401000})[0x11] == 0x401000


def test_an_export_with_a_number_and_no_name_is_started_by_its_number(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """As `rundll32 library,#3` asks for it: the loader names it `ordinal_3`."""
    copy = tmp_path / "ordwin.O1.dll"
    copy.write_bytes((CORPUS / "emu-pe-x86_64" / "ordwin.O1.dll").read_bytes())
    assert main(["emulate", str(copy), "--begin", "#3", "--steps", "10000"]) == 0
    assert "main returned 9" in capsys.readouterr().err
