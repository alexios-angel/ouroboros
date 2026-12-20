"""Java, as a Python script for Ghidra sees it through JPype.

PyGhidra runs a script in CPython and hands it Ghidra's Java objects through JPype; the
script may also make Java's own: arrays (`JArray(JByte)(16)`), strings, boxed numbers and
the collections of `java.util`. This module gives `ouro`'s objects for scripts the faces
JPype gives Java's, so that a script written for PyGhidra runs unchanged:

- `JavaClass` is the class of each such class: it writes the class `<java class 'NAME'>`
  and gives its `java.lang.Class` as `class_`. `Object`, their base, gives `getClass`,
  `toString`, `equals` and `hashCode`, and writes an object with `repr` as with `str`, as
  PyGhidra does. A class names its Java class where it is made:
  `class Program(Wrapper, java="ghidra.program.model.listing.Program", ...)`.
- `Throwable` and the exceptions under it are Java's: `str` of one is Java's `toString`
  (`java.lang.IllegalStateException: from python`), and the `__name__` of its class is
  its Java name, as JPype has them.
- JPype's primitive types (`JByte` ... `JDouble`), Java's arrays of them and of objects
  (`JArray`), and `String`, `Integer` and `Long` of `java.lang`.
- `ArrayList`, `LinkedList`, `HashMap`, `LinkedHashMap`, `TreeMap`, `HashSet`,
  `LinkedHashSet` and `TreeSet` of `java.util`, written as Java writes them and walked in
  the order Java walks them, with the Python forms JPype gives them (`len`, `in`, `[i]`,
  `[a:b]`, `for`).

What Java has and this does not is not here: a script that asks for it gets an
`ImportError` or an `AttributeError` that names it.
"""

from __future__ import annotations

import decimal
import math
import struct
import sys
import types
from collections.abc import Iterable, Iterator
from typing import Any, ClassVar, Self, SupportsIndex


def cast(value: int, bits: int) -> int:
    """`value` as Java casts it to a signed number of `bits` bits."""
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >> (bits - 1) else value


class JavaClass(type):
    """The class of a class a script sees as Java's, written as JPype writes it."""

    def __repr__(cls) -> str:
        return f"<java class '{cls.__name__}'>"

    @property
    def class_(cls) -> Class:
        """The class's `java.lang.Class`."""
        return Class(cls.__name__, getattr(cls, "java_interface", False))


class Object(metaclass=JavaClass):
    """An object a script sees as Java's. A subclass names its Java class where it is made:
    `java` is the name a script imports it by, `interface` says whether that is an
    interface, and `impl` is the class its objects say they are of (`getClass`), where
    Ghidra makes them of a class that implements the one a script imports."""

    __slots__ = ()
    java_interface: ClassVar[bool] = False
    java_impl: ClassVar[str] = "java.lang.Object"

    def __init_subclass__(
        cls,
        java: str | None = None,
        interface: bool = False,
        impl: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init_subclass__(**kwargs)
        if java is not None:
            cls.__name__ = java
            cls.java_interface = interface
            cls.java_impl = impl or java

    def getClass(self) -> Class:
        return Class(type(self).java_impl)

    def toString(self) -> str:
        return str(self)

    def equals(self, other: object) -> bool:
        return self == other

    def hashCode(self) -> int:
        # Java's identity hash: 31 bits, never below 0.
        return hash(self) & 0x7FFFFFFF

    def __repr__(self) -> str:
        # PyGhidra writes a Java object with `repr` as with `str`; one with no words of its
        # own as Java's `Object.toString` writes it.
        if type(self).__str__ is object.__str__:
            return f"{type(self).java_impl}@{self.hashCode():x}"
        return str(self)


Object.__name__ = "java.lang.Object"


class Class(Object, java="java.lang.Class"):
    """A class, as Java's `java.lang.Class` names it."""

    __slots__ = ("_interface", "_name")

    def __init__(self, name: str, interface: bool = False) -> None:
        self._name, self._interface = name, interface

    def getName(self) -> str:
        return self._name

    def getSimpleName(self) -> str:
        return self._name.rpartition(".")[2].rpartition("$")[2]

    def isInterface(self) -> bool:
        return self._interface

    def toString(self) -> str:
        return ("interface " if self._interface else "class ") + self._name

    __str__ = toString

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Class) and other._name == self._name

    def __hash__(self) -> int:
        return hash(self._name)


# Exceptions


