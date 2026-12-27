"""What the instructions of a Java method are written as."""

from __future__ import annotations

from typing import Any, cast

import pytest
from tests.jvm import body_of, branched
from xdsl.dialects.builtin import ModuleOp

from ouroboros.codegen.java_writer import JavaWriter
from ouroboros.core.registry import PluginError, registry
from ouroboros.passes.bytecode.jvm_to_clike import raised
from ouroboros.passes.bytecode.jvm_types import Method
from ouroboros.passes.roads import JAVA_PASSES


def java(
    code: str, kinds: str = "()V", own: bool = False, name: str = "f", owner: str = "A"
) -> str:
    """A method of a class as Java, one that belongs to an object where it is its `own`."""
    method = Method(owner, name, kinds, not own, False)
    blocks, handlers = branched(code)
    made = raised(method, body_of(blocks), handlers)
    module = ModuleOp([made])
    for step in JAVA_PASSES[1:]:
        registry.get("passes", step).apply(module, cast(Any, None))
    module.verify()
    return JavaWriter(made, method).text()


def body(code: str, kinds: str = "()V", own: bool = False, name: str = "f") -> list[str]:
    """The lines between the first of a method and its last."""
    return [line.strip() for line in java(code, kinds, own, name).splitlines()[1:-1] if line]


def straight(code: str, kinds: str, own: bool = False) -> str:
    """The statements of a method of one block, in one line. The instructions have a `;`
    between them."""
    return " ".join(body("all: " + "\n".join(code.split("; ")), kinds, own))


@pytest.mark.parametrize(
    ("kinds", "code", "wanted"),
    [
        ("(II)I", "iload_0; iload_1; iconst_2; imul; iadd; ireturn", "param_1 + param_2 * 2"),
        # A number is widened without a word, and cut only when that is said.
        ("(I)B", "iload_0; i2b; ireturn", "(byte) param_1"),
        ("(IJ)J", "iload_0; i2l; lload_1; ladd; lreturn", "param_1 + param_2"),
        ("(JI)J", "lload_0; iload_2; lushr; lreturn", "param_1 >>> param_2"),
        ("(I)I", "iload_0; sipush -300; iand; ireturn", "param_1 & 0xfffffed4"),
        ("(D)D", "dload_0; dneg; dreturn", "-param_1"),
        ("()F", "ldc 1.5; freturn", "1.5f"),
        ("()D", "ldc2_w nan; dreturn", "Double.NaN"),
        ("()D", "ldc2_w -inf; dreturn", "Double.NEGATIVE_INFINITY"),
        ("()F", "ldc inf; freturn", "Float.POSITIVE_INFINITY"),
        ("()J", "ldc2_w 9; lreturn", "9L"),
        ("()C", "bipush 39; ireturn", r"'\''"),
        ("()C", "sipush 233; ireturn", r"'\u00e9'"),
        ("()Z", "iconst_1; ireturn", "true"),
        ("()LA;", "aconst_null; areturn", "null"),
        ("()Ljava/lang/Class;", "ldc java/lang/String; areturn", "String.class"),
        ("()I", "ldc A; invokevirtual java/lang/Class.f:()I; ireturn", "A.class.f()"),
        ("(JJ)I", "lload_0; lload_2; lcmp; ireturn", "Long.compare(param_1, param_2)"),
        ("([I)I", "aload_0; arraylength; ireturn", "param_1.length"),
        ("([II)I", "aload_0; iload_1; iaload; ireturn", "param_1[param_2]"),
        ("(I)[I", "iload_0; newarray int; areturn", "new int[param_1]"),
        ("(I)I", "iload_0; newarray int; iconst_1; iaload; ireturn", "(new int[param_1])[1]"),
        ("(II)[[[I", "iload_0; iload_1; multianewarray [[[I 2; areturn",
         "new int[param_1][param_2][]"),
        ("(I)LA;", "new A; dup; iload_0; invokespecial A.<init>:(I)V; areturn", "new A(param_1)"),
        # What is asked of an object that is only known to be one is asked of it as another.
        ("(Ljava/lang/Object;)Z", "aload_0; instanceof [I; ireturn", "param_1 instanceof int[]"),
        ("(Ljava/lang/Object;)I", "aload_0; getfield B.x:I; ireturn", "((B) param_1).x"),
        ("(Ljava/lang/Object;)I", "aload_0; iconst_0; iaload; ireturn", "((int[]) param_1)[0]"),
        ("(Ljava/lang/Object;)I", "aload_0; arraylength; ireturn",
         "java.lang.reflect.Array.getLength(param_1)"),
    ],
)  # fmt: skip
def test_what_a_method_gives_back_is_written_in_place(kinds: str, code: str, wanted: str) -> None:
    assert straight(code, kinds) == f"return {wanted};"


