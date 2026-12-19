"""Loads Mach-O executables and libraries, thin or universal, 64 bit."""

from __future__ import annotations

from pathlib import Path

from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import LoaderError

MAGIC_64 = 0xFEEDFACF
MAGIC_FAT = 0xCAFEBABE
CPU_X86_64, CPU_ARM64 = 0x01000007, 0x0100000C
LANGUAGES = {CPU_X86_64: "x86:LE:64:default", CPU_ARM64: "AARCH64:LE:64:v8A"}

LC_SYMTAB, LC_DYSYMTAB, LC_SEGMENT_64, LC_FUNCTION_STARTS = 0x2, 0xB, 0x19, 0x26
LC_MAIN, LC_CHAINED_FIXUPS = 0x80000028, 0x80000034
# The commands that name a library the program needs, as Ghidra reads them: to load,
# weakly, to export again, lazily and upward; a sub-library; and one prebound.
LC_LIBRARIES = frozenset({0xC, 0x80000018, 0x8000001F, 0x20, 0x80000023, 0x15, 0x10})
S_ZEROFILL, S_NON_LAZY_POINTERS, S_LAZY_POINTERS, S_STUBS = 1, 6, 7, 8
S_GB_ZEROFILL, S_THREAD_ZEROFILL = 0xC, 0x12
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


