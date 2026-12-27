"""The `jpype` module that a Python script for Ghidra imports, as `ouro` gives it.

PyGhidra runs a script with JPype's bridge to the Java machine Ghidra runs in. `ouro` has
no Java: what a script asks of the bridge is answered from `api/java.py`, and from the
packages a running script may import (`api/ghidra/objects.py`'s `importable`). The machine is
always started, and the names a script makes Java's objects with are here: `JArray`, the
primitive types, `JString`, `JObject`, `JClass`, `JPackage` and `JException`. A class
that a script makes to implement a Java interface (`JImplements`) is used as it is, as
`ouro`'s objects take Python's.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from types import ModuleType
from typing import Any

from ouroboros.api.java import (
    Boolean,
    Integer,
    JArray,
    JBoolean,
    JByte,
    JChar,
    JDouble,
    JFloat,
    JInt,
    JLong,
    JShort,
    Long,
    String,
    Throwable,
    class_named,
)

JException = Throwable
# JPype's `JString` is Java's `String`: made from text, and an array's type.
JString = String

__all__ = [
    "JArray",
    "JBoolean",
    "JByte",
    "JChar",
    "JClass",
    "JDouble",
    "JException",
    "JFloat",
    "JImplements",
    "JInt",
    "JLong",
    "JObject",
    "JOverride",
    "JPackage",
    "JShort",
    "JString",
    "imports",
    "isJVMStarted",
    "startJVM",
    "types",
]


def JClass(name: str | type) -> type:
    """The class of a Java name, as JPype's `JClass` finds it."""
    return name if isinstance(name, type) else class_named(name)


class JPackage:
    """A Java package by its name, as JPype's `JPackage` gives it: what is in it is looked
    for when it is asked for, among the packages a running script may import."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, name: str) -> Any:
        package = sys.modules.get(self._name)
        if package is None:
            raise AttributeError(f"Java package '{self._name}' is not valid")
        try:
            found = getattr(package, name)
        except AttributeError:
            raise AttributeError(f"Java package '{self._name}' has no attribute '{name}'") from None
        return JPackage(found.__name__) if isinstance(found, ModuleType) else found

    def __str__(self) -> str:
        return self._name

    def __repr__(self) -> str:
        return f"<java package '{self._name}'>"


# JPype's own class, which a script sees.
JPackage.__module__, JPackage.__qualname__ = "_jpype", "_JPackage"

# The box JPype puts a value of each type in, as Java's.
_BOXES: dict[type, type] = {
    bool: Boolean,
    JBoolean: Boolean,
    int: Long,
    JLong: Long,
    JInt: Integer,
    str: String,
}


def JObject(value: Any, kind: Any = None) -> Any:
    """`value` as a Java object, as JPype's `JObject` makes one: put in the box of its own
    type, or of the primitive type `kind`."""
    # ponytail: Java's other boxes (`Double`, `Float`, `Short`, `Byte`, `Character`) are not
    # made, nor a cast to a class: such a value is given as it is, as `ouro`'s objects need no
    # cast to be used as one of the classes they implement.
    box = _BOXES.get(type(value) if kind is None else kind)
    return value if box is None else box(value)


def JImplements(*interfaces: Any, **options: Any) -> Callable[[type], type]:
    """JPype's decorator for a class that implements Java interfaces: the class as it is."""
    return lambda made: made


def JOverride(*args: Any, **options: Any) -> Any:
    """JPype's decorator for a method that implements a Java one: the method as it is."""
    if len(args) == 1 and callable(args[0]) and not options:
        return args[0]
    return lambda method: method


def isJVMStarted() -> bool:
    return True


def startJVM(*args: Any, **options: Any) -> None:
    raise OSError("JVM is already started")


def _register_domain(name: str, alias: str | None = None) -> None:
    """JPype's `imports.registerDomain`: Java's packages are importable already."""


imports = ModuleType("jpype.imports", "JPype's imports of Java's packages: here already.")
imports.__dict__["registerDomain"] = _register_domain

types = ModuleType("jpype.types", "JPype's types for Java's.")
for _name in (
    "JArray",
    "JBoolean",
    "JByte",
    "JChar",
    "JClass",
    "JDouble",
    "JException",
    "JFloat",
    "JInt",
    "JLong",
    "JObject",
    "JShort",
    "JString",
):
    setattr(types, _name, globals()[_name])


def __getattr__(name: str) -> Any:
    # `jpype.java` and `jpype.javax`: Java's packages, as a running script may import them.
    if name in ("java", "javax") and name in sys.modules:
        return sys.modules[name]
    raise AttributeError(f"module 'jpype' has no attribute '{name}'")
