"""Loads a file that has no format: firmware images and shellcode.

The file is one block of memory. Nothing in it says what processor it is for
or where it sits, so the options must: `language`, and optionally `base`,
`entry`, `compiler` and `os`. `file_offset` and `length` take a piece of the file
in place of all of it, and `block` names the block (`ram` unless it is given).
"""

from __future__ import annotations

from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import LoaderError


@register_loader
class RawLoader:
    name = "raw"
    # The options this loader reads, which `ouro headless` holds a loader to.
    options = frozenset({"base", "entry", "compiler", "os", "block", "file_offset", "length"})

    def sniff(self, buf: BinaryBuffer) -> int:
        # Any file can be loaded raw, so this loader is the last resort.
        return 1 if len(buf) else 0

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        language = program.meta("option.language")
        if not language:
            raise LoaderError("a raw file needs the language option, such as x86:LE:64:default")
        base = int(program.meta("option.base", 0))
        program.set_meta("format", "raw")
        program.set_meta("language", language)
        program.set_meta("compiler", program.meta("option.compiler", "default"))
        program.set_meta("os", program.meta("option.os", "none"))
        program.set_meta("base", base)
        program.set_meta("bigendian", ":BE:" in language)
        program.set_meta("pointer_size", int(language.split(":")[2]) // 8)
        offset = int(program.meta("option.file_offset", 0))
        size = int(program.meta("option.length", len(buf) - offset))
        if offset < 0 or size <= 0 or offset + size > len(buf):
            raise LoaderError(
                f"{size} bytes from offset {offset} are not in a file of {len(buf)} bytes"
            )
        block = str(program.meta("option.block", "ram"))
        program.add_segment(block, base, size, offset, size, writable=True, executable=True)
        entry = int(program.meta("option.entry", base))
        program.set_meta("entry", entry)
        program.add_entry(entry, "entry")