@pytest.mark.parametrize(
    ("kinds", "code", "wanted"),
    [
        # What a call is passed says which of several methods is meant.
        ("()V", "iconst_5; invokestatic A.g:(B)V", "A.g((byte) 5);"),
        ("()V", "bipush 65; invokestatic A.g:(C)V", "A.g('A');"),
        ("(I)V", "iload_0; i2l; invokestatic A.g:(J)V", "A.g((long) param_1);"),
        # What is given and not asked for is worked out for what it does.
        ("(I)V", "invokestatic A.g:()I; pop; iload_0; pop", "A.g();"),
        ("()V", "new A; dup; invokespecial A.<init>:()V; pop", "new A();"),
        ("()V", "invokestatic A.g:()I", "A.g();"),  # what it gives may be left on the stack
        ("()V", "nop", ""),
        ("(I)V", "iinc 0 -3; iload_0; invokestatic A.g:(I)V", "param_1 -= 3; A.g(param_1);"),
        ("([CI)V", "aload_0; iload_1; bipush 65; castore", "param_1[param_2] = 'A';"),
        ("([BI)V", "aload_0; iload_1; iload_1; bastore", "param_1[param_2] = (byte) param_2;"),
        ("(LA;)V", "aload_0; iconst_1; putfield A.x:Z", "param_1.x = true;"),
        ("(LA;)V", "aload_0; monitorenter",
         "// the monitor of param_1 is taken here (a synchronized block)"),
        ("()V", "invokedynamic run:()V",
         "/* an `invokedynamic` is shown by the name it asks for; what it binds to is not read */"
         " /* invokedynamic */ run();"),
    ],
)  # fmt: skip
def test_what_an_instruction_does_is_a_statement(kinds: str, code: str, wanted: str) -> None:
    assert straight(f"{code}; return", kinds) == wanted


@pytest.mark.parametrize(
    ("kinds", "divided", "wanted"),
    [
        ("(II)I", "iload_0; iload_1; idiv",
         "int local_1 = param_1 / param_2; A.g(); return local_1;"),
        ("(I)I", "iload_0; bipush 7; idiv", "A.g(); return param_1 / 7;"),
        ("(I)I", "iload_0; iconst_0; irem", "int local_1 = param_1 % 0; A.g(); return local_1;"),
        ("(FF)F", "fload_0; fload_1; fdiv", "A.g(); return param_1 / param_2;"),
    ],
)  # fmt: skip
def test_what_may_throw_is_not_put_off_past_a_call(kinds: str, divided: str, wanted: str) -> None:
    gives = kinds[-1].lower()
    assert straight(f"{divided}; invokestatic A.g:()V; {gives}return", kinds) == wanted


