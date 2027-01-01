"""A machine kept in a file, to go on from with a later `ouro`.

A long run that stops at something the models lack costs its whole length
again after the model is written. So a run can leave the machine as it was a
little before it stopped, and a later run starts there. What is kept is plain
data: registers, changed pages, the models' state and the events so far. What
a fresh start makes again (the program's image, library images, gates) is made
again, not kept, so the file holds no code of this tool.

ponytail: a kept machine is read by a later version only while the models keep
the shape of what they save; a field added to a record gets its default, any
other change is refused with the error it raises, and the run is done from the
start.

A file may be a stranger's, and pickle makes whatever a file names and calls it. So
a file may name nothing but what is listed in `NAMED`: the records a machine holds,
which are data and do nothing when they are made.
"""

from __future__ import annotations

import io
import pickle
from dataclasses import MISSING, fields, is_dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ouroboros.emulation.memory import Region

if TYPE_CHECKING:
    from ouroboros.emulation.engine import Engine
    from ouroboros.emulation.os.process import Process

# A checkpoint this often, and one at least this far before the end is the one kept.
EVERY, MARGIN = 200_000, 2_000
# All that a kept machine may name, by the module it is written in.
NAMED = {
    "builtins": {"bytearray", "frozenset", "set"},
    "ouroboros.emulation.cpu": {"Held"},
    "ouroboros.emulation.engine": {"Event"},
    "ouroboros.emulation.os.descriptors": {
        "Channel", "Counter", "Descriptors", "Device", "File", "Folder", "Never", "Socket",
        "Stream", "Terminal", "Timer", "Watch",
    },
    "ouroboros.emulation.os.threads": {"Again", "Waitable"},
    "ouroboros.emulation.os.windows.cng": {"Provider"},
    "ouroboros.emulation.os.windows.crypt": {"Hash", "Key"},
    "ouroboros.emulation.os.windows.model": {"Store"},
}  # fmt: skip


class _Reader(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> Any:
        if name in NAMED.get(module, ()):
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"a kept machine may not name {module}.{name}")


def _identity(engine: Engine) -> str:
    # ponytail: the program's format, processor and entry, not a hash of its bytes.
    program = engine.analysis.program
    return " ".join(str(program.meta(key)) for key in ("format", "language", "entry"))


def watch(engine: Engine) -> None:
    """Have the run keep its start and its two latest moments, and no more."""
    engine.every, engine.kept = EVERY, 3


def write(engine: Engine, process: Process, path: Path) -> int | None:
    """Keep the latest moment a little before the end, or before the first call that had
    no model if there was one; the step it is at."""
    end = engine.held or engine.cpu.steps
    for taken, pc, saved in reversed(engine.checkpoints):
        if taken > end - MARGIN and taken != engine.checkpoints[0][0]:
            continue
        regions, pages = saved[3]
        plain = [(r.start, r.size, r.permissions, r.name) for r in regions]
        gates = (process.import_gates, process.import_names, process.import_libraries)
        kept = {
            "of": _identity(engine),
            "pc": pc,
            "saved": (*saved[:3], (plain, pages), *saved[4:]),
            "events": engine.events[: saved[5]],
            "gates": gates,
        }
        try:
            data = pickle.dumps(kept, protocol=4)
            # What a later run would refuse is not worth keeping.
            _Reader(io.BytesIO(data)).load()
        except (pickle.PickleError, AttributeError, TypeError):
            # A moment that holds a function of this run (a wait's answer) cannot be kept.
            continue
        path.write_bytes(data)
        return taken
    return None


def _filled(value: Any) -> None:
    """Give a record read from an older file the fields it has gained since."""
    if not is_dataclass(value) or isinstance(value, type):
        return
    for one in fields(value):
        if not hasattr(value, one.name) and one.default_factory is not MISSING:
            setattr(value, one.name, one.default_factory())


def read(engine: Engine, process: Process, path: Path) -> int:
    """Put the machine as the file kept it, on a process that was just loaded; where to go on."""
    with path.open("rb") as file:
        kept = _Reader(file).load()
    if kept["of"] != _identity(engine):
        raise ValueError("the kept machine is of another program")
    saved = kept["saved"]
    names, gates, libraries = kept["gates"]
    process.import_gates, process.import_names = dict(names), dict(gates)
    process.import_libraries = dict(libraries)
    for gate in names.values():
        engine.gates[gate] = process._imported
    for part, held in zip(engine.parts, saved[8], strict=True):
        for value in held:
            _filled(value)
        if hasattr(part, "remap"):
            part.remap(held)
    # A region read from a file or a library's image reads from there again.
    sources = {r.start: r.source for r in engine.memory.regions}
    plain, pages = saved[3]
    regions = [Region(*one, sources.get(one[0])) for one in plain]
    # The observers are told what happened before, as they were when it did; those that
    # keep state of their own in the machine have it put back just after.
    engine.events[:] = kept["events"]
    for event in kept["events"]:
        for observer in engine.observers:
            observer.see(engine, event)
    del engine.events[len(kept["events"]) :]
    engine.restore((*saved[:3], (regions, pages), *saved[4:]))
    return int(kept["pc"])
