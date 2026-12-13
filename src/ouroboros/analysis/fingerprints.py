"""Give a library function its name back from what its code looks like.

A program with a library linked into it and its symbols stripped still holds
the library's code. `abi/libraries/` holds, for each function of a known
library, a profile of the function as one build compiled it. Functions with no
name are compared with those profiles, and several kinds of evidence are
weighed, strongest first:

1. *Exact shape.* The function's p-code with everything linking changes taken
   out: which registers and addresses are used is dropped; the operations,
   their sizes and the small constants (structure offsets, masks, shift
   counts) are kept. Equal shapes mean the same code.
2. *Who it calls.* A function whose callees already have names is the library
   function that calls exactly those.
3. *Who calls it.* A function called by an already named function is one of
   the functions that one calls and that nobody else in the program is yet.
   When it is the only one of them left, that settles it.
4. *Likeness.* How alike two functions are in which operations they use and
   which small constants they hold, for a build that is not the one profiled.
   Only profiles of about the same size that call nothing the function does
   not are compared.

A name is given only when one profile stands clear of every other, and naming
a function gives its neighbours new evidence, so the comparison repeats until
nothing changes. Likeness names a function only together with what its caller
says; by itself it is reported as a lead ("may be") and nothing is renamed. Every name given is
a finding that says what the evidence was; "exact" and "likely" are kept
apart, and nothing here is a verdict (CLAUDE.md section 11 item 8).

The p-code is what the decompiler's IR is lifted from, operation for
operation. It is used here because a function must have its name before the
functions that call it are lifted.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from math import sqrt

from ouroboros.abi.libraries import Profile, interfaces
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_analyzer

LIBRARY_FUNCTION = "library function"
# A short function is shaped like many others, so its shape alone names nothing.
SMALLEST = 40
# Constants below this are kept: they are offsets, masks and counts, not addresses.
SMALL = 0x1000
# How alike a function and a profile must be to be named on likeness alone,
# with the callers' evidence, and by how much the best must lead the next.
ALONE, WITH_CONTEXT, LEAD = 0.92, 0.6, 0.08


@dataclass(frozen=True, slots=True)
class Features:
    """What is kept of one function's code for comparing."""

    shape: str
    size: int
    # How often each p-code operation appears, by its number.
    operations: dict[int, int]
    constants: frozenset[int]
    # The entries of the functions it calls, in address order of the calls.
    calls: tuple[int, ...]


def features(analysis: Analysis, entry: int) -> Features:
    program = analysis.program
    digest = sha256()
    operations: Counter[int] = Counter()
    constants: set[int] = set()
    calls: list[int] = []
    blocks = program.execute(
        "SELECT start, stop FROM blocks WHERE function = ? ORDER BY start", (entry,)
    ).fetchall()
    for start, stop in blocks:
        at = start
        while at < stop:
            length, lifted = analysis.pcode(at)
            for op in lifted:
                digest.update(bytes((op.opcode, op.output.size if op.output else 0)))
                operations[op.opcode] += 1
                for value in op.inputs:
                    if value.space == 0 and value.offset < SMALL:
                        digest.update(b"c" + value.offset.to_bytes(2, "little"))
                        constants.add(value.offset)
                    else:
                        digest.update(bytes((0x76, value.size & 0xFF)))
            at += length
        calls += [
            xref.target
            for xref in program.xrefs_within(start, stop)
            if xref.kind in ("call", "tailcall") and xref.target != entry
        ]
    return Features(
        digest.hexdigest()[:16],
        sum(operations.values()),
        dict(operations),
        frozenset(constants),
        tuple(calls),
    )


def likeness(found: Features, profile: Profile) -> float:
    """From 0 to 1: how alike a function and a profile are in operations and constants."""
    dot = sum(count * profile.operations.get(op, 0) for op, count in found.operations.items())
    norms = sqrt(sum(n * n for n in found.operations.values())) * sqrt(
        sum(n * n for n in profile.operations.values())
    )
    union = found.constants | profile.constants
    shared = len(found.constants & profile.constants) / len(union) if union else 1.0
    return 0.0 if not norms else (dot / norms + shared) / 2


def consistent(found: Features, profile: Profile, called: set[str]) -> bool:
    """Whether a function could be this profile at all: near its size, calling nothing else."""
    return 0.85 <= found.size / max(profile.size, 1) <= 1.18 and called <= set(profile.calls)


def clear_winner(scores: dict[str, float], least: float) -> str | None:
    """The best-scoring name, when it reaches `least` and leads every other by `LEAD`."""
    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    if not ranked or ranked[0][1] < least:
        return None
    if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < LEAD:
        return None
    return ranked[0][0]


