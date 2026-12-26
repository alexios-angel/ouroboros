"""Which values of a stack machine are written where they are read, and which have a variable."""

from __future__ import annotations

import pytest
from tests.jvm import body_of, branched
from xdsl.ir import Operation

from ouroboros.dialects.bytecode import StackInstruction
from ouroboros.passes.bytecode.in_place import WORLD, InPlace, Touch
from ouroboros.passes.bytecode.jvm_locals import plain

ALL = frozenset((WORLD,))


def touch(op: Operation) -> Touch:
    """A call reads and changes all there is, and a field reads that; the rest is the locals."""
    name, argument = plain(op) if isinstance(op, StackInstruction) else ("", "")
    slot = frozenset((argument,))
    return {
        "iload": Touch(slot),
        "istore": Touch(writes=slot),
        "invokestatic": Touch(ALL, ALL),
        "getstatic": Touch(ALL),
    }.get(name, Touch())


def free(op: Operation) -> bool:
    return isinstance(op, StackInstruction) and plain(op)[0] == "iconst"


def with_variables(code: str) -> list[str]:
    """What gives a value that is kept in a variable, a call or a field by its one letter."""
    blocks, _ = branched(code)
    places = InPlace(touch, free)
    for block in body_of(blocks).blocks:
        places.block(block)
    return [
        op.text.rpartition("A.")[2].partition(":")[0]
        for op in body_of(blocks).walk()
        if isinstance(op, StackInstruction) and op.outs and op.outs[0] not in places.inline
    ]


F, G, H = (f"invokestatic A.{name}:()I\n" for name in "fgh")
X = "getstatic A.x:I\n"
END = "ireturn\n"


@pytest.mark.parametrize(
    ("code", "wanted"),
    [
        # Worked out from the left, as the instructions are.
        (F + G + "isub\n" + H + "isub\n" + END, []),
        # Taken the other way round, both are worked out before.
        (F + G + "swap\nisub\n" + END, ["f", "g"]),
        # What is read twice is worked out once, but a variable may be read again,
        (F + "dup\nimul\n" + END, ["f"]),
        ("iload_1\ndup\nimul\n" + END, []),
        # until it is set to something else.
        ("iload_1\ndup\niconst_5\nistore_1\nimul\n" + END, ["iload_1"]),
        ("iload_1\niconst_5\nistore_1\n" + END, ["iload_1"]),
        ("iload_1\niconst_5\nistore_2\n" + END, []),
        ("iload_1\ndup\nistore_2\nistore_1\nreturn", []),
        ("iload_1\niconst_1\niadd\niconst_5\nistore_1\n" + END, ["iadd"]),
        # A call may change what a field has, and another call may tell.
        (X + F + "istore_1\n" + END, ["x"]),
        (F + X + "istore_1\n" + END, ["f"]),
        (X + "dup\nimul\n" + END, ["x"]),
        (F + G + "istore_1\n" + END, ["f"]),
        (F + "iconst_5\nistore_1\n" + END, []),
        # What waits below something that has to be worked out may have to go first.
        (F + X + G + "istore_1\niadd\n" + END, ["f", "x"]),
        (F + X + "iload_1\niadd\niconst_5\nistore_1\niadd\n" + END, ["f", "iadd"]),
    ],
)
def test_a_value_is_written_where_that_changes_nothing(code: str, wanted: list[str]) -> None:
    assert with_variables(f"all: {code}") == wanted


@pytest.mark.parametrize(
    ("given", "asked", "wanted"),
    [
        ("iload_1\n", F, []),
        (X, "iload_0\n", []),
        (X, F, ["x"]),
        (F, "iload_0\n", ["f"]),
        (F, X, ["f"]),
    ],
)
def test_what_a_branch_hands_on_is_worked_out_after_what_it_goes_by(
    given: str, asked: str, wanted: list[str]
) -> None:
    """The value of `given` lies on the stack while `asked` is, and one way returns without
    taking it off."""
    code = f"""
        start: iconst_1
               iload_0
               ifeq -> one, more
        more:  pop
               {given}
               {asked}
               ifeq -> one, two
        one:   ireturn
        two:   return
    """
    assert with_variables(code) == wanted


def test_what_another_block_reads_is_in_a_variable() -> None:
    assert with_variables("start: iload_1\ngoto -> end\nend: ireturn") == ["iload_1"]
