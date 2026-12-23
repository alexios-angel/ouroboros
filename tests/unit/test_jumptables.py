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
# What stands before the jump, up to where its branch goes, and what is done after the branch.
CHECKS = {
    "from zero": ("83ff03 77", ""),  # cmp edi, 3; ja
    "from ten": ("83ef0a 83ff03 77", ""),  # sub edi, 10; cmp edi, 3; ja
    "from minus two": ("83c702 83ff03 77", ""),  # add edi, 2; cmp edi, 3; ja
    # mov [rbp-4], edi; add [rbp-4], 2; cmp [rbp-4], 3; ja; mov edi, [rbp-4]
    "from minus two, on the stack": ("897dfc 8345fc02 837dfc03 77", "8b7dfc"),
    # cmp edi, 3; jg: nothing turns away what is below zero, and no case is there.
    "a check of one side": ("83ff03 7f", ""),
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
    code, jump, ways = switching(*CHECKS[name])
    with loaded(tmp_path, code) as analysis:
        assert JumpTableAnalyzer().targets(analysis, jump) == ways
        assert {x.target for x in analysis.program.xrefs_from(jump)} == set(ways)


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
