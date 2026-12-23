"""A jump table is read for every number the check before it lets by, and for no other, and
becomes a `switch` with those numbers."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from tests.support import analysed

from ouroboros.analysis.jumptables import JumpTableAnalyzer
from ouroboros.analysis.session import Analysis
from ouroboros.loaders.common import load_binary
from ouroboros.passes.pipeline import PassPipeline

BASE = 0x1000
# lea rdx, [rip + 40]; movsxd rax, dword ptr [rdx + rdi*4]; add rax, rdx; jmp rax
JUMP = bytes.fromhex("488d1528000000 486304ba 4801d0 ffe0")
# mov eax, 10; ret, and so on up to 13, then xor eax, eax; ret
WAYS = bytes.fromhex("".join(f"b8{number:02x}000000c3" for number in range(10, 14)) + "31c0c3")
# What stands before the jump, up to where its branch goes, what is done after the branch, and
# the number of the first case.
CHECKS = {
    "from zero": ("83ff03 77", "89ff", 0),  # cmp edi, 3; ja; mov edi, edi
    "from ten": ("83ef0a 83ff03 77", "", 10),  # sub edi, 10; cmp edi, 3; ja
    "from ten, a long": ("4883ef0a 4883ff03 77", "", 10),  # sub rdi, 10; cmp rdi, 3; ja
    "from minus two": ("83c702 83ff03 77", "", -2),  # add edi, 2; cmp edi, 3; ja
    # add dil, 2; cmp dil, 3; ja; movzx edi, dil
    "from minus two, a byte": ("4080c702 4080ff03 77", "400fb6ff", -2),
    # mov [rbp-4], edi; add [rbp-4], 2; cmp [rbp-4], 3; ja; mov edi, [rbp-4]: what the caller's
    # rbp leads to may be anything, so the jump goes by what is read there, which begins at 0.
    "from minus two, on the stack": ("897dfc 8345fc02 837dfc03 77", "8b7dfc", 0),
    # cmp edi, 3; jg: nothing turns away what is below zero, and no case is there.
    "a check of one side": ("83ff03 7f", "", None),
}
FOLLOWED = {name: row for name, row in CHECKS.items() if row[2] is not None} | {
    # mov eax, [rdi]; sub eax, 10; cmp eax, 3; ja; mov edi, [rdi]; sub edi, 10: the emulator
    # does not know what is read again, and value sets find the ways.
    "from ten, read again": ("8b07 83e80a 83f803 77", "8b3f 83ef0a", 10),
}


def switching(check: str, after: str, others: int = 0) -> tuple[bytes, int, list[int]]:
    """A function that goes one of four ways by a table, where its jump is, and the ways.
    `others` is how many numbers stand before those four that have no case."""
    head = bytes.fromhex(f"{check} {len(bytes.fromhex(after)) + 40:02x} {after}")
    first = BASE + len(head) + len(JUMP)
    ways = [first + 24] * others + [first + 6 * number for number in range(4)]
    table = BASE + len(head) + 47
    entries = b"".join((way - table).to_bytes(4, "little", signed=True) for way in ways)
    return head + JUMP + WAYS + bytes(4) + entries, BASE + len(head) + 14, ways


@contextmanager
def loaded(folder: Path, code: bytes) -> Iterator[Analysis]:
    binary = folder / "code.bin"
    binary.write_bytes(code)
    options: dict[str, str | int] = {"language": "x86:LE:64:default", "base": BASE, "os": "linux"}
    with load_binary(binary, folder / "code.bin.ouro", loader="raw", options=options) as program:
        # A table in memory that can be written is not believed.
        program.execute("UPDATE segments SET writable = 0")
    with analysed(folder, binary) as analysis:
        yield analysis


@pytest.mark.parametrize("name", CHECKS)
def test_each_number_let_by_has_its_way(name: str, tmp_path: Path) -> None:
    code, jump, ways = switching(*CHECKS[name][:2])
    with loaded(tmp_path, code) as analysis:
        assert JumpTableAnalyzer().targets(analysis, jump) == ways
        assert {x.target for x in analysis.program.xrefs_from(jump)} == set(ways)


def switched(folder: Path, code: bytes, emitter: str) -> tuple[str, dict[int, int]]:
    """The line a function's only `switch` begins on, and what each of its cases gives."""
    with loaded(folder, code) as analysis:
        text = PassPipeline(emitter=emitter).decompile(analysis, BASE)
    parts = [part.partition(":") for part in text.split("case ")[1:]]
    given = {int(number): int(rest.partition(";")[0].split()[-1]) for number, _, rest in parts}
    return next((line for line in text.splitlines() if "switch (" in line), ""), given


@pytest.mark.parametrize("emitter", ["c", "c-high"])
@pytest.mark.parametrize("name", FOLLOWED)
def test_a_switch_goes_by_the_number_and_not_by_how_far_it_is_from_the_first_case(
    name: str, emitter: str, tmp_path: Path
) -> None:
    check, after, first = FOLLOWED[name]
    line, given = switched(tmp_path, switching(check, after)[0], emitter)
    assert given == {first + way: 10 + way for way in range(4)}
    assert not set(line) & set("+-")


def test_the_last_number_a_mask_lets_by_is_the_default(tmp_path: Path) -> None:
    # and edi, 3; test al, 40, whose flags nothing reads
    line, given = switched(tmp_path, switching("83e703 a8", "")[0], "c-high")
    assert "& 0x3) {" in line and given == {0: 10, 1: 11, 2: 12}


def test_a_table_that_is_not_known_to_its_end_is_no_switch(tmp_path: Path) -> None:
    code, _, _ = switching(*CHECKS["from ten"][:2])
    assert switched(tmp_path, code[:-4] + bytes.fromhex("00000040"), "c-high") == ("", {})


@pytest.mark.parametrize("emitter", ["c", "c++", "rust", "c-high", "c++-abstract"])
def test_a_byte_past_127_has_the_number_an_unsigned_one_has(emitter: str, tmp_path: Path) -> None:
    # cmp dil, 129; ja; movzx edi, dil
    code, _, _ = switching("4080ff81 77", "400fb6ff", others=126)
    with loaded(tmp_path, code) as analysis:
        text = PassPipeline(emitter=emitter).decompile(analysis, BASE)
    tested, case = ("(in_RDI as u8)", "=> {") if emitter == "rust" else ("(uint8_t)in_RDI", "case ")
    assert tested in text
    lines = [line.strip().removeprefix("case ") for line in text.splitlines() if case in line]
    numbers = [line.split()[0].rstrip(":") for line in lines]
    assert numbers[:4] == ["126", "127", "128", "129"]
