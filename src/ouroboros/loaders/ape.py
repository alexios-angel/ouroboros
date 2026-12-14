"""Loads Actually Portable Executables: one file that several systems each take for their own.

The format is Cosmopolitan Libc's (`ape/specification.md` in its repository,
read for this loader; none of its code is used). The file starts as a shell
script, and for Windows as a PE. For Unix the script spells an ELF header in
octal in a `printf` line within the first 8192 bytes, one line for each
processor, and the program headers that header points at are in the file as
they stand. So the ELF program is loaded by the ELF loader over a view of the
file with the spelled header in place of its first bytes. Nothing of the
script is run.

Which program: `--language` picks the processor; `--loader pe` reads the same
file as the Windows program it also is.

ponytail: the Mach-O header a `dd` line names (macOS on x86-64) is reported,
not loaded; read it when a sample needs the macOS view.
"""

from __future__ import annotations

import struct
from typing import Any

from lark import Token

from ouroboros.core.grammar import compiled
from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import LoaderError
from ouroboros.loaders.elf import MAGIC, ElfLoader

MAGICS = (b"MZqFpD='", b"jartsr='", b"APEDBG='")
PAGE, HEADER = 8192, 64
# The ELF machine numbers of the processors a file may carry, by the start of a language's name.
MACHINES = {"x86": 62, "AARCH64": 183}


ESCAPES = compiled(
    r"""
    start: (ESCAPE | PLAIN)*
    // A backslash and one to three octal digits; a backslash before anything else is itself.
    ESCAPE: "\\" OCT OCT? OCT?
    OCT: "0".."7"
    PLAIN: /./s
    """,
)


def unescaped(text: bytes) -> bytes:
    """`text` with each backslash and its one to three octal digits made the byte they name."""
    # Latin-1 gives each byte one character, so the grammar reads bytes as text.
    pieces = ESCAPES.parse(text.decode("latin-1")).children
    return bytes(
        int(piece[1:], 8) & 0xFF if isinstance(piece, Token) and piece.type == "ESCAPE"
        else ord(str(piece))
        for piece in pieces
    )  # fmt: skip


def headers(page: bytes) -> list[bytes]:
    """The ELF headers the script's `printf` lines spell, in the order they stand."""
    found, at = [], 0
    while (at := page.find(b"printf '", at)) >= 0:
        stop = page.find(b"'", at + 8)
        if stop < 0:
            break
        header = unescaped(page[at + 8 : stop])
        if header[:4] == MAGIC and len(header) >= HEADER:
            found.append(header[:HEADER])
        at = stop
    return found


def machine(header: bytes) -> int:
    return struct.unpack_from("<H", header, 18)[0]


class Headed(BinaryBuffer):
    """A file read with other bytes in place of its first ones."""

    __slots__ = ("head", "under")

    def __init__(self, under: BinaryBuffer, head: bytes) -> None:
        super().__init__(under.path)
        self.under, self.head = under, head

    def __len__(self) -> int:
        return len(self.under)

    def read(self, offset: int, size: int) -> bytes:
        data = self.under.read(offset, size)
        patch = self.head[offset : offset + size]
        return patch + data[len(patch) :]

    def unpack_from(self, fmt: str | struct.Struct, offset: int) -> tuple[Any, ...]:
        layout = fmt if isinstance(fmt, struct.Struct) else struct.Struct(fmt)
        return layout.unpack(self.read(offset, layout.size))

    def find(self, needle: bytes, start: int = 0, end: int | None = None) -> int:
        return self.under.find(needle, start, end)


@register_loader
class ApeLoader:
    name = "ape"

    def sniff(self, buf: BinaryBuffer) -> int:
        # Surer than the PE loader, which the same first two bytes also suit.
        page = buf.read(0, PAGE)
        return 110 if page[:8] in MAGICS and headers(page) else 0

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        page = buf.read(0, PAGE)
        found = headers(page)
        if not found:
            raise LoaderError("no ELF header is spelled in the file's first 8192 bytes")
        language = str(program.meta("option.language") or "x86")
        wanted = next((m for name, m in MACHINES.items() if language.startswith(name)), None)
        header = next((h for h in found if machine(h) == wanted), None)
        if header is None:
            have = ", ".join(str(machine(h)) for h in found)
            raise LoaderError(f"the file holds no program for {language} (ELF machines: {have})")
        ElfLoader().load(Headed(buf, header), program)
        program.set_meta("container", "ape")
        others = [f"an ELF program for machine {machine(h)}" for h in found if h is not header]
        if page[:2] == b"MZ":
            others.append("a Windows program (read it with --loader pe)")
        if b"dd if=" in page:
            others.append("a macOS program, by a header the script copies into place")
        entry = int(program.meta("entry", 0))
        held = "; it also holds " + ", ".join(others) if others else ""
        program.add_finding(entry, "portable executable", f"one file for several systems{held}")
