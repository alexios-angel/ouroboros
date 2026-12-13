"""What every analyzer works with: the program, its language and a way to queue work."""

from __future__ import annotations

from ouroboros.abi.profiles import conventions, profile_for
from ouroboros.db.program import ProgramDB
from ouroboros.sleigh.context import ContextDatabase
from ouroboros.sleigh.decoder import Decoded, Decoder, Language
from ouroboros.sleigh.types import RawPcodeOp

# The longest instruction of any supported processor is 15 bytes, on x86.
WINDOW = 16


class Analysis:
    """One program open for analysis."""

    __slots__ = (
        "abi", "contexts", "conventions", "decoder", "frontend", "language", "pointer_size",
        "program",
    )  # fmt: skip

    def __init__(self, program: ProgramDB) -> None:
        self.program = program
        # Which kind of code this is. Only machine code has a processor
        # language, a decoder and a calling convention; a bytecode program
        # has none of them, and nothing that runs for it may ask.
        self.frontend = str(program.meta("frontend", "machine"))
        self.pointer_size = int(program.meta("pointer_size"))
        if self.frontend != "machine":
            return
        self.language = Language(program.meta("language"))
        self.decoder = Decoder(self.language)
        # ponytail: context commits are kept in memory only. A processor that
        # switches modes mid-program (ARM and Thumb) needs them stored in the
        # project so that a resumed run decodes the same way.
        self.contexts = ContextDatabase(self.language.default_context())
        self.abi = profile_for(program.meta("language"), program.meta("os", "none"))
        self.conventions = conventions(self.language, program.meta("compiler", "default"))

    def close(self) -> None:
        if self.frontend == "machine":
            self.language.close()

    def schedule(self, analyzer: str, address: int, priority: int | None = None) -> None:
        """Queue `address` for `analyzer`. An item already queued stays where it is."""
        if priority is None:
            from ouroboros.core.registry import registry

            priority = registry.get("analyzers", analyzer).priority
        self.program.execute(
            "INSERT OR IGNORE INTO worklist (priority, analyzer, address) VALUES (?, ?, ?)",
            (priority, analyzer, address),
        )

    def decode(self, address: int) -> Decoded:
        """Decode the instruction at `address`. Raises DecodeError when there is none."""
        data = self.program.read(address, WINDOW)
        decoded = self.decoder.decode(data, address, self.contexts.get(address))
        for target, mask, value in decoded.commits:
            self.contexts.set(target, mask, value)
        return decoded

    def pcode(self, address: int) -> tuple[int, list[RawPcodeOp]]:
        """The length and p-code of the instruction at `address`."""
        decoded = self.decode(address)
        return decoded.length, decoded.pcode()
