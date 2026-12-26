"""Runs the decompiler passes over one function at a time.

Which passes run, in what order and with what settings is data: a list of
pass names and a table of options, read from a TOML file or given directly.
A pass somebody else wrote is put to work by naming it in that list.

    passes = ["heritage", "mba", "my_devirtualizer", "structuring", "merge"]
    debug = true

    [options.mba]
    variables = 3

Functions are done callee first, so that a call can be read with the callee's
recovered signature. Each function's text goes to the project file and its IR
is dropped before the next one is lifted.
"""

from __future__ import annotations

import gc
import hashlib
import json
import multiprocessing
import os
import threading
import tomllib
from collections.abc import Generator, Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from xdsl.dialects.builtin import ModuleOp

from ouroboros.analysis.objects import object_at
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import registry
from ouroboros.db.program import Function, ProgramDB, Xref
from ouroboros.passes.context import FunctionContext, lay_out

DEFAULT_PASSES = (
    "heritage",
    "double_prec",
    "mba",
    "known_bits",
    "unflatten",
    "atomics",
    "system",
    "types",
    "shared",
    "structuring",
    "merge",
)

# The passes that raise a function to C's syntax tree and make it read better, run after
# the others when the output is printed from that tree (`ouro decompile --high`).
HIGH_PASSES = (
    "c",
    "c_copies",
    "c_outline",
    "c_returns",
    "c_coalesce",
    "c_pointers",
    "c_narrow",
    "c_library",
    "c_operators",
    "c_loops",
    "c_main",
    "c_flat",
    "c_guards",
    "c_declare",
    "c_convert",
)
# With the abstractions programmers name found as well (`ouro decompile --abstract`), and
# deep parts of a function made functions of their own: before the declarations are placed,
# so that a variable a `swap` or a rotation takes the place of is gone by then, and each
# function declares its own. A test that stood alone in another but for work that is taken
# out is joined to it after that.
_MAIN = HIGH_PASSES.index("c_main")
ABSTRACT_PASSES = (
    *HIGH_PASSES[:_MAIN],
    "cs",
    "c_main",
    "c_flat",
    "c_usual",
    "cs_parts",
    "c_flat",
    "c_guards",
    *HIGH_PASSES[_MAIN + 3 :],
)
# Raised whenever the passes change what they produce, so that stored output is redone.
PASS_SET_VERSION = 191
# How many times one run does a function over when signatures it reads keep moving.
REDO_LIMIT = 2
# How many new objects a function may make before the collector comes to look at
# them: more than all but the largest functions make, and few enough that what waits
# to be freed stays small beside the function itself.
HELD_OFF = 100_000
# What one worker process may use; -j asks this much free memory for each worker.
WORKER_BUDGET = 512 << 20


def free_memory() -> int:
    """Bytes of memory new processes can have, counting what the file cache would give up."""
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) << 10
    return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")


def processes(asked: int) -> int:
    """How many processes to decompile with: `asked`, where 0 means one for each core,
    checked against the memory that is free."""
    jobs = (os.cpu_count() or 1) if asked == 0 else max(1, asked)
    try:
        free = free_memory()
    except (AttributeError, ValueError, OSError):
        return jobs  # This system does not say how much is free.
    if jobs > 1 and jobs * WORKER_BUDGET > free:
        raise ValueError(
            f"-j {jobs} needs {jobs * WORKER_BUDGET >> 20} MiB free and there are {free >> 20}"
        )
    return jobs


