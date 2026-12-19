"""How alike two functions are, seen several ways at once (CLAUDE.md section 17).

One way of looking at a function is easy to blind: packing hides the
operations, a different compiler setting moves the bytes. So a function is
looked at through several views, each view says how alike two functions are
from 0 to 1 and how far that can be trusted, and the answers are added up by
trust. Every result keeps the score and the weight of each view, so a reader
sees why two functions were called alike.

The four views built in need no training and give the same answer on every run:

- `opcode`: the p-code operations in runs of a few, kept as a MinHash sketch.
- `graph`: the control-flow graph, relabelled as the Weisfeiler-Lehman test does.
- `system`: the imports and system calls the function reaches.
- `bytes`: how often each byte value appears, and how random the bytes are.

A result says how alike two things are and why. It is never a verdict on what
a program is.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from hashlib import blake2b, sha256
from itertools import pairwise
from math import fsum, log2
from typing import Any

from ouroboros.analysis.packing import PLAIN, entropy
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_view, registry
from ouroboros.db.program import ProgramDB
from ouroboros.sleigh.types import CONST_SPACE, COPY, OPCODES, RawPcodeOp

# Changing how a sketch is made changes this, so that stored ones are made again.
SKETCH_VERSION = 1
# The lengths of the runs of operations that are compared.
RUNS = (1, 2, 3)
# How many smallest hashes a sketch keeps, and how they are grouped for the index.
SLOTS, BAND = 64, 2
# How many times a run is counted at most, for being rare in its program.
RAREST = 4
# Rounds of relabelling a graph. Each round lets a label see one block further.
ROUNDS = 2
# A function shorter than this in operations, blocks or bytes is shaped like
# many others, so the view that counts them is trusted less.
FEW_OPERATIONS, FEW_BLOCKS, FEW_BYTES = 40, 4, 32
# What is left of the trust in the operations of a file whose code looks packed.
PACKED_TRUST = 0.25
# Bytes say less than operations do, even when nothing is wrong with them.
BYTE_TRUST = 0.5
# How far calls are followed for the imports a function reaches.
DEPTH = 2
# At or above the first score two functions are the same one; at or above the
# second they are the same one, changed.
SAME, ALIKE = 0.95, 0.5
# Below this two functions are not paired, whatever else is true of them.
LEAST = 0.2
# With fewer candidates than this from the index, everything is compared.
FEW_CANDIDATES = 8

_PRIME = (1 << 61) - 1
_EMPTY = 0xFFFFFFFF


def _hash(text: str) -> int:
    """A number for a text that is the same in every process, unlike `hash()`."""
    return int.from_bytes(blake2b(text.encode(), digest_size=8).digest(), "little")


# The multiplier and the offset of each slot's own ordering of the hashes.
_ORDERINGS = [
    (_hash(f"ouroboros.similarity.a{slot}") % (_PRIME - 1) + 1, _hash(f"ouroboros.b{slot}"))
    for slot in range(SLOTS)
]

# The kinds of operation a block keeps whatever the compiler setting: a jump, a
# call, a return, a multiplication or division, floating point. By opcode number.
_LASTING = {
    "j": range(4, 7), "c": range(7, 9), "r": range(10, 11), "m": range(32, 37),
    "f": range(41, 60),
}  # fmt: skip
OPERATION_KIND = {opcode: kind for kind, opcodes in _LASTING.items() for opcode in opcodes}


# The opcode view


def tokens(operations: Iterable[RawPcodeOp]) -> list[str]:
    """Each operation by name, marked when it takes a constant.

    Which register or temporary holds a value differs from one processor and
    one compiler setting to the next, so a value is only told from a constant.
    A copy moves a value and computes nothing, so it is left out.
    """
    return [
        OPCODES.get(op.opcode, "?")
        + ("c" if any(v.space == CONST_SPACE for v in op.inputs) else "")
        for op in operations
        if op.opcode != COPY
    ]


def runs(blocks: Iterable[Sequence[str]]) -> Counter[int]:
    """How often each run of operations appears. A run never crosses from one block to the next."""
    found: Counter[int] = Counter()
    for block in blocks:
        for length in RUNS:
            for at in range(len(block) - length + 1):
                found[_hash(" ".join(block[at : at + length]))] += 1
    return found


def rarity_weight(holders: int, functions: int) -> int:
    """How many times a run counts, from how many of the program's functions hold it."""
    return 1 + min(RAREST - 1, int(log2(max(functions, 1) / max(holders, 1))))


