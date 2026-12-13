"""The contracts every plugin kind implements.

A plugin is a class with a constructor that takes no arguments. The registry
makes one instance and checks it against the Protocol of its kind.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from ouroboros.analysis.session import Analysis
    from ouroboros.core.io import BinaryBuffer
    from ouroboros.db.program import ProgramDB


@runtime_checkable
class BinaryLoader(Protocol):
    """Reads one executable format into a program database."""

    name: str

    def sniff(self, buf: BinaryBuffer) -> int:
        """How sure this loader is that it can read `buf`: 0 is no, 100 is certain."""
        ...

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        """Fill `program` with the file's segments, symbols, imports and entry points."""
        ...


@runtime_checkable
class TargetABI(Protocol):
    """Calling conventions and system interfaces of one target platform."""

    name: str

    def matches(self, processor: str, os_name: str) -> bool: ...


@runtime_checkable
class PcodeInjector(Protocol):
    """Supplies p-code for a CALLOTHER intrinsic or a call fixup."""

    name: str

    def inject(self, context: object) -> Iterator[object]: ...


@dataclass(frozen=True, slots=True)
class MachineModel:
    """What the machine a front end reads code for is like, in plain words.

    Machine code, the Java machine and the Python interpreter disagree on
    all three, so nothing above a front end may assume one of them.
    """

    # Where values live while code runs: registers, or an operand stack.
    values: str
    # What memory is: bytes at addresses, or objects reached by reference.
    memory: str
    # How code runs side by side, and what keeps it apart.
    concurrency: str


@runtime_checkable
class Frontend(Protocol):
    """Turns one function of a program into IR, for one kind of code."""

    name: str
    model: MachineModel
    # The family of IR its functions come out in: "high" for what the passes
    # raise to the shared middle form, "jvm" and "pybc" for bytecode not yet raised.
    gives: str
    # The passes and the emitter used when the user names none.
    passes: tuple[str, ...]
    emitter: str

    def lift(self, analysis: Analysis, entry: int) -> object: ...


@runtime_checkable
class AnalyzerPass(Protocol):
    """One step of automatic analysis over a program database."""

    name: str
    # Analyzers run in order of priority, lowest first.
    priority: int

    def seed(self, analysis: Analysis) -> None:
        """Queue the first items. Called once in the life of a project."""
        ...

    def run(self, analysis: Analysis, address: int) -> None:
        """Handle one queued address. It may be asked twice, so it must not mind."""
        ...


@runtime_checkable
class DecompilerPass(Protocol):
    """Rewrites the IR of one function in place."""

    name: str

    def apply(self, module: object, context: object) -> None: ...


@runtime_checkable
class CodeEmitter(Protocol):
    """Prints the IR of one function as text."""

    name: str
    # The families of IR it can print (see `Frontend.gives`).
    reads: tuple[str, ...]

    def emit(self, module: object, context: object) -> str: ...


@runtime_checkable
class Solver(Protocol):
    """Searches for values that make bit-vector conditions hold, within a step budget."""

    name: str

    def available(self) -> bool: ...

    def search(self, conditions: Sequence[Any], budget: int) -> Any: ...


@runtime_checkable
class Suggester(Protocol):
    """Proposes names for one function. It never decides: every proposal is checked."""

    name: str
    # Recorded with each answer, so a stored answer says what gave it.
    model: str

    def suggest(self, request: Mapping[str, Any]) -> str:
        """The raw answer for one function: JSON with `names` and, if wanted, `comment`."""
        ...


@runtime_checkable
class View(Protocol):
    """One way of looking at a function, for saying how alike two functions are.

    A fingerprint must survive being written as JSON and read back, since it
    is stored in the project file.
    """

    name: str

    def fingerprint(self, analysis: Analysis, entry: int) -> Any:
        """What this view keeps of the function at `entry`."""
        ...

    def compare(self, ours: Any, theirs: Any) -> float:
        """From 0 to 1: how alike two fingerprints of this view are."""
        ...

    def reliability(self, ours: Any, theirs: Any) -> float:
        """From 0 to 1: how far comparing these two can be trusted, from what they hold."""
        ...


@runtime_checkable
class Observer(Protocol):
    """Watches an emulated machine for a reader's sake, and never changes the run.

    It is told of every event the engine records, and may record its own
    through `engine.emit`. The engine and event are typed loosely here so that
    this layer does not know the emulator.
    """

    name: str

    def watch(self, engine: Any) -> None:
        """Called once when the engine is made; the place to add hooks."""
        ...

    def see(self, engine: Any, event: Any) -> None:
        """Called for each event as it is recorded."""
        ...

    def finish(self, engine: Any) -> None:
        """Called once when a run ends; the place to report what only the end shows."""
        ...
