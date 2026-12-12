"""Loads a file that has no format: firmware images and shellcode.

The file is one block of memory. Nothing in it says what processor it is for
or where it sits, so the options must: `language`, and optionally `base`,
`entry`, `compiler` and `os`.
"""

from __future__ import annotations

from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import LoaderError


@register_loader
class RawLoader:
    name = "raw"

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
        program.add_segment("ram", base, len(buf), 0, len(buf), writable=True, executable=True)
        entry = int(program.meta("option.entry", base))
        program.set_meta("entry", entry)
        program.add_entry(entry, "entry")
