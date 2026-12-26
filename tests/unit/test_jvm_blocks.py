"""The blocks of a Java method, made to end in branches that hand values on."""

from __future__ import annotations

import struct

from tests.jvm import body_of, branched
from xdsl.dialects import cf
from xdsl.ir import Block

from ouroboros.dialects.bytecode import JvmAskOp, StackInstruction
from ouroboros.passes.graph.edges import handed_on, numbered


def texts(block: Block) -> list[str]:
    """The instructions of a block, without its branch and what that goes by."""
    return [op.text for op in block.ops if isinstance(op, StackInstruction)]


def ways(block: Block) -> list[Block]:
    """Where a block goes, each once."""
    assert block.last_op is not None
    return list(dict.fromkeys(block.last_op.successors))


def test_what_is_left_on_the_stack_is_handed_to_the_block_that_takes_it() -> None:
    """The object is the same on both ways and needs no handing; the number is not."""
    blocks, _ = branched("""
        start: aload_0
               iload_1
               ifeq -> zero, more
        more:  iconst_1
               goto -> end
        zero:  iconst_2
               goto -> end
        end:   invokevirtual A.f:(I)V
               return
    """)
    end = blocks["end"]
    call = end.first_op
    assert isinstance(call, StackInstruction) and len(end.args) == 1
    given = [pair for op in body_of(blocks).walk() for pair in handed_on(op)]
    assert [value.owner.text for _, value in given] == ["iconst_1", "iconst_2"]
    assert {into for into, _ in given} == {end.args[0]}
    first = blocks["start"].first_op
    assert first is not None
    assert list(call.args) == [first.results[0], end.args[0]]
    assert texts(blocks["start"]) == ["aload_0", "iload_1"], "nothing made up is left"
    test = blocks["start"].last_op
    assert isinstance(test, cf.ConditionalBranchOp)
    assert isinstance(test.cond.owner, JvmAskOp) and test.cond.owner.mnemonic.data == "ifeq"
    assert (test.then_block, test.else_block) == (blocks["zero"], blocks["more"])


def test_an_object_is_made_where_its_constructor_is_called() -> None:
    blocks, _ = branched("""
        all: new A
             dup
             iload_0
             new B
             dup
             invokespecial B.<init>:()V
             invokespecial A.<init>:(ILB;)V
             areturn
    """)
    assert texts(blocks["all"]) == [
        "iload_0",
        "new B.<init>:()V",
        "new A.<init>:(ILB;)V",
        "areturn",
    ]
    last = blocks["all"].last_op
    assert last is not None and last.operands[0].owner is last.prev_op


def test_a_call_on_an_object_that_is_made_does_not_make_it() -> None:
    blocks, _ = branched("""
        all: new A
             dup
             invokespecial A.<init>:()V
             invokespecial A.own:()I
             ireturn
    """)
    assert texts(blocks["all"]) == ["new A.<init>:()V", "invokespecial A.own:()I", "ireturn"]


def test_a_switch_goes_by_numbers_that_have_a_sign() -> None:
    code = """
        start: iload_0
               lookupswitch -> other, low, high
        low:   iconst_1
               ireturn
        high:  iconst_2
               ireturn
        other: iconst_3
               ireturn
    """
    numbers = (-(2**31), 0, 2**31 - 1)
    places = {100: "low", 200: "high", 300: "other"}
    # The offsets count from the instruction, whose numbers begin at a multiple of four.
    cases = zip(numbers, (99, 199, 99), strict=True)
    held = struct.pack(">ii", 299, 3) + b"".join(struct.pack(">ii", *case) for case in cases)
    blocks, _ = branched(code, bytes((0x1A, 0xAB, 0, 0)) + held, places)
    made = blocks["start"].last_op
    assert isinstance(made, cf.SwitchOp)
    assert numbered(made)[1:] == (True, list(numbers))
    assert list(made.case_blocks) == [blocks["low"], blocks["high"], blocks["low"]]
    assert made.default_block is blocks["other"]
    # One may have no case but the default.
    none = bytes((0x1A, 0xAB, 0, 0)) + struct.pack(">ii", 299, 0)
    blocks, _ = branched(code.replace("-> other, low, high", "-> other"), none, places)
    made = blocks["start"].last_op
    assert isinstance(made, cf.SwitchOp) and ways(blocks["start"]) == [blocks["other"]]
    made.verify()
    assert numbered(made)[1:] == (None, [])