@pytest.mark.parametrize(
    ("kinds", "code", "wanted"),
    [
        # A division by 0 throws before the call it was written before.
        ("(II)V", "iload_0; iload_1; idiv; istore_2; invokestatic A.g:()I; iload_2; "
         "invokestatic A.h:(II)V; return",
         "int local_1 = param_1 / param_2; A.h(A.g(), local_1);"),
        # A call is made before what may throw after it.
        ("(II)I", "invokestatic A.g:()I; istore_2; iload_0; iload_1; idiv; iload_2; iadd; "
         "ireturn", "int local_1 = A.g(); return param_1 / param_2 + local_1;"),
        # It throws although nothing asks for what it gives.
        ("(II)I", "iload_0; iload_1; idiv; istore_2; iconst_1; ireturn",
         "int local_1 = param_1 / param_2; return 1;"),
        ("(Ljava/lang/Object;)I", "aload_0; checkcast A; astore_1; iconst_1; ireturn",
         "A local_1 = (A) param_1; return 1;"),
        # What cannot throw, or still does in the same order, is written where it is read.
        ("(II)V", "iload_0; bipush 7; idiv; istore_2; invokestatic A.g:()I; iload_2; "
         "invokestatic A.h:(II)V; return", "A.h(A.g(), param_1 / 7);"),
        ("([I[I)I", "aload_0; iconst_0; iaload; istore_2; iload_2; aload_1; iconst_0; iaload; "
         "iadd; ireturn", "return param_1[0] + param_2[0];"),
    ],
)  # fmt: skip
def test_what_may_throw_does_so_where_it_did(kinds: str, code: str, wanted: str) -> None:
    assert straight(code, kinds) == wanted


def test_what_may_throw_is_not_left_to_a_choice() -> None:
    """The length of no array is asked for even where only one of two ways reads it."""
    lines = body(
        """start: aload_0
                  arraylength
                  istore_2
                  iload_1
                  ifeq -> no, yes
           yes:   iload_2
                  goto -> end
           no:    iconst_0
                  goto -> end
           end:   ireturn""",
        "([II)I",
    )
    assert lines == ["int local_1 = param_1.length;", "return param_2 == 0 ? 0 : local_1;"]


def test_a_call_is_not_taken_past_what_may_throw_in_a_test() -> None:
    """`x = g();` stays before a test that divides before it reads `x`."""
    lines = body(
        """start: goto -> top
           top:   invokestatic A.g:()I
                  istore_2
                  iload_0
                  iload_1
                  idiv
                  iload_2
                  if_icmple -> end, then
           then:  iload_2
                  invokestatic A.h:(I)V
                  goto -> top
           end:   return""",
        "(II)V",
    )
    assert lines == [
        "while (true) {",
        "int local_1 = A.g();",
        "if (param_1 / param_2 <= local_1) break;",
        "A.h(local_1);",
        "}",
    ]


def test_a_call_on_an_object_and_a_text() -> None:
    printed = straight(
        "getstatic java/lang/System.out:Ljava/io/PrintStream;; "
        r'ldc "a\n\"é"; invokevirtual java/io/PrintStream.println:(Ljava/lang/String;)V; return',
        "()V",
    )
    assert printed == r'System.out.println("a\n\"é");'


@pytest.mark.parametrize(
    ("asked", "kinds", "wanted"),
    [
        # A number that is none is on neither side of another, and which way a test goes for
        # it is up to the instruction: `!(x >= y)` holds of one.
        ("fload_0\nfload_1\nfcmpl\niflt", "(FF)Z", "!(param_1 >= param_2)"),
        ("fload_0\nfload_1\nfcmpg\niflt", "(FF)Z", "param_1 < param_2"),
        ("fload_0\nfload_1\nfcmpl\nifgt", "(FF)Z", "param_1 > param_2"),
        ("fload_0\nfload_1\nfcmpg\nifgt", "(FF)Z", "!(param_1 <= param_2)"),
        ("fload_0\nfload_1\nfcmpg\nifeq", "(FF)Z", "param_1 == param_2"),
        ("dload_0\ndload_2\ndcmpl\nifle", "(DD)Z", "!(param_1 > param_2)"),
        ("lload_0\nlload_2\nlcmp\nifle", "(JJ)Z", "param_1 <= param_2"),
        ("iload_0\nifne", "(Z)Z", "param_1"),
        ("iload_0\nifne", "(I)Z", "param_1 != 0"),
        ("iload_0\nbipush 65\nif_icmplt", "(C)Z", "param_1 < 'A'"),
        ("aload_0\nifnull", "(LA;)Z", "param_1 == null"),
        ("aload_0\naload_1\nif_acmpne", "(LA;LA;)Z", "param_1 != param_2"),
    ],
)
def test_what_a_branch_asks(asked: str, kinds: str, wanted: str) -> None:
    code = f"start: {asked} -> no, yes\nyes: iconst_1\nireturn\nno: iconst_0\nireturn"
    assert body(code, kinds) == [f"if ({wanted}) return false;", "return true;"]


