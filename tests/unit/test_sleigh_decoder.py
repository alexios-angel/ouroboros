from collections.abc import Iterator

import pytest

from ouroboros.core.registry import registry
from ouroboros.sleigh.context import ContextDatabase
from ouroboros.sleigh.decoder import DecodeError, Decoder, Language
from ouroboros.sleigh.inject import InjectContext, PcodeInjectLibrary
from ouroboros.sleigh.types import CALLOTHER, COPY, OPCODES, RawPcodeOp, Varnode


@pytest.fixture(scope="module")
def x86() -> tuple[Decoder, int]:
    language = Language("x86:LE:64:default")
    return Decoder(language), language.default_context()


def test_a_decision_tree_is_built_once_for_a_file() -> None:
    first, second = Language("x86:LE:64:default"), Language("x86:LE:64:default")
    try:
        # The tree every instruction starts at is most of what opening costs.
        assert first.root is second.root
        assert second.subtable(first.root.id) is first.root
        # A file that is written again counts as another.
        stat = first.path.stat()
        assert first._file == (str(first.path), stat.st_mtime_ns, stat.st_size)
    finally:
        first.close()
        second.close()


def test_decodes_text_length_and_pcode(x86: tuple[Decoder, int]) -> None:
    decoder, context = x86
    names = [space.name for space in decoder.language.spaces]
    decoded = decoder.decode(bytes.fromhex("488b45f8") + bytes(16), 0x401000, context)
    assert (decoded.length, decoded.text()) == (4, "MOV RAX,qword ptr [RBP + -0x8]")
    ops = decoded.pcode()
    assert [OPCODES[op.opcode] for op in ops] == ["INT_ADD", "LOAD", "COPY"]
    rax = ops[-1].output
    assert rax is not None and (names[rax.space], rax.offset, rax.size) == ("register", 0, 8)
    assert decoder.language.register_name(rax.space, 0, 8) == "RAX"


def test_relative_branch_inside_one_instruction(x86: tuple[Decoder, int]) -> None:
    decoder, context = x86
    # REP MOVSB tests RCX and jumps past its own body; that target is the next instruction.
    ops = decoder.decode(bytes.fromhex("f3a4") + bytes(16), 0x401000, context).pcode()
    assert OPCODES[ops[1].opcode] == "CBRANCH" and ops[1].inputs[0].offset == 0x401002
    assert OPCODES[ops[-1].opcode] == "BRANCH" and ops[-1].inputs[0].offset == 0x401000


def test_bytes_that_are_no_instruction(x86: tuple[Decoder, int]) -> None:
    decoder, context = x86
    with pytest.raises(DecodeError):
        decoder.decode(bytes.fromhex("06") + bytes(16), 0x401000, context)  # PUSH ES, 32 bit only
    with pytest.raises(DecodeError):
        decoder.decode(b"\xe8\x00", 0x401000, context)  # a call cut short


def test_context_changes_the_decoding(x86: tuple[Decoder, int]) -> None:
    decoder, context = x86
    language = decoder.language
    mask, value = language.context_mask("longMode", 0)
    compat = (context & ~mask) | value
    mask, value = language.context_mask("addrsize", 1)
    compat = (compat & ~mask) | value
    mask, value = language.context_mask("opsize", 1)
    compat = (compat & ~mask) | value
    assert decoder.decode(bytes.fromhex("40") + bytes(16), 0x1000, compat).text() == "INC EAX"
    # In 64 bit mode the same byte is a prefix of the instruction after it.
    assert decoder.decode(bytes.fromhex("4090") + bytes(16), 0x1000, context).length == 2


def test_context_database_holds_from_an_address_on() -> None:
    contexts = ContextDatabase(0b1000)
    assert contexts.everywhere() == 0b1000
    contexts.set(0x20, 0b0011, 0b0001)
    assert contexts.everywhere() is None, "an address has a value of its own"
    contexts.set(0x40, 0b1000, 0)
    assert [contexts.get(a) for a in (0, 0x1F, 0x20, 0x3F, 0x40, 0x99)] == [8, 8, 9, 9, 1, 1]


class SyscallAsCopy:
    name = "syscall"

    def inject(self, context: InjectContext) -> Iterator[RawPcodeOp]:
        space, offset, size = context.language.register("RAX") or (0, 0, 0)
        yield RawPcodeOp(COPY, Varnode(space, offset, size), (Varnode(0, 0x1234, size),))


def test_injector_replaces_a_callother(x86: tuple[Decoder, int]) -> None:
    decoder, context = x86
    decoded = decoder.decode(bytes.fromhex("0f05") + bytes(16), 0x401000, context)
    ops = decoded.pcode()
    assert [op.opcode for op in ops].count(CALLOTHER) == 1
    registry.register("injectors", SyscallAsCopy)
    try:
        library = PcodeInjectLibrary(decoder.language)
        expanded = list(library.expand(ops, decoded.address, decoded.address + decoded.length))
    finally:
        del registry._plugins["injectors"]["syscall"]
    assert library.has("syscall") and len(expanded) == len(ops)
    assert [op.opcode for op in expanded].count(CALLOTHER) == 0
    assert [op.opcode for op in expanded].count(COPY) == [op.opcode for op in ops].count(COPY) + 1