def minhash(weights: Mapping[int, int]) -> tuple[int, ...]:
    """A sketch of fixed size; two sketches agree in about the share of weight they hold alike."""
    lowest = [_EMPTY] * SLOTS
    for item, weight in weights.items():
        for copy in range(weight):
            value = (item + copy * 0x9E3779B97F4A7C15) % _PRIME
            for slot, (times, plus) in enumerate(_ORDERINGS):
                ordered = (times * value + plus) % _PRIME & 0xFFFFFFFF
                if ordered < lowest[slot]:
                    lowest[slot] = ordered
    return tuple(lowest)


def sketch_likeness(ours: Sequence[int], theirs: Sequence[int]) -> float:
    return sum(a == b for a, b in zip(ours, theirs, strict=True)) / len(ours)


# The graph view


def kind_label(operations: Iterable[RawPcodeOp]) -> str:
    """A block's first label: its operation-kind histogram, cut down to what lasts.

    How many loads, stores and additions a block holds changes with every
    compiler setting. Whether it calls, returns, branches, multiplies or
    divides, or computes in floating point does not, so only that is kept.
    """
    return "".join(
        sorted({OPERATION_KIND[op.opcode] for op in operations if op.opcode in OPERATION_KIND})
    )


def graph_labels(first: Sequence[str], edges: Iterable[tuple[int, int]]) -> Counter[str]:
    """The labels of every block after every round, counted.

    A round gives a block a new label from its own and from those of the
    blocks before and after it. Where a block is stored and what number it
    has play no part, so blocks may be reordered freely.
    """
    after: list[list[int]] = [[] for _ in first]
    before: list[list[int]] = [[] for _ in first]
    for source, target in sorted(set(edges)):
        after[source].append(target)
        before[target].append(source)
    labels = [f"{_hash(label):016x}"[:8] for label in first]
    counted = Counter(labels)
    for _ in range(ROUNDS):
        seen = [
            (
                labels[at],
                sorted(labels[n] for n in after[at]),
                sorted(labels[n] for n in before[at]),
            )
            for at in range(len(labels))
        ]
        labels = [f"{_hash(repr(one)):016x}"[:8] for one in seen]
        counted.update(labels)
    return counted


def shared(ours: Mapping[Any, float], theirs: Mapping[Any, float]) -> float:
    """The share of two counted collections that both hold; 1 when both are empty."""
    most = sum(max(ours.get(key, 0), theirs.get(key, 0)) for key in ours.keys() | theirs.keys())
    least = sum(min(count, theirs.get(key, 0)) for key, count in ours.items())
    return least / most if most else 1.0


# The system view


def plain_name(name: str) -> str:
    """An import's name without what a hardened build adds: `__printf_chk` is `printf`."""
    return name.removeprefix("__").removesuffix("_chk") or name


def system_calls(direct: Sequence[str], reached: Iterable[str]) -> list[str]:
    """What a function asks of the system: each name it reaches, and each call followed by the next.

    `direct` holds the calls the function makes itself, in address order.
    """
    names = [plain_name(name) for name in direct]
    pairs = {f"{first}>{second}" for first, second in pairwise(names)}
    return sorted({*names, *map(plain_name, reached)} | pairs)


# The byte view


def byte_counts(data: bytes) -> list[int]:
    counted = Counter(data)
    return [counted.get(value, 0) for value in range(256)]


