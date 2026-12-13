"""What a run leaves for other tools: the bytes it made, a technique summary, STIX indicators."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from pathlib import Path

from ouroboros.emulation.engine import Engine, Event
from ouroboros.emulation.memory import READ, Fault
from ouroboros.emulation.observers import DECODED, INDICATOR, runs

# A run of written bytes shorter than this is a variable, not something made.
SMALLEST = 16
STIX_KINDS = {
    "path": "file:name",
    "address": "ipv4-addr:value",
    "name": "file:name",
    "registry key": "windows-registry-key:key",
}
NAMESPACE = uuid.UUID("7b0f6a54-0a3e-5d0c-9a55-6f75726f0001")


def artefacts(engine: Engine, folder: Path) -> list[dict[str, object]]:
    """Write each run of bytes the program stored outside its stack to `folder`; list them.

    The files are data for a reader and for other tools. They are written
    without the execute bit and nothing runs them.
    """
    stack = engine.memory.region_at(engine.reg_read(engine.analysis.conventions.stack_pointer) or 0)
    ran = {event.address for event in engine.events if event.kind == "ran written memory"}
    decoded = [event.detail for event in engine.events if event.kind == DECODED]
    listed: list[dict[str, object]] = []
    folder.mkdir(parents=True, exist_ok=True)
    for start, length in runs(engine.cpu.written):
        region = engine.memory.region_at(start)
        made = any(start <= address < start + length for address in ran)
        if region is None or region is stack or (length < SMALLEST and not made):
            continue
        try:
            data = engine.memory.read(start, length, READ)
        except Fault:
            continue
        name = f"written-{start:#x}.bin"
        path = folder / name
        path.write_bytes(data)
        path.chmod(0o600)
        listed.append(
            {
                "file": name,
                "address": start,
                "size": length,
                "region": region.name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "stored by": sorted({engine.cpu.written[a] for a in range(start, start + length)}),
                "ran": made,
                "text": [d for d in decoded if start <= int(d.split(":")[0], 16) < start + length],
            }
        )
    (folder / "index.json").write_text(json.dumps(listed, indent=1) + "\n")
    return listed


def techniques(events: list[Event]) -> list[tuple[str, int, str]]:
    """Each ATT&CK technique the events are evidence of: its id, how often, and an example."""
    counts = Counter(event.technique for event in events if event.technique)
    first = {event.technique: f"{event.kind}: {event.detail}" for event in reversed(events)}
    return [(technique, count, first[technique]) for technique, count in sorted(counts.items())]


def stix(events: list[Event]) -> dict[str, object]:
    """The indicators as a STIX 2.1 bundle. Ids are made from the content, so a run repeats."""
    objects = []
    for event in events:
        if event.kind != INDICATOR:
            continue
        kind, _, value = event.detail.partition(": ")
        quoted = value.replace("\\", "\\\\").replace("'", "\\'")
        pattern = f"[{STIX_KINDS.get(kind, 'file:name')} = '{quoted}']"
        objects.append(
            {
                "type": "indicator",
                "spec_version": "2.1",
                "id": f"indicator--{uuid.uuid5(NAMESPACE, pattern)}",
                "pattern_type": "stix",
                "pattern": pattern,
                "description": f"asked for by the program at {event.address:#x} when emulated",
            }
        )
    bundle = uuid.uuid5(NAMESPACE, json.dumps(objects, sort_keys=True))
    return {"type": "bundle", "id": f"bundle--{bundle}", "objects": objects}