class Throwable(Exception, Object, java="java.lang.Throwable"):
    """An error as Java has it, written as JPype writes it: `str` gives Java's `toString`,
    the name of its class and its message, and `repr` its simple name and its message."""

    # What it says when it is made with nothing to say; Java's say nothing.
    unsaid: ClassVar[str | None] = None

    def getMessage(self) -> str | None:
        return str(self.args[0]) if self.args else self.unsaid

    def getLocalizedMessage(self) -> str | None:
        return self.getMessage()

    def message(self) -> str:
        """JPype's: the message, as text."""
        return str(self.getMessage())

    def getCause(self) -> Throwable | None:
        return None

    def toString(self) -> str:
        said, name = self.getLocalizedMessage(), type(self).java_impl
        return name if said is None else f"{name}: {said}"

    __str__ = toString

    def __repr__(self) -> str:
        said, simple = self.getMessage(), type(self).java_impl.rpartition(".")[2]
        return f"{simple}()" if said is None else f"{simple}({said!r})"

    def stacktrace(self) -> str:
        """JPype's: Java's stack trace, as text."""
        # ponytail: the trace's first line alone; ouro has no Java frames to list under it.
        return self.toString()


class JavaException(Throwable, java="java.lang.Exception"):
    """Java's `Exception`."""


class RuntimeException(JavaException, java="java.lang.RuntimeException"):
    """Java's `RuntimeException`: what a caller is not told it may meet."""


class IllegalArgumentException(RuntimeException, java="java.lang.IllegalArgumentException"):
    """What was given is not allowed, as Java says it."""


class IllegalStateException(RuntimeException, java="java.lang.IllegalStateException"):
    """What was asked cannot be done as things stand, as Java says it."""


class UnsupportedOperationException(
    RuntimeException, java="java.lang.UnsupportedOperationException"
):
    """What is not done at all, as Java says it."""


class ClassNotFoundException(JavaException, java="java.lang.ClassNotFoundException"):
    """A class Java's `Class.forName` was asked for by a name nothing has, as Java says it."""


class ArithmeticException(RuntimeException, java="java.lang.ArithmeticException"):
    """A sum Java's numbers cannot do, as Java says it."""


class IndexOutOfBoundsException(RuntimeException, java="java.lang.IndexOutOfBoundsException"):
    """A place past the end of a list or an array, as Java says it."""


class NumberFormatException(IllegalArgumentException, java="java.lang.NumberFormatException"):
    """Text that is no number, as Java says it."""


class ConcurrentModificationException(
    RuntimeException, java="java.util.ConcurrentModificationException"
):
    """What a script holds changed under it, as Java says it."""


class NoSuchElementException(RuntimeException, java="java.util.NoSuchElementException"):
    """An item asked for past the last, as Java says it."""


class IOException(JavaException, java="java.io.IOException"):
    """A file that could not be read or written, as Java says it."""


class FileNotFoundException(IOException, java="java.io.FileNotFoundException"):
    """A file that is not there, as Java says it."""


# Primitive types, as JPype makes them


class _Integral(int, Object):
    """One of Java's whole-number types, as JPype makes it: a Python `int` cut to its width as
    Java casts it (`JByte(200)` is -56)."""

    bits: ClassVar[int] = 64
    java_primitive: ClassVar[str] = "long"

    def __new__(cls, value: Any = 0) -> Self:
        return super().__new__(cls, cast(int(value), cls.bits))

    def __class_getitem__(cls, length: int) -> Any:
        """JPype's `JByte[10]`: an array of ten."""
        return JArray(cls)(length)

    def hashCode(self) -> int:
        # Java's `Long.hashCode`, and for the narrower ones, the number.
        return java_hash(int(self)) if self.bits == 64 else int(self)


class JByte(_Integral, java="JByte"):
    bits, java_primitive = 8, "byte"


class JShort(_Integral, java="JShort"):
    bits, java_primitive = 16, "short"


class JInt(_Integral, java="JInt"):
    bits, java_primitive = 32, "int"


class JLong(_Integral, java="JLong"):
    bits, java_primitive = 64, "long"


class JBoolean(int, Object, java="JBoolean"):
    """Java's `boolean`, as JPype makes it: a Python `int` written `True` or `False`."""

    java_primitive: ClassVar[str] = "boolean"

    def __new__(cls, value: Any = False) -> Self:
        return super().__new__(cls, bool(value))

    def __repr__(self) -> str:
        return "True" if self else "False"

    __str__ = __repr__

    def hashCode(self) -> int:
        return 1231 if self else 1237


class JChar(str, Object, java="JChar"):
    """Java's `char`, as JPype makes it: one character, from text or from its number."""

    java_primitive: ClassVar[str] = "char"

    def __new__(cls, value: Any = "\0") -> Self:
        return super().__new__(cls, chr(value) if isinstance(value, int) else value)

    def hashCode(self) -> int:
        return ord(self)


class JDouble(float, Object, java="JDouble"):
    """Java's `double`, as JPype makes it: a Python `float`."""

    java_primitive: ClassVar[str] = "double"

    def __new__(cls, value: Any = 0.0) -> Self:
        return super().__new__(cls, float(value))

    def hashCode(self) -> int:
        return java_hash(float(self))


