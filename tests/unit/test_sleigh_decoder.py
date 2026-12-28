from collections.abc import Iterator

import pytest
from tests.support import written_language

from ouroboros._ouro import ContextDatabase
from ouroboros.core.registry import registry
from ouroboros.sleigh.decoder import DecodeError, Decoder, Language, image_of
from ouroboros.sleigh.inject import InjectContext, PcodeInjectLibrary
from ouroboros.sleigh.types import CALLOTHER, COPY, OPCODES, RawPcodeOp, Varnode


@pytest.fixture(scope="module")
def x86() -> tuple[Decoder, int]:
    language = Language("x86:LE:64:default")
    return Decoder(language), language.default_context()


def test_a_language_is_read_once_for_a_file() -> None:
    first, second = Language("x86:LE:64:default"), Language("x86:LE:64:default")
    try:
        assert image_of(first) is image_of(second)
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


@pytest.fixture(scope="module")
def modes(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Decoder]:
    """A decoder of `tests/corpus/sleigh/modes.slaspec`."""
    language = written_language("modes", tmp_path_factory.mktemp("modes"))
    yield Decoder(language)
    language.close()


def with_fields(language: Language, **fields: int) -> int:
    """The context in which the named fields have these values, and all others are 0."""
    return sum(language.context_mask(name, value)[1] for name, value in fields.items())


@pytest.mark.parametrize(
    ("code", "fields", "text"),
    [
        ("00", {}, "nop"),
        ("00", {"first": 1}, "halt"),
        ("05", {"first": 2}, "trap 0x5"),
        ("10", {}, "show plain"),
        ("10", {"last": 1}, "show marked"),
        ("10", {"last": 9}, "show other.0x9"),
        ("20", {"second": 0x89ABCDEF, "third": 0x7654321}, "numbers 0x89abcdef, 0x7654321"),
        ("30", {"second": 0xA, "third": 0x5000000}, "middle"),
        ("30", {"second": 0xB, "third": 0x5000000}, "middle 0xb5"),
    ],
)
def test_the_whole_context_decides_how_code_is_read(
    modes: Decoder, code: str, fields: dict[str, int], text: str
) -> None:
    context = with_fields(modes.language, **fields)
    decoded = modes.decode(bytes.fromhex(code) + bytes(4), 0x1000, context)
    assert (decoded.text(), decoded.context, decoded.commits) == (text, context, [])


@pytest.mark.parametrize(
    ("code", "text", "reached"),
    [
        ("45", "mark 0x5", [(0x1001, "last", 5)]),
        ("50", "count", [(0x1001, "last", 4)]),
        ("6010", "jump 0x1012", [(0x1012, "first", 1)]),
        ("60f0", "jump 0xff2", [(0xFF2, "first", 1)]),
        ("7008", "point 0x1008", [(0x1008, "first", 2)]),
        ("87", "self 0x7", [(0x1000, "first", 7)]),
        ("92", "number r2", [(8, "second", 0x12345678)]),
        ("a0", "fixed", [(12, "third", 0x9ABCDEF)]),
        ("b010", "both 0x1012", [(0x1012, "third", 7), (0x1002, "lower", 9)]),
    ],
)
def test_an_instruction_changes_the_context_of_other_code(
    modes: Decoder, code: str, text: str, reached: list[tuple[int, str, int]]
) -> None:
    language = modes.language
    context = with_fields(language, last=3)
    decoded = modes.decode(bytes.fromhex(code) + bytes(4), 0x1000, context)
    changes = [(at, *language.context_mask(name, value)) for at, name, value in reached]
    assert (decoded.text(), decoded.commits) == (text, changes)


@pytest.mark.parametrize(
    ("code", "at", "reached"), [("70f0", 4, 0xFFFFFFF4), ("45", 0xFFFFFFFF, 0)]
)
def test_a_change_past_the_end_of_memory_goes_on_from_the_other_end(
    modes: Decoder, code: str, at: int, reached: int
) -> None:
    ((address, _, _),) = modes.decode(bytes.fromhex(code) + bytes(4), at, 0).commits
    assert address == reached


def test_context_database_holds_from_an_address_on() -> None:
    contexts = ContextDatabase(0b1000)
    contexts.set(0x20, 0b0011, 0b0001)
    contexts.set(0x40, 0b1000, 0)
    assert [contexts.get(a) for a in (0, 0x1F, 0x20, 0x3F, 0x40, 0x99)] == [8, 8, 9, 9, 1, 1]
    # What is no address has the default, whatever holds from the first address on.
    contexts.set(0, 0b1000, 0)
    assert [contexts.get(a) for a in (0, -1, 1 << 64)] == [0, 8, 8]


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


@pytest.fixture(scope="module")
def flows(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Decoder]:
    """A decoder of `tests/corpus/sleigh/flows.slaspec`."""
    language = written_language("flows", tmp_path_factory.mktemp("flows"))
    yield Decoder(language)
    language.close()


@pytest.mark.parametrize(
    ("code", "text", "kinds", "targets"),
    [
        ("00", "nop", [], []),
        ("0110", "jump 0x1012", [0x30], [0x1012]),
        # A place in another space than code's is noted as no address, and memory at a
        # computed address, or a number written in the template, is not noted.
        ("0210", "jump 0x1012", [0x30], [None]),
        ("0310", "jump @r0", [0x30], []),
        ("04", "jump home", [0x30], []),
        ("05", "jump back", [0x20], []),
        ("06", "jump on", [0x40], []),
        ("08", "jump r0", [0x24], []),
        ("0910", "branch 0x1012", [0x10], [0x1012]),
        ("0a", "branch on", [0x40], []),
        # A label counts where it stands among the branches.
        ("0b", "count", [0x100, 0], []),
        ("0c", "choose", [0, 0x20, 0x100, 0x100], []),
        ("0d10", "call 0x1012", [0x08], [0x1012]),
        ("0e", "call r0", [0x02], []),
        ("0f1020", "call 0x1013, @r0", [0x08, 0x30], [0x1013]),
        ("10", "return", [0x21], []),
        # What comes before a part with no semantics is noted, and nothing after it.
        ("1110", "start 0x10", [0x100, 0], []),
    ],
)
def test_an_instruction_says_where_control_can_go(
    flows: Decoder, code: str, text: str, kinds: list[int], targets: list[int | None]
) -> None:
    decoded = flows.decode(bytes.fromhex(code) + bytes(4), 0x1000, 0)
    assert (decoded.text(), decoded.flows()) == (text, (kinds, targets))


def test_a_number_that_places_a_temporary_is_shown_as_a_number(flows: Decoder) -> None:
    ((shown,),) = [
        piece.shown
        for piece in flows.decode(bytes.fromhex("1210") + bytes(4), 0x1000, 0).printed()
        if not isinstance(piece, str)
    ]
    assert (shown.space, shown.offset) == (0, 0x10)


def test_a_flow_before_the_start_of_memory_goes_to_its_end(flows: Decoder) -> None:
    assert flows.decode(bytes.fromhex("0180") + bytes(4), 0, 0).flows() == ([0x30], [0xFFFFFF82])


def test_a_flow_past_the_next_instruction_is_not_known(flows: Decoder) -> None:
    decoded = flows.decode(bytes.fromhex("07") + bytes(4), 0x1000, 0)
    with pytest.raises(DecodeError, match="after the next is not available"):
        decoded.flows()
