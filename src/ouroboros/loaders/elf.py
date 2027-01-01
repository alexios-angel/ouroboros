"""Loads ELF executables and shared objects, 32 and 64 bit, either byte order."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from itertools import chain

from ouroboros.core.bits import mask
from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import LIBRARY, ProgramDB
from ouroboros.loaders.common import DAMAGE, LoaderError, made_by
from ouroboros.loaders.dwarf import read_dwarf

MAGIC = b"\x7fELF"
ET_DYN = 3
PT_LOAD, PT_DYNAMIC = 1, 2
DT_NEEDED, DT_STRTAB = 1, 5
PF_X, PF_W, PF_R = 1, 2, 4
# Where a position independent file is placed, the address Ghidra also picks.
PIE_BASE = 0x100000

SHT_SYMTAB, SHT_RELA, SHT_NOBITS, SHT_REL, SHT_DYNSYM = 2, 4, 8, 9, 11
# Sections of pointers to what runs before `main` and after it: .init_array, .fini_array and
# .preinit_array.
STARTERS = {14, 15, 16}
SHF_WRITE, SHF_ALLOC, SHF_EXEC = 1, 2, 4
STT_OBJECT, STT_FUNC, STT_SECTION, STT_FILE, STT_TLS = 1, 2, 3, 4, 6
STB_GLOBAL, STB_WEAK = 1, 2
SHF_TLS = 0x400
SYMBOL_KINDS = {STT_OBJECT: "object", STT_FUNC: "function"}

# (machine, 64 bit, big endian) to the language that reads it.
LANGUAGES = {
    (62, True, False): "x86:LE:64:default",
    (3, False, False): "x86:LE:32:default",
    (183, True, False): "AARCH64:LE:64:v8A",
    (183, True, True): "AARCH64:BE:64:v8A",
}

# What each relocation type does to the pointer it names, per machine:
# "abs" stores the symbol's address plus the addend, "slot" the symbol's
# address alone, "relative" the load base plus the addend, and "copy" places
# the symbol's own data there.
RELOCATIONS = {
    62: {1: "abs", 5: "copy", 6: "slot", 7: "slot", 8: "relative", 37: "relative"},
    3: {1: "abs", 5: "copy", 6: "slot", 7: "slot", 8: "relative", 42: "relative"},
    183: {257: "abs", 1024: "copy", 1025: "slot", 1026: "slot", 1027: "relative", 1032: "relative"},
}


@dataclass(slots=True, frozen=True)
class Section:
    name: str
    type: int
    flags: int
    address: int
    offset: int
    size: int
    link: int
    entsize: int
    align: int = 1


@dataclass(slots=True, frozen=True)
class Load:
    """One program header: a run of the file the system maps."""

    type: int
    flags: int
    offset: int
    address: int
    filesz: int
    size: int


@dataclass(slots=True, frozen=True)
class ElfSymbol:
    name: str
    value: int
    size: int
    type: int
    section: int
    bind: int


class Elf:
    """The headers of one ELF file."""

    __slots__ = (
        "big",
        "buf",
        "end",
        "entry",
        "loads",
        "machine",
        "sections",
        "type",
        "wide",
        "word",
    )

    def __init__(self, buf: BinaryBuffer) -> None:
        self.buf = buf
        ident = buf.read(0, 16)
        if ident[:4] != MAGIC or ident[4] not in (1, 2) or ident[5] not in (1, 2):
            raise LoaderError("not an ELF file")
        self.wide = ident[4] == 2
        self.big = ident[5] == 2
        self.end = ">" if self.big else "<"
        self.word = 8 if self.wide else 4
        if self.wide:
            fields = buf.unpack_from(f"{self.end}HHIQQQIHHHHHH", 16)
        else:
            fields = buf.unpack_from(f"{self.end}HHIIIIIHHHHHH", 16)
        self.type, self.machine, _, self.entry, phoff, shoff = fields[:6]
        _, _, phentsize, phnum, shentsize, shnum, shstrndx = fields[6:]
        self.loads = [self._load(phoff + index * phentsize) for index in range(phnum)]
        raw = [self._section(shoff + index * shentsize) for index in range(shnum)]
        names = raw[shstrndx] if shstrndx < len(raw) else None
        self.sections = [
            Section(self.string(names, int(entry[0])) if names else "", *entry[1:]) for entry in raw
        ]

    def _load(self, at: int) -> Load:
        if self.wide:
            kind, flags, offset, address, _, filesz, size, _ = self.buf.unpack_from(
                f"{self.end}IIQQQQQQ", at
            )
        else:
            kind, offset, address, _, filesz, size, flags, _ = self.buf.unpack_from(
                f"{self.end}IIIIIIII", at
            )
        return Load(kind, flags, offset, address, filesz, size)

    def _section(self, at: int) -> tuple[int | str, int, int, int, int, int, int, int, int]:
        layout = "IIQQQQIIQQ" if self.wide else "IIIIIIIIII"
        name, kind, flags, address, offset, size, link, _, align, entsize = self.buf.unpack_from(
            self.end + layout, at
        )
        return name, kind, flags, address, offset, size, link, entsize, align

    def held(self, section: Section) -> int:
        """How many bytes of a section the file has, which may be fewer than it says."""
        return len(self.buf.read(section.offset, section.size))

    def string(self, table: Section | tuple[int | str, ...], at: int) -> str:
        offset = table.offset if isinstance(table, Section) else int(table[4])
        size = table.size if isinstance(table, Section) else int(table[5])
        if at >= size:
            return ""
        stop = self.buf.find(b"\0", offset + at, offset + size)
        return self.buf.read(
            offset + at, (stop if stop >= 0 else offset + size) - offset - at
        ).decode("utf-8", "replace")

    def symbols(self, table: Section) -> list[ElfSymbol]:
        strings = self.sections[table.link]
        entsize = table.entsize or (24 if self.wide else 16)
        found = []
        for at in range(table.offset, table.offset + table.size, entsize):
            if self.wide:
                name, info, _, section, value, size = self.buf.unpack_from(f"{self.end}IBBHQQ", at)
            else:
                name, value, size, info, _, section = self.buf.unpack_from(f"{self.end}IIIBBH", at)
            symbol = ElfSymbol(
                self.string(strings, name), value, size, info & 0xF, section, info >> 4
            )
            found.append(symbol)
        return found

    def needed(self) -> list[str]:
        """The libraries the dynamic table names (its `DT_NEEDED` entries), in its order."""
        table = next((part for part in self.loads if part.type == PT_DYNAMIC), None)
        if table is None:
            return []
        entry = 2 * self.word
        data = self.buf.read(table.offset, table.filesz - table.filesz % entry)
        entries = []
        for tag, value in struct.iter_unpack(self.end + ("qQ" if self.wide else "iI"), data):
            if tag == 0:
                break
            entries.append((tag, value))
        strings = next((value for tag, value in entries if tag == DT_STRTAB), None)
        # The table names its strings by address, which a loaded part of the file holds.
        part = next(
            (
                part
                for part in self.loads
                if part.type == PT_LOAD
                and strings is not None
                and part.address <= strings < part.address + part.filesz
            ),
            None,
        )
        if part is None or strings is None:
            return []
        at = part.offset + strings - part.address
        stop = part.offset + part.filesz
        names = []
        for tag, value in entries:
            if tag == DT_NEEDED and at + value < stop:
                end = self.buf.find(b"\0", at + value, stop)
                text = self.buf.read(at + value, (end if end >= 0 else stop) - at - value)
                names.append(text.decode("utf-8", "replace"))
        return names

    def relocations(self, table: Section) -> list[tuple[int, int, int, int | None]]:
        """(offset, type, symbol index, addend); the addend is None when memory holds it."""
        explicit = table.type == SHT_RELA
        entsize = table.entsize or (self.word * (3 if explicit else 2))
        found = []
        for at in range(table.offset, table.offset + table.size, entsize):
            if self.wide:
                offset, info = self.buf.unpack_from(f"{self.end}QQ", at)
                kind, symbol = info & 0xFFFFFFFF, info >> 32
                addend = self.buf.unpack_from(f"{self.end}q", at + 16)[0] if explicit else None
            else:
                offset, info = self.buf.unpack_from(f"{self.end}II", at)
                kind, symbol = info & 0xFF, info >> 8
                addend = self.buf.unpack_from(f"{self.end}i", at + 8)[0] if explicit else None
            found.append((offset, kind, symbol, addend))
        return found


def is_cold(name: str) -> bool:
    """Whether a symbol names the part of a function its compiler moved away, as gcc's
    `main.cold`. The function jumps there and is jumped back to, so that is no other one."""
    _, found, number = name.rpartition(".cold")
    return bool(found) and not number.strip(".0123456789")


def _note_thread_data(program: ProgramDB, sections: list[Section], base: int) -> None:
    """Notes how long each thread's own copy of its variables is, and where the file keeps
    their first values."""
    template = [section for section in sections if section.flags & SHF_TLS]
    if not template:
        return
    start = min(section.address for section in template)
    held = [s.address + s.size for s in template if s.type != SHT_NOBITS]
    program.set_meta("tls_start", base + start)
    # What starts as zero comes last and is not kept: something else is at its addresses.
    program.set_meta("tls_held", max(held, default=start) - start)
    program.set_meta("tls_size", max(s.address + s.size for s in template) - start)
    program.set_meta("tls_align", max(section.align for section in template) or 1)


class _Writer:
    """Writes what an ELF file says into a project file, at the addresses it is placed at."""

    def __init__(self, elf: Elf, program: ProgramDB) -> None:
        self.elf = elf
        self.program = program
        self.allocated = [s for s in elf.sections if s.flags & SHF_ALLOC and s.size]
        # A packer removes the section headers; what the system maps is still
        # in the program headers, and the entry point in the file's header.
        # ponytail: segments and entry only. Imports and symbols of such a file
        # need the dynamic segment read; add when a sample needs their names.
        mapped = [part for part in elf.loads if part.type == PT_LOAD and part.size]
        self.loads = [] if self.allocated else mapped
        if not self.allocated and not self.loads:
            raise LoaderError("the ELF file has neither section headers nor loadable segments")
        self.base = self._base()

    def _base(self) -> int:
        """What is added to each address of the file."""
        if self.elf.type != ET_DYN:
            return 0
        asked = self.program.meta("option.base")
        if asked is not None:
            return int(asked)
        lowest = min(part.address for part in self.allocated or self.loads)
        return PIE_BASE if lowest < PIE_BASE else 0

    def facts(self, language: str) -> None:
        """What the program is made for."""
        self.program.set_meta("format", "elf")
        self.program.set_meta("language", language)
        self.program.set_meta("compiler", "gcc")
        self.program.set_meta("os", "linux")
        self.program.set_meta("base", self.base)
        self.program.set_meta("bigendian", self.elf.big)
        self.program.set_meta("pointer_size", self.elf.word)

    def segments(self) -> None:
        for section in self.allocated:
            self.program.add_segment(
                section.name,
                self.base + section.address,
                section.size,
                section.offset,
                0 if section.type == SHT_NOBITS else section.size,
                writable=bool(section.flags & SHF_WRITE),
                executable=bool(section.flags & SHF_EXEC),
            )
        for index, part in enumerate(self.loads):
            self.program.add_segment(
                f"load{index}",
                self.base + part.address,
                part.size,
                part.offset,
                part.filesz,
                readable=bool(part.flags & PF_R),
                writable=bool(part.flags & PF_W),
                executable=bool(part.flags & PF_X),
            )

    def entry(self) -> None:
        if self.elf.entry:
            self.program.set_meta("entry", self.base + self.elf.entry)
            self.program.add_entry(self.base + self.elf.entry, "entry")

    def stubs(self) -> None:
        """Each entry of a procedure linkage table is a stub of its own, and nothing in the
        file points at the older, lazy-binding kind."""
        code = [s for s in self.allocated if s.flags & SHF_EXEC and s.entsize]
        for section in code:
            if not section.name.startswith(".plt"):
                continue
            # A 32-bit x86 file says an entry is 4 bytes long; no stub is under 8, and
            # its stubs are 16 like the rest.
            stride = section.entsize if section.entsize >= 8 else 16
            for offset in range(0, self.elf.held(section), stride):
                self.program.add_entry(self.base + section.address + offset, "")

    def makers(self) -> None:
        """Compilers sign their work in a section the program never loads."""
        notes = [s for s in self.elf.sections if s.name == ".comment" and s.type != SHT_NOBITS]
        for section in notes[:1]:
            signed = self.elf.buf.read(section.offset, min(section.size, 4096)).split(b"\0")
            names = dict.fromkeys(text.decode("utf-8", "replace") for text in signed if text)
            made_by(self.program, "; ".join(names))

    def symbols(self) -> dict[int, list[ElfSymbol]]:
        """The symbols of each table of them, by the number of its section."""
        tables = {
            index: self.elf.symbols(section)
            for index, section in enumerate(self.elf.sections)
            if section.type in (SHT_SYMTAB, SHT_DYNSYM)
        }
        for symbol in chain.from_iterable(tables.values()):
            if symbol.name and 0 < symbol.section < 0xFF00:
                self._symbol(symbol)
        return tables

    def _symbol(self, symbol: ElfSymbol) -> None:
        if symbol.type in (STT_SECTION, STT_FILE):
            return
        if symbol.type == STT_TLS:
            # Its value is an offset into each thread's copy, not an address. One whose name
            # begins with `$` is a marker the assembler leaves, not a variable.
            if not symbol.name.startswith("$"):
                self.program.add_thread_local(symbol.value, symbol.name, symbol.size)
            return
        address = self.base + symbol.value
        kind = SYMBOL_KINDS.get(symbol.type, "label")
        self.program.add_symbol(address, symbol.name, kind, symbol.size)
        if kind == "function" and not is_cold(symbol.name):
            self.program.add_entry(address, symbol.name)
        # A weak symbol is one too, as Ghidra has it, so others may link to it.
        if symbol.bind in (STB_GLOBAL, STB_WEAK):
            self.program.add_export(address, symbol.name)

    def debug_names(self) -> None:
        """A -g build names its functions in DWARF too; those names are used only where the
        symbol table left a function unnamed (a build stripped of .symtab but not of
        .debug_*). Parameter names and types wait for a types table."""
        # ponytail: whole .debug_* read into memory; fine for -g builds, and
        # only one covering function is kept per address.
        sections = [s for s in self.elf.sections if s.name.startswith(".debug")]
        debug = {s.name: self.elf.buf.read(s.offset, s.size) for s in sections}
        if ".debug_info" not in debug or ".debug_abbrev" not in debug:
            return
        try:
            subprograms = read_dwarf(debug)
        except DAMAGE:
            return
        for function in subprograms:
            address, size = self.base + function.low, function.high - function.low
            if function.name and not self.program.symbols_at(address):
                self.program.add_symbol(address, function.name, "function", size, "dwarf")
                self.program.add_entry(address, function.name)

    def relocations(self, tables: dict[int, list[ElfSymbol]]) -> None:
        """What the system's loader writes into the program as it starts, for `tables` of
        symbols by the number of their section."""
        actions = RELOCATIONS.get(self.elf.machine, {})
        for section in self.elf.sections:
            if section.type not in (SHT_RELA, SHT_REL):
                continue
            symbols = tables.get(section.link, [])
            for offset, kind, index, addend in self.elf.relocations(section):
                symbol = symbols[index] if index < len(symbols) else None
                self._relocate(actions.get(kind), self.base + offset, symbol, addend)

    def _relocate(
        self, action: str | None, slot: int, symbol: ElfSymbol | None, addend: int | None
    ) -> None:
        elf, program = self.elf, self.program
        if action is None:
            return
        if addend is None:
            addend = program.read_int(slot, elf.word, bigendian=elf.big) or 0
        if action == "relative":
            value = self.base + addend
        elif symbol is None:
            return
        elif action == "copy":
            program.add_symbol(slot, symbol.name, "object", symbol.size, LIBRARY)
            return
        elif not symbol.section:
            program.add_import(slot, symbol.name)
            return
        else:
            value = self.base + symbol.value + (addend if action == "abs" else 0)
        word = (value & mask(8 * elf.word)).to_bytes(elf.word, "big" if elf.big else "little")
        program.add_patch(slot, word)

    def starters(self) -> None:
        """The functions that run before `main` and after it."""
        word = self.elf.word
        arrays = [s for s in self.elf.sections if s.type in STARTERS and s.flags & SHF_ALLOC]
        held = ((s.address, self.elf.held(s)) for s in arrays)
        slots = (start + at for start, size in held for at in range(0, size - word + 1, word))
        for slot in slots:
            pointer = self.program.read_int(self.base + slot, word, bigendian=self.elf.big)
            if pointer and self.program.segment_at(pointer) is not None:
                self.program.add_entry(pointer, "")
        # The start-up and shut-down code the linker gathers has fixed section
        # names, which survive when the symbols do not.
        for section in self.allocated:
            if section.name in (".init", ".fini") and section.flags & SHF_EXEC:
                self.program.add_entry(self.base + section.address, "_" + section.name[1:])


@register_loader
class ElfLoader:
    name = "elf"
    # Where a position-independent file is placed.
    options = frozenset({"base"})

    def sniff(self, buf: BinaryBuffer) -> int:
        return 100 if buf.read(0, 4) == MAGIC else 0

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        elf = Elf(buf)
        language = LANGUAGES.get((elf.machine, elf.wide, elf.big))
        if language is None:
            raise LoaderError(f"ELF machine {elf.machine} is not supported")
        writer = _Writer(elf, program)
        writer.facts(language)
        writer.segments()
        _note_thread_data(program, writer.allocated, writer.base)
        writer.entry()
        writer.stubs()
        writer.makers()
        tables = writer.symbols()
        for name in elf.needed():
            program.add_library(name)
        writer.debug_names()
        writer.relocations(tables)
        writer.starters()
