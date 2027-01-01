"""Loads Windows PE executables and DLLs, 32 bit (PE32) and 64 bit (PE32+)."""

from __future__ import annotations

from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import LoaderError

LANGUAGES = {
    0x8664: "x86:LE:64:default",
    0x14C: "x86:LE:32:default",
    0xAA64: "AARCH64:LE:64:v8A",
}
SCN_EXECUTE, SCN_WRITE = 0x20000000, 0x80000000
DIR_EXPORT, DIR_IMPORT, DIR_EXCEPTION = 0, 1, 3
SYM_FUNCTION = 0x20
UNW_CHAININFO = 4


def _pe_offset(buf: BinaryBuffer) -> int:
    if buf.read(0, 2) != b"MZ" or len(buf) < 0x40:
        return -1
    (offset,) = buf.unpack_from("<I", 0x3C)
    return offset if buf.read(offset, 4) == b"PE\0\0" else -1


def _cstring(program: ProgramDB, address: int, limit: int = 512) -> str:
    data = program.read(address, 64)
    # Few names are longer, and the program may have many thousands.
    if len(data) == 64 and b"\0" not in data:
        data += program.read(address + 64, limit - 64)
    return data.split(b"\0", 1)[0].decode("utf-8", "replace")


@register_loader
class PeLoader:
    name = "pe"

    def sniff(self, buf: BinaryBuffer) -> int:
        return 100 if _pe_offset(buf) >= 0 else 0

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        pe = _pe_offset(buf)
        if pe < 0:
            raise LoaderError("not a PE file")
        machine, count, _, symbol_table, symbol_count, optional_size, _ = buf.unpack_from(
            "<HHIIIHH", pe + 4
        )
        language = LANGUAGES.get(machine)
        if language is None:
            raise LoaderError(f"PE machine {machine:#x} is not supported")
        optional = pe + 24
        (magic,) = buf.unpack_from("<H", optional)
        plus = magic == 0x20B
        word = 8 if plus else 4
        (entry,) = buf.unpack_from("<I", optional + 16)
        (base,) = buf.unpack_from("<Q" if plus else "<I", optional + (24 if plus else 28))
        directories_at = optional + (112 if plus else 96)
        (directory_count,) = buf.unpack_from("<I", directories_at - 4)

        def directory(index: int) -> tuple[int, int]:
            if index >= directory_count:
                return 0, 0
            rva, size = buf.unpack_from("<II", directories_at + 8 * index)
            return rva, size

        program.set_meta("format", "pe")
        program.set_meta("language", language)
        program.set_meta("compiler", "windows")
        program.set_meta("os", "windows")
        program.set_meta("base", base)
        program.set_meta("bigendian", False)
        program.set_meta("pointer_size", word)

        strings = symbol_table + 18 * symbol_count if symbol_table else 0
        headers = optional + optional_size
        sections = self._sections(
            buf, program, base, range(headers, headers + 40 * count, 40), strings
        )
        if entry:
            program.set_meta("entry", base + entry)
            program.add_entry(base + entry, "entry")

        self._imports(program, base, word, directory(DIR_IMPORT)[0])
        self._exports(program, base, *directory(DIR_EXPORT))
        if plus and machine == 0x8664:
            self._unwind(program, base, *directory(DIR_EXCEPTION))
        if symbol_table:
            self._coff_symbols(buf, program, base, sections, symbol_table, symbol_count, strings)

    def _sections(
        self, buf: BinaryBuffer, program: ProgramDB, base: int, headers: range, strings: int
    ) -> list[tuple[int, str]]:
        """Where each section starts and its name. What it holds becomes a segment."""
        sections = []
        for at in headers:
            raw, vsize, rva, rsize, offset = buf.unpack_from("<8sIIII", at)
            (flags,) = buf.unpack_from("<I", at + 36)
            name = raw.rstrip(b"\0").decode("utf-8", "replace")
            if name.startswith("/") and name[1:].isdigit() and strings:
                # A name too long for the header lives in the symbol string table.
                raw = buf.read(strings + int(name[1:]), 64).split(b"\0", 1)[0]
                name = raw.decode("utf-8", "replace")
            sections.append((rva, name))
            size = vsize or rsize
            if size:
                program.add_segment(
                    name, base + rva, size, offset, rsize,
                    writable=bool(flags & SCN_WRITE), executable=bool(flags & SCN_EXECUTE),
                )  # fmt: skip
        return sections

    def _imports(self, program: ProgramDB, base: int, word: int, rva: int) -> None:
        if not rva:
            return
        ordinal_flag = 1 << (8 * word - 1)
        at = base + rva
        while True:
            row = program.read(at, 20)
            if len(row) < 20:
                return
            lookup, name_rva, thunks = (
                int.from_bytes(row[0:4], "little"),
                int.from_bytes(row[12:16], "little"),
                int.from_bytes(row[16:20], "little"),
            )
            if not name_rva and not thunks:
                return
            library = _cstring(program, base + name_rva)
            # Ghidra names a DLL in capitals.
            program.add_library(library.upper())
            index = 0
            while True:
                value = program.read_int(base + (lookup or thunks) + index * word, word)
                if not value:
                    break
                if value & ordinal_flag:
                    name = f"{library}_Ordinal_{value & 0xFFFF}"
                else:
                    name = _cstring(program, base + value + 2)
                program.add_import(base + thunks + index * word, name, library)
                index += 1
            at += 20

    def _exports(self, program: ProgramDB, base: int, rva: int, size: int) -> None:
        if not rva:
            return
        table = program.read(base + rva, 40)
        if len(table) < 40:
            return
        names = int.from_bytes(table[24:28], "little")
        functions_at, names_at, ordinals_at = (
            int.from_bytes(table[at : at + 4], "little") for at in (28, 32, 36)
        )
        first, count = (int.from_bytes(table[at : at + 4], "little") for at in (16, 20))
        named: dict[int, str] = {}
        # Each has six bytes in the file, whatever the table says.
        for index in range(min(names, len(program.buffer) // 6)):
            name_rva = program.read_int(base + names_at + 4 * index, 4)
            ordinal = program.read_int(base + ordinals_at + 2 * index, 2)
            if name_rva is None or ordinal is None:
                return
            named[ordinal] = _cstring(program, base + name_rva)
        # An export with a number and no name is called by that number (`#3` to rundll32),
        # so it is given a name that says it. ponytail: at most 4096 slots are read.
        for ordinal in range(min(count, 4096)):
            target = program.read_int(base + functions_at + 4 * ordinal, 4)
            if not target or rva <= target < rva + size:
                # A target inside the export table is a forward to another DLL.
                continue
            name = named.get(ordinal, f"ordinal_{first + ordinal}")
            segment = program.segment_at(base + target)
            if segment is not None and segment.executable:
                program.add_symbol(base + target, name, "function")
                program.add_entry(base + target, name)
            else:
                program.add_symbol(base + target, name, "object")
            program.add_export(base + target, name)

    def _unwind(self, program: ProgramDB, base: int, rva: int, size: int) -> None:
        """Function starts from the x64 exception table, which is no longer than the file."""
        for at in range(base + rva, base + rva + min(size, len(program.buffer)), 12):
            row = program.read(at, 12)
            if len(row) < 12:
                return
            begin = int.from_bytes(row[0:4], "little")
            info = int.from_bytes(row[8:12], "little")
            flags = program.read_int(base + info, 1)
            if begin and flags is not None and not (flags >> 3) & UNW_CHAININFO:
                program.add_entry(base + begin, "")

    def _coff_symbols(
        self,
        buf: BinaryBuffer,
        program: ProgramDB,
        base: int,
        sections: list[tuple[int, str]],
        table: int,
        count: int,
        strings: int,
    ) -> None:
        index = 0
        while index < count:
            raw, value, section, kind, storage, aux = buf.unpack_from(
                "<8sIhHBB", table + 18 * index
            )
            index += 1 + aux
            if not 0 < section <= len(sections) or storage not in (2, 3):
                continue
            if raw[:4] == b"\0\0\0\0":
                offset = int.from_bytes(raw[4:8], "little")
                name = buf.read(strings + offset, 256).split(b"\0", 1)[0].decode("utf-8", "replace")
            else:
                name = raw.rstrip(b"\0").decode("utf-8", "replace")
            if not name or name.startswith("."):
                continue
            address = base + sections[section - 1][0] + value
            if kind == SYM_FUNCTION:
                program.add_symbol(address, name, "function")
                program.add_entry(address, name)
            elif storage == 2:
                program.add_symbol(address, name, "label")