@register_analyzer
class Fingerprints:
    """Names functions that have no name and match a known library function."""

    name = "fingerprints"
    # After every analyzer that finds functions or names them some other way.
    priority = 70

    def seed(self, analysis: Analysis) -> None:
        analysis.schedule(self.name, 0)

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        known = interfaces()
        if not known.profiles:
            return
        names = {function.entry: function.name for function in program.functions()}
        unnamed = {entry for entry, name in names.items() if name == f"FUN_{entry:08x}"}
        if not unnamed:
            return
        found = {entry: features(analysis, entry) for entry in sorted(unnamed)}
        by_shape: dict[str, list[Profile]] = {}
        for profile in known.profiles.values():
            by_shape.setdefault(profile.shape, []).append(profile)
        taken = set(names.values())
        callers: dict[int, set[int]] = {}
        for entry in unnamed:
            callers[entry] = {
                row[0]
                for row in program.execute(
                    "SELECT b.function FROM xrefs x JOIN blocks b ON b.start <= x.source "
                    "AND x.source < b.stop WHERE x.target = ? AND x.kind IN ('call', 'tailcall')",
                    (entry,),
                )
            }

        # The features of functions named here, for what they call.
        found_named: dict[int, Features] = {}

        def give(entry: int, profile: Profile, strength: str, evidence: str) -> None:
            program.rename_function(entry, profile.name)
            names[entry] = profile.name
            taken.add(profile.name)
            unnamed.discard(entry)
            found_named[entry] = found[entry]
            program.add_finding(
                entry,
                LIBRARY_FUNCTION,
                f"{profile.library} {profile.name} ({strength}): {evidence}",
            )

        # Equal code, when no other function of the library has the same.
        for entry in sorted(unnamed):
            same = by_shape.get(found[entry].shape, [])
            if len(same) == 1 and found[entry].size >= SMALLEST and same[0].name not in taken:
                give(entry, same[0], "exact", "its code is this build's, operation for operation")

        if not any(name in known.profiles for name in names.values()):
            # Nothing of any known library is here, so likeness alone would be a guess.
            return
        hinted: set[int] = set()
        changed = True
        while changed:
            changed = False
            for entry in sorted(unnamed):
                mine = found[entry]
                free = [p for p in known.profiles.values() if p.name not in taken]
                called = {
                    names[target]
                    for target in mine.calls
                    if target in names and target not in unnamed
                }
                unknown_calls = any(target in unnamed for target in mine.calls)
                # What the callers say: one of the functions a named caller is
                # known to call and that is not in the program under its name yet.
                expected: set[str] | None = None
                # Whether some caller has every other function it calls named.
                last_one = ""
                for caller in sorted(callers[entry]):
                    profile = known.profiles.get(names.get(caller, ""))
                    if profile is None or caller in unnamed:
                        continue
                    wanted = set(profile.calls) - taken
                    expected = wanted if expected is None else expected & wanted
                    if caller in found_named:
                        others = set(found_named[caller].calls) & unnamed
                        if others == {entry} and len(wanted) == 1:
                            last_one = profile.name
                if last_one and expected is not None and len(expected) == 1:
                    (only,) = expected
                    if only not in known.profiles:
                        # The caller calls something the library has no profile of.
                        continue
                    reason = f"the one function {last_one} calls that had no name"
                    give(entry, known.profiles[only], "deduced", reason)
                    changed = True
                    continue
                same = [p for p in free if p.shape == mine.shape]
                if expected is not None:
                    same = [p for p in same if p.name in expected] or same
                agreeing = [p for p in same if unknown_calls or set(p.calls) == called]
                if len(agreeing) == 1:
                    reason = "its code is this build's, and what it calls or is called by tells it"
                    give(entry, agreeing[0], "exact", f"{reason} from the others of that shape")
                    changed = True
                    continue
                if mine.size < SMALLEST:
                    continue
                pool = [
                    p
                    for p in free
                    if (expected is None or p.name in expected) and consistent(mine, p, called)
                ]
                scores = {p.name: likeness(mine, p) for p in pool}
                winner = clear_winner(scores, ALONE if expected is None else WITH_CONTEXT)
                if winner is None:
                    continue
                profile = known.profiles[winner]
                alike = f"{scores[winner]:.2f} alike by its operations and constants"
                if expected is not None:
                    among = "among the functions its caller is known to call"
                    give(entry, profile, "likely", f"{alike}, {among}")
                    changed = True
                elif entry not in hinted:
                    # Likeness with nothing else behind it is a lead for the
                    # reader, not grounds for a name.
                    hinted.add(entry)
                    program.add_finding(
                        entry, LIBRARY_FUNCTION, f"may be {profile.library} {winner}: {alike}"
                    )