# Reading one function out of a program


@dataclass(frozen=True, slots=True)
class Lifted:
    """One function: the p-code of each block, the edges between blocks, and its bytes."""

    blocks: tuple[tuple[RawPcodeOp, ...], ...]
    edges: frozenset[tuple[int, int]]
    data: bytes


def _blocks(program: ProgramDB, entry: int) -> list[tuple[int, int]]:
    return program.execute(
        "SELECT start, stop FROM blocks WHERE function = ? ORDER BY start", (entry,)
    ).fetchall()


# Only the function last asked for is kept, so one function is in memory at a time.
@lru_cache(maxsize=1)
def lifted(analysis: Analysis, entry: int) -> Lifted:
    program = analysis.program
    ranges = _blocks(program, entry)
    number = {start: at for at, (start, _) in enumerate(ranges)}
    blocks = []
    edges = set()
    data = b""
    for at, (start, stop) in enumerate(ranges):
        operations: list[RawPcodeOp] = []
        address = start
        while address < stop:
            length, found = analysis.pcode(address)
            operations += found
            address += length
        blocks.append(tuple(operations))
        data += program.read(start, stop - start)
        edges |= {
            (at, number[xref.target])
            for xref in program.xrefs_within(start, stop)
            if xref.kind == "jump" and xref.target in number
        }
        last = program.instruction_containing(stop - 1)
        if last is not None and last.fallthrough and stop in number:
            edges.add((at, number[stop]))
    return Lifted(tuple(blocks), frozenset(edges), data)


def _runs_of(analysis: Analysis, entry: int) -> Counter[int]:
    return runs(tokens(block) for block in lifted(analysis, entry).blocks)


def sketched_functions(program: ProgramDB) -> list[int]:
    """The functions that have code of their own: a thunk only passes control on."""
    return [
        entry
        for (entry,) in program.execute(
            "SELECT entry FROM functions WHERE thunk IS NULL"
            " AND entry IN (SELECT function FROM blocks) ORDER BY entry"
        )
    ]


@lru_cache(maxsize=1)
def rarity(analysis: Analysis) -> tuple[dict[int, int], int]:
    """In how many of the program's functions each run of operations appears."""
    holders: Counter[int] = Counter()
    entries = sketched_functions(analysis.program)
    for entry in entries:
        holders.update(_runs_of(analysis, entry).keys())
    return dict(holders), len(entries)


def direct_calls(analysis: Analysis, entry: int) -> tuple[list[str], list[int]]:
    """The imports and system calls a function makes itself, in order, and its callees."""
    program = analysis.program
    names: list[tuple[int, str]] = []
    callees = []
    for start, stop in _blocks(program, entry):
        for xref in program.xrefs_within(start, stop):
            if xref.kind == "slot":
                name = program.import_at(xref.target)
                names += [(xref.source, name)] if name else []
            elif xref.kind in ("call", "tailcall"):
                callee = program.function_at(xref.target)
                if callee is not None and callee.thunk:
                    names.append((xref.source, callee.thunk))
                elif callee is not None and callee.entry != entry:
                    callees.append(callee.entry)
        for address, service in program.execute(
            "SELECT address, number FROM services WHERE address >= ? AND address < ?", (start, stop)
        ):
            build = program.meta("option.os_build", "")
            known = analysis.abi.syscall_name(service, build) if analysis.abi else None
            names.append((address, f"syscall {known or service}"))
    return [name for _, name in sorted(names)], callees


def reached_calls(analysis: Analysis, entry: int) -> tuple[list[str], set[str]]:
    """A function's own calls of the system, and those of the functions it calls, a few deep."""
    direct, level = direct_calls(analysis, entry)
    reached: set[str] = set()
    seen = {entry}
    for _ in range(DEPTH):
        following = []
        for callee in level:
            if callee not in seen:
                seen.add(callee)
                names, further = direct_calls(analysis, callee)
                reached.update(names)
                following += further
        level = following
    return direct, reached


