"""Byte patterns in the notation of Ghidra's pattern files, and the files themselves.

A pattern is a run of tokens. A token that starts with `0x` is hexadecimal and
a `.` in it stands for any four bits; any other token is binary and a `.`
stands for any one bit. A `*` marks where the function starts, when the
pattern also says what comes before it. A pattern is read with a small lark
grammar into a mask and a value, and found by looking for its longest run of
fixed bytes and comparing the rest under the mask.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from fnmatch import fnmatchcase
from functools import cache, lru_cache
from typing import NamedTuple

from lark import Token, Transformer
from lark.exceptions import LarkError

from ouroboros.core.grammar import compiled
from ouroboros.sleigh.specs import data_root, pattern_folder

# The longest pattern in the shipped files is well under this many bytes.
LONGEST = 64
# Markers that say the bytes after a match start a function.
STARTS = ("funcstart", "possiblefuncstart")

GRAMMAR = """
start: run [STAR run]
run: (HEX | BITS)*

HEX: "0x"i (HEXDIGIT | ".")+
BITS: ("0" | "1" | ".")+
STAR: "*"

%import common.HEXDIGIT
%import common.WS
%ignore WS
"""


class BytePattern(NamedTuple):
    """Bytes that must be as `value` says wherever `mask` has a one."""

    size: int
    mask: int
    value: int
    # The longest run of bytes that are fixed in full, and where in the pattern it is.
    anchor: bytes
    anchor_at: int

    def at(self, data: bytes, offset: int) -> bool:
        """Whether `data` holds the pattern at `offset`."""
        if offset < 0 or offset + self.size > len(data):
            return False
        found = int.from_bytes(data[offset : offset + self.size], "big")
        return found & self.mask == self.value

    def offsets(self, data: bytes, start: int = 0) -> Iterator[int]:
        """Every offset from `start` on where `data` holds the pattern."""
        if not self.anchor:
            yield from (at for at in range(start, len(data) - self.size + 1) if self.at(data, at))
            return
        hit = data.find(self.anchor, start + self.anchor_at)
        while hit >= 0:
            if self.at(data, hit - self.anchor_at):
                yield hit - self.anchor_at
            hit = data.find(self.anchor, hit + 1)


def _pattern(bits: str) -> BytePattern:
    if len(bits) % 8:
        raise ValueError("not a whole number of bytes")
    mask = int(bits.replace("0", "1").replace(".", "0") or "0", 2)
    value = int(bits.replace(".", "0") or "0", 2)
    size = len(bits) // 8
    fixed = [bits[at : at + 8].isdigit() for at in range(0, len(bits), 8)]
    # The longest run of fixed bytes, the first such when several tie.
    best, best_at, at = 0, 0, 0
    while at < size:
        stop = at
        while stop < size and fixed[stop]:
            stop += 1
        if stop - at > best:
            best, best_at = stop - at, at
        at = stop + 1
    anchor = value.to_bytes(size, "big")[best_at : best_at + best]
    return BytePattern(size, mask, value, anchor, best_at)


class _Read(Transformer[Token, tuple[BytePattern | None, BytePattern]]):
    def HEX(self, token: Token) -> str:
        return "".join("...." if c == "." else f"{int(c, 16):04b}" for c in token[2:])

    def BITS(self, token: Token) -> str:
        return str(token)

    def run(self, parts: list[str]) -> str:
        return "".join(parts)

    def start(self, parts: list[str | None]) -> tuple[BytePattern | None, BytePattern]:
        first, star, second = parts
        if star is None:
            assert first is not None
            return None, _pattern(first)
        assert first is not None and second is not None
        return (_pattern(first) if first else None), _pattern(second)


_PARSER = compiled(GRAMMAR, transformer=_Read())


@lru_cache(maxsize=512)
def read_pattern(text: str) -> tuple[BytePattern | None, BytePattern]:
    """What must come before a start, if the pattern says, and the pattern of the start."""
    try:
        lead, found = _PARSER.parse(text)  # ty: ignore[not-iterable]
    except (LarkError, ValueError) as error:
        raise ValueError(f"not a byte pattern: {text!r}") from error
    if not found.size:
        raise ValueError(f"not a byte pattern: {text!r}")
    return lead, found


def byte_pattern(text: str) -> BytePattern:
    """A pattern that has no start marker in it."""
    lead, found = read_pattern(text)
    if lead is not None:
        raise ValueError(f"not a byte pattern: {text!r}")
    return found


class FunctionStarts:
    """The function-start patterns of one language and compiler."""

    __slots__ = ("_defined", "_pairs")

    def __init__(self, language_id: str, compiler: str) -> None:
        # Each entry pairs what may come before a start with what the start looks like.
        self._pairs: list[tuple[list[BytePattern], list[BytePattern]]] = []
        # Patterns that count only right after something already known.
        self._defined: list[BytePattern] = []
        for document in _pattern_files(language_id, compiler):
            for node in document:
                if node.tag == "patternpairs":
                    after = node.find("postpatterns")
                    before = node.find("prepatterns")
                    if after is not None and any(after.find(tag) is not None for tag in STARTS):
                        self._pairs.append(
                            (
                                [byte_pattern(text) for text in _data(before)],
                                [byte_pattern(text) for text in _data(after)],
                            )
                        )
                elif node.tag == "pattern":
                    marks = [mark for tag in STARTS for mark in node.findall(tag)]
                    read = [read_pattern(text) for text in _data(node)]
                    if any(mark.get("after") for mark in marks):
                        # ponytail: `after` also tells data from code from a
                        # function; all three are taken as "an instruction".
                        self._defined += [start for _, start in read]
                    elif marks:
                        self._pairs += [([lead] if lead else [], [start]) for lead, start in read]
        # ponytail: `setcontext` and alignment marks in the files are ignored.
        # A processor with two instruction sets (ARM and Thumb) needs the first.

    def __bool__(self) -> bool:
        return bool(self._pairs) or bool(self._defined)

    def find(
        self, data: bytes, start: int = 0, defined: Callable[[int], bool] | None = None
    ) -> list[int]:
        """Offsets in `data`, from `start` on, where a function seems to begin.

        `defined` says whether the byte before an offset is part of something
        known. Some patterns count only there.
        """
        found: set[int] = set()
        if defined is not None:
            for pattern in self._defined:
                found.update(at for at in pattern.offsets(data, start) if defined(at))
        for before, after in self._pairs:
            for pattern in after:
                for at in pattern.offsets(data, start):
                    if not before or any(lead.at(data, at - lead.size) for lead in before):
                        found.add(at)
        return sorted(found)


def function_starts(language_id: str, compiler: str) -> FunctionStarts:
    """The patterns of a language and compiler, read once from the folder they lie in."""
    return _starts(str(data_root()), language_id, compiler)


@cache
def _starts(_folder: str, language_id: str, compiler: str) -> FunctionStarts:
    return FunctionStarts(language_id, compiler)


def _data(node: ET.Element | None) -> list[str]:
    return [
        child.text
        for child in (node if node is not None else [])
        if child.tag == "data" and child.text
    ]


def _pattern_files(language_id: str, compiler: str) -> list[ET.Element]:
    folder = pattern_folder(language_id)
    constraints = folder.joinpath("patternconstraints.xml")
    if not constraints.is_file():
        return []
    names: list[str] = []
    for language in ET.fromstring(constraints.read_text(encoding="utf-8")).iter("language"):
        if not fnmatchcase(language_id, language.get("id", "")):
            continue
        for node in language.iter("compiler"):
            if node.get("id") == compiler:
                names += [file.text.strip() for file in node.iter("patternfile") if file.text]
        # Files listed for the language itself apply to every compiler.
        names += [file.text.strip() for file in language.findall("patternfile") if file.text]
    return [
        ET.fromstring(folder.joinpath(name).read_text(encoding="utf-8"))
        for name in dict.fromkeys(names)
    ]
