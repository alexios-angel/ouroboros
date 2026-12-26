"""The types of the variables of a Java method, which its class file does not have."""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from tests.jvm import body_of, branched

from ouroboros.passes.bytecode.jvm_kinds import Kinds
from ouroboros.passes.bytecode.jvm_locals import Locals, stores
from ouroboros.passes.bytecode.stack_values import OBJECT, STRING


def kinds(code: str, returns: str = "V", given: Mapping[int, str] | None = None) -> list[str]:
    """The type of the variable that each store is to, in the order they are written."""
    blocks, handlers = branched(code)
    body = body_of(blocks)
    variables = Locals(body, given or {}, handlers)
    found = Kinds(body, variables, returns)
    keys = [variables.key(op) for op in body.walk() if stores(op)]
    return [found.types[found.joined.find(key)] for key in keys]


def kept(value: str, use: str, returns: str = "V", given: Mapping[int, str] | None = None) -> str:
    """The type of a variable that is given one value and used once."""
    load = "iload" if "istore" in value else "aload"
    [kind] = kinds(f"all: {value}\n{load}_1\n{use}", returns, given)
    return kind


ONE, LETTER = "iconst_1\nistore_1", "bipush 65\nistore_1"


@pytest.mark.parametrize(
    ("value", "use", "returns", "wanted"),
    [
        # A 0 or 1 is a truth where one is asked for,
        (ONE, "ireturn", "Z", "Z"),
        (ONE, "invokestatic A.f:(Z)V\nreturn", "V", "Z"),
        (ONE, "putstatic A.x:Z\nreturn", "V", "Z"),
        (ONE, "iconst_0\nixor\nireturn", "Z", "Z"),
        # and a number where that is, or where nothing tells.
        (ONE, "ireturn", "I", "I"),
        (ONE, "pop\nreturn", "V", "I"),
        (ONE, "iconst_3\niadd\nireturn", "I", "I"),
        (ONE, "iconst_0\nixor\nireturn", "I", "I"),
        (LETTER, "ireturn", "Z", "I"),
        # A small number is what it is passed or returned as.
        (LETTER, "ireturn", "C", "C"),
        (LETTER, "invokestatic A.f:(B)V\nreturn", "V", "B"),
        ("iload_0\ni2s\nistore_1", "ireturn", "I", "S"),
        ("aload_0\niload_2\nbaload\nistore_1", "ireturn", "I", "Z"),
        ("aload_0\ninstanceof A\nistore_1", "ireturn", "Z", "Z"),
        ("invokestatic A.f:()C\nistore_1", "ireturn", "I", "C"),
        # An object is what it is made as; `null` is whatever it is used as.
        ('ldc "text"\nastore_1', "areturn", OBJECT, STRING),
        ("aconst_null\nastore_1", "areturn", STRING, STRING),
        ("aconst_null\nastore_1", "pop\nreturn", "V", OBJECT),
        ("aconst_null\nastore_1", "getfield A.x:I\nireturn", "I", "LA;"),
        ("aconst_null\nastore_1", "iconst_0\niaload\nireturn", "I", "[I"),
        ("aconst_null\nastore_1", "arraylength\nireturn", "I", f"[{OBJECT}"),
    ],
)
def test_a_variable_has_the_type_of_what_it_is_given_or_used_for(
    value: str, use: str, returns: str, wanted: str
) -> None:
    assert kept(value, use, returns, {0: "[Z", 2: "I"}) == wanted


def test_what_is_not_asked_or_asked_two_ways_tells_nothing() -> None:
    assert kinds("all: iconst_1\nistore_1\nreturn") == ["I"]
    twice = "aload_1\ngetfield A.x:I\npop\naload_1\ngetfield B.x:I\npop\nreturn"
    assert kinds(f"all: aconst_null\nastore_1\n{twice}") == [OBJECT]


def test_what_goes_in_an_array_of_truths_is_one() -> None:
    """The instruction is the same for an array of the smallest numbers."""
    code = "all: iconst_1\nistore_1\naload_0\niconst_0\niload_1\nbastore\nreturn"
    assert kinds(code, given={0: "[Z"}) == ["Z"]
    assert kinds(code, given={0: "[B"}) == ["B"]