class JFloat(float, Object, java="JFloat"):
    """Java's `float`, as JPype makes it: a Python `float` rounded to Java's 32 bits."""

    java_primitive: ClassVar[str] = "float"

    def __new__(cls, value: Any = 0.0) -> Self:
        try:
            narrow = struct.unpack("<f", struct.pack("<f", float(value)))[0]
        except OverflowError:
            narrow = math.copysign(math.inf, float(value))
        return super().__new__(cls, narrow)

    def hashCode(self) -> int:
        # Java's `Float.hashCode`: the number's 32 bits, every NaN as one.
        if math.isnan(self):
            return 0x7FC00000
        return struct.unpack("<i", struct.pack("<f", self))[0]


# Hashes and words, as Java has them


def java_hash(value: Any) -> int:
    """`value`'s `hashCode`, as Java gives it for what JPype makes of `value`: of a whole
    number a `Long`, of a `float` a `Double`, of text a `String`."""
    if value is None:
        return 0
    if isinstance(value, Object):
        return value.hashCode()
    if isinstance(value, bool):
        return 1231 if value else 1237
    if isinstance(value, int):
        value &= (1 << 64) - 1
        return cast(value ^ (value >> 32), 32)
    if isinstance(value, float):
        bits = (
            0x7FF8000000000000
            if math.isnan(value)
            else struct.unpack("<Q", struct.pack("<d", value))[0]
        )
        return cast(bits ^ (bits >> 32), 32)
    if isinstance(value, str):
        return _string_hash(value)
    # ponytail: Python's hash for an object Java would ask a class of its own for; a map of
    # these is walked in an order of Python's, not Java's.
    return cast(hash(value), 32)


def _string_hash(text: str) -> int:
    """Java's `String.hashCode`: over the text's UTF-16 units."""
    units = text.encode("utf-16-le")
    code = 0
    for index in range(0, len(units), 2):
        code = (31 * code + int.from_bytes(units[index : index + 2], "little")) & 0xFFFFFFFF
    return cast(code, 32)


def java_str(value: Any) -> str:
    """`value` as Java's `String.valueOf` writes what JPype makes of it."""
    if value is None:
        return "null"
    if isinstance(value, bool | JBoolean):
        return "true" if value else "false"
    if isinstance(value, float):
        return _double(value)
    return str(value)


def _double(value: float) -> str:
    """`value` as Java's `Double.toString` writes it: the fewest digits that read back as it,
    which Python's `repr` gives too, in Java's form."""
    # ponytail: a `JFloat` is written as the `double` it is; Java writes the fewest digits
    # of its 32 bits.
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    if value == 0 or 1e-3 <= abs(value) < 1e7:
        return repr(value)
    sign, numerals, exponent = decimal.Decimal(repr(value)).as_tuple()
    assert isinstance(exponent, int)
    point = len(numerals) + exponent - 1
    digits = "".join(map(str, numerals)).rstrip("0") or "0"
    return f"{'-' if sign else ''}{digits[0]}.{digits[1:] or '0'}E{point}"


# java.lang


