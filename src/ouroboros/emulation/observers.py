"""Observers a defender wants: what the program decoded, ran, and reached for.

Each watches the machine and writes events; none changes what the machine
does. A new one is a class with `see` and `finish`, registered with
`register_observer`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from lark import Token
from lark.exceptions import LarkError

from ouroboros.core.grammar import compiled
from ouroboros.core.registry import register_observer
from ouroboros.emulation.memory import READ, Fault

if TYPE_CHECKING:
    from ouroboros.emulation.engine import Engine, Event

DECODED = "decoded text"
RAN_WRITTEN = "ran written memory"
INDICATOR = "indicator"

TEXT = re.compile(rb"[\x20-\x7e]{5,}")
# A written run this long counts as a buffer, and text inside a mostly binary one must be
# this long to be told.
BINARY, LONG = 256, 12
# The quoted pieces of a line such as `connect(3, "192.0.2.1:80", 0x10) = 0`.
QUOTED = compiled(
    r"""
    start: (ESCAPED_STRING | REST)*
    REST: /[^"]+/
    %import common.ESCAPED_STRING
    """,
)
# An IPv4 address, with or without a port.
ADDRESS = compiled(
    r"""
    start: octet "." octet "." octet "." octet (":" INT)?
    octet: DIGIT DIGIT? DIGIT?
    %import common (DIGIT, INT)
    """,
)


def quoted(line: str) -> list[str]:
    """What stands between each pair of quotes in `line`, escapes left as written."""
    if '"' not in line:  # most calls show no text, and parsing each was a third of a call's cost
        return []
    try:
        pieces = QUOTED.parse(line).children
    except LarkError:
        return []
    return [piece[1:-1] for piece in pieces if isinstance(piece, Token) and piece.type != "REST"]


def is_address(text: str) -> bool:
    try:
        ADDRESS.parse(text)
    except LarkError:
        return False
    return True


def runs(addresses: Iterable[int]) -> list[tuple[int, int]]:
    """Sorted addresses as (start, length) runs of neighbours."""
    found: list[tuple[int, int]] = []
    for address in sorted(addresses):
        if found and found[-1][0] + found[-1][1] == address:
            found[-1] = (found[-1][0], found[-1][1] + 1)
        else:
            found.append((address, 1))
    return found


@register_observer
class DecodedText:
    """Text in memory the program wrote that the file does not hold there: what it decoded."""

    name = "decoded-text"

    def watch(self, engine: Engine) -> None:
        pass

    def see(self, engine: Engine, event: Event) -> None:
        pass

    def finish(self, engine: Engine) -> None:
        program = engine.analysis.program
        seen: set[str] = set()
        # Text the model itself handed the program (its environment) was decoded by nobody.
        for part in engine.parts:
            seen.update(getattr(part, "given", lambda: ())())
        for start, length in runs(engine.cpu.written):
            try:
                data = engine.memory.read(start, length, READ)
            except Fault:
                continue
            found = list(TEXT.finditer(data))
            # In a large buffer that is mostly not text (a payload being decrypted, a key),
            # a few printable bytes in a row are chance: only longer text counts there.
            texty = sum(len(match.group()) for match in found) * 2 >= length
            least = 5 if texty or length < BINARY else LONG
            for match in found:
                if len(match.group()) < least:
                    continue
                text = match.group().decode("ascii")
                at = start + match.start()
                # A copy of text the file already holds at that place decoded nothing.
                if text in seen or program.read(at, len(text)) == match.group():
                    continue
                seen.add(text)
                by = engine.writer(at)
                where = "" if by is None else f", stored by code at {by:#x}"
                engine.emit(DECODED, f"{at:#x}: {text!r}{where}", "T1140")


@register_observer
class RanWritten:
    """An instruction fetched from memory this run stored to: unpacked or built code."""

    name = "ran-written"

    def __init__(self) -> None:
        self.told: set[int] = set()

    def see(self, engine: Engine, event: Event) -> None:
        pass

    def watch(self, engine: Engine) -> None:
        from ouroboros.emulation.engine import CODE

        def check(engine: Engine, address: int) -> None:
            # Asked before every instruction, so the table of writers is read in place.
            page = engine.cpu.written.pages.get(address >> 12)
            if page is not None and page[address & 0xFFF] and address // 4096 not in self.told:
                self.told.add(address // 4096)
                engine.emit(
                    RAN_WRITTEN, f"control reached {address:#x}, which this run wrote", "T1027.002"
                )

        engine.hook_add(CODE, check, written=True)
        engine.parts.append(self)

    def save(self) -> set[int]:
        return set(self.told)

    def reload(self, held: set[int]) -> None:
        self.told = set(held)

    def finish(self, engine: Engine) -> None:
        pass


@register_observer
class Indicators:
    """The files, hosts and commands named in what the program asked the system for."""

    name = "indicators"

    def __init__(self) -> None:
        self.found: dict[str, str] = {}

    def watch(self, engine: Engine) -> None:
        pass

    def see(self, engine: Engine, event: Event) -> None:
        if event.kind not in ("system call", "library call"):
            return
        for text in quoted(event.detail):
            text = text.replace("\\\\", "\\")  # as the program wrote it, not as it is shown
            if text.startswith("/") or text[1:3] == ":\\":
                self.found.setdefault(text, "path")
            elif event.detail.startswith("Reg") and "\\" in text:
                self.found.setdefault(text, "registry key")
            elif is_address(text):
                self.found.setdefault(text, "address")
            elif "." in text and " " not in text and len(text) > 4:
                self.found.setdefault(text, "name")

    def finish(self, engine: Engine) -> None:
        for text, kind in self.found.items():
            engine.emit(INDICATOR, f"{kind}: {text}")
