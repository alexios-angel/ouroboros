"""Runs the analyzers over a work list that lives in the project file.

Each item is an analyzer and an address. Items run in order of the analyzer's
priority, lowest first, then in the order they were queued. The list is on
disk, so memory use does not grow with the program, and a run that is
interrupted picks up where it stopped: work is each item is committed with its removal from
the list, so a run killed at any moment loses that one item at most.
"""

from __future__ import annotations

from collections.abc import Callable

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import registry


class Scheduler:
    __slots__ = ("analysis",)

    def __init__(self, analysis: Analysis) -> None:
        self.analysis = analysis

    def seed(self) -> None:
        """Let each analyzer queue its first items, once in the life of a project."""
        program = self.analysis.program
        for analyzer in sorted(registry.all("analyzers"), key=lambda a: (a.priority, a.name)):
            key = f"seeded.{analyzer.name}"
            # An analyzer is for machine code unless it says which front ends it serves.
            if self.analysis.frontend not in getattr(analyzer, "frontends", ("machine",)):
                continue
            if not program.meta(key):
                analyzer.seed(self.analysis)
                program.set_meta(key, 1)
        program.commit()

    def pending(self) -> int:
        (count,) = self.analysis.program.execute("SELECT count(*) FROM worklist").fetchone()
        return int(count)

    def run(self, limit: int | None = None, stop: Callable[[], bool] | None = None) -> int:
        """Work through the list, or `limit` items of it, or until `stop` says so before an
        item. Returns how many items ran."""
        program = self.analysis.program
        self.seed()
        done = 0
        try:
            while (limit is None or done < limit) and not (stop is not None and stop()):
                row = program.execute(
                    "SELECT id, analyzer, address FROM worklist ORDER BY priority, id LIMIT 1"
                ).fetchone()
                if row is None:
                    break
                ident, name, address = row
                # Removed before it runs, so that the analyzer can queue itself again.
                program.execute("DELETE FROM worklist WHERE id = ?", (ident,))
                registry.get("analyzers", name).run(self.analysis, address)
                done += 1
                program.commit()
        except BaseException:
            program.rollback()
            raise
        program.commit()
        return done