class String(str, Object, java="java.lang.String"):
    """Java's `String`, as JPype's `JString` makes one: Python's text, with Java's methods."""

    def length(self) -> JInt:
        return JInt(len(self.encode("utf-16-le")) // 2)

    def charAt(self, index: int) -> JChar:
        return JChar(str.__getitem__(self, index))

    def isEmpty(self) -> bool:
        return not self

    def equals(self, other: object) -> bool:
        return isinstance(other, str) and str.__eq__(self, other)

    def toUpperCase(self) -> str:
        return self.upper()

    def toLowerCase(self) -> str:
        return self.lower()

    def startsWith(self, prefix: str) -> bool:
        return self.startswith(prefix)

    def endsWith(self, suffix: str) -> bool:
        return self.endswith(suffix)

    def contains(self, part: str) -> bool:
        return part in self

    def indexOf(self, part: str) -> int:
        return self.find(part)

    def substring(self, begin: int, end: int | None = None) -> str:
        return str.__getitem__(self, slice(begin, end))

    def toString(self) -> str:
        return str(self)

    def hashCode(self) -> int:
        return _string_hash(self)

    def __getitem__(self, index: Any) -> Any:
        part = str.__getitem__(self, index)
        return part if isinstance(index, slice) else JChar(part)


class _Boxed(int, Object):
    """A boxed whole number of Java's, and the methods Java's class gives for numbers of its
    width."""

    bits: ClassVar[int] = 32
    # The primitive of the same width, which a number given to a method is passed as.
    primitive: ClassVar[type]

    def __new__(cls, value: Any = 0) -> Self:
        # As JPype makes one: Python's `int` of the value, which the class's primitive holds.
        return super().__new__(cls, _converted(cls.primitive, int(value)))

    @classmethod
    def valueOf(cls, value: Any, radix: int = 10) -> Self:
        return cls(cls._parsed(value, radix) if isinstance(value, str) else value)

    @classmethod
    def _parsed(cls, text: str, radix: int) -> int:
        """`text` read as Java's `parseInt` and `parseLong` read it: a sign, then digits of
        `radix`, and nothing else; refused in Java's words."""
        digits = text[1:] if text[:1] in ("+", "-") else text
        try:
            if any(int(one, 36) >= radix for one in digits):
                raise ValueError(text)
            value: int | None = int(text, radix)
        except ValueError:
            value = None
        half = 1 << (cls.bits - 1)
        if value is None or not -half <= value < half:
            under = "" if radix == 10 else f" under radix {radix}"
            raise NumberFormatException(f'For input string: "{text}"{under}')
        return value

    @classmethod
    def toHexString(cls, value: int) -> str:
        return format(int(value) & ((1 << cls.bits) - 1), "x")

    @classmethod
    def toOctalString(cls, value: int) -> str:
        return format(int(value) & ((1 << cls.bits) - 1), "o")

    @classmethod
    def toBinaryString(cls, value: int) -> str:
        return format(int(value) & ((1 << cls.bits) - 1), "b")


class Integer(_Boxed, java="java.lang.Integer"):
    bits = 32
    primitive = JInt
    MAX_VALUE: ClassVar[JInt] = JInt((1 << 31) - 1)
    MIN_VALUE: ClassVar[JInt] = JInt(-(1 << 31))

    @classmethod
    def parseInt(cls, text: str, radix: int = 10) -> JInt:
        return JInt(cls._parsed(text, radix))

    def hashCode(self) -> int:
        return int(self)


class Long(_Boxed, java="java.lang.Long"):
    bits = 64
    primitive = JLong
    MAX_VALUE: ClassVar[JLong] = JLong((1 << 63) - 1)
    MIN_VALUE: ClassVar[JLong] = JLong(-(1 << 63))

    @classmethod
    def parseLong(cls, text: str, radix: int = 10) -> JLong:
        return JLong(cls._parsed(text, radix))

    def hashCode(self) -> int:
        return java_hash(int(self))


class Boolean(int, Object, java="java.lang.Boolean"):
    """Java's boxed `boolean`, written as PyGhidra writes it: `True` or `False`."""

    def __new__(cls, value: Any = False) -> Self:
        return super().__new__(cls, bool(value))

    def __repr__(self) -> str:
        return "True" if self else "False"

    def booleanValue(self) -> bool:
        return bool(self)

    def toString(self) -> str:
        return "true" if self else "false"

    def hashCode(self) -> int:
        return 1231 if self else 1237


# Arrays


def class_named(name: str) -> type:
    """The class of a Java name, among the packages a running script may import; refused as
    JPype refuses it."""
    package, _, simple = name.rpartition(".")
    found = getattr(sys.modules.get(package), simple, None)
    if not isinstance(found, type):
        raise TypeError(f"Class {name} is not found")
    return found


_ARRAYS: dict[Any, type] = {}


def JArray(component: Any, dims: int = 1) -> Any:
    """JPype's `JArray`: the class of Java's arrays of `component` (a primitive type, a
    class, or a class's Java name), or of arrays of them `dims` deep."""
    if isinstance(component, str):
        # JPype asks Java's `Class.forName`, so a name nothing has is refused in Java's words.
        try:
            component = class_named(component)
        except TypeError:
            raise ClassNotFoundException(component) from None
    if dims > 1:
        component = JArray(component, dims - 1)
    if component is JByte:
        return ByteArray
    made = _ARRAYS.get(component)
    if made is None:
        name = f"{getattr(component, 'java_primitive', None) or component.__name__}[]"
        made = types.new_class(
            name, (Array,), {"java": name}, lambda space: space.update(component=component)
        )
        _ARRAYS[component] = made
    return made


def _converted(component: Any, value: Any) -> Any:
    """`value` as an item of an array of `component`, as JPype converts it: refused where
    Java has no such conversion, or where the number does not fit."""
    if issubclass(component, _Integral):
        kind = component.java_primitive
        if not isinstance(value, int):
            raise TypeError(f"Unable to convert to Java {kind}")
        # Python's words for a number past 64 bits come first, then JPype's for its width.
        if not -(1 << 63) <= value < 1 << 63:
            raise OverflowError("int too big to convert")
        half = 1 << (component.bits - 1)
        if not -half <= value < half:
            raise OverflowError(f"Cannot convert value to Java {kind}")
        return component(value)
    if issubclass(component, JDouble | JFloat):
        if not isinstance(value, int | float):
            raise TypeError(f"Unable to convert to Java {component.java_primitive}")
        return component(value)
    if issubclass(component, JBoolean | JChar):
        return component(value)
    return value


def _default(component: Any) -> Any:
    """What an item of a new array of `component` holds, as in Java."""
    if issubclass(component, _Integral | JBoolean | JDouble | JFloat | JChar):
        return component()
    return None


def _same_length(expected: int, given: int) -> None:
    if expected != given:
        raise ValueError(f"Slice assignment must be of equal lengths : {expected} != {given}")


class Array(list, Object, java="java.lang.Object[]"):
    """A Java array, as JPype gives one: as many items as it was made with, each of its
    type. `str` writes its items as a list does, `repr` names its class, and it is equal to
    itself alone."""

    component: ClassVar[Any] = Object

    def __init__(self, items: int | Iterable[Any] = 0) -> None:
        if isinstance(items, int):
            super().__init__([_default(self.component)] * items)
        else:
            super().__init__(_converted(self.component, one) for one in items)

    @property
    def length(self) -> int:
        return len(self)

    def clone(self) -> Self:
        return type(self)(self)

    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            return type(self)(list.__getitem__(self, index))
        try:
            return list.__getitem__(self, index)
        except IndexError:
            raise IndexError("array index out of bounds") from None

    def __setitem__(self, index: Any, value: Any) -> None:
        if isinstance(index, slice):
            values = [_converted(self.component, one) for one in value]
            _same_length(len(range(*index.indices(len(self)))), len(values))
            list.__setitem__(self, index, values)
            return
        try:
            list.__setitem__(self, index, _converted(self.component, value))
        except IndexError:
            raise IndexError("array index out of bounds") from None

    def __str__(self) -> str:
        return list.__repr__(self)

    def __repr__(self) -> str:
        return f"<java array '{type(self).__name__}'>"

    def __eq__(self, other: object) -> bool:
        return self is other

    def __ne__(self, other: object) -> bool:
        return self is not other

    __hash__ = object.__hash__


class ByteArray(bytearray, Object, java="byte[]"):
    """Java's `byte[]`, as JPype gives it: bytes, each read signed (from -128 to 127), that a
    method may fill (`memory.getBytes(address, array)`). As bytes (`bytes(array)`) it is
    what memory holds; as text (`str`), its bytes read as UTF-8, as Java's
    `new String(array)` reads them."""

    def __init__(self, source: int | bytes | bytearray | Iterable[int] = 0) -> None:
        if isinstance(source, int | bytes | bytearray | memoryview):
            super().__init__(source)
        else:
            super().__init__(_converted(JByte, one) & 0xFF for one in source)

    @property
    def length(self) -> int:
        return len(self)

    def clone(self) -> ByteArray:
        return ByteArray(self)

    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            return ByteArray(bytearray.__getitem__(self, index))
        try:
            return JByte(bytearray.__getitem__(self, index))
        except IndexError:
            raise IndexError("array index out of bounds") from None

    def __setitem__(self, index: Any, value: Any) -> None:
        if isinstance(index, slice):
            values = bytes(_converted(JByte, one) & 0xFF for one in value)
            _same_length(len(range(*index.indices(len(self)))), len(values))
            bytearray.__setitem__(self, index, values)
            return
        try:
            bytearray.__setitem__(self, index, _converted(JByte, value) & 0xFF)
        except IndexError:
            raise IndexError("array index out of bounds") from None

    def __iter__(self) -> Iterator[JByte]:
        return map(JByte, bytearray.__iter__(self))

    def __contains__(self, value: object) -> bool:
        return any(one == value for one in self)

    def __str__(self) -> str:
        return bytes(self).decode("utf-8", "replace")

    def __repr__(self) -> str:
        return "<java array 'byte[]'>"

    def __eq__(self, other: object) -> bool:
        return self is other

    def __ne__(self, other: object) -> bool:
        return self is not other

    __hash__ = object.__hash__


# java.util


class JavaIterator(Object, java="java.util.Iterator", interface=True):
    """An iterator that a script may walk with `for`, or with `hasNext` and `next` as in
    Java."""

    __slots__ = ("_ahead", "_items")

    _NONE: ClassVar[Any] = object()

    def __init__(self, items: Iterable[Any]) -> None:
        self._items = iter(items)
        self._ahead = self._NONE

    def hasNext(self) -> bool:
        if self._ahead is self._NONE:
            self._ahead = next(self._items, self._NONE)
        return self._ahead is not self._NONE

    def next(self) -> Any:
        if not self.hasNext():
            raise NoSuchElementException()
        item, self._ahead = self._ahead, self._NONE
        return item

    def __iter__(self) -> JavaIterator:
        return self

    def __next__(self) -> Any:
        if not self.hasNext():
            raise StopIteration
        return self.next()


class ArrayList(list, Object, java="java.util.ArrayList"):
    """Java's `ArrayList`, with the Python forms JPype gives a Java list: `[i]` counts back
    from the end for `i` below 0, `[a:b]` is a list of the same class, `index` gives -1 for
    what is not there, and `+=` adds one item."""

    def __init__(self, items: int | Iterable[Any] = ()) -> None:
        # `ArrayList(10)` is Java's: an empty list with room for ten.
        super().__init__(() if isinstance(items, int) else items)

    def _out_of_bounds(self, index: int) -> IndexOutOfBoundsException:
        return IndexOutOfBoundsException(f"Index {index} out of bounds for length {len(self)}")

    def _checked(self, index: int) -> int:
        if not 0 <= index < len(self):
            raise self._out_of_bounds(index)
        return index

    def _place(self, index: int) -> int:
        """`index` as a place to add at, which may be the end, refused in Java's words."""
        if not 0 <= index <= len(self):
            raise IndexOutOfBoundsException(f"Index: {index}, Size: {len(self)}")
        return index

    # Java's methods

    def add(self, *args: Any) -> bool | None:
        """`add(item)`, at the end, or `add(index, item)`."""
        if len(args) == 1:
            list.append(self, args[0])
            return True
        index, item = args
        list.insert(self, self._place(index), item)
        return None

    def addAll(self, *args: Any) -> bool:
        """`addAll(items)`, at the end, or `addAll(index, items)`."""
        index, items = (len(self), args[0]) if len(args) == 1 else args
        added = list(items)
        list.__setitem__(self, slice(self._place(index), index), added)
        return bool(added)

    def get(self, index: int) -> Any:
        return list.__getitem__(self, self._checked(index))

    def set(self, index: int, item: Any) -> Any:
        old = self.get(index)
        list.__setitem__(self, index, item)
        return old

    def size(self) -> JInt:
        return JInt(len(self))

    def isEmpty(self) -> bool:
        return not self

    def contains(self, item: object) -> bool:
        return list.__contains__(self, item)

    def indexOf(self, item: object) -> JInt:
        return JInt(next((at for at, one in enumerate(self) if one == item), -1))

    def subList(self, start: int, stop: int) -> Self:
        return type(self)(list.__getitem__(self, slice(start, stop)))

    def iterator(self) -> JavaIterator:
        return JavaIterator(list.__iter__(self))

    def toArray(self) -> Array:
        return JArray(Object)(self)

    def clone(self) -> Self:
        return type(self)(self)

    def toString(self) -> str:
        return "[" + ", ".join(map(java_str, self)) + "]"

    __str__ = toString
    __repr__ = toString

    def hashCode(self) -> int:
        code = 1
        for one in self:
            code = (31 * code + java_hash(one)) & 0xFFFFFFFF
        return cast(code, 32)

    def __hash__(self) -> int:
        return self.hashCode()

    def __eq__(self, other: object) -> bool:
        return isinstance(other, ArrayList) and list.__eq__(self, other)

    def __ne__(self, other: object) -> bool:
        return not self.__eq__(other)

    # The Python forms JPype gives a Java list

    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            return type(self)(list.__getitem__(self, index))
        return self.get(index + len(self) if index < 0 else index)

    def __setitem__(self, index: Any, item: Any) -> None:
        if isinstance(index, slice):
            list.__setitem__(self, index, item)
        else:
            self.set(index + len(self) if index < 0 else index, item)

    def __delitem__(self, index: Any) -> None:
        if isinstance(index, slice):
            list.__delitem__(self, index)
        else:
            self.pop(index)

    def pop(self, index: Any = -1) -> Any:
        return list.pop(self, self._checked(index + len(self) if index < 0 else index))

    def index(self, item: Any, *bounds: Any) -> int:
        return self.indexOf(item)

    def remove(self, item: Any) -> None:
        at = self.indexOf(item)
        if at < 0:
            raise ValueError("item not in list")
        list.pop(self, at)

    def append(self, item: Any) -> bool:  # ty: ignore[incompatible-method-override]
        return list.append(self, item) or True

    def extend(self, items: Iterable[Any]) -> None:
        self.addAll(items)

    def insert(self, index: Any, item: Any) -> None:
        self.add(index + len(self) if index < 0 else index, item)

    def __iadd__(self, item: Any) -> Self:
        list.append(self, item)
        return self

    def __add__(self, items: Any) -> ArrayList:
        # JPype's: an `ArrayList`, whatever list it is added to.
        made = ArrayList(self)
        made.extend(items)
        return made

    def __mul__(self, times: SupportsIndex) -> ArrayList:
        return ArrayList(list.__mul__(self, times))


class LinkedList(ArrayList, java="java.util.LinkedList"):
    """Java's `LinkedList`: a list, and its two ends."""

    def _out_of_bounds(self, index: int) -> IndexOutOfBoundsException:
        return IndexOutOfBoundsException(f"Index: {index}, Size: {len(self)}")

    def _end(self, at: int) -> int:
        if not self:
            raise NoSuchElementException()
        return at

    def addFirst(self, item: Any) -> None:
        list.insert(self, 0, item)

    def addLast(self, item: Any) -> None:
        list.append(self, item)

    def getFirst(self) -> Any:
        return list.__getitem__(self, self._end(0))

    def getLast(self) -> Any:
        return list.__getitem__(self, self._end(-1))

    def removeFirst(self) -> Any:
        return list.pop(self, self._end(0))

    def removeLast(self) -> Any:
        return list.pop(self, self._end(-1))


class Arrays(Object, java="java.util.Arrays"):
    """Java's `Arrays`, for the list it makes of what it is given."""

    @staticmethod
    def asList(*items: Any) -> ArrayList:
        return ArrayList(items)


def _table_size(wanted: int) -> int:
    """The size of Java's hash table for room for `wanted`: the power of two that is not
    less, and 1 at least."""
    return 1 << max(wanted - 1, 0).bit_length()


class Entry(Object, java="java.util.Map$Entry", interface=True, impl="java.util.HashMap$Node"):
    """A key and its value in a map, as Java's `Map.Entry` gives them, and as JPype lets a
    script take them apart (`for key, value in map.items()`)."""

    __slots__ = ("_key", "_value")

    def __init__(self, key: Any, value: Any) -> None:
        self._key, self._value = key, value

    def getKey(self) -> Any:
        return self._key

    def getValue(self) -> Any:
        return self._value

    def toString(self) -> str:
        return f"{java_str(self._key)}={java_str(self._value)}"

    __str__ = toString

    def __len__(self) -> int:
        return 2

    def __getitem__(self, index: int) -> Any:
        if index == 0:
            return self._key
        if index == 1:
            return self._value
        raise IndexError("Pairs are always length 2")

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Entry) and (other._key, other._value) == (self._key, self._value)

    def __hash__(self) -> int:
        return self.hashCode()

    def hashCode(self) -> int:
        return java_hash(self._key) ^ java_hash(self._value)


