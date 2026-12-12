"""Replaces CALLOTHER operations by p-code that plugins supply.

A specification leaves some instructions opaque: it emits a CALLOTHER naming a
user operation such as `cpuid`. An injector plugin whose name is that of the
user operation can spell the operation out, and analysis then sees through it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from ouroboros.core.registry import registry
from ouroboros.sleigh.language import Language
from ouroboros.sleigh.types import CALLOTHER, RawPcodeOp, Varnode


@dataclass(slots=True, frozen=True)
class InjectContext:
    """What an injector is told about the operation it replaces."""

    language: Language
    address: int
    next_address: int
    userop: str
    inputs: tuple[Varnode, ...]
    output: Varnode | None


class PcodeInjectLibrary:
    """The injectors that apply to one language."""

    __slots__ = ("_injectors", "language")

    def __init__(self, language: Language) -> None:
        self.language = language
        self._injectors = {plugin.name: plugin for plugin in registry.all("injectors")}

    def has(self, userop: str) -> bool:
        return userop in self._injectors

    def expand(
        self, ops: Iterable[RawPcodeOp], address: int, next_address: int
    ) -> Iterator[RawPcodeOp]:
        """The operations of one instruction, with every known CALLOTHER replaced."""
        for op in ops:
            if op.opcode == CALLOTHER:
                name = self.language.userop_name(op.inputs[0].offset)
                injector = self._injectors.get(name)
                if injector is not None:
                    context = InjectContext(
                        self.language, address, next_address, name, op.inputs[1:], op.output
                    )
                    yield from injector.inject(context)
                    continue
            yield op
