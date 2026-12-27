"""What every one of Ghidra's objects that a script is given has: `x.foo` answered with
`x.getFoo()` or `x.isFoo()`, as PyGhidra's beans do, and an error that names what is not here.
"""

from __future__ import annotations

import keyword
from collections.abc import Callable
from typing import Any

from ouroboros.api.java import Object

LONG = 1 << 64


def bean(name: str) -> str:
    """What follows `get`, `is` or `set` in the name of the method a bean stands for:
    `EntryPoint` for `entryPoint`, and `Global` for `global_`, as JPype writes a name that
    Python keeps for itself."""
    if name.endswith("_") and keyword.iskeyword(name[:-1]):
        name = name[:-1]
    return name[:1].upper() + name[1:]


def no_attribute(owner: Object, name: str) -> AttributeError:
    """What JPype says of a name that a Java object has nothing for."""
    return AttributeError(f"'{type(owner).java_impl}' object has no attribute '{name}'")


def getter(owner: object, name: str) -> Callable[..., Any] | None:
    """The method of `owner` that gives its bean `name`, if it has one."""
    for prefix in ("get", "is"):
        method = getattr(owner, prefix + bean(name), None)
        if callable(method):
            return method
    return None


class Bean(Object):
    """Gives `x.foo` for `x.getFoo()` or `x.isFoo()`, and `x.foo = value` for
    `x.setFoo(value)`, as PyGhidra's beans do."""

    __slots__ = ()

    def __getattr__(self, name: str) -> Any:
        method = getter(type(self), name) if name[:1].islower() else None
        if method is None:
            raise no_attribute(self, name)
        return method(self)

    def __setattr__(self, name: str, value: Any) -> None:
        setter = getattr(type(self), "set" + bean(name), None) if name[:1].islower() else None
        if setter is None:
            object.__setattr__(self, name, value)
        else:
            setter(self, value)


class Wrapper(Bean):
    """One of `ouro`'s records or objects as Ghidra's object: what this has no getter for is
    read through to what it wraps, a field (`function.entry`) or a getter of its own."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return super().__getattr__(name)
        except AttributeError:
            pass
        inner = self._inner
        if hasattr(inner, name):
            return getattr(inner, name)
        method = getter(inner, name)
        if method is None:
            raise no_attribute(self, name)
        return method()


class JavaSet(set):
    """A set as a script sees Java's: written `[a, b]`, with Java's `size`, `isEmpty` and
    `contains`. Java walks a `HashSet` in the order of its hashes, which this does not
    keep."""

    def __str__(self) -> str:
        return "[" + ", ".join(map(str, self)) + "]"

    __repr__ = __str__

    def size(self) -> int:
        return len(self)

    def isEmpty(self) -> bool:
        return not self

    def contains(self, item: object) -> bool:
        return item in self