@pytest.mark.parametrize(
    ("asked", "kinds", "wanted"),
    [
        ("fload_0\nfload_1\nfcmpl\nifle", "(FF)V", "param_1 > param_2"),
        ("fload_0\nfload_1\nfcmpg\nifle", "(FF)V", "!(param_1 <= param_2)"),
        ("fload_0\nfload_1\nfcmpg\nifeq", "(FF)V", "param_1 != param_2"),
        ("lload_0\nlload_2\nlcmp\nifle", "(JJ)V", "param_1 > param_2"),
        ("iload_0\nifne", "(Z)V", "!param_1"),
        ("aload_0\nifnonnull", "(LA;)V", "param_1 == null"),
    ],
)
def test_what_a_branch_does_not_ask(asked: str, kinds: str, wanted: str) -> None:
    code = f"start: {asked} -> end, work\nwork: invokestatic A.g:()V\ngoto -> end\nend: return"
    assert body(code, kinds) == [f"if ({wanted}) {{", "A.g();", "}"]


def test_a_comparison_that_is_kept_is_asked_as_a_number() -> None:
    """What was compared may be something else by the time it is asked."""
    lines = body("""
        start: lload_0
               lload_2
               lcmp
               dup
               ifle -> end, more
        more:  invokestatic A.g:()V
               goto -> end
        end:   ireturn
    """, "(JJ)I")  # fmt: skip
    assert lines == [
        "int local_1 = Long.compare(param_1, param_2);",
        "if (local_1 > 0) {",
        "A.g();",
        "}",
        "return local_1;",
    ]


def test_another_object_may_take_the_place_of_what_a_method_is_called_on() -> None:
    """A compiler may give its local to another variable once it is no longer needed. Only
    where the two are one is there a variable that starts as `this`."""
    apart = "aload_0; getfield A.next:LA;; astore_0; aload_0; areturn"
    assert straight(apart, "()LA;", own=True) == "return this.next;"
    assert body("""
        start: aload_0
               getfield A.next:LA;
               ifnull -> end, more
        more:  aload_0
               getfield A.next:LA;
               astore_0
               goto -> end
        end:   aload_0
               areturn
    """, "()LA;", own=True) == [
        "A local_1 = this;",
        "if (local_1.next != null) {",
        "local_1 = local_1.next;",
        "}",
        "return local_1;",
    ]  # fmt: skip


def test_a_handler_may_read_what_took_the_place_of_the_receiver() -> None:
    """The variable starts as `this`, and with nothing else before that."""
    assert body("""
        start:  aload_0
                getfield A.next:LA;
                astore_0
                invokestatic A.f:()V
                aload_0
                areturn
        caught: pop
                aload_0
                areturn
    """, "()LA;", own=True)[1:] == [
        "A local_1 = this;",
        "if (caught_1 != null) {",
        "/* a handler; what it guards is not read */",
        "return local_1;",
        "}",
        "local_1 = local_1.next;",
        "A.f();",
        "return local_1;",
    ]  # fmt: skip


def test_what_a_handler_reads_is_set_when_it_was() -> None:
    """A call that throws has not yet let the next value be set."""
    lines = body("""
        start:  iconst_1
                istore_1
                invokestatic A.f:()I
                iconst_2
                istore_1
                ireturn
        caught: pop
                iload_1
                ireturn
    """, "()I")  # fmt: skip
    assert lines[-4:] == [
        "local_1 = 1;",
        "int local_2 = A.f();",
        "local_1 = 2;",
        "return local_2;",
    ]