@contextmanager
def collected_at_its_end() -> Generator[None]:
    """Keep the collector away from a function while it is worked on, and free it after.

    A function's operations refer to one another in rings, which only the collector
    frees. Left alone it comes after every two thousand new objects, finds the function
    still in use, and counts what it has seen as old: to be freed only by a collection
    of everything there is. Kept away, it finds the whole function among the new
    objects once the function is done, and a collection of those alone frees it.

    A function that makes more than `HELD_OFF` objects is not waited for. The collector
    comes, comes as often as it usually does from then on, so that what such a function
    throws away does not pile up, and everything is collected at the end.
    """
    usual = gc.get_threshold()
    came = False

    def note(phase: str, _told: dict[str, int]) -> None:
        nonlocal came
        if phase == "stop" and not came:
            came = True
            gc.set_threshold(*usual)

    # A first number of zero means the collector never comes by itself, and it is left so.
    gc.set_threshold(max(usual[0], HELD_OFF) if usual[0] else 0, *usual[1:])
    gc.callbacks.append(note)
    try:
        yield
    finally:
        gc.callbacks.remove(note)
        gc.set_threshold(*usual)
        gc.collect(2 if came else 0)


@dataclass(slots=True)
class Made:
    """Everything decompiling one function gives, before any of it is stored."""

    text: str
    signature: Any = None
    findings: list[tuple[int, str, str]] = field(default_factory=list)
    accesses: list[tuple[int, int, int, str]] = field(default_factory=list)
    # The functions it takes a result of two registers from.
    pairs: list[int] = field(default_factory=list)
    # Those it reads the result of, which by themselves seemed to give none.
    read: list[int] = field(default_factory=list)
    # Those whose work was found written out in it, which its text calls.
    inlined: list[int] = field(default_factory=list)


