from pathlib import Path

import pytest

from ouroboros.__main__ import main
from ouroboros.abi.profiles import conventions
from ouroboros.analysis.session import Analysis
from ouroboros.analysis.superset import (
    MANY,
    NO_DELTA,
    S_REG,
    UNKNOWN,
    Facts,
    Registers,
    scan,
    superset_of,
)
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import load_binary
from ouroboros.sleigh.language import Language

CORPUS = Path(__file__).resolve().parents[1] / "corpus"
# The corpus has no `-O1` build of this program; `-O2` is the optimised one.
BINARY = CORPUS / "elf-x86_64" / "basic.O2"
BASE = 0x1000


@pytest.fixture(scope="module")
def language() -> Language:
    return Language("x86:LE:64:default")


def facts(language: Language, code: str, k: int = 3) -> Facts:
    record, registers = superset_of(
        language, conventions(language, "gcc"), bytes.fromhex(code), BASE
    )
    return Facts(record, registers, k)


def test_a_wrong_offset_that_meets_the_right_stream(language: Language) -> None:
    found = facts(
        language,
        "b806000000"  # 0: mov eax, 6
        "c3"  # 5: ret
        "ebf9"  # 6: jmp 1, into the middle of the first instruction
        "74fc"  # 8: jz 6
        "c3",  # 10: ret
    )
    record = found.record
    assert list(record.length) == [5, 0, 2, 2, 2, 1, 2, 1, 2, 1, 1]
    # Offset 1 is no instruction. Offset 2 runs through 4 into the jump at 6,
    # and 6 jumps to 1, so all of them go, with 7 (which falls into 8) and 8
    # (whose branch goes to 6, though what follows it is sound).
    assert [at for at, gone in enumerate(found.struck) if gone] == [1, 2, 4, 6, 7, 8]
    # Offset 3 is not where an instruction starts, but it reaches the real
    # return at 5 and nothing bad, so it stays.
    assert record.length[3] == 2 and not found.struck[3]
    assert found.depths(BASE + 3) == [(0, 0, 0, 1)]
    assert not found.score(BASE + 6).passes
    # Successors come before what leads to them.
    order = list(found.order)
    assert order.index(5) < order.index(0) and order.index(10) < order.index(9)


def test_what_one_instruction_does(language: Language) -> None:
    record = facts(language, "534883ec10c94883e4f0").record
    assert [record.delta[at] for at in (0, 1, 5, 6)] == [-8, -16, NO_DELTA, NO_DELTA]


def test_stack_depth_of_a_small_function(language: Language) -> None:
    found = facts(
        language,
        "53"  # 0: push rbx
        "4883ec10"  # 1: sub rsp, 16
        "4889fb"  # 5: mov rbx, rdi
        "4883c410"  # 8: add rsp, 16
        "5b"  # 12: pop rbx
        "c3",  # 13: ret
    )
    # Base, depth, deepest, paths: level at the start, 24 bytes down at most.
    assert found.depths(BASE) == [(0, 0, -24, 1)]
    assert found.depths(BASE + 1) == [(0, 8, -16, 1)]
    assert found.depths(BASE + 8) == [(0, 24, 0, 1)]
    assert found.depths(BASE + 13) == [(0, 0, 0, 1)]
    start = found.score(BASE)
    assert start.passes and not start.reasons
    assert found.sources(BASE)["RBX"][:2] == (S_REG, found.registers.names.index("RBX"))
    # Starting after the push leaves the stack off and RBX loaded from nowhere.
    late = found.score(BASE + 1)
    assert not late.passes
    assert any("+8 bytes off" in reason for reason in late.reasons)
    assert any("RBX" in reason and "nothing stored" in reason for reason in late.reasons)


def test_stack_depth_through_a_frame_pointer(language: Language) -> None:
    found = facts(
        language,
        "55"  # push rbp
        "4889e5"  # mov rbp, rsp
        "53"  # push rbx
        "4883ec18"  # sub rsp, 24
        "488b5df8"  # mov rbx, [rbp - 8]
        "c9"  # leave
        "c3",  # ret
    )
    assert found.score(BASE).passes
    assert found.depths(BASE)[0][:2] == (0, 0)
    # Before `leave` the depth is counted from RBP, which the stack pointer is taken from.
    assert found.depths(BASE + 13) == [(found.registers.names.index("RBP"), 8, 0, 1)]
    assert not found.score(BASE + 4).passes


def test_depths_that_disagree(language: Language) -> None:
    code = "740150c3"  # jz to the ret; push rax; ret
    assert facts(language, code).depths(BASE) == [(0, 0, 0, 1), (0, -8, -8, 1)]
    assert facts(language, code, k=1).depths(BASE) == [(MANY, 0, 0, 2)]
    # `and rsp, -16` leaves a depth nobody can count.
    assert facts(language, "4883e4f0c3").depths(BASE) == [(UNKNOWN, 0, 0, 1)]
    # A loop is gone over a bounded number of times, and its paths agree.
    loop = facts(language, "4883c00175fac3")  # add rax, 1; jnz 0; ret
    assert 2 in loop.sizes
    assert loop.depths(BASE)[0][:3] == (0, 0, 0) and loop.score(BASE).passes


