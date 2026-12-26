"""The collections of `java.util`, as a Python script for Ghidra sees them through JPype: written
as Java writes them and walked in the order Java walks them, with the Python forms JPype gives
them (`len`, `in`, `[i]`, `[a:b]`, `for`).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from typing import Any, ClassVar, Self, SupportsIndex

from ouroboros.api.java import (
    Array,
    IndexOutOfBoundsException,
    JArray,
    JInt,
    NoSuchElementException,
    Object,
    cast,
    java_hash,
    java_str,
)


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
