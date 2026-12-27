"""References as Ghidra's reference manager keeps them (`api/references.py`), where the
corpus script's golden does not reach: the rules worked on instructions built by hand, how
two types combine, and what clearing the listing does to references a script changed."""

from __future__ import annotations

import sqlite3
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.pcode.test_operands_golden import language
from tests.support import DATA_BASE
from tests.unit.test_flat_data import loaded
from tests.unit.test_objects import run

from ouroboros.api.flat import FlatProgramAPI
from ouroboros.api.ghidra.objects import Objects
from ouroboros.api.ghidra.symbols import Reference
from ouroboros.api.references import (
    Ref,
    References,
    RefType,
    _added,
    _combined,
    _inputs_of,
    _Instruction,
    _result_of,
    _touched,
    flow_type,
)
from ouroboros.sleigh.decoder import _HANDLE, _NEXT2, decode
from ouroboros.sleigh.flows import FlowFlag, Noted
from ouroboros.sleigh.types import (
    BRANCH,
    BRANCHIND,
    CALL,
    CALLIND,
    CBRANCH,
    COPY,
    INT_ADD,
    INT_ZEXT,
    LOAD,
    RETURN,
    STORE,
    RawPcodeOp,
    Varnode,
)

RAM = 3
UNIQUE = 1
TARGET = 0x30080
F = FlowFlag
# The spaces of a made-up language, by index, each a name and a kind. As in a real one, the
# register space is read as memory is.
SPACES = (
    ("const", "const"),
    ("unique", "unique"),
    ("", "none"),
    ("ram", "ram"),
    ("register", "ram"),
)


def built(ops: list[RawPcodeOp], flows: list[int | None], flow: RefType) -> _Instruction:
    """An instruction at 0x1000 of five bytes with this p-code and these flows, and one
    operand that is a register."""
    made = object.__new__(_Instruction)
    made.address = 0x1000
    made.end = 0x1005
    made.ops = ops
    made.flows = flows
    made.flow = flow
    made.handles = [SimpleNamespace(offset_space=None, space=4, value=0, size=8)]
    made.objects = [["RAX"]]
    made.spaces = [
        SimpleNamespace(name=name, kind=kind, mask=(1 << 64) - 1) for name, kind in SPACES
    ]
    made.ram = SimpleNamespace(index=RAM, mask=(1 << 64) - 1)
    made.read = set()
    made.written = set()
    return made


def ram(offset: int, size: int = 8) -> Varnode:
    return Varnode(RAM, offset, size)


def const(value: int, size: int = 8) -> Varnode:
    return Varnode(0, value, size)


def temporary(offset: int) -> Varnode:
    return Varnode(UNIQUE, offset, 8)


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ([], RefType.FALL_THROUGH),
        # A repeated string instruction branches to its end, then not past it.
        ([F.BRANCH_TO_END, F.NO_FALLTHRU], RefType.FALL_THROUGH),
        # What does not fall through counts only last, and a label is a branch to the end.
        ([F.NO_FALLTHRU, F(0)], RefType.FALL_THROUGH),
        ([F.NO_FALLTHRU, F.LABEL], RefType.FALL_THROUGH),
        ([F.JUMPOUT | F.NO_FALLTHRU, F.LABEL], RefType.CONDITIONAL_JUMP),
        ([F.CALL, F.RETURN | F.NO_FALLTHRU], RefType.CALL_TERMINATOR),
        ([F.CALL_INDIRECT, F.BRANCH_TO_END], RefType.CONDITIONAL_COMPUTED_CALL),
        ([F.RETURN, F.CALL], RefType.INVALID),
    ],
)
def test_an_instruction_s_flags_sum_to_ghidra_s_flow_type(
    flags: list[FlowFlag], expected: RefType
) -> None:
    assert flow_type(flags) is expected