class _Absent:
    """A method that Python's class has and Java's has not, which JPype does not give."""

    def __set_name__(self, owner: type, name: str) -> None:
        self._name = name

    def __get__(self, owner: Any, kind: type | None = None) -> Any:
        holder = type(owner) if owner is not None else kind
        said = getattr(holder, "java_impl", "?")
        raise AttributeError(f"'{said}' object has no attribute '{self._name}'")


class HashMap(dict, Object, java="java.util.HashMap"):
    """Java's `HashMap`, with the Python forms JPype gives a Java map: `[key]` refuses a key
    that is not there, but `del` of one does not. It is walked in the order Java's is: by
    the bucket of each key's hash in a table of the size Java's has, and in a bucket by when
    the key was put. The table starts at 16, or at the room asked for, and doubles when
    more than three quarters of it are taken, as Java's does."""

    def __init__(self, source: int | Any = None) -> None:
        super().__init__()
        # The size of the table: none until the first key is put, and then `_first`, or 16
        # where that is 0.
        self._table = 0
        self._first = _table_size(source) if isinstance(source, int) else 0
        if source is not None and not isinstance(source, int):
            self.putAll(source)

    def _order(self) -> list[Any]:
        # ponytail: Java turns a bucket of eight keys or more into a tree, in a table of 64
        # or more, and walks it in an order of its own; this keeps walking it as a list.
        mask = self._table - 1
        return sorted(dict.__iter__(self), key=lambda key: _spread(java_hash(key)) & mask)

    # Java's methods

    def put(self, key: Any, value: Any) -> Any:
        if dict.__contains__(self, key):
            old = dict.__getitem__(self, key)
            dict.__setitem__(self, key, value)
            return old
        self._table = self._table or self._first or 16
        dict.__setitem__(self, key, value)
        if len(self) > self._table * 3 // 4:
            self._table *= 2
        return None

    def putAll(self, source: Any) -> None:
        if not isinstance(source, HashMap):
            # JPype gives Java a Python dict as a `HashMap` it puts the dict's keys in.
            made = HashMap()
            for key, value in dict(source).items():
                made.put(key, value)
            source = made
        pairs = [(key, dict.__getitem__(source, key)) for key in source._order()]
        # An empty map is made the size Java gives it for these. A map with keys in it grows
        # as it is put in: Java doubles it first, but a doubling keeps each bucket's order,
        # so the order it is walked in comes out the same.
        if pairs and not self._table:
            self._first = max(self._first, _table_size(math.ceil(len(pairs) / 0.75)))
        for key, value in pairs:
            self.put(key, value)

    def putIfAbsent(self, key: Any, value: Any) -> Any:
        old = dict.get(self, key)
        return self.put(key, value) if old is None else old

    def get(self, key: Any, default: Any = None) -> Any:
        return dict.get(self, key, default)

    def getOrDefault(self, key: Any, default: Any) -> Any:
        return dict.get(self, key, default)

    def containsKey(self, key: object) -> bool:
        return dict.__contains__(self, key)

    def containsValue(self, value: object) -> bool:
        return value in dict.values(self)

    def remove(self, key: Any) -> Any:
        return dict.pop(self, key, None)

    def size(self) -> JInt:
        return JInt(len(self))

    def isEmpty(self) -> bool:
        return not self

    def keySet(self) -> ArrayList:
        return ArrayList(self._order())

    def values(self) -> ArrayList:  # ty: ignore[incompatible-method-override]
        return ArrayList(dict.__getitem__(self, key) for key in self._order())

    def entrySet(self) -> ArrayList:
        return ArrayList(Entry(key, dict.__getitem__(self, key)) for key in self._order())

    def toString(self) -> str:
        return "{" + ", ".join(map(str, self.entrySet())) + "}"

    __str__ = toString
    __repr__ = toString

    def hashCode(self) -> int:
        return cast(sum(map(java_hash, self.entrySet())), 32)

    # The Python forms JPype gives a Java map

    def __getitem__(self, key: Any) -> Any:
        if dict.__contains__(self, key):
            return dict.__getitem__(self, key)
        # JPype's words: the key as text.
        raise KeyError(f"{key}")

    def __iter__(self) -> Iterator[Any]:
        return iter(self._order())

    def keys(self) -> list[Any]:  # ty: ignore[incompatible-method-override]
        return self._order()

    def items(self) -> ArrayList:  # ty: ignore[incompatible-method-override]
        return self.entrySet()

    def __setitem__(self, key: Any, value: Any) -> None:
        self.put(key, value)

    def __delitem__(self, key: Any) -> None:
        self.remove(key)

    # What Python's `dict` has and a Java map has not.
    setdefault = _Absent()
    update = _Absent()
    pop = _Absent()
    popitem = _Absent()
    copy = _Absent()