# The views, as plugins


def _packed(analysis: Analysis) -> bool:
    return analysis.program.meta("packing", PLAIN) != PLAIN


@register_view
class OpcodeView:
    """Runs of p-code operations, the rare ones counted more, as a MinHash sketch."""

    name = "opcode"

    def fingerprint(self, analysis: Analysis, entry: int) -> dict[str, Any]:
        holders, functions = rarity(analysis)
        found = _runs_of(analysis, entry)
        weights = {run: rarity_weight(holders.get(run, 1), functions) for run in found}
        return {
            "sketch": minhash(weights),
            "operations": sum(map(len, lifted(analysis, entry).blocks)),
            "packed": _packed(analysis),
        }

    def compare(self, ours: Any, theirs: Any) -> float:
        return sketch_likeness(ours["sketch"], theirs["sketch"])

    def reliability(self, ours: Any, theirs: Any) -> float:
        fewest = min(ours["operations"], theirs["operations"])
        packed = PACKED_TRUST if ours["packed"] or theirs["packed"] else 1.0
        return min(1.0, fewest / FEW_OPERATIONS) * packed


@register_view
class GraphView:
    """The control-flow graph, as the labels the Weisfeiler-Lehman test gives its blocks."""

    name = "graph"

    def fingerprint(self, analysis: Analysis, entry: int) -> dict[str, Any]:
        function = lifted(analysis, entry)
        labels = graph_labels([kind_label(block) for block in function.blocks], function.edges)
        return {
            "labels": dict(sorted(labels.items())),
            "blocks": len(function.blocks),
            "packed": _packed(analysis),
        }

    def compare(self, ours: Any, theirs: Any) -> float:
        return shared(ours["labels"], theirs["labels"])

    def reliability(self, ours: Any, theirs: Any) -> float:
        fewest = min(ours["blocks"], theirs["blocks"])
        packed = PACKED_TRUST if ours["packed"] or theirs["packed"] else 1.0
        return min(1.0, fewest / FEW_BLOCKS) * packed


@register_view
class SystemView:
    """The imports and system calls a function reaches, and the order it makes its own in."""

    name = "system"

    def fingerprint(self, analysis: Analysis, entry: int) -> dict[str, Any]:
        return {"calls": system_calls(*reached_calls(analysis, entry))}

    def compare(self, ours: Any, theirs: Any) -> float:
        return shared(dict.fromkeys(ours["calls"], 1), dict.fromkeys(theirs["calls"], 1))

    def reliability(self, ours: Any, theirs: Any) -> float:
        # A function that asks nothing of the system says nothing through this view.
        return 1.0 if ours["calls"] and theirs["calls"] else 0.0


@register_view
class ByteView:
    """How often each byte value appears. It needs no disassembly, so packing cannot blind it."""

    name = "bytes"

    def fingerprint(self, analysis: Analysis, entry: int) -> dict[str, Any]:
        data = lifted(analysis, entry).data
        counts = byte_counts(data)
        return {
            "counts": {str(value): count for value, count in enumerate(counts) if count},
            "entropy": round(entropy(Counter(data)), 4),
            "size": len(data),
            "language": str(analysis.program.meta("language")),
        }

    def compare(self, ours: Any, theirs: Any) -> float:
        def share(found: Any) -> dict[str, float]:
            return {value: count / found["size"] for value, count in found["counts"].items()}

        apart = abs(ours["entropy"] - theirs["entropy"]) / 8
        return shared(share(ours), share(theirs)) * (1 - apart)

    def reliability(self, ours: Any, theirs: Any) -> float:
        if ours["language"] != theirs["language"]:
            # Two processors spell the same work with different bytes.
            return 0.0
        return BYTE_TRUST * min(1.0, min(ours["size"], theirs["size"]) / FEW_BYTES)


# Fusion


