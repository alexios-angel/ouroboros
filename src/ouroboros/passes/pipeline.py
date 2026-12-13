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
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import registry
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.lift import lift_function

DEFAULT_PASSES = (
    "heritage",
    "double_prec",
    "mba",
    "known_bits",
    "atomics",
    "system",
    "types",
    "shared",
    "structuring",
    "merge",
)

# Raised whenever the passes change what they produce, so that stored output is redone.
PASS_SET_VERSION = 4
# How many times one run does a function over when signatures it reads keep moving.
REDO_LIMIT = 2


@dataclass(slots=True)
class PassPipeline:
    passes: tuple[str, ...] = DEFAULT_PASSES
    options: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Check the IR after every pass.
    debug: bool = False
    emitter: str = "c"

    @classmethod
    def from_file(cls, path: Path) -> PassPipeline:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
        unknown = data.keys() - {"passes", "options", "debug", "emitter"}
        if unknown:
            raise ValueError(f"{path}: unknown settings {sorted(unknown)}")
        return cls(
            tuple(data.get("passes", DEFAULT_PASSES)),
            dict(data.get("options", {})),
            bool(data.get("debug", False)),
            str(data.get("emitter", "c")),
        )

    def decompile(self, analysis: Analysis, entry: int) -> str:
        """Decompile the function at `entry`, store its text and signature, and return the text."""
        module = lift_function(analysis, entry)
        context = FunctionContext(analysis, entry, self.options)
        for name in self.passes:
            registry.get("passes", name).apply(module, context)
            if self.debug:
                module.verify()
        text = registry.get("emitters", self.emitter).emit(module, context)
        program = analysis.program
        program.store_output(entry, self.emitter, text)
        program.clear_findings(entry)
        for address, kind, detail in context.notes.get("findings", ()):
            program.add_finding(address, kind, detail, entry)
        program.execute("DELETE FROM accesses WHERE function = ?", (entry,))
        for address, size, write, how in context.notes.get("accesses", ()):
            program.execute(
                "INSERT OR REPLACE INTO accesses VALUES (?, ?, ?, ?, ?)",
                (entry, address, size, write, how),
            )
        if "signature" in context.notes:
            program.set_function(entry, signature=json.dumps(context.notes["signature"]))
        del module, context
        gc.collect()
        return text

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
        settings = [PASS_SET_VERSION, self.passes, self.options, self.emitter]
        digest.update(json.dumps(settings, sort_keys=True).encode())
        blocks = program.execute(
            "SELECT start, stop FROM blocks WHERE function = ? ORDER BY start", (entry,)
        ).fetchall()
        for start, stop in blocks:
            digest.update(f"{start:x}:".encode() + program.read(start, stop - start))
            # What the code refers to: a callee's signature, a name, a string.
            for xref in program.xrefs_within(start, stop):
                callee = program.function_at(xref.target)
                seen = (
                    xref.kind,
                    xref.target,
                    program.name_at(xref.target),
                    callee and (callee.name, callee.signature, callee.noreturn),
                )
                digest.update(repr(seen).encode())
        return digest.hexdigest()

    def enqueue(self, analysis: Analysis) -> int:
        """Queue the functions whose stored output is missing or out of date."""
        program = analysis.program
        known = dict(program.execute("SELECT function, fingerprint FROM decompile_state"))
        queued = 0
        for entry in callee_first(analysis):
            function = program.function_at(entry)
            if function is None or function.thunk:
                continue
            if known.get(entry) != self.fingerprint(analysis, entry):
                queued += program.execute(
                    "INSERT OR IGNORE INTO decompile_queue (function) VALUES (?)", (entry,)
                ).rowcount
        program.commit()
        return queued

    def work(
        self, analysis: Analysis, limit: int | None = None
    ) -> Iterator[tuple[int, str | Exception]]:
        """Work through the queue, one function to a transaction.

        A function that fails is recorded with its reason and left behind.
        Stopped at any point, the project holds whole functions only.
        """
        program = analysis.program
        # How often each function was done over because a callee's signature moved.
        again: dict[int, int] = {}
        done = 0
        while limit is None or done < limit:
            row = program.execute(
                "SELECT function FROM decompile_queue ORDER BY position LIMIT 1"
            ).fetchone()
            if row is None:
                break
            (entry,) = row
            before = program.function_at(entry)
            made_from = self.fingerprint(analysis, entry)
            result: str | Exception
            try:
                result = self.decompile(analysis, entry)
            except Exception as error:  # One bad function must not stop the rest.
                program.rollback()
                result = error
            except BaseException:
                program.rollback()
                raise
            failure = (
                f"{type(result).__name__}: {result}" if isinstance(result, Exception) else None
            )
            program.execute(
                "INSERT OR REPLACE INTO decompile_state VALUES (?, ?, ?)",
                (entry, made_from, failure),
            )
            program.execute("DELETE FROM decompile_queue WHERE function = ?", (entry,))
            after = program.function_at(entry)
            if before is not None and after is not None and before.signature != after.signature:
                # Whoever read the old signature reads it again, a bounded number of times.
                for caller in callers_of(analysis, entry):
                    if again.get(caller, 0) < REDO_LIMIT:
                        again[caller] = again.get(caller, 0) + 1
                        program.execute(
                            "INSERT OR IGNORE INTO decompile_queue (function) VALUES (?)",
                            (caller,),
                        )
            program.commit()
            done += 1
            yield entry, result

    def pending(self, analysis: Analysis) -> int:
        (count,) = analysis.program.execute("SELECT count(*) FROM decompile_queue").fetchone()
        return int(count)


def callers_of(analysis: Analysis, entry: int) -> list[int]:
    """The functions that refer to the one at `entry`, itself included if it does.

    Taking its address counts as much as calling it: both read its signature.
    """
    rows = analysis.program.execute(
        "SELECT DISTINCT blocks.function FROM xrefs JOIN blocks"
        " ON xrefs.source >= blocks.start AND xrefs.source < blocks.stop"
        " WHERE xrefs.target = ? ORDER BY 1",
        (entry,),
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
