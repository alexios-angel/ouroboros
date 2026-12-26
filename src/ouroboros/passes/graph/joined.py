"""Which things turned out to belong together, such as the values that live in one variable."""

from __future__ import annotations

from collections.abc import Iterable


class Joined:
    """Sets of keys, where joining two keys makes one set of the two they are in."""

    def __init__(self) -> None:
        self.parent: dict[object, object] = {}

    def find(self, key: object) -> object:
        self.parent.setdefault(key, key)
        while self.parent[key] != key:
            self.parent[key] = self.parent[self.parent[key]]
            key = self.parent[key]
        return key

    def join(self, a: object, b: object) -> None:
        self.parent[self.find(a)] = self.find(b)

    def spread(self, keys: Iterable[object]) -> set[object]:
        """`keys` and all that is in one set with any of them."""
        roots = {self.find(key) for key in keys}
        return {key for key in self.parent if self.find(key) in roots}