def test_what_a_handler_reads_is_kept_where_it_is_set() -> None:
    """What the handler guards is not known, so it stands before the place it goes on to, and
    the two values that local 1 has before that both stay."""
    printed = java("""
        start:  iconst_1
                istore_1
                invokestatic A.f:()V
                iconst_2
                istore_1
                goto -> end
        caught: invokevirtual java/lang/Throwable.printStackTrace:()V
                iload_1
                invokestatic A.g:(I)V
                goto -> end
        end:    iload_1
                ireturn
    """, "()I")  # fmt: skip
    assert printed == (
        "static int f() {\n"
        "    Throwable caught_1 = null;\n"
        "    int local_1 = 0;\n"
        "    local_1 = 1;\n"
        "    A.f();\n"
        "    local_1 = 2;\n"
        "    if (caught_1 != null) {\n"
        "        /* a handler; what it guards is not read */\n"
        "        caught_1.printStackTrace();\n"
        "        A.g(local_1);\n"
        "    }\n"
        "    return local_1;\n"
        "}\n"
    )


def test_a_constructor_calls_another_and_a_method_the_one_above() -> None:
    first = "all: aload_0\niload_1\ninvokespecial {of}.<init>:(I)V\nreturn"
    made = [java(first.format(of=of), "(I)V", own=True, name="<init>") for of in "AB"]
    assert made == [f"A(int param_1) {{\n    {name}(param_1);\n}}\n" for name in ("this", "super")]
    within = java("all: return", own=True, name="<init>", owner="a/A$B")
    assert within == "B() {\n}\n"
    called = "aload_0; invokespecial {of}.h:()I; ireturn"
    lines = [straight(called.format(of=of), "()I", own=True) for of in "AB"]
    assert lines == ["return this.h();", "return super.h();"]
    assert java("all: iconst_1\nputstatic A.x:I\nreturn", name="<clinit>") == (
        "static {\n    A.x = 1;\n}\n"
    )


# Two loops, one within the other, which `work` leaves both of, and `after` too.
SEARCH = """
        start: iconst_0
               istore_0
               goto -> outer
        outer: iload_0
               bipush 9
               if_icmpge -> after, begin
        begin: iconst_0
               istore_1
               goto -> inner
        inner: iload_1
               bipush 9
               if_icmpge -> next, work
        work:  iload_0
               iload_1
               invokestatic A.g:(II)Z
               ifne -> end, more
        more:  iinc 1 1
               goto -> inner
        next:  iinc 0 1
               goto -> outer
        after: invokestatic A.after:()V
               goto -> end
        end:   iload_0
               invokestatic A.h:(I)V
               iload_0
               ifeq -> done, again
        again: iload_0
               invokestatic A.h:(I)V
               goto -> done
        done:  invokestatic A.h:()V
               return
"""


def test_a_jump_out_of_two_loops_and_past_what_follows_leaves_a_named_block() -> None:
    assert body(SEARCH) == [
        "int local_1;",
        "L1: {",
        "for (local_1 = 0; local_1 < 9; local_1++) {",
        "for (int local_2 = 0; local_2 < 9; local_2++) {",
        "if (A.g(local_1, local_2)) break L1;",
        "}",
        "}",
        "A.after();",
        "}",
        "A.h(local_1);",
        "if (local_1 != 0) {",
        "A.h(local_1);",
        "}",
        "A.h();",
    ]


@pytest.mark.parametrize(
    ("code", "why"),
    [
        ("new A; dup; astore_0; pop; return", "not followed by a call of a constructor"),
        ("ldc (I)V; pop; return", None),
        ("ldc (I)V; astore_0; aload_0; invokestatic A.f:(LA;)V; return", "has no Java spelling"),
        ("aload_0; invokespecial B.h:()V; return", "is called on is not followed"),
    ],
)
def test_what_java_cannot_say_is_refused_by_name(code: str, why: str | None) -> None:
    if why is None:
        assert straight(code, "(LB;)V") == ""  # what is not asked for is not written
        return
    with pytest.raises(PluginError, match=why):
        straight(code, "(LB;)V")