def _spread(code: int) -> int:
    """Java's `HashMap.hash`: a key's hash with its high half folded into its low."""
    code &= 0xFFFFFFFF
    return code ^ (code >> 16)


class LinkedHashMap(HashMap, java="java.util.LinkedHashMap"):
    """Java's `LinkedHashMap`: a map walked in the order its keys were put."""

    def _order(self) -> list[Any]:
        return list(dict.__iter__(self))


class TreeMap(HashMap, java="java.util.TreeMap"):
    """Java's `TreeMap`: a map walked in the order of its keys."""

    def _order(self) -> list[Any]:
        return sorted(dict.__iter__(self))


class HashSet(Object, java="java.util.HashSet"):
    """Java's `HashSet`: the keys of a `HashMap`, walked in its order."""

    __slots__ = ("_map",)
    _kind: ClassVar[type[HashMap]] = HashMap

    def __init__(self, items: int | Iterable[Any] | None = None) -> None:
        if items is None or isinstance(items, int):
            self._map = self._kind(items)
            return
        made = list(items)
        # Java makes room for what it is given, and for twelve at least.
        self._map = self._kind(math.ceil(max(len(made), 12) / 0.75))
        self.addAll(made)

    def add(self, item: Any) -> bool:
        if self._map.containsKey(item):
            return False
        self._map.put(item, True)
        return True

    def addAll(self, items: Iterable[Any]) -> bool:
        return any([self.add(one) for one in items])

    def remove(self, item: Any) -> bool:
        return self._map.remove(item) is not None

    def contains(self, item: object) -> bool:
        return self._map.containsKey(item)

    def size(self) -> JInt:
        return self._map.size()

    def isEmpty(self) -> bool:
        return self._map.isEmpty()

    def clear(self) -> None:
        dict.clear(self._map)

    def iterator(self) -> JavaIterator:
        return JavaIterator(self._map)

    def toArray(self) -> Array:
        return JArray(Object)(self._map)

    def toString(self) -> str:
        return "[" + ", ".join(map(java_str, self._map)) + "]"

    __str__ = toString

    def hashCode(self) -> int:
        return cast(sum(map(java_hash, self._map)), 32)

    def __iter__(self) -> Iterator[Any]:
        return iter(self._map)

    def __len__(self) -> int:
        return len(self._map)

    def __contains__(self, item: object) -> bool:
        return self.contains(item)

    def __delitem__(self, item: Any) -> None:
        self.remove(item)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, HashSet) and set(self._map) == set(other._map)

    def __hash__(self) -> int:
        return self.hashCode()


class LinkedHashSet(HashSet, java="java.util.LinkedHashSet"):
    """Java's `LinkedHashSet`: a set walked in the order its items were added."""

    _kind = LinkedHashMap


class TreeSet(HashSet, java="java.util.TreeSet"):
    """Java's `TreeSet`: a set walked in the order of its items."""

    _kind = TreeMap
