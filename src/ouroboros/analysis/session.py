"""What every analyzer works with: the program, its language and a way to queue work."""

from __future__ import annotations

from dataclasses import replace

from ouroboros._ouro import ContextDatabase, Decoded
from ouroboros.abi.profiles import conventions, profile_for
from ouroboros.db.program import HIGHEST, ProgramDB
from ouroboros.sleigh.decoder import Decoder, Language
from ouroboros.sleigh.types import RawPcodeOp

# The longest instruction of any supported processor is 15 bytes, on x86.
WINDOW = 16
# How many decoded instructions an analysis keeps; past that it begins again.
KEPT_DECODES = 4096
# The front ends whose programs are laid out for a processor: its own code, and C source,
# which says how wide its numbers are only once it is compiled for one.
FOR_A_PROCESSOR = ("machine", "c")


class Analysis:
    """One program open for analysis."""

    __slots__ = (
        "_decoded", "abi", "contexts", "conventions", "decoder", "frontend", "laid_out",
        "language", "pointer_size", "program", "scripted",
    )  # fmt: skip

    def __init__(self, program: ProgramDB) -> None:
        self.program = program
        # Which kind of code this is. Only what is laid out for a processor has
        # its language, a decoder and a calling convention; a bytecode program
        # has none of them, and nothing that runs for it may ask.
        self.frontend = str(program.meta("frontend", "machine"))
        self.pointer_size = int(program.meta("pointer_size"))
        # Whether a script's `disassemble` is at work: as Ghidra's, it decodes wherever
        # memory has bytes, not only in memory that may run, and leaves making a function
        # where a call goes to the analysis after it.
        self.scripted = False
        # Where the global objects begin, by the stretch of memory no symbol describes that
        # they are in (`analysis/objects.py`). Emptied before functions are decompiled.
        self.laid_out: dict[tuple[int, int], list[int]] = {}
        if self.frontend not in FOR_A_PROCESSOR:
            return
        self.language = Language(program.meta("language"))
        self.decoder = Decoder(self.language)
        # ponytail: context commits are kept in memory only. A processor that
        # switches modes mid-program (ARM and Thumb) needs them stored in the
        # project so that a resumed run decodes the same way.
        # The decoder state that is not in an instruction's bytes, at every address.
        self.contexts = ContextDatabase(self.language.default_context())
        # The length and p-code of instructions decoded lately, by address, with how
        # many changes the bytes and the context had seen then.
        self._decoded: dict[int, tuple[tuple[int, int], int, list[RawPcodeOp]]] = {}
        self.abi = profile_for(program.meta("language"), program.meta("os", "none"))
        self.conventions = replace(
            conventions(self.language, program.meta("compiler", "default")),
            thread_register=self.abi.thread_register if self.abi else "",
        )

    def close(self) -> None:
        if self.frontend in FOR_A_PROCESSOR:
            self.language.close()

    def schedule(self, analyzer: str, address: int, priority: int | None = None) -> None:
        """Queue `address` for `analyzer`. An item already queued stays where it is."""
        if address > HIGHEST:
            return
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
        """The length and p-code of the instruction at `address`.

        An instruction decoded again, while its bytes and the context are as they
        were, is what it was: the same list is given, which nobody changes.
        """
        now = (self.program.memory_changes, self.contexts.changes)
        kept = self._decoded.get(address)
        if kept is not None and kept[0] == now:
            return kept[1], kept[2]
        decoded = self.decode(address)
        length, ops = decoded.length, decoded.pcode()
        # An instruction that sets the context sets it again each time it is decoded.
        if not decoded.commits:
            if len(self._decoded) >= KEPT_DECODES:
                self._decoded.clear()
            self._decoded[address] = (now, length, ops)
        return length, ops
