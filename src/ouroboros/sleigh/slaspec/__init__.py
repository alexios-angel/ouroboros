"""Compiles SLEIGH source (`.slaspec` and `.sinc`) into the element stream of a `.sla` file."""

from __future__ import annotations

from collections.abc import Iterator
from importlib.resources.abc import Traversable

from ouroboros.sleigh.packed import Event
from ouroboros.sleigh.slaspec.compiler import compile_specification
from ouroboros.sleigh.slaspec.emit import events


def compile_events(
    folder: Traversable,
    name: str,
    defines: dict[str, str] | None = None,
    case_sensitive: bool = False,
    enforce_local: bool = False,
) -> Iterator[Event]:
    """The compiled form of the specification `name` in `folder`.

    `defines` are macros defined before the source begins. As in Ghidra's compiler, two
    registers whose names differ only in case are an error unless `case_sensitive`, and
    with `enforce_local` so is a temporary made without `local`.
    """
    spec = compile_specification(folder, name, defines, case_sensitive, enforce_local)
    return events(spec)