@pytest.mark.parametrize(
    ("new", "old", "expected"),
    [
        (RefType.READ, RefType.READ, RefType.READ),
        (RefType.DATA, RefType.UNCONDITIONAL_CALL, RefType.UNCONDITIONAL_CALL),
        (RefType.CONDITIONAL_JUMP, RefType.READ, RefType.CONDITIONAL_JUMP),
        (RefType.DATA, RefType.WRITE, RefType.WRITE),
        (RefType.DATA_IND, RefType.READ_IND, RefType.READ_IND),
        (RefType.DATA_IND, RefType.READ, RefType.DATA_IND),
        (RefType.READ, RefType.WRITE, RefType.READ_WRITE),
        (RefType.WRITE, RefType.READ_WRITE, RefType.READ_WRITE),
        (RefType.READ_IND, RefType.WRITE_IND, RefType.READ_WRITE_IND),
        (RefType.WRITE_IND, RefType.READ_IND, RefType.READ_WRITE_IND),
        (RefType.PARAM, RefType.READ, RefType.PARAM),
    ],
)
def test_two_types_combine_as_ghidra_combines_them(
    new: RefType, old: RefType, expected: RefType
) -> None:
    assert _combined(new, old) is expected


def test_a_reference_added_where_one_is_keeps_its_place_or_goes_last() -> None:
    refs: list[Ref] = []
    first = _added(refs, Ref(0x10, 0x80, 0, RefType.READ))
    other = _added(refs, Ref(0x10, 0x90, 0, RefType.DATA))
    mnemonic = _added(refs, Ref(0x10, 0x90, -1, RefType.DATA))
    assert (first.primary, other.primary, mnemonic.primary) == (True, False, True)
    # Nothing changes for a type that adds nothing, and the old one is given back.
    assert _added(refs, Ref(0x10, 0x80, 0, RefType.DATA, origin="USER_DEFINED")) is first
    both = _added(refs, Ref(0x10, 0x80, 0, RefType.WRITE, origin="USER_DEFINED", made=4))
    assert refs == [other, mnemonic, both]
    assert (both.type, both.primary, both.origin, both.made) == (
        RefType.READ_WRITE,
        True,
        "USER_DEFINED",
        4,
    )


def test_a_place_copied_loaded_or_gone_through_is_typed_by_its_use() -> None:
    copied = built([RawPcodeOp(COPY, temporary(0x10), (const(TARGET),))], [], RefType.FALL_THROUGH)
    assert copied._memory_type(TARGET) is RefType.DATA
    through = [
        RawPcodeOp(COPY, temporary(0x10), (const(TARGET),)),
        RawPcodeOp(LOAD, temporary(0x20), (const(RAM, 4), temporary(0x10))),
        RawPcodeOp(CALLIND, None, (temporary(0x20),)),
    ]
    assert built(through, [], RefType.COMPUTED_CALL)._memory_type(TARGET) is RefType.INDIRECTION
    loaded = [RawPcodeOp(LOAD, temporary(0x20), (const(RAM, 4), const(TARGET)))]
    assert built(loaded, [], RefType.FALL_THROUGH)._memory_type(TARGET) is RefType.READ
    # A load from another space, and a store, count for nothing.
    elsewhere = [RawPcodeOp(LOAD, temporary(0x20), (const(4, 4), const(TARGET)))]
    stored = [RawPcodeOp(STORE, None, (const(RAM, 4), const(TARGET), temporary(0x20)))]
    for ops in (elsewhere, stored):
        assert built(ops, [], RefType.FALL_THROUGH)._memory_type(TARGET) is None
    read = [RawPcodeOp(COPY, temporary(0x10), (ram(TARGET),))]
    assert built(read, [], RefType.FALL_THROUGH)._memory_type(TARGET) is RefType.READ
    # A number widened is a pointer as one copied is, and the load through it reads.
    widened = [
        RawPcodeOp(INT_ZEXT, temporary(0x10), (const(TARGET, 4),)),
        RawPcodeOp(LOAD, temporary(0x20), (const(RAM, 4), temporary(0x10))),
    ]
    assert built(widened, [], RefType.FALL_THROUGH)._memory_type(TARGET) is RefType.READ
    # The number counts only where nothing was found before it.
    added = [*read, RawPcodeOp(INT_ADD, temporary(0x20), (temporary(0x10), const(TARGET)))]
    assert built(added, [], RefType.FALL_THROUGH)._memory_type(TARGET) is RefType.READ


