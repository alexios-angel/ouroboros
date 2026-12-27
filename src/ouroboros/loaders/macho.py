"""Loads Mach-O executables and libraries, thin or universal, 64 bit."""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import LoaderError
from ouroboros.loaders.dwarf import uleb

MAGIC_64 = 0xFEEDFACF
MAGIC_FAT = 0xCAFEBABE
CPU_X86_64, CPU_ARM64 = 0x01000007, 0x0100000C
LANGUAGES = {CPU_X86_64: "x86:LE:64:default", CPU_ARM64: "AARCH64:LE:64:v8A"}

LC_SYMTAB, LC_DYSYMTAB, LC_SEGMENT_64, LC_FUNCTION_STARTS = 0x2, 0xB, 0x19, 0x26
LC_MAIN, LC_CHAINED_FIXUPS = 0x80000028, 0x80000034
# The numbers of the commands that are read once all are known: where in the command they
# are, and their layout.
NUMBERS = {
    LC_MAIN: (8, "<Q"),
    LC_SYMTAB: (8, "<IIII"),
    LC_DYSYMTAB: (56, "<II"),
    LC_FUNCTION_STARTS: (8, "<II"),
    LC_CHAINED_FIXUPS: (8, "<II"),
}
# The commands that name a library the program needs, as Ghidra reads them: to load,
# weakly, to export again, lazily and upward; a sub-library; and one prebound.
LC_LIBRARIES = frozenset({0xC, 0x80000018, 0x8000001F, 0x20, 0x80000023, 0x15, 0x10})
S_NON_LAZY_POINTERS, S_LAZY_POINTERS, S_STUBS = 6, 7, 8
# Sections that start as zero, and so are not in the file: plain, over 4 GB, and of a thread.
ZEROED = {1, 0xC, 0x12}
VM_WRITE, VM_EXECUTE = 2, 4
N_STAB, N_TYPE, N_SECT, N_EXT = 0xE0, 0x0E, 0x0E, 0x01
INDIRECT_LOCAL_OR_ABS = 0xC0000000
# Chained pointer formats whose 64 bit entries this loader understands.
PTR_64, PTR_64_OFFSET = 2, 6


def _slice(buf: BinaryBuffer, wanted: int | None) -> int:
    """The file offset of the Mach-O image to load, or -1 when there is none."""
    if len(buf) < 32:
        return -1
    (magic,) = buf.unpack_from("<I", 0)
    if magic == MAGIC_64:
        return 0
    if buf.unpack_from(">I", 0)[0] != MAGIC_FAT:
        return -1
    (count,) = buf.unpack_from(">I", 4)
    if count > 32:
        # Java class files share this magic; they never hold this many images.
        return -1
    found = {}
    for index in range(count):
        cpu, _, offset, _, _ = buf.unpack_from(">IIIII", 8 + 20 * index)
        found[cpu] = offset
    for cpu in (wanted, CPU_X86_64, CPU_ARM64):
        if cpu in found and buf.unpack_from("<I", found[cpu])[0] == MAGIC_64:
            return int(found[cpu])
    return -1


