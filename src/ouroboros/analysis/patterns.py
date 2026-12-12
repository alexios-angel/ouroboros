"""Byte patterns with wildcard bits, in the notation Ghidra's pattern files use.

A pattern is a run of tokens. A token that starts with `0x` is hexadecimal and
a `.` in it stands for any four bits; any other token is binary and a `.`
stands for any one bit. Patterns are turned into regular expressions over
bytes, so that the search itself is done by the `re` module.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from fnmatch import fnmatchcase

from ouroboros.sleigh.specs import find_language

# The longest pattern in the shipped files is well under this many bytes.
LONGEST = 64
# Markers that say the bytes after a match start a function.
STARTS = ("funcstart", "possiblefuncstart")


def pattern_regex(text: str) -> bytes:
    """The regular expression for one pattern."""
    bits = ""
    for token in text.split():
        if token.lower().startswith("0x"):
            bits += "".join("...." if c == "." else f"{int(c, 16):04b}" for c in token[2:])
        else:
            bits += token
    if not bits or len(bits) % 8 or set(bits) - set("01."):
        raise ValueError(f"not a byte pattern: {text!r}")
    out = b""
    for at in range(0, len(bits), 8):
        byte = bits[at : at + 8]
        if "." not in byte:
            out += re.escape(bytes([int(byte, 2)]))
        elif byte == "........":
            out += b"."
        else:
            mask = int(byte.replace("0", "1").replace(".", "0"), 2)
            value = int(byte.replace(".", "0"), 2)
            out += b"[" + b"".join(b"\\x%02x" % b for b in range(256) if b & mask == value) + b"]"
    return out


def any_of(patterns: list[str]) -> bytes:
    return b"(?:" + b"|".join(pattern_regex(pattern) for pattern in patterns) + b")"


class FunctionStarts:
    """The function-start patterns of one language and compiler."""

    __slots__ = ("_after", "_before", "_defined")

    def __init__(self, language_id: str, compiler: str) -> None:
        # Each entry pairs what must come before a start with what the start looks like.
        pairs: list[tuple[list[str], list[str]]] = []
        # Patterns that count only right after something already known.
        defined: list[str] = []
        for document in _pattern_files(language_id, compiler):
            for node in document:
                if node.tag == "patternpairs":
                    after = node.find("postpatterns")
                    before = node.find("prepatterns")
                    if after is not None and any(after.find(tag) is not None for tag in STARTS):
                        pairs.append((_data(before), _data(after)))
                elif node.tag == "pattern":
                    marks = [mark for tag in STARTS for mark in node.findall(tag)]
                    if any(mark.get("after") for mark in marks):
                        # ponytail: `after` also tells data from code from a
                        # function; all three are taken as "an instruction".
                        defined += _data(node)
                    elif marks:
                        pairs.append(([], _data(node)))
        self._defined = re.compile(b"(?=" + any_of(defined) + b")", re.DOTALL) if defined else None
        # ponytail: `setcontext` and alignment marks in the files are ignored.
        # A processor with two instruction sets (ARM and Thumb) needs the first.
        self._after = [re.compile(b"(?=" + any_of(a) + b")", re.DOTALL) for _, a in pairs if a]
        self._before = [
            re.compile(any_of(b) + rb"\Z", re.DOTALL) if b else None for b, a in pairs if a
        ]

    def __bool__(self) -> bool:
        return bool(self._after) or self._defined is not None

    def find(
        self, data: bytes, start: int = 0, defined: Callable[[int], bool] | None = None
    ) -> list[int]:
        """Offsets in `data`, from `start` on, where a function seems to begin.

        `defined` says whether the byte before an offset is part of something
        known. Some patterns count only there.
        """
        found: set[int] = set()
        if self._defined is not None and defined is not None:
            found.update(
                match.start()
                for match in self._defined.finditer(data, start)
                if defined(match.start())
            )
        for after, before in zip(self._after, self._before, strict=True):
            for match in after.finditer(data, start):
                at = match.start()
                if before is None or before.search(data, max(0, at - LONGEST), at):
                    found.add(at)
        return sorted(found)


def _data(node: ET.Element | None) -> list[str]:
    return [
        child.text
        for child in (node if node is not None else [])
        if child.tag == "data" and child.text
    ]


def _pattern_files(language_id: str, compiler: str) -> list[ET.Element]:
    folder = find_language(language_id)[0].joinpath("..", "patterns")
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