def test_a_variable_compared_with_a_truth_is_one() -> None:
    code = """
        start: iconst_1
               istore_1
               iload_1
               iload_0
               if_icmpeq -> no, yes
        yes:   return
        no:    return
    """
    assert kinds(code, given={0: "Z"}) == ["Z"]
    assert kinds(code, given={0: "I"}) == ["I"]


def either(one: str, other: str, use: str, returns: str = "V") -> str:
    """The type of a variable that is given one value on one way and another on the other."""
    letter = "a" if "ldc" in one or "new" in one or "null" in one else "i"
    found = kinds(
        f"""
        start: iload_0
               ifeq -> right, left
        left:  {one}
               {letter}store_1
               goto -> end
        right: {other}
               {letter}store_1
               goto -> end
        end:   {letter}load_1
               {use}
        """,
        returns,
        {0: "I"},
    )
    assert len(set(found)) == 1
    return found[0]


CHAR, TEXT, BOTH = "invokestatic A.f:()C", 'ldc "text"', "new A\ndup\ninvokespecial A.<init>:()V"


@pytest.mark.parametrize(
    ("one", "other", "use", "returns", "wanted"),
    [
        ("iconst_1", "iconst_0", "ireturn", "Z", "Z"),
        ("iconst_1", "iconst_3", "ireturn", "Z", "I"),
        ("iconst_1", "invokestatic A.f:()Z", "ireturn", "Z", "Z"),
        (CHAR, "bipush 65", "ireturn", "I", "C"),
        (CHAR, "iconst_m1", "ireturn", "I", "I"),  # which no `char` can be
        (CHAR, "invokestatic A.f:()S", "ireturn", "I", "I"),
        (TEXT, "aconst_null", "areturn", OBJECT, STRING),
        (TEXT, BOTH, "areturn", OBJECT, OBJECT),
        # Of two classes, it is what one that is used for both has to be.
        (TEXT, BOTH, "areturn", "Ljava/lang/Comparable;", "Ljava/lang/Comparable;"),
    ],
)
def test_a_variable_given_several_values_has_a_type_for_all(
    one: str, other: str, use: str, returns: str, wanted: str
) -> None:
    assert either(one, other, use, returns) == wanted


def test_a_variable_and_what_it_is_copied_to_have_one_type() -> None:
    """The second is all that is used for a truth, and the first a step from it; a counter
    that is stepped is a number, whatever it starts at."""
    code = """
        start: iconst_0
               istore_1
               iload_1
               istore_2
               iload_2
               ifeq -> end, more
        more:  iload_2
               ireturn
        end:   {step}
               iload_1
               ireturn
    """
    assert kinds(code.format(step="nop"), "Z") == ["Z", "Z"]
    assert kinds(code.format(step="iinc 1 1"), "Z") == ["I", "I"]


def test_an_object_may_be_kept_as_less_than_it_is() -> None:
    """The first variable is a text; the second is that, or an object of another class."""
    code = """
        start: ldc "text"
               astore_1
               iload_0
               ifeq -> other, same
        same:  aload_1
               astore_2
               goto -> end
        other: new A
               dup
               invokespecial A.<init>:()V
               astore_2
               goto -> end
        end:   aload_2
               areturn
    """
    assert kinds(code, OBJECT, {0: "I"}) == [STRING, OBJECT, OBJECT]


def test_what_a_method_is_given_is_no_type_for_what_else_a_variable_holds() -> None:
    code = """
        start: iload_0
               istore_1
               iload_0
               ifeq -> end, more
        more:  sipush 300
               istore_1
               goto -> end
        end:   iload_1
               ireturn
    """
    assert kinds(code, "I", {0: "B"}) == ["I", "I"]


def test_what_a_method_is_given_keeps_the_type_it_has() -> None:
    code = """
        start: iload_0
               ifge -> end, below
        below: iconst_1
               istore_0
               goto -> end
        end:   iload_0
               istore_1
               iload_1
               ireturn
    """
    assert kinds(code, "Z", {0: "S"}) == ["S", "S"]


def test_a_truth_beside_a_number_is_one() -> None:
    """`x & 1` for a number `x` is a number, and so is what it is kept in, but the two sides
    of an `&` of truths are truths."""
    code = (
        "all: {left}\niconst_1\niand\nistore_1\niload_1\nifeq -> no, yes\nno: return\nyes: return"
    )
    assert kinds(code.format(left="iload_0"), given={0: "I"}) == ["I"]
    assert kinds(code.format(left="iload_0"), given={0: "Z"}) == ["Z"]
