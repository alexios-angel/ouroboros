"""What a class file says of types, members and methods, read for the syntax tree."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from xdsl.dialects.builtin import StringAttr

from ouroboros.dialects import clike
from ouroboros.passes.bytecode.jvm_types import Method, class_name, member, typed


@pytest.mark.parametrize(
    ("name", "wanted"),
    [
        ("java/lang/String", "String"),
        ("java/lang/reflect/Array", "java.lang.reflect.Array"),
        ("java/util/Map$Entry", "java.util.Map.Entry"),
        ("Shapes$1", "Shapes$1"),  # a class without a name of its own
        ("[I", "int[]"),
        ("[[Ljava/lang/String;", "String[][]"),
        # What an obfuscator may call a class, and Java's source cannot.
        ("a/do/if$for", "a.do_.if_.for_"),
        ("[La/package-info;", "a.package_info[]"),
    ],
)
def test_a_class_is_named_as_java_source_does(name: str, wanted: str) -> None:
    assert class_name(name) == wanted


def test_a_reference_is_a_pointer() -> None:
    text = clike.PointerType(clike.NamedType(StringAttr("String"), clike.VoidType()))
    assert typed("Ljava/lang/String;") == text
    assert typed("[Ljava/lang/String;") == clike.PointerType(text)
    assert typed("[B") == clike.PointerType(clike.IntType.of(8, True))
    assert typed("C") == clike.IntType.of(16) and typed("Z") == clike.BOOL


def test_the_parts_of_a_member() -> None:
    assert member("java/io/PrintStream.println:(I)V") == ("java/io/PrintStream", "println", "(I)V")
    assert member("dynamic run:(LA;)Ljava/lang/Runnable;") == (
        "",
        "run",
        "(LA;)Ljava/lang/Runnable;",
    )
    names = ["do", "this", "this$0", "a-b", "<init>", "größe"]
    assert [member(f"A.{name}:I")[1] for name in names] == [
        "do_", "this_", "this$0", "a_b", "<init>", "größe"
    ]  # fmt: skip


def method(name: str, signature: str, held: bool = False) -> Method:
    """What is said of a method that a project file has under `name`."""
    function = SimpleNamespace(name=name, signature=signature)
    found = SimpleNamespace(fetchone=lambda: (1,) if held else None)
    program = SimpleNamespace(function_at=lambda _: function, execute=lambda *_: found)
    context = SimpleNamespace(entry=0, analysis=SimpleNamespace(program=program))
    return Method.of(cast(Any, context))


def test_a_method_is_told_by_its_signature() -> None:
    assert method("Kinds.show", "static a/Kinds.show:(C)V") == Method(
        "a/Kinds", "show", "(C)V", True, False
    )
    assert method("Kinds.run", "a/Kinds.run:()V", held=True).synchronized
    # The loader numbers the second of one name, and a name may end in a number by itself.
    assert method("Kinds.show_2", "a/Kinds.show:(I)V").name == "show"
    assert method("Kinds.show_2", "a/Kinds.show_2:(I)V").name == "show_2"
    # The user has given it another name.
    assert method("Kinds.shown", "a/Kinds.show:(I)V").name == "shown"
    assert method("Kinds.do_2", "a/Kinds.do:(I)V").name == "do_"
    # A project file from before the signature had the method's name in it.
    assert method("Kinds.show", "a/Kinds:(I)V") == Method("a/Kinds", "show", "(I)V", False, False)


def test_what_a_method_starts_with_takes_two_places_where_it_is_wide() -> None:
    kinds = "(IJLjava/lang/String;DZ)V"
    after = {1: "I", 2: "J", 4: "Ljava/lang/String;", 5: "D", 7: "Z"}
    assert Method("a/A", "f", kinds, False, False).given == {0: "La/A;", **after}
    assert Method("a/A", "f", kinds, True, False).given == {
        slot - 1: kind for slot, kind in after.items()
    }