def _name(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("utf-8", "replace")


class Section(NamedTuple):
    kind: int
    address: int
    size: int
    # Its first entry in the table of indirect symbols, and how long a stub is in it.
    first: int
    stub_size: int
    executable: bool


class _Image:
    """One program of the file, at `start` in it, as it is read into a project."""

    def __init__(self, buf: BinaryBuffer, program: ProgramDB, start: int) -> None:
        self.buf = buf
        self.program = program
        self.start = start
        self.base = 0
        self.sections: list[Section] = []
        # The names of the symbol table, in its order.
        self.names: list[str] = []

    def commands(self, count: int) -> dict[int, tuple[int, ...]]:
        """Reads the segments and the libraries, and gives the numbers of the other commands."""
        numbers: dict[int, tuple[int, ...]] = {}
        at = self.start + 32
        for _ in range(count):
            command, size = self.buf.unpack_from("<II", at)
            if size == 0:
                # The count is damaged, or this is: nothing says where the next one is.
                break
            if command == LC_SEGMENT_64:
                self._segment(at)
            elif command in NUMBERS:
                offset, layout = NUMBERS[command]
                numbers[command] = self.buf.unpack_from(layout, at + offset)
            elif command in LC_LIBRARIES:
                self._library(at, size)
            at += size
        return numbers

    def _segment(self, at: int) -> None:
        raw, base, _, _, _, _, protection, count, _ = self.buf.unpack_from("<16sQQQQiiII", at + 8)
        if _name(raw) == "__TEXT":
            self.base = base
        for index in range(count):
            self._section(at + 72 + 80 * index, _name(raw), protection)

    def _section(self, at: int, segment: str, protection: int) -> None:
        name, _, address, size, offset = self.buf.unpack_from("<16s16sQQI", at)
        flags, first, stub_size = self.buf.unpack_from("<III", at + 64)
        executable = bool(protection & VM_EXECUTE)
        self.sections.append(Section(flags & 0xFF, address, size, first, stub_size, executable))
        if size:
            self.program.add_segment(
                f"{segment}.{_name(name)}",
                address,
                size,
                self.start + offset,
                0 if flags & 0xFF in ZEROED else size,
                writable=bool(protection & VM_WRITE),
                executable=executable,
            )

    def _library(self, at: int, size: int) -> None:
        (offset,) = self.buf.unpack_from("<I", at + 8)
        library = _name(self.buf.read(at + offset, max(size - offset, 0)))
        # A library that names itself is not one it needs.
        if library.rsplit("/", 1)[-1] != Path(self.program.meta("binary", "")).name:
            self.program.add_library(library)

    def main(self, offset: int) -> None:
        self.program.set_meta("entry", self.base + offset)
        self.program.add_entry(self.base + offset, "entry")

    def _text(self, at: int, end: int) -> str:
        """The name at `at`, which a zero ends before `end`; none when there is no zero."""
        stop = self.buf.find(b"\0", at, end)
        name = self.buf.read(at, stop - at).decode("utf-8", "replace") if stop >= 0 else ""
        # C names carry one leading underscore in Mach-O symbol tables.
        return name.removeprefix("_")

    def symbols(self, at: int, count: int, strings: int, size: int) -> None:
        strings += self.start
        for index in range(count):
            offset, kind, section, _, value = self.buf.unpack_from(
                "<IBBHQ", self.start + at + 16 * index
            )
            name = self._text(strings + offset, strings + size)
            self.names.append(name)
            if name and not kind & N_STAB and kind & N_TYPE == N_SECT:
                code = 0 < section <= len(self.sections) and self.sections[section - 1].executable
                self._symbol(name, value, code=code, shared=bool(kind & N_EXT))

    def _symbol(self, name: str, address: int, *, code: bool, shared: bool) -> None:
        self.program.add_symbol(address, name, "function" if code else "object")
        if code:
            self.program.add_entry(address, name)
        if shared:
            self.program.add_export(address, name)

    def indirect(self, table: int, count: int) -> None:
        """Names the import pointers and the stubs that jump through them."""
        for section in self.sections:
            step = section.stub_size if section.kind == S_STUBS else 8
            if section.kind in (S_NON_LAZY_POINTERS, S_LAZY_POINTERS, S_STUBS) and step:
                self._slots(section, step, table, count)

    def _slots(self, section: Section, step: int, table: int, count: int) -> None:
        for index in range(min(section.size // step, count - section.first)):
            (symbol,) = self.buf.unpack_from("<I", self.start + table + 4 * (section.first + index))
            if symbol & INDIRECT_LOCAL_OR_ABS or symbol >= len(self.names):
                continue
            address, name = section.address + index * step, self.names[symbol]
            if section.kind == S_STUBS:
                self._symbol(name, address, code=True, shared=False)
            else:
                self.program.add_import(address, name)

    def function_starts(self, at: int, size: int) -> None:
        """Where functions start, stored as a list of unsigned LEB128 gaps."""
        data = self.buf.read(self.start + at, size)
        address, index = self.base, 0
        while index < len(data):
            gap, index = uleb(data, index)
            if gap == 0:
                break
            address += gap
            self.program.add_entry(address, "")

    def fixups(self, at: int, _size: int) -> None:
        """Resolves chained fixups: pointers the system's loader would rebase or bind."""
        at += self.start
        _, starts, imports_at, strings, count, kind, _ = self.buf.unpack_from("<IIIIIII", at)
        entries = self.buf.unpack_from(f"<{count}I", at + imports_at) if kind == 1 else ()
        places = [at + strings + (entry >> 9) for entry in entries]
        imports = [self._text(place, place + 1024) for place in places]
        (count,) = self.buf.unpack_from("<I", at + starts)
        for offset in self.buf.unpack_from(f"<{count}I", at + starts + 4):
            if offset:
                self._chains(at + starts + offset, imports)

    def _chains(self, at: int, imports: list[str]) -> None:
        """The chains of one segment, one for each page of it that has any."""
        _, page_size, kind, segment, _, pages = self.buf.unpack_from("<IHHQIH", at)
        if kind not in (PTR_64, PTR_64_OFFSET):
            # ponytail: arm64e's authenticated pointer formats are not read.
            return
        for page, first in enumerate(self.buf.unpack_from(f"<{pages}H", at + 22)):
            if first != 0xFFFF:
                address = self.base + segment + page * page_size + first
                self._chain(address, self.base if kind == PTR_64_OFFSET else 0, imports)

    def _chain(self, address: int, base: int, imports: list[str]) -> None:
        """Each pointer of a chain also says how far away the next one is."""
        step = 1
        while step and (raw := self.program.read_int(address, 8)) is not None:
            if not raw >> 63:
                target = (raw & 0xFFFFFFFFF) | (((raw >> 36) & 0xFF) << 56)
                self.program.add_patch(address, (base + target).to_bytes(8, "little"))
            elif raw & 0xFFFFFF < len(imports):
                self.program.add_import(address, imports[raw & 0xFFFFFF])
            step = (raw >> 51) & 0xFFF
            address += 4 * step


@register_loader
class MachoLoader:
    name = "macho"
    # Which program of a universal file is read.
    options = frozenset({"arch"})

    def sniff(self, buf: BinaryBuffer) -> int:
        return 100 if _slice(buf, None) >= 0 else 0

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        arch = {"x86_64": CPU_X86_64, "arm64": CPU_ARM64}.get(program.meta("option.arch", ""))
        start = _slice(buf, arch)
        if start < 0:
            raise LoaderError("not a 64 bit Mach-O file")
        _, cpu, _, _, commands, _, _, _ = buf.unpack_from("<IIIIIIII", start)
        language = LANGUAGES.get(cpu)
        if language is None:
            raise LoaderError(f"Mach-O cpu type {cpu:#x} is not supported")
        program.set_meta("format", "macho")
        program.set_meta("language", language)
        program.set_meta("compiler", "gcc" if cpu == CPU_X86_64 else "default")
        program.set_meta("os", "macos")
        program.set_meta("bigendian", False)
        program.set_meta("pointer_size", 8)

        image = _Image(buf, program, start)
        numbers = image.commands(commands)
        program.set_meta("base", image.base)
        for command, read in (
            (LC_MAIN, image.main),
            (LC_SYMTAB, image.symbols),
            (LC_DYSYMTAB, image.indirect),
            (LC_FUNCTION_STARTS, image.function_starts),
            (LC_CHAINED_FIXUPS, image.fixups),
        ):
            if command in numbers:
                read(*numbers[command])