@dataclass(slots=True)
class PassPipeline:
    passes: tuple[str, ...] = DEFAULT_PASSES
    options: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Check the IR after every pass.
    debug: bool = False
    emitter: str = "c"
    # The version of the emitter's language to print; empty means its default.
    version: str = ""

    def steps(self) -> tuple[str, ...]:
        """The passes that run: those named, and for output printed from C's syntax
        tree, `idioms` after `known_bits`, `unread` and `results` before `types` and the
        passes over the tree after them all. `idioms` reads division by a constant back, and
        the other two take away parameters and results that are none; the default list
        leaves them out because they change the C of committed goldens."""
        if not self.emitter.endswith(("-high", "-abstract")):
            return self.passes
        # A pipeline kept from before these were added here names the tree's already, and
        # the first of the tree's passes makes statements of blocks itself.
        done = {*ABSTRACT_PASSES, "structuring", "merge"}
        named = [name for name in self.passes if name not in done]
        if "known_bits" in named and "idioms" not in named:
            named.insert(named.index("known_bits") + 1, "idioms")
        if "types" in named and "results" not in named:
            named.insert(named.index("types"), "results")
        if "results" in named and "unread" not in named:
            named.insert(named.index("results"), "unread")
        return (*named, *(HIGH_PASSES if self.emitter.endswith("-high") else ABSTRACT_PASSES))

    def given(self) -> dict[str, dict[str, Any]]:
        """The options the passes are given: those named and, for output printed from C's
        syntax tree, pointers to structures and to arrays of them recovered and casts by the
        rules of the language asked for, and for the abstract output, work written out in
        place tried against the algorithms programmers name, unless the options say
        otherwise."""
        if not self.emitter.endswith(("-high", "-abstract")):
            return self.options
        types = {
            "structures": True,
            "structure_arrays": True,
            **self.options.get("types", {}),
        }
        given = {**self.options, "types": types}
        given["c_convert"] = {"cplusplus": self.emitter.startswith("c++")}
        if self.emitter.endswith("-abstract"):
            outline = {"abstractions": True, **self.options.get("c_outline", {})}
            given["c_outline"] = outline
        return given

    @classmethod
    def from_file(cls, path: Path) -> PassPipeline:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
        unknown = data.keys() - {"passes", "options", "debug", "emitter", "version"}
        if unknown:
            raise ValueError(f"{path}: unknown settings {sorted(unknown)}")
        return cls(
            tuple(data.get("passes", DEFAULT_PASSES)),
            dict(data.get("options", {})),
            bool(data.get("debug", False)),
            str(data.get("emitter", "c")),
            str(data.get("version", "")),
        )

    def compute(self, analysis: Analysis, entry: int) -> Made:
        """Decompile the function at `entry`. Reads the project file and writes nothing."""
        with collected_at_its_end():
            # The function is let go of where this returns, before the collection.
            return self._made(analysis, entry)

    def _made(self, analysis: Analysis, entry: int) -> Made:
        context = FunctionContext(analysis, entry, self.given(), self.version)
        module = self.begin(context, hold=True)
        self.run_passes(module, context)
        text = registry.get("emitters", self.emitter).emit(module, context)
        return Made(
            text,
            context.notes.get("signature"),
            list(context.notes.get("findings", ())),
            list(context.notes.get("accesses", ())),
            list(context.notes.get("pairs", ())),
            list(context.notes.get("read", ())),
            list(context.notes.get("inlined", ())),
        )

    def begin(self, context: FunctionContext, hold: bool = False) -> ModuleOp:
        """The function for the passes to work on: lifted, or begun by the first of them.

        A pass that can make the function itself, further along than lifting leaves it,
        has a method `begin`. It gives the function, or None for one it does not make,
        and its `apply` goes on from there. It may leave the function with the compiled
        twins (`context.held`). Such a function is laid out here, unless `hold` says
        that whoever asks goes on to `run_passes`, which sees to it.
        """
        analysis = context.analysis
        steps = self.steps()
        first = registry.get("passes", steps[0]) if steps else None
        begin = getattr(first, "begin", None)
        module = begin(context) if begin is not None else None
        if module is None:
            module = registry.get("frontends", analysis.frontend).lift(analysis, context.entry)
        if not hold:
            lay_out(module, context)
        return module

    def run_passes(self, module: ModuleOp, context: FunctionContext) -> None:
        """Run the passes over a lifted function, in their order.

        A function the compiled twins hold is laid out before the first pass that does
        not say it `takes_held`, before the IR is checked, and once the passes are done
        at the latest: whoever reads the module afterwards finds xDSL objects.
        """
        for name in self.steps():
            # What a pass left at rest is news for the pass right after it, and no other.
            context.found_at_rest, context.left_at_rest = context.left_at_rest, frozenset()
            found = registry.get("passes", name)
            if not getattr(found, "takes_held", False):
                lay_out(module, context)
            found.apply(module, context)
            if self.debug:
                lay_out(module, context)
                module.verify()
        lay_out(module, context)

    def store(self, analysis: Analysis, entry: int, made: Made) -> None:
        """Put what `compute` gave for the function at `entry` into the project file."""
        program = analysis.program
        program.store_output(entry, self.emitter, made.text)
        program.clear_findings(entry)
        for address, kind, detail in made.findings:
            program.add_finding(address, kind, detail, entry)
        program.execute("DELETE FROM accesses WHERE function = ?", (entry,))
        for address, size, write, how in made.accesses:
            program.execute(
                "INSERT OR REPLACE INTO accesses VALUES (?, ?, ?, ?, ?)",
                (entry, address, size, write, how),
            )
        if made.signature is not None:
            program.set_function(entry, signature=json.dumps(made.signature))
        for callee in made.inlined:
            program.add_inlined(entry, callee)
        for callee in made.pairs:
            function = program.function_at(callee)
            if function is not None and not function.thunk and not program.gives_pair(callee):
                # It is done again, to give back both halves.
                program.set_meta(f"pair.{callee:x}", 1)
                self.queued(program, callee)
        for callee in made.read:
            if not program.result_read(callee):
                # It is done again, to give its result.
                program.set_meta(f"read.{callee:x}", 1)
                self.queued(program, callee)

    def decompile(self, analysis: Analysis, entry: int) -> str:
        """Decompile the function at `entry`, store its text and signature, and return the text."""
        made = self.compute(analysis, entry)
        self.store(analysis, entry, made)
        return made.text

    def run(self, analysis: Analysis) -> Iterator[tuple[int, str | Exception]]:
        """Decompile every function that needs it, callee first.

        Yields each function's text, or the error that stopped it.
        """
        self.enqueue(analysis)
        yield from self.work(analysis)

    # Work that can stop and go on

    def fingerprint(self, analysis: Analysis, entry: int) -> str:
        """A digest of everything the output of the function at `entry` is made from."""
        program = analysis.program
        digest = hashlib.sha256()
        settings = [PASS_SET_VERSION, self.steps(), self.given(), self.emitter]
        # Only a version that was asked for is counted, so older fingerprints stand.
        settings += [self.version] if self.version else []
        settings += ["pair"] if program.gives_pair(entry) else []

        digest.update(json.dumps(settings, sort_keys=True).encode())
        if "c_outline" in self.steps():
            # Outlining may write a function's work as a call of any other.
            # ponytail: not the other functions' code, which no command changes once a
            # program is analysed; digest their blocks as well if one ever does.
            digest.update(program.functions_digest())
        blocks = program.execute(
            "SELECT start, stop FROM blocks WHERE function = ? ORDER BY start", (entry,)
        ).fetchall()
        for start, stop in blocks:
            digest.update(f"{start:x}:".encode() + program.read(start, stop - start))
            # What the code refers to: a callee's signature, a name, a string.
            for xref in program.xrefs_within(start, stop):
                digest.update(repr(_seen(analysis, xref)).encode())
        for callee in program.inlined(caller=entry):
            digest.update(repr(program.function_at(callee)).encode())
        return digest.hexdigest()

    def enqueue(self, analysis: Analysis) -> int:
        """Queue the functions whose stored output is missing or out of date."""
        program = analysis.program
        analysis.laid_out.clear()
        known = dict(program.execute("SELECT function, fingerprint FROM decompile_state"))
        queued = 0
        for entry in callee_first(analysis):
            function = program.function_at(entry)
            if function is None or function.thunk:
                continue
            if known.get(entry) != self.fingerprint(analysis, entry):
                queued += self.queued(program, entry)
        program.commit()
        return queued

    @staticmethod
    def queued(program: ProgramDB, entry: int) -> int:
        """Put a function at the end of the queue; 0 for one that is in it already."""
        return program.execute(
            "INSERT OR IGNORE INTO decompile_queue (function) VALUES (?)", (entry,)
        ).rowcount

    def work(
        self, analysis: Analysis, limit: int | None = None, jobs: int = 1
    ) -> Iterator[tuple[int, str | Exception]]:
        """Work through the queue, one function to a transaction.

        A function that fails is recorded with its reason and left behind.
        Stopped at any point, the project holds whole functions only. With
        `jobs` above one, that many processes decompile and this one alone
        writes; the output is the same for any number.
        """
        program = analysis.program
        # How often each function was done over because a callee's signature moved.
        again: dict[int, int] = {}
        done = 0
        longest = longest_block(analysis)
        pool = None
        # What was written before is the caller's, and stays whatever a function does: one
        # that fails takes back its own work only. Workers read the file as it stands, too.
        program.commit()
        if jobs > 1:
            pool = ProcessPoolExecutor(
                jobs,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_start_worker,
                initargs=(str(program.path),),
            )
        # Whether a failure was handed out whose function no collection has yet freed.
        unsettled = False
        try:
            while limit is None or done < limit:
                room = None if limit is None else limit - done
                batch = self._batch(analysis, 1 if pool is None else 4 * jobs, room)
                if not batch:
                    break
                made_from = {entry: self.fingerprint(analysis, entry) for entry in batch}
                waiting = [pool.submit(_work_one, self, entry) for entry in batch] if pool else []
                for index, entry in enumerate(batch):
                    before = program.function_at(entry), program.inlined(caller=entry)
                    result: str | Exception
                    failure: str | None
                    try:
                        if pool is None:
                            result, failure = self.decompile(analysis, entry), None
                        elif isinstance(made := waiting[index].result(), str):
                            result = RuntimeError(made)
                            failure = made
                        else:
                            self.store(analysis, entry, made)
                            result, failure = made.text, None
                    except Exception as error:  # One bad function must not stop the rest.
                        program.rollback()
                        result = error
                        failure = f"{type(error).__name__}: {error}"
                    except BaseException:
                        program.rollback()
                        raise
                    program.execute(
                        "INSERT OR REPLACE INTO decompile_state VALUES (?, ?, ?)",
                        (entry, made_from[entry], failure),
                    )
                    program.execute("DELETE FROM decompile_queue WHERE function = ?", (entry,))
                    for reader in readers_of(analysis, entry, before, longest):
                        # Whoever read what has changed reads it again, a bounded number of times.
                        if again.get(reader, 0) < REDO_LIMIT:
                            # One that still waits for its turn reads what is new then.
                            again[reader] = again.get(reader, 0) + self.queued(program, reader)
                    program.commit()
                    done += 1
                    yield entry, result
                    if pool is not None:
                        continue
                    if failure is not None:
                        # A failure holds, by its traceback, the function it stopped in, until
                        # the caller lets go of it: a loop does as it takes the next result.
                        unsettled = True
                        continue
                    if unsettled:
                        gc.collect()
                        unsettled = False
                    # What is alive now stays for the run: what the run began with, and
                    # what outlived this function's own collection (tables read once,
                    # instructions decoded). Left where it is, every collection of
                    # everything would walk it again, as a large function's is, and a run
                    # would slow down as it went on. The first of these walks all there
                    # is, once; no collection of everything is needed before it, since an
                    # analysis leaves the collector nothing to free.
                    gc.freeze()
        finally:
            gc.unfreeze()
            if pool is not None:
                pool.shutdown(wait=True, cancel_futures=True)

    def _batch(self, analysis: Analysis, most: int, room: int | None) -> list[int]:
        """The functions at the front of the queue that can be done side by side.

        None of them refers to another, so none reads what another's
        decompilation is about to store, and doing them at once gives what
        doing them in turn gives.
        """
        program = analysis.program
        most = most if room is None else min(most, room)
        queued = [
            row[0]
            for row in program.execute(
                "SELECT function FROM decompile_queue ORDER BY position LIMIT ?", (most,)
            )
        ]
        batch: list[int] = []
        for entry in queued:
            if batch and (
                set(batch) & set(_refers_to(analysis, entry))
                or any(entry in _refers_to(analysis, other) for other in batch)
            ):
                break
            batch.append(entry)
        return batch

    def pending(self, analysis: Analysis) -> int:
        (count,) = analysis.program.execute("SELECT count(*) FROM decompile_queue").fetchone()
        return int(count)


