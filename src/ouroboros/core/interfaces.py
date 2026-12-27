"""The contracts every plugin kind implements.

A plugin is a class with a constructor that takes no arguments. The registry
makes one instance and checks it against the Protocol of its kind.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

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
    # raise to the shared middle form, "jvm" and "pybc" for bytecode not yet raised,
    # "java" for the tree of Java source.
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
class StartingPass(DecompilerPass, Protocol):
    """A pass that can make the function itself, further along than lifting leaves it."""

    def begin(self, context: object) -> Any:
        """The module, or None for a function this pass does not make. It is asked only of
        the pass that runs first, whose `apply` then goes on from there."""
        ...


@runtime_checkable
class HeldPass(DecompilerPass, Protocol):
    """A pass that takes a function as the compiled twins hold it, not laid out as objects."""

    takes_held: Literal[True]


@dataclass(frozen=True, slots=True)
class Road:
    """What is done to a function for one kind of output, beyond the passes its front end or
    the user names. The pipeline reads it, and so knows no output by name."""

    # What runs in the place of a named pass, whether that pass is among it or not.
    instead: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # What runs after all those named.
    after: tuple[str, ...] = ()
    # Options for passes; those the user gives come before them, one by one.
    options: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def steps(self, named: tuple[str, ...]) -> tuple[str, ...]:
        """The passes that run where those of `named` are asked for. One this road has itself
        that is named as well, as in a pipeline kept from before it had it, runs once."""
        kept = [name for name in named if name not in self.after]
        put = [
            each
            for name in kept
            for each in self.instead.get(name, (name,))
            if each == name or each not in kept
        ]
        return (*put, *self.after)

    def given(self, options: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
        """The options the passes are given where the user gives `options`."""
        given = {name: dict(told) for name, told in options.items()}
        for name, mine in self.options.items():
            given[name] = {**mine, **given.get(name, {})}
        return given


@runtime_checkable
class CodeEmitter(Protocol):
    """Prints the IR of one function as text. One made from this class says only where it
    differs from what stands here."""

    name: str
    # The families of IR it can print (see `Frontend.gives`).
    reads: tuple[str, ...]
    # The language it prints, by its name in `core/languages.py`; empty for none of them.
    language: str = ""
    # How far a function is raised for it, for a language with several emitters: "high" and
    # "abstract" are what `ouro decompile --high` and `--abstract` ask for.
    level: str = ""
    road: Road = Road()

    def emit(self, module: Any, context: Any) -> str: ...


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
