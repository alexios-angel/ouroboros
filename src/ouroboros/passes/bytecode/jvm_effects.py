"""What each instruction of Java's bytecode takes off the operand stack and puts on it, and how
a class file writes a type.

The table is read off the Java Virtual Machine Specification, chapter 6; descriptors are in
chapter 4 of it.
"""

from __future__ import annotations

from functools import lru_cache

from lark import Tree

from ouroboros.core.grammar import compiled

OBJECT = "Ljava/lang/Object;"
STRING = "Ljava/lang/String;"
# The letter an instruction's name starts with, and the type it works on.
KINDS = {"i": "I", "l": "J", "f": "F", "d": "D", "a": OBJECT, "b": "I", "c": "I", "s": "I"}
# The letter a descriptor has for each type that is none of an object, by Java's word for it.
PRIMITIVE = {
    "boolean": "Z", "byte": "B", "char": "C", "short": "S", "int": "I", "long": "J",
    "float": "F", "double": "D", "void": "V",
}  # fmt: skip
# How many values an instruction takes, and the type of what it gives, where nothing else says.
FIXED: dict[str, tuple[int, str | None]] = {
    **dict.fromkeys(("", "nop", "goto", "goto_w", "iinc", "return"), (0, None)),
    **dict.fromkeys(("pop", "athrow", "monitorenter", "monitorexit"), (1, None)),
    **dict.fromkeys(("tableswitch", "lookupswitch"), (1, None)),
    **dict.fromkeys(("bipush", "sipush"), (0, "I")),
    **dict.fromkeys(("arraylength", "instanceof"), (1, "I")),
    **dict.fromkeys(("lcmp", "fcmpl", "fcmpg", "dcmpl", "dcmpg"), (2, "I")),
    "aconst_null": (0, OBJECT),
}
# How many values one takes that has a letter for its type before these, and whether it gives one.
ARITHMETIC = ("add", "sub", "mul", "div", "rem", "shl", "shr", "ushr", "and", "or", "xor")
TYPED = {
    "const": (0, True), "load": (0, True), "store": (1, False), "return": (1, False),
    "aload": (2, True), "astore": (3, False), "neg": (1, True),
    **dict.fromkeys(ARITHMETIC, (2, True)),
}  # fmt: skip


# A method descriptor, as the Java virtual machine's specification writes it.
DESCRIPTOR = compiled(
    r"""
    start: "(" field* ")" (field | VOID)
    field: ARRAY* (BASE | "L" CLASS ";")
    ARRAY: "["
    BASE: "B" | "C" | "D" | "F" | "I" | "J" | "S" | "Z"
    VOID: "V"
    // A class's name runs to its semicolon; lark has no built-in for "any character but".
    CLASS: /[^;\[.]+/
    """,
    propagate_positions=True,
)


@lru_cache(maxsize=512)
def _fields(descriptor: str) -> tuple[tuple[str, ...], str | None]:
    """The text of each parameter's type, and of what comes back (None for nothing)."""
    *taken, back = DESCRIPTOR.parse(descriptor).children
    texts = [
        descriptor[field.meta.start_pos : field.meta.end_pos]
        for field in (*taken, back)
        if isinstance(field, Tree)
    ]
    return (tuple(texts[: len(taken)]), texts[-1] if isinstance(back, Tree) else None)


def parameters(descriptor: str) -> list[str]:
    """The type of each parameter in a method descriptor such as `(I[JLjava/lang/String;)V`."""
    return list(_fields(descriptor)[0])


def returned(descriptor: str) -> str | None:
    """What a method descriptor says comes back; None for nothing."""
    return _fields(descriptor)[1]


def of_class(name: str) -> str:
    """The descriptor of the class an instruction names; that of an array is its name."""
    return name if name.startswith("[") else f"L{name};"


def constant(mnemonic: str, argument: str) -> str:
    """The type of what a `ldc` puts on the stack, by how the loader writes it."""
    if argument.startswith('"'):
        return STRING
    if argument.startswith(("(", "handle ", "dynamic ")):
        return OBJECT
    if not (argument.lstrip("-")[:1].isdigit() or argument in ("nan", "inf", "-inf")):
        return "Ljava/lang/Class;"
    real = any(c in argument for c in ".en")
    return ("JD" if mnemonic == "ldc2_w" else "IF")[real]


def _by_argument(mnemonic: str, argument: str) -> tuple[int, str | None] | None:
    """What an instruction does that goes by what it names; None for any other."""
    described = argument.rpartition(":")[2]
    match mnemonic:
        case "new" | "checkcast":
            return int(mnemonic == "checkcast"), of_class(argument)
        case "ldc" | "ldc_w" | "ldc2_w":
            return 0, constant(mnemonic, argument)
        case "getstatic" | "getfield":
            return int(mnemonic == "getfield"), described
        case "putstatic" | "putfield":
            return 1 + int(mnemonic == "putfield"), None
        case _ if mnemonic.startswith("invoke"):
            receiver = mnemonic not in ("invokestatic", "invokedynamic")
            return len(parameters(described)) + receiver, returned(described)
        case "newarray" | "anewarray":
            return 1, "[" + (PRIMITIVE.get(argument) or of_class(argument))
        case "multianewarray":
            name, _, dimensions = argument.rpartition(" ")
            return int(dimensions), name
    return None


def _by_letter(mnemonic: str) -> tuple[int, str | None]:
    """What an instruction does whose name starts with the letter of the type it works on."""
    if len(mnemonic) == 3 and mnemonic[1] == "2":
        return 1, KINDS[mnemonic[2]]
    name = mnemonic[1:].partition("_")[0]
    if name not in TYPED:
        raise LookupError("not an instruction that Java's table has")
    takes, gives = TYPED[name]
    return takes, KINDS.get(mnemonic[0], OBJECT) if gives else None


def jvm_effect(mnemonic: str, argument: str) -> tuple[int, str | None]:
    """How many values a Java instruction takes off the stack, and the type of what it puts on."""
    if mnemonic in FIXED:
        return FIXED[mnemonic]
    if mnemonic.startswith("if"):
        return 1 + mnemonic.startswith("if_"), None
    if mnemonic in ("jsr", "jsr_w", "ret"):
        raise LookupError("a subroutine inside a method is not followed")
    return _by_argument(mnemonic, argument) or _by_letter(mnemonic)