# The session of a worker process, opened once when the process starts.
_WORKER: Analysis | None = None


def _start_worker(project: str) -> None:
    global _WORKER
    _WORKER = Analysis(ProgramDB(project))
    # A worker only decompiles: what it starts with is never garbage.
    gc.collect()
    gc.freeze()
    # A worker whose parent was killed has nobody to work for, and would
    # otherwise wait for ever.
    threading.Thread(target=_leave_with_parent, daemon=True).start()


def _leave_with_parent() -> None:
    parent = multiprocessing.parent_process()
    if parent is not None:
        parent.join()
        os._exit(1)


def _work_one(pipeline: PassPipeline, entry: int) -> Made | str:
    """Decompile one function in a worker. A failure comes back as its message."""
    assert _WORKER is not None
    try:
        made: Made | str = pipeline.compute(_WORKER, entry)
    except Exception as error:
        made = f"{type(error).__name__}: {error}"
    if isinstance(made, str):
        # The failure held the function it stopped in, which no collection has seen yet.
        gc.collect()
    # As in `work`: what outlived the function is left out of the collections after it.
    gc.freeze()
    return made


def readers_of(
    analysis: Analysis, entry: int, before: tuple[Function | None, list[int]], longest: int | None
) -> list[int]:
    """The functions to do again now that the one at `entry` is done, which was `before`:
    itself where work of another was found in it, as that one's signature may not have been
    known, and those that read its own signature where that changed."""
    program = analysis.program
    was, held = before
    after = program.function_at(entry)
    again = [entry] if program.inlined(caller=entry) != held else []
    if was and after and was.signature != after.signature:
        again += [*callers_of(analysis, entry, longest), *program.inlined(callee=entry)]
    return again


