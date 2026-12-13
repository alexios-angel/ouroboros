"""Compiles SLEIGH source (`.slaspec` and `.sinc`) into the element stream of a `.sla` file."""

from __future__ import annotations

from collections.abc import Iterator
from importlib.resources.abc import Traversable

from ouroboros.sleigh.packed import Event
from ouroboros.sleigh.slaspec.compiler import compile_specification
from ouroboros.sleigh.slaspec.emit import events


def compile_events(folder: Traversable, name: str) -> Iterator[Event]:
    """The compiled form of the specification `name` in `folder`."""
    return events(compile_specification(folder, name))