@dataclass(frozen=True, slots=True)
class Likeness:
    """How alike two functions are, and what each view said and how much it counted."""

    score: float
    scores: dict[str, float]
    weights: dict[str, float]

    def explain(self) -> str:
        return "  ".join(
            f"{view} {self.scores[view]:.2f} x {self.weights[view]:.2f}" for view in self.scores
        )


def fuse(scores: Mapping[str, float], reliabilities: Mapping[str, float]) -> Likeness:
    """Add the views' scores up, each weighted by its share of the trust."""
    total = fsum(reliabilities[view] for view in scores)
    weights = {view: (reliabilities[view] / total if total else 0.0) for view in scores}
    # Divided once at the end, so that views which all say 1 add up to exactly 1.
    score = fsum(scores[view] * reliabilities[view] for view in scores) / total if total else 0.0
    return Likeness(score, dict(scores), weights)


def compare(ours: Mapping[str, Any], theirs: Mapping[str, Any]) -> Likeness:
    """Compare two functions through every view both were fingerprinted by."""
    views = [view for view in registry.all("views") if view.name in ours and view.name in theirs]
    return fuse(
        {view.name: view.compare(ours[view.name], theirs[view.name]) for view in views},
        {view.name: view.reliability(ours[view.name], theirs[view.name]) for view in views},
    )


# Storage


def code_fingerprint(analysis: Analysis, entry: int) -> str:
    """A digest of what a function's sketches are made from."""
    program = analysis.program
    digest = sha256(
        repr((SKETCH_VERSION, registry.names("views"), program.meta("packing"))).encode()
    )
    for start, stop in _blocks(program, entry):
        digest.update(f"{start - entry:x}:".encode() + program.read(start, stop - start))
    digest.update(repr(reached_calls(analysis, entry)[0]).encode())
    return digest.hexdigest()


def sketch_all(analysis: Analysis) -> int:
    """Store the sketches of every function that has none or has changed. Says how many."""
    if analysis.frontend != "machine":
        raise ValueError("functions are compared for machine code only; this is bytecode")
    program = analysis.program
    known = dict(program.execute("SELECT function, fingerprint FROM sketches"))
    entries = sketched_functions(program)
    made = 0
    for entry in entries:
        fingerprint = code_fingerprint(analysis, entry)
        if known.get(entry) == fingerprint:
            continue
        # ponytail: a run's rarity is counted over the program as it is now, and
        # only the changed function is sketched again; sketch everything again
        # if one edit ever moves the rarities enough to matter.
        found = {view.name: view.fingerprint(analysis, entry) for view in registry.all("views")}
        program.execute(
            "INSERT OR REPLACE INTO sketches VALUES (?, ?, ?)",
            (entry, fingerprint, json.dumps(found, separators=(",", ":"))),
        )
        # One function, one transaction: a stopped run keeps what it finished.
        program.commit()
        made += 1
    gone = set(known) - set(entries)
    for entry in sorted(gone):
        program.execute("DELETE FROM sketches WHERE function = ?", (entry,))
    program.commit()
    lifted.cache_clear()
    rarity.cache_clear()
    return made


@dataclass(frozen=True, slots=True)
class Sketched:
    """One stored function: where it is from, its name and its sketches by view."""

    project: str
    entry: int
    name: str
    views: dict[str, Any]


def stored(program: ProgramDB) -> Iterator[Sketched]:
    rows = program.execute(
        "SELECT s.function, f.name, s.data FROM sketches s JOIN functions f"
        " ON f.entry = s.function ORDER BY s.function"
    )
    for entry, name, data in rows:
        yield Sketched(program.path.name, entry, name, json.loads(data))


# Search


def bands(views: Mapping[str, Any]) -> list[tuple[int, ...]]:
    """The bands of a function's opcode sketch that it fills: where each begins, then its
    slots."""
    sketch = views.get("opcode", {}).get("sketch", ())
    return [
        (at, *sketch[at : at + BAND])
        for at in range(0, len(sketch), BAND)
        if _EMPTY not in sketch[at : at + BAND]
    ]