def _seen(analysis: Analysis, xref: Xref) -> tuple[object, ...]:
    """What the code a reference is made from can tell of what it refers to."""
    program = analysis.program
    # A trampoline's caller reads the signature of where it ends.
    callee = program.function_at(program.call_target(xref.target))
    seen = (
        xref.kind,
        xref.target,
        program.name_at(xref.target),
        callee and (callee.name, callee.signature, callee.noreturn),
    )
    if xref.kind == "data":
        # Where an object begins and ends depends on what other functions reach.
        return (*seen, object_at(analysis, xref.target))
    return seen


def _refers_to(analysis: Analysis, entry: int) -> list[int]:
    """The addresses the function at `entry` refers to."""
    rows = analysis.program.execute(
        "SELECT DISTINCT xrefs.target FROM xrefs JOIN blocks"
        " ON xrefs.source >= blocks.start AND xrefs.source < blocks.stop"
        " WHERE blocks.function = ?",
        (entry,),
    )
    # A call of a trampoline reads what is stored for the function it ends at.
    targets = [target for (target,) in rows]
    targets += [final for t in targets if (final := analysis.program.call_target(t)) != t]
    return targets + analysis.program.inlined(caller=entry)


def longest_block(analysis: Analysis) -> int | None:
    """The size of the program's longest block, or None when it has no blocks."""
    (longest,) = analysis.program.execute("SELECT max(stop - start) FROM blocks").fetchone()
    return longest


