"""Several programs that work together: which starts which, and what they share.

One project file stays one binary. A workspace is a small JSON file that
lists project files and the links found between them, so a set of programs
can be read as the system it is.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from ouroboros.db.program import ProgramDB
from ouroboros.passes.pcode.shared import IPC, STARTS

VERSION = 1
# How many shared names of one kind are listed for a pair of programs.
MOST = 20


def _base(path: str) -> str:
    """The file name at the end of a path written for either kind of system."""
    return PureWindowsPath(path).name if "\\" in path else PurePosixPath(path).name


@dataclass(slots=True)
class _Program:
    project: str
    binary: str
    starts: set[str]
    ipc: set[str]
    imports: set[str]
    exports: set[str]


def _facts(path: Path) -> _Program:
    with ProgramDB(path) as program:
        found = list(program.findings())
        imports = {name for _, name, _ in program.imports()}
        return _Program(
            str(path),
            _base(str(program.meta("binary", path.stem))),
            {detail for _, kind, detail in found if kind == STARTS},
            {detail for _, kind, detail in found if kind == IPC},
            imports,
            # A stub that only jumps to an import is not something the program offers.
            {f.name for f in program.functions() if not f.thunk} - imports,
        )


def link(projects: list[Path]) -> dict[str, object]:
    """The workspace of `projects`: their names and every link between two of them."""
    facts = [_facts(path) for path in projects]
    links: list[dict[str, object]] = []

    def add(kind: str, one: _Program, other: _Program, names: list[str]) -> None:
        links.append({"kind": kind, "from": one.binary, "to": other.binary, "names": names})

    for one in facts:
        for other in facts:
            if one is other:
                continue
            for started in sorted(one.starts):
                if _base(started) == other.binary:
                    add("starts", one, other, [started])
            met = sorted(one.imports & other.exports)
            if met:
                add("imports from", one, other, met[:MOST])
            shared = sorted(one.ipc & other.ipc)
            if shared and one.project < other.project:
                add("shares", one, other, shared[:MOST])
    return {"version": VERSION, "projects": [fact.project for fact in facts], "links": links}


def write(path: Path, workspace: dict[str, object]) -> None:
    path.write_text(json.dumps(workspace, indent=2) + "\n", encoding="utf-8")


def describe(path: Path) -> list[str]:
    """One line for each link of a workspace file."""
    workspace = json.loads(path.read_text(encoding="utf-8"))
    if workspace.get("version") != VERSION:
        raise ValueError(f"{path}: not a workspace file of version {VERSION}")
    return [
        f"{found['from']} {found['kind']} {found['to']}: {', '.join(found['names'])}"
        for found in workspace["links"]
    ]