def test_saved_registers_and_registers_that_must_be_set(language: Language) -> None:
    clobbered = facts(language, "4889fbc3").score(BASE)  # mov rbx, rdi; ret
    assert clobbered.reasons == ["RBX at the return is RDI on 1 of 1 paths"]
    needs = facts(language, "488b03c3")  # mov rax, [rbx]; ret
    assert needs.needed(BASE) == ["RSP", "RBX"]
    assert needs.score(BASE).reasons == ["uses RBX as an address before setting it"]
    # An argument register is set by whoever calls.
    assert facts(language, "488b07c3").score(BASE).passes
    # Two paths keep RBX and one overwrites it: the majority is believed.
    voted = facts(language, "740574034889fbc3")  # jz ret; jz ret; mov rbx, rdi; ret
    assert voted.sources(BASE)["RBX"][3:] == (2, 3) and voted.score(BASE).passes


def test_a_call_that_does_not_come_back(language: Language) -> None:
    found = facts(
        language,
        "4883ec08"  # 0: sub rsp, 8
        "85ff"  # 4: test edi, edi
        "7405"  # 6: jz 13
        "4883c408"  # 8: add rsp, 8
        "c3"  # 12: ret
        "e800100000"  # 13: call something far away, which never returns
        "53"  # 18: push rbx, the start of the next function
        "5b"  # 19: pop rbx
        "c3",  # 20: ret
    )
    assert [at for at, cut in enumerate(found.noreturn) if cut] == [13]
    # The next function's return is not one of this function's.
    assert found.depths(BASE) == [(0, 0, -8, 1)]
    assert found.score(BASE).passes and found.score(BASE + 18).passes
    assert found.score(BASE + 13).notes == ["no return is reached"]


def test_data_among_code(language: Language) -> None:
    found = facts(language, "c3" + "06" * 20 + "c3")
    assert found.data_regions() == [(BASE + 1, 20)]
    assert facts(language, "c3" + "06" * 4 + "c3").data_regions() == [], "too short to tell"


def test_function_starts_of_a_real_program(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    project = tmp_path / "p.ouro"
    load_binary(BINARY, project).close()
    with ProgramDB(project, BINARY) as program:
        analysis = Analysis(program)
        try:
            text = next(s for s in program.segments() if s.name == ".text")
            registers = Registers(analysis.language, analysis.conventions)
            record, fresh = scan(analysis, registers, text.start, text.stop)
            assert fresh == text.size == len(record)
            again, fresh = scan(analysis, registers, text.start, text.stop)
            assert fresh == 0 and again.pack() == record.pack(), "read back, not decoded again"
            found = Facts(record, registers)
            starts = {
                symbol.name: symbol.address
                for symbol in program.symbols("function")
                if text.start <= symbol.address < text.stop
            }
            assert {"main", "fib", "gcd", "collatz", "_start"} <= set(starts)
            for name, address in starts.items():
                verdict = found.score(address)
                assert verdict.passes, (name, verdict.reasons)
            # `_start` never returns, so there was nothing to judge it by.
            assert found.score(starts["_start"]).notes == ["no return is reached"]
            # Each starts with a four-byte ENDBR64; two bytes in is no instruction.
            for name in ("main", "fib", "gcd"):
                assert record.length[starts[name] - record.base] == 4
                assert not found.score(starts[name] + 2).passes
            # A push with its prefix cut off pushes another register, and the
            # pop that was to restore the first then loads what was never saved.
            cut = next(
                at + 1
                for at in range(starts["main"], starts["main"] + 16)
                if program.read(at, 1) == b"\x41" and 0x50 <= program.read(at + 1, 1)[0] <= 0x57
            )
            verdict = found.score(cut)
            assert not verdict.passes and "at the return" in verdict.reasons[0]
        finally:
            analysis.close()

    plain = tmp_path / "plain.ouro"
    asked = tmp_path / "asked.ouro"
    assert main(["analyze", str(BINARY), "--project", str(plain)]) == 0
    capsys.readouterr()
    assert main(["analyze", str(BINARY), "--project", str(asked), "--superset"]) == 0
    assert "s per megabyte" in capsys.readouterr().err
    with ProgramDB(plain, BINARY) as one, ProgramDB(asked, BINARY) as other:
        assert [f.entry for f in one.functions()] == [f.entry for f in other.functions()]
        assert one.execute("SELECT count(*) FROM superset").fetchone() == (0,)
        assert other.execute("SELECT count(*) FROM superset").fetchone()[0] > 0
        assert not [kind for _, kind, _ in other.findings() if kind == "doubtful function start"]