def callers_of(analysis: Analysis, entry: int, longest: int | None) -> list[int]:
    """The functions that refer to the one at `entry`, itself included if it does.

    Taking its address counts as much as calling it: both read its signature.
    `longest` is what `longest_block` gives. A block that holds a reference
    starts no further before it than that, so the blocks of each reference are
    looked up by where they start, where trying every block of the program
    against the references made each call as slow as the program is big.
    """
    rows = analysis.program.execute(
        "SELECT DISTINCT blocks.function FROM xrefs CROSS JOIN blocks"
        " ON blocks.start BETWEEN xrefs.source - ? AND xrefs.source"
        " AND xrefs.source < blocks.stop"
        " WHERE xrefs.target = ? OR xrefs.target IN"
        " (SELECT entry FROM trampolines WHERE final = ?) ORDER BY 1",
        (longest, entry, entry),
    )
    return [caller for (caller,) in rows]


def callee_first(analysis: Analysis) -> list[int]:
    """Function addresses ordered so that a function comes after those it calls.

    Functions that call each other in a ring come in address order.
    """
    program = analysis.program
    calls: dict[int, list[int]] = {function.entry: [] for function in program.functions()}
    rows = program.execute(
        "SELECT DISTINCT blocks.function, xrefs.target FROM xrefs JOIN blocks"
        " ON xrefs.source >= blocks.start AND xrefs.source < blocks.stop"
        " WHERE xrefs.kind IN ('call', 'tailcall') ORDER BY 1, 2"
    )
    for caller, callee in rows:
        if caller in calls and callee in calls and caller != callee:
            calls[caller].append(callee)
    order: list[int] = []
    seen: set[int] = set()
    for root in calls:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(calls[root]))]
        while stack:
            entry, callees = stack[-1]
            for callee in callees:
                if callee not in seen:
                    seen.add(callee)
                    stack.append((callee, iter(calls[callee])))
                    break
            else:
                order.append(entry)
                stack.pop()
    return order