def test_an_instruction_of_several_flows_types_each_by_its_own_branch() -> None:
    ops = [
        RawPcodeOp(CBRANCH, None, (ram(0x2000), const(1, 1))),
        RawPcodeOp(BRANCH, None, (ram(0x3000),)),
        RawPcodeOp(CALL, None, (ram(0x4000),)),
    ]
    made = built(ops, [0x2000, 0x3000, 0x4000], RefType.CONDITIONAL_JUMP)
    assert made._flow_to(0x2000) is RefType.CONDITIONAL_JUMP
    assert made._flow_to(0x3000) is RefType.CONDITIONAL_JUMP
    assert made._flow_to(0x4000) is RefType.CONDITIONAL_CALL
    assert made._flow_to(0x5000) is None
    assert made._computed() is None
    jumps = [RawPcodeOp(BRANCHIND, None, (temporary(0),)), RawPcodeOp(CBRANCH, None, ())]
    assert built(jumps, [1, 2], RefType.INVALID)._computed() is RefType.CONDITIONAL_COMPUTED_JUMP
    both = [*jumps, RawPcodeOp(CALLIND, None, (temporary(0),))]
    assert built(both, [1, 2], RefType.INVALID)._computed() is None
    # One flow: the instruction's own type, where it is no computed one.
    assert built(ops[:1], [0x2000], RefType.CONDITIONAL_JUMP)._computed() is (
        RefType.CONDITIONAL_JUMP
    )
    assert built(ops[:1], [0x2000], RefType.COMPUTED_JUMP)._flow_to(0x2000) is None
    # An instruction whose flags make no type is typed branch by branch.
    assert built(ops[1:2], [0x3000], RefType.INVALID)._flow_to(0x3000) is RefType.CONDITIONAL_JUMP


def test_a_flow_no_operand_shows_is_the_mnemonic_s_or_the_operand_s_place() -> None:
    # The operand shows no address but stands for a place in memory, which takes the flow.
    ops = [RawPcodeOp(CALL, None, (ram(0x4000),))]
    made = built(ops, [0x4000], RefType.UNCONDITIONAL_CALL)
    made.handles = [SimpleNamespace(offset_space=None, space=RAM, value=0x4000, size=8)]
    assert made.references() == [Ref(0x1000, 0x4000, 0, RefType.UNCONDITIONAL_CALL, primary=True)]
    # Where it stands for a register, the mnemonic takes it; a jump to the next instruction
    # of one that falls through is none.
    made = built(ops, [0x4000, 0x1005, None], RefType.CONDITIONAL_JUMP)
    made.ops = [*ops, RawPcodeOp(CBRANCH, None, (ram(0x1005), const(1, 1)))]
    assert made.references() == [Ref(0x1000, 0x4000, -1, RefType.CONDITIONAL_CALL, primary=True)]


def test_an_operand_is_what_control_goes_through_only_where_ghidra_says() -> None:
    place = ram(0x6000)
    gone = built([RawPcodeOp(BRANCHIND, None, (place,))], [], RefType.COMPUTED_JUMP)
    gone.handles = [SimpleNamespace(offset_space=None, space=RAM, value=0x6000, size=8)]
    assert gone._indirection(0)
    # A direct branch to it first says it is not.
    gone.ops = [RawPcodeOp(BRANCH, None, (place,)), *gone.ops]
    assert not gone._indirection(0)
    # Memory at a computed address: the temporary as the handle names it.
    handle = SimpleNamespace(
        offset_space=4, value=0, offset_size=8, temp_space=UNIQUE, temp_offset=0x80, size=8
    )
    loaded = built([RawPcodeOp(CALLIND, None, (temporary(0x80),))], [], RefType.COMPUTED_CALL)
    loaded.handles = [handle]
    assert loaded._indirection(0)
    loaded.ops = [RawPcodeOp(CALLIND, None, (temporary(0x80 | 0x1000_00),))]
    assert not loaded._indirection(0)
    # A return goes through it as an indirect branch does; a number is never gone through.
    gone.ops = [RawPcodeOp(RETURN, None, (place,))]
    assert gone._indirection(0)
    gone.handles = [SimpleNamespace(offset_space=None, space=0, value=0x6000, size=8)]
    gone.ops = [RawPcodeOp(BRANCHIND, None, (const(0x6000),))]
    assert not gone._indirection(0)


