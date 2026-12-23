"""A jump table is read for every number the check before it lets by, and for no other."""

from pathlib import Path

import pytest
from tests.support import analysed

from ouroboros.analysis.jumptables import JumpTableAnalyzer
from ouroboros.loaders.common import load_binary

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


def switching(check: str, after: str) -> tuple[bytes, int, list[int]]:
    """A function that goes one of four ways by a table, where its jump is, and the ways."""
    head = bytes.fromhex(f"{check} {len(bytes.fromhex(after)) + 40:02x} {after}")
    ways = [BASE + len(head) + len(JUMP) + 6 * number for number in range(4)]
    table = BASE + len(head) + 47
    entries = b"".join((way - table).to_bytes(4, "little", signed=True) for way in ways)
    return head + JUMP + WAYS + bytes(4) + entries, BASE + len(head) + 14, ways


@pytest.mark.parametrize("name", CHECKS)
def test_each_number_let_by_has_its_way(name: str, tmp_path: Path) -> None:
    code, jump, ways = switching(*CHECKS[name])
    binary = tmp_path / "code.bin"
    binary.write_bytes(code)
    options: dict[str, str | int] = {"language": "x86:LE:64:default", "base": BASE, "os": "linux"}
    with load_binary(binary, tmp_path / "code.bin.ouro", loader="raw", options=options) as program:
        # A table in memory that can be written is not believed.
        program.execute("UPDATE segments SET writable = 0")
    with analysed(tmp_path, binary) as analysis:
        assert JumpTableAnalyzer().targets(analysis, jump) == ways
        assert {x.target for x in analysis.program.xrefs_from(jump)} == set(ways)