GUARDED = """
    start:  iload_0
            ifeq -> end, work
    work:   invokestatic A.f:()V
            goto -> end
    caught: astore_1
            {caught}
    end:    return
"""


def test_a_handler_is_gone_to_right_before_the_place_it_goes_on_to() -> None:
    blocks, handlers = branched(GUARDED.format(caught="goto -> end"))
    gate = handlers.pop(blocks["caught"])
    assert not handlers
    assert ways(gate) == [blocks["caught"], blocks["end"]]
    assert texts(gate) == ["caught 1"] and texts(blocks["caught"]) == ["astore_1"]
    assert ways(blocks["start"]) == [gate, blocks["work"]] and ways(blocks["work"]) == [gate]


def test_what_is_guarded_hands_its_value_on_past_the_handler() -> None:
    blocks, handlers = branched("""
        start:  invokestatic A.f:()I
                invokestatic A.g:()I
                ifeq -> end, more
        more:   pop
                iconst_3
                goto -> end
        caught: pop
                iconst_m1
                goto -> end
        end:    ireturn
    """)
    gate, end = handlers[blocks["caught"]], blocks["end"]
    assert ways(blocks["start"]) == [gate, blocks["more"]] and ways(gate)[1] is end
    given = {
        (op.parent, value.owner.text if isinstance(value.owner, StackInstruction) else value.owner)
        for op in body_of(blocks).walk()
        for _, value in handed_on(op)
    }
    assert given == {
        (blocks["start"], "invokestatic A.f:()I"),
        (blocks["more"], "iconst_3"),
        (gate, gate),
        (blocks["caught"], "iconst_m1"),
    }


def test_a_handler_that_goes_on_to_nothing_is_gone_to_first() -> None:
    blocks, handlers = branched(GUARDED.format(caught="return"))
    gate = handlers[blocks["caught"]]
    assert body_of(blocks).blocks.first is gate
    assert ways(gate) == [blocks["caught"], blocks["start"]]


def test_a_handler_in_a_loop_is_gone_to_before_the_loop_it_goes_on_with() -> None:
    """The way back to the start of the loop is not through what asks for the exception, or
    the loop would have two places to go on from."""
    blocks, handlers = branched("""
        start:  iconst_0
                istore_1
                goto -> turn
        turn:   iload_1
                bipush 9
                if_icmpge -> end, work
        work:   invokestatic A.f:()V
                goto -> next
        caught: astore_2
                goto -> next
        next:   iinc 1 1
                goto -> turn
        end:    return
    """)
    gate = handlers[blocks["caught"]]
    assert ways(gate) == [blocks["caught"], blocks["next"]]
    assert ways(blocks["work"]) == [gate] and ways(blocks["next"]) == [blocks["turn"]]
    blocks, handlers = branched("""
        start:  iconst_0
                istore_1
                goto -> turn
        turn:   invokestatic A.g:()Z
                ifeq -> end, work
        work:   invokestatic A.f:()V
                goto -> turn
        caught: astore_2
                goto -> turn
        end:    return
    """)
    gate = handlers[blocks["caught"]]
    assert ways(gate) == [blocks["caught"], blocks["turn"]]
    assert ways(blocks["start"]) == [gate] and ways(blocks["work"]) == [blocks["turn"]]


def test_a_handler_that_goes_on_with_a_loop_of_one_block_stands_before_it() -> None:
    """The block is its own way back."""
    blocks, handlers = branched("""
        start:  invokestatic A.f:()V
                goto -> turn
        caught: astore_2
                goto -> turn
        turn:   invokestatic A.g:()Z
                ifeq -> end, turn
        end:    return
    """)
    gate = handlers[blocks["caught"]]
    assert ways(blocks["start"]) == [gate] and ways(blocks["turn"]) == [
        blocks["end"],
        blocks["turn"],
    ]


def test_a_handler_that_may_leave_the_loop_is_gone_to_within_it() -> None:
    """It goes on with the next turn or after the loop. Before the second it could only get
    to the first by a jump into the loop."""
    blocks, handlers = branched("""
        turn:   invokestatic A.g:()Z
                ifeq -> end, work
        work:   invokestatic A.f:()V
                goto -> next
        caught: pop
                invokestatic A.g:()Z
                ifeq -> end, next
        next:   invokestatic A.f:()V
                goto -> turn
        end:    return
    """)
    gate = handlers[blocks["caught"]]
    assert ways(gate) == [blocks["caught"], blocks["next"]]
    assert ways(blocks["work"]) == [gate]
