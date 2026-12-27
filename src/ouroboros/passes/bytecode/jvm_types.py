"""What a class file says of types, members and methods, as the syntax tree has them."""

from __future__ import annotations

import re
from dataclasses import dataclass

from xdsl.dialects.builtin import StringAttr
from xdsl.ir import Attribute

from ouroboros.core.languages import LANGUAGES
from ouroboros.dialects import clike
from ouroboros.loaders.javaclass import SYNCHRONIZED
from ouroboros.passes.bytecode.jvm_effects import PRIMITIVE, parameters
from ouroboros.passes.context import FunctionContext

PRIMITIVES: dict[str, Attribute] = {
    "V": clike.VoidType(),
    "Z": clike.BOOL,
    "B": clike.IntType.of(8, True),
    "C": clike.IntType.of(16),
    "S": clike.IntType.of(16, True),
    "I": clike.IntType.of(32, True),
    "J": clike.IntType.of(64, True),
    "F": clike.FloatType.of(32),
    "D": clike.FloatType.of(64),
}
# Java's word for each of them.
WORDS = {letter: word for word, letter in PRIMITIVE.items()}
# A class file may have names that Java source cannot, and obfuscators give such on purpose.
fitting = LANGUAGES["java"].fitting


def class_name(name: str) -> str:
    """A class as Java source names it: `java/lang/String` is `String`, and the class of an
    array, which is named by its descriptor, `[I`, is `int[]`."""
    if name.startswith("["):
        inner = name[1:]
        return f"{WORDS.get(inner) or class_name(inner.removeprefix('L').removesuffix(';'))}[]"
    package, _, own = name.rpartition("/")
    # The `$` before a class within another is a dot, but for one without a name of its own,
    # such as `Shapes$1`, which can only be written so.
    whole = (own if package == "java/lang" else name).replace("/", ".")
    return ".".join(map(fitting, re.sub(r"(?<=\w)\$(?=[^\W\d])", ".", whole).split(".")))


def typed(descriptor: str) -> Attribute:
    """The type a descriptor such as `[Ljava/lang/String;` names. A reference is a pointer: to
    a class by its name, or to the first element of an array."""
    if descriptor.startswith("["):
        return clike.PointerType(typed(descriptor[1:]))
    if descriptor in PRIMITIVES:
        return PRIMITIVES[descriptor]
    name = StringAttr(class_name(descriptor.removeprefix("L").removesuffix(";")))
    return clike.PointerType(clike.NamedType(name, clike.VoidType()))


def parts(argument: str) -> tuple[str, str, str]:
    """The class, name and descriptor in `java/io/PrintStream.println:(I)V`."""
    owner, _, rest = argument.removeprefix("dynamic ").rpartition(".")
    name, _, descriptor = rest.partition(":")
    return owner, name, descriptor


def own_name(name: str) -> str:
    """A field or method as Java source names it, but for what makes an object or a class."""
    return name if name in ("<init>", "<clinit>") else fitting(name)


def member(argument: str) -> tuple[str, str, str]:
    """The same parts, with the name as Java source has it."""
    owner, name, descriptor = parts(argument)
    return owner, own_name(name), descriptor


def without_number(shown: str, own: str) -> str:
    """A method's name without the number a loader adds to tell two of one name apart."""
    added = shown.removeprefix(f"{own}_") if own else shown
    return own if added != shown and added.isdigit() else shown


@dataclass(frozen=True, slots=True)
class Method:
    """What a class file says of one method."""

    owner: str
    name: str
    descriptor: str
    static: bool
    synchronized: bool
    # Its own type parameters, `<T>`, which only source has.
    generic: str = ""
    # Whether the last parameter takes any number of values, `int...`; a class file has it as
    # the array that it is.
    several: bool = False

    @classmethod
    def of(cls, context: FunctionContext) -> Method:
        program = context.analysis.program
        function = program.function_at(context.entry)
        assert function is not None and function.signature
        words = function.signature.rpartition(" ")
        owner, own, descriptor = parts(words[2])
        if not owner:
            # An older project file has the class alone there.
            owner, own = own, ""
        held = program.execute(
            "SELECT 1 FROM findings WHERE function = ? AND detail = ?",
            (context.entry, SYNCHRONIZED),
        ).fetchone()
        flags, sign, generic = words[0].partition("<")
        return cls(
            owner,
            own_name(without_number(function.name.rpartition(".")[2], own)),
            descriptor,
            "static" in flags.split(),
            held is not None,
            sign + generic,
            "varargs" in flags.split(),
        )

    @property
    def given(self) -> dict[int, str]:
        """The type in each local the method starts with something in: what it is called on,
        and its parameters."""
        kinds = parameters(self.descriptor)
        found: dict[int, str] = {}
        slot = 0
        for kind in kinds if self.static else [f"L{self.owner};", *kinds]:
            found[slot] = kind
            slot += 2 if kind in ("J", "D") else 1
        return found