def _strip(name: str) -> str:
    """C names carry one leading underscore in Mach-O symbol tables."""
    return name[1:] if name.startswith("_") else name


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

        text_base = 0
        segment_bases: list[int] = []
        sections: list[tuple[int, int, int, int, int, bool]] = []
        symtab = None
        dysymtab = None
        main = None
        starts = None
        fixups = None
        at = start + 32
        for _ in range(commands):
            command, size = buf.unpack_from("<II", at)
            if command == LC_SEGMENT_64:
                raw, vmaddr, _, _, _, _, protection, count, _ = buf.unpack_from(
                    "<16sQQQQiiII", at + 8
                )
                segment = _name(raw)
                segment_bases.append(vmaddr)
                if segment == "__TEXT":
                    text_base = vmaddr
                for index in range(count):
                    entry = at + 72 + 80 * index
                    section_raw, _, address, length, offset = buf.unpack_from("<16s16sQQI", entry)
                    flags, reserved1, reserved2 = buf.unpack_from("<III", entry + 64)
                    kind = flags & 0xFF
                    zero = kind in (S_ZEROFILL, S_GB_ZEROFILL, S_THREAD_ZEROFILL)
                    executable = bool(protection & VM_EXECUTE)
                    sections.append((kind, address, length, reserved1, reserved2, executable))
                    if length:
                        program.add_segment(
                            f"{segment}.{_name(section_raw)}", address, length, start + offset,
                            0 if zero else length,
                            writable=bool(protection & VM_WRITE), executable=executable,
                        )  # fmt: skip
            elif command == LC_SYMTAB:
                symtab = buf.unpack_from("<IIII", at + 8)
            elif command == LC_DYSYMTAB:
                dysymtab = buf.unpack_from("<II", at + 56)
            elif command == LC_MAIN:
                (main,) = buf.unpack_from("<Q", at + 8)
            elif command == LC_FUNCTION_STARTS:
                starts = buf.unpack_from("<II", at + 8)
            elif command == LC_CHAINED_FIXUPS:
                fixups = buf.unpack_from("<II", at + 8)
            elif command in LC_LIBRARIES:
                (offset,) = buf.unpack_from("<I", at + 8)
                library = _name(buf.read(at + offset, max(size - offset, 0)))
                # A library that names itself is not one it needs.
                if library.rsplit("/", 1)[-1] != Path(program.meta("binary", "")).name:
                    program.add_library(library)
            at += size
        program.set_meta("base", text_base)
        if main is not None:
            program.set_meta("entry", text_base + main)
            program.add_entry(text_base + main, "entry")

        names: list[str] = []
        if symtab is not None:
            symbols_at, count, strings_at, strings_size = symtab
            for index in range(count):
                strx, kind, section, _, value = buf.unpack_from(
                    "<IBBHQ", start + symbols_at + 16 * index
                )
                stop = buf.find(b"\0", start + strings_at + strx, start + strings_at + strings_size)
                name = (
                    _strip(
                        buf.read(
                            start + strings_at + strx, stop - start - strings_at - strx
                        ).decode("utf-8", "replace")
                    )
                    if stop >= 0
                    else ""
                )
                names.append(name)
                if kind & N_STAB or kind & N_TYPE != N_SECT or not name:
                    continue
                if 0 < section <= len(sections) and sections[section - 1][5]:
                    program.add_symbol(value, name, "function")
                    program.add_entry(value, name)
                else:
                    program.add_symbol(value, name, "object")
                if kind & N_EXT:
                    program.add_export(value, name)
        if dysymtab is not None:
            self._indirect(buf, program, start, sections, names, *dysymtab)
        if starts is not None:
            self._function_starts(buf, program, start + starts[0], starts[1], text_base)
        if fixups is not None:
            self._chained(buf, program, start + fixups[0], segment_bases, text_base)

    def _indirect(
        self,
        buf: BinaryBuffer,
        program: ProgramDB,
        start: int,
        sections: list[tuple[int, int, int, int, int, bool]],
        names: list[str],
        table: int,
        count: int,
    ) -> None:
        """Name the import pointers and the stubs that jump through them."""
        for kind, address, length, first, stub_size, _ in sections:
            if kind in (S_NON_LAZY_POINTERS, S_LAZY_POINTERS):
                step = 8
            elif kind == S_STUBS and stub_size:
                step = stub_size
            else:
                continue
            for index in range(length // step):
                if first + index >= count:
                    break
                (symbol,) = buf.unpack_from("<I", start + table + 4 * (first + index))
                if symbol & INDIRECT_LOCAL_OR_ABS or symbol >= len(names):
                    continue
                if kind == S_STUBS:
                    program.add_symbol(address + index * step, names[symbol], "function")
                    program.add_entry(address + index * step, names[symbol])
                else:
                    program.add_import(address + index * step, names[symbol])

    def _function_starts(
        self, buf: BinaryBuffer, program: ProgramDB, at: int, size: int, address: int
    ) -> None:
        """Function addresses, stored as a list of unsigned LEB128 gaps."""
        data = buf.read(at, size)
        index = 0
        while index < len(data):
            gap = 0
            shift = 0
            while True:
                byte = data[index]
                index += 1
                gap |= (byte & 0x7F) << shift
                shift += 7
                if not byte & 0x80:
                    break
            if gap == 0:
                break
            address += gap
            program.add_entry(address, "")

    def _chained(
        self, buf: BinaryBuffer, program: ProgramDB, at: int, segments: list[int], base: int
    ) -> None:
        """Resolve chained fixups: pointers the loader would rebase or bind."""
        _, starts_at, imports_at, symbols_at, import_count, import_format, _ = buf.unpack_from(
            "<IIIIIII", at
        )
        imports = []
        if import_format == 1:
            for index in range(import_count):
                (entry,) = buf.unpack_from("<I", at + imports_at + 4 * index)
                name_at = at + symbols_at + (entry >> 9)
                stop = buf.find(b"\0", name_at, name_at + 1024)
                imports.append(
                    _strip(buf.read(name_at, max(0, stop - name_at)).decode("utf-8", "replace"))
                )
        (count,) = buf.unpack_from("<I", at + starts_at)
        for index in range(count):
            (offset,) = buf.unpack_from("<I", at + starts_at + 4 + 4 * index)
            if not offset:
                continue
            info = at + starts_at + offset
            _, page_size, pointer_format, segment_offset, _, pages = buf.unpack_from(
                "<IHHQIH", info
            )
            if pointer_format not in (PTR_64, PTR_64_OFFSET):
                # ponytail: arm64e's authenticated pointer formats are not read.
                continue
            for page in range(pages):
                (first,) = buf.unpack_from("<H", info + 22 + 2 * page)
                if first == 0xFFFF:
                    continue
                address = base + segment_offset + page * page_size + first
                while True:
                    raw = program.read_int(address, 8)
                    if raw is None:
                        break
                    if raw >> 63:
                        ordinal = raw & 0xFFFFFF
                        if ordinal < len(imports):
                            program.add_import(address, imports[ordinal])
                    else:
                        target = (raw & 0xFFFFFFFFF) | (((raw >> 36) & 0xFF) << 56)
                        if pointer_format == PTR_64_OFFSET:
                            target += base
                        program.add_patch(address, target.to_bytes(8, "little"))
                    step = (raw >> 51) & 0xFFF
                    if not step:
                        break
                    address += 4 * step