def test_an_operand_s_reference_type_is_what_the_p_code_does_with_its_place() -> None:
    # An indirect call through the operand's place goes through it.
    called = built([RawPcodeOp(CALLIND, None, (ram(0x6000),))], [], RefType.COMPUTED_CALL)
    called.handles = [SimpleNamespace(offset_space=None, space=RAM, value=0x6000, size=8)]
    assert called.operand_ref_type(0) is RefType.INDIRECTION
    # Control goes through a branch's first input alone: AArch64's `csinc x0,x10,x9,eq`
    # branches on the flag its last operand is, and only reads it.
    lang, context = language("AARCH64:LE:64:v8A", False)
    decoded = decode(lang, bytes.fromhex("4005899a") + bytes(16), 0x10000, context)
    assert _Instruction(lang, decoded).operand_ref_type(3) is RefType.READ
    # A register operand is the smallest register that holds its handle's bytes.
    x86, _ = language("x86:LE:64:default", False)
    called.language = x86
    called.handles = [
        SimpleNamespace(offset_space=None, space=x86.register_space.index, value=0, size=3)
    ]
    assert called.register(0) == "EAX"


def test_clearing_the_listing_takes_away_the_references_kept_there(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    printed = run(
        tmp_path,
        capsys,
        textwrap.dedent(
            """
            from ghidra.program.model.symbol import RefType
            start = toAddr(0x30000)
            createMemoryBlock("code", start, bytes.fromhex("8b042580000300c3"), False)
            disassemble(start)
            mov = getInstructionAt(start)
            createMemoryReference(mov, 1, toAddr(0x30090), RefType.DATA)
            print([str(ref) for ref in getReferencesFrom(start)])
            clearListing(start, start.add(7))
            print([str(ref) for ref in getReferencesFrom(start)])
            print([str(ref) for ref in getReferencesTo(toAddr(0x30090))])
            disassemble(start)
            print([str(ref) for ref in getReferencesFrom(start)])
            """
        ),
    )
    read = "From: 00030000 To: 00030080 Type: READ Op: 1 DEFAULT"
    made = "From: 00030000 To: 00030090 Type: DATA Op: 1 USER_DEFINED"
    assert printed.splitlines() == [str([read, made]), "[]", "[]", str([read])]


def test_a_change_is_in_the_project_at_once_and_goes_with_the_listing(tmp_path: Path) -> None:
    project = loaded(tmp_path, sample=bytes.fromhex("8b042580000300c3"))
    with FlatProgramAPI(project) as api:
        api.disassemble(DATA_BASE)
        References(api).add(DATA_BASE, 0x30090, RefType.DATA, "USER_DEFINED", 1)
        # Another connection to the project sees the change, so it was committed.
        other = sqlite3.connect(project)
        rows = other.execute("SELECT target FROM refs WHERE source = ?", (DATA_BASE,))
        assert rows.fetchall() == [(0x30080,), (0x30090,)]
        other.close()
        api.clearListing(DATA_BASE, DATA_BASE + 7)
        assert api.program.execute("SELECT count(*) FROM refs").fetchone() == (0,)


def test_the_flat_interface_gives_at_most_4096_references_to_a_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    many = SimpleNamespace(getReferencesTo=lambda address: iter(range(0x1001)))
    monkeypatch.setattr(Objects, "_references", lambda self: many)
    assert len(object.__new__(Objects).getReferencesTo(0x30000)) == 0x1000


def test_an_operand_takes_a_place_of_its_own_only_while_a_flow_is_left() -> None:
    # The first operand shows where the call goes and takes the flow; the second names
    # memory outright, but with no flow left it is given nothing.
    made = built([RawPcodeOp(CALL, None, (ram(0x4000),))], [0x4000], RefType.UNCONDITIONAL_CALL)
    made.objects = [[0x4000], []]
    made.handles = [
        SimpleNamespace(offset_space=None, space=RAM, value=0x4000, size=8),
        SimpleNamespace(offset_space=None, space=RAM, value=0x5000, size=8),
    ]
    assert made.references() == [Ref(0x1000, 0x4000, 0, RefType.UNCONDITIONAL_CALL, primary=True)]


def test_a_jump_to_the_next_instruction_is_left_out_only_where_it_falls_through() -> None:
    jump = built([RawPcodeOp(BRANCH, None, (ram(0x1005),))], [0x1005], RefType.UNCONDITIONAL_JUMP)
    assert jump.references() == [Ref(0x1000, 0x1005, -1, RefType.UNCONDITIONAL_JUMP, primary=True)]
    ops = [RawPcodeOp(CBRANCH, None, (ram(0x2000), const(1, 1)))]
    branch = built(ops, [0x2000], RefType.CONDITIONAL_JUMP)
    assert branch.references() == [Ref(0x1000, 0x2000, -1, RefType.CONDITIONAL_JUMP, primary=True)]


def test_what_an_instruction_reads_and_writes_is_listed_as_ghidra_lists_it() -> None:
    # A place written before it is read is written only.
    written = [
        RawPcodeOp(COPY, ram(TARGET), (temporary(0x10),)),
        RawPcodeOp(COPY, temporary(0x20), (ram(TARGET),)),
    ]
    assert _touched(written, RAM) == (set(), {TARGET})
    # Where a branch goes, and the space of a load, are not read; a condition is.
    assert _inputs_of(RawPcodeOp(BRANCH, None, (ram(0x2000),)), RAM) == set()
    elsewhere = RawPcodeOp(LOAD, temporary(0x20), (const(4, 4), const(TARGET)))
    assert _inputs_of(elsewhere, RAM) == set()
    tested = RawPcodeOp(CBRANCH, None, (ram(0x2000), ram(TARGET, 1)))
    assert _inputs_of(tested, RAM) == {TARGET}
    # A store to another space writes nothing of memory.
    stored = RawPcodeOp(STORE, None, (const(4, 4), const(TARGET), temporary(0x20)))
    assert _result_of(stored, RAM) == set()


def test_a_branch_out_notes_where_it_goes_as_ghidra_s_flows_do() -> None:
    hands = [
        SimpleNamespace(offset_space=None, space=RAM, value=0x2000),
        # Memory at a computed address, and a place in another space.
        SimpleNamespace(offset_space=UNIQUE, space=RAM, value=0x3000),
        SimpleNamespace(offset_space=None, space=4, value=0x4000),
    ]
    noted = object.__new__(Noted)
    noted.flows = []
    noted.walker = SimpleNamespace(
        next2_address=lambda: 0x1007,
        point=SimpleNamespace(subs=hands),
        language=SimpleNamespace(default_space=SimpleNamespace(index=RAM)),
    )
    for destination in ([_HANDLE, 0], [_HANDLE, 1], [_HANDLE, 2], [_NEXT2]):
        noted._flow(destination)
    assert noted.flows == [0x2000, None, 0x1007]


def test_references_of_two_programs_are_never_equal() -> None:
    ref = Ref(0x1000, 0x2000, 0, RefType.DATA)
    one, other = (SimpleNamespace(_inner=SimpleNamespace(database=object())) for _ in "ab")
    assert Reference(ref, one) == Reference(ref, one)
    assert Reference(ref, one) != Reference(ref, other)