class Index:
    """Finds the functions worth comparing with one, without comparing with all.

    Two functions are candidates when their opcode sketches agree in every
    slot of some band.
    """

    def __init__(self, functions: Iterable[Sketched]) -> None:
        # ponytail: the bands are kept in memory, a few hundred bytes a function;
        # make them a table when a workspace holds millions of functions.
        self.functions = list(functions)
        self._bands: dict[tuple[int, ...], list[int]] = {}
        for at, function in enumerate(self.functions):
            for band in bands(function.views):
                self._bands.setdefault(band, []).append(at)

    def candidates(self, function: Sketched) -> list[Sketched]:
        found = sorted({at for band in bands(function.views) for at in self._bands.get(band, [])})
        if len(found) < FEW_CANDIDATES:
            # The opcode view sees too little here to choose by, so the others must.
            return self.functions
        return [self.functions[at] for at in found]

    def nearest(
        self, function: Sketched, most: int | None = None
    ) -> list[tuple[Likeness, Sketched]]:
        """The functions most like `function`, the most alike first."""
        scored = [
            (compare(function.views, other.views), other) for other in self.candidates(function)
        ]
        scored.sort(key=lambda pair: (-pair[0].score, pair[1].project, pair[1].entry))
        return scored[:most]


# What a function of two compared programs can be, in the order they are counted.
KINDS = ("matched", "changed", "added", "removed")


@dataclass(frozen=True, slots=True)
class Change:
    """One line of a comparison of two programs: `matched`, `changed`, `added` or `removed`."""

    kind: str
    old: Sketched | None
    new: Sketched | None
    likeness: Likeness | None


def diff(old: Iterable[Sketched], new: Iterable[Sketched]) -> list[Change]:
    """Pair the functions of two programs, the most alike first, each used once."""
    olds = list(old)
    index = Index(new)
    scored = [
        (likeness, at, other)
        for at, function in enumerate(olds)
        for likeness, other in index.nearest(function)
        if likeness.score >= LEAST
    ]
    scored.sort(key=lambda found: (-found[0].score, found[1], found[2].entry))
    # Two builds of one source can be far apart. Below `ALIKE` a pair still
    # stands when each is the other's nearest, which chance seldom arranges.
    best_old: dict[int, int] = {}
    best_new: dict[int, int] = {}
    for _, at, other in scored:
        best_old.setdefault(at, other.entry)
        best_new.setdefault(other.entry, at)
    scored = [
        found
        for found in scored
        if found[0].score >= ALIKE
        or (best_old[found[1]] == found[2].entry and best_new[found[2].entry] == found[1])
    ]
    taken: set[int] = set()
    pairs: dict[int, tuple[Likeness, Sketched]] = {}
    # A function that kept its own name is the same function, however far the
    # two builds moved its code apart; the views then say how much it changed.
    names = Counter(f.name for f in index.functions)
    by_name = {f.name: f for f in index.functions if names[f.name] == 1}
    ours = Counter(f.name for f in olds)
    for at, function in enumerate(olds):
        other = by_name.get(function.name)
        made_up = function.name == f"FUN_{function.entry:08x}"
        if other is not None and ours[function.name] == 1 and not made_up:
            pairs[at] = (compare(function.views, other.views), other)
            taken.add(other.entry)
    for likeness, at, other in scored:
        if at not in pairs and other.entry not in taken:
            pairs[at] = (likeness, other)
            taken.add(other.entry)
    changes = [
        Change(
            "matched" if pairs[at][0].score >= SAME else "changed",
            olds[at],
            pairs[at][1],
            pairs[at][0],
        )
        if at in pairs
        else Change("removed", function, None, None)
        for at, function in enumerate(olds)
    ]
    changes += [
        Change("added", None, function, None)
        for function in index.functions
        if function.entry not in taken
    ]
    return changes
