"""Which instructions of a Java method are of one variable, and what a handler may read."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import pytest
from tests.jvm import body_of, followed

from ouroboros.passes.bytecode.jvm_locals import Locals, local_of


def variables(
    code: str, given: Mapping[int, str], handlers: Sequence[tuple[str, str]] = ()
) -> tuple[str, str]:
    """A letter for each instruction that loads, stores or steps a local, in the order they are
    written, which is the same for those of one variable; and the letters of the variables
    that a handler finds other values in than the tree shows."""
    blocks = followed(code)
    body = body_of(blocks)
    found = Locals(body, given, {blocks[one]: blocks[other] for one, other in handlers})
    keys = [found.key(op) for op in body.walk() if local_of(op) is not None]
    letters = {key: "abcdef"[at] for at, key in enumerate(dict.fromkeys(keys))}
    return "".join(letters[key] for key in keys), "".join(letters[key] for key in found.exposed)


REUSED = """
    all: iconst_1
         istore_1
         iload_1
         istore_2
         ldc "text"
         astore_1
         aload_1
         invokestatic A.show:(Ljava/lang/Object;)V
         iinc 2 1
         iload_2
         istore_1
         iload_1
         ireturn
"""
LOOP = """
    start: iconst_0
           istore_1
           goto -> turn
    turn:  iload_1
           iload_0
           if_icmpge -> done, work
    work:  iinc 1 1
           goto -> turn
    done:  iconst_5
           istore_1
           iload_1
           ireturn
"""
# One local has an object on one way and a number on the other, and is read as a number.
EITHER = """
    start: iload_0
           ifeq -> text, more
    text:  ldc "text"
           astore_1
           goto -> done
    more:  iconst_2
           istore_1
           goto -> done
    done:  iload_1
           ireturn
"""


# What the method starts with, and what is put in its place on one way.
TURNED = """
    start: iload_0
           ifge -> done, below
    below: iload_0
           ineg
           istore_0
           goto -> done
    done:  iload_0
           ireturn
"""


@pytest.mark.parametrize(
    ("code", "given", "wanted"),
    [
        (REUSED, {}, "aabccbbdd"),
        (LOOP, {0: "I"}, "aabacc"),
        (EITHER, {0: "I"}, "abcc"),
        (TURNED, {0: "I"}, "aaaa"),
    ],
    ids=["reused", "loop", "either", "turned"],
)
def test_one_local_holds_several_variables(
    code: str, given: Mapping[int, str], wanted: str
) -> None:
    assert variables(code, given)[0] == wanted


def test_a_handler_may_read_whatever_its_locals_ever_held() -> None:
    """Local 1 has another value where the call throws than where it does not, and local 2 the
    same, so only the first may be read unseen."""
    code = """
        start:  iconst_1
                istore_1
                bipush 7
                istore_2
                invokestatic A.f:()V
                iconst_2
                istore_1
                goto -> gate
        gate:   iconst_0
                ifne -> caught, end
        caught: iload_1
                invokestatic A.g:(I)V
                iload_2
                invokestatic A.g:(I)V
                goto -> end
        end:    iload_1
                ireturn
    """
    gated = [("caught", "gate")]
    assert variables(code, {}) == ("abccbc", "")
    assert variables(code, {}, gated) == ("abaaba", "a")
    # A step is one more value it held; what the handler sets before it reads it is its own.
    stepped = code.replace("iconst_2\n                istore_1", "iinc 1 1")
    assert variables(stepped, {}, gated) == ("abaaba", "a")
    own = code.replace("caught: iload_1", "caught: iconst_5\nistore_1\niload_1")
    assert variables(own, {}, gated)[1] == ""
