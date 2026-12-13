"""Finds processor data files and keeps their compiled `.psla` databases.

The data files ship inside the package. A `.psla` is built the first time a
language is used and kept in the user's cache folder, named after a hash of
its inputs so that new data files never meet a stale database.
"""

from __future__ import annotations

import hashlib
import os
import sys
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from ouroboros.sleigh.compile_sla import PSLA_VERSION, compile_language, languages


class UnknownLanguageError(KeyError):
    pass


def data_root() -> Traversable:
    """The folder holding one folder of data files per processor."""
    override = os.environ.get("OURO_SPEC_DIR")
    if override:
        return Path(override)
    packaged = files("ouroboros").joinpath("_specs")
    if packaged.is_dir():
        return packaged
    # A source checkout keeps the files outside the package.
    return Path(__file__).resolve().parents[3] / "vendor" / "ghidra-data"


def cache_dir() -> Path:
    override = os.environ.get("OURO_CACHE_DIR")
    if override:
        return Path(override)
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "ouroboros"


def _processors() -> list[Traversable]:
    return [
        processor
        for processor in sorted(data_root().iterdir(), key=lambda entry: entry.name)
        if processor.is_dir() and processor.joinpath("languages").is_dir()
    ]


def _language_folders() -> list[Traversable]:
    return [processor.joinpath("languages") for processor in _processors()]


def pattern_folder(language_id: str) -> Traversable:
    """The folder of byte patterns that sits beside the language's own folder.

    Inside a zip file a path cannot step up to its parent, so the processor
    folder is found again from the top.
    """
    name = find_language(language_id)[1]
    for processor in _processors():
        if processor.joinpath("languages", name).is_file():
            return processor.joinpath("patterns")
    raise UnknownLanguageError(language_id)


def all_languages() -> list[dict[str, Any]]:
    """Every language of every processor shipped."""
    found = []
    for folder in _language_folders():
        for entry in sorted(folder.iterdir(), key=lambda e: e.name):
            if entry.name.endswith(".ldefs"):
                found.extend(languages(entry))
    return found


def find_language(language_id: str) -> tuple[Traversable, str]:
    """The folder and `.ldefs` file name that define `language_id`."""
    for folder in _language_folders():
        for entry in sorted(folder.iterdir(), key=lambda e: e.name):
            if entry.name.endswith(".ldefs") and any(
                language["id"] == language_id for language in languages(entry)
            ):
                return folder, entry.name
    raise UnknownLanguageError(language_id)


def psla_path(language_id: str, from_source: bool | None = None) -> Path:
    """The compiled database of `language_id`, building it if it is not cached.

    With `from_source` the SLEIGH source is compiled here; otherwise the `.sla`
    file Ghidra's compiler wrote is read. Left out, the environment decides:
    `OURO_SLEIGH=source` asks for the source.
    """
    if from_source is None:
        from_source = os.environ.get("OURO_SLEIGH") == "source"
    folder, ldefs = find_language(language_id)
    language = next(
        entry for entry in languages(folder.joinpath(ldefs)) if entry["id"] == language_id
    )
    digest = hashlib.sha256(f"{PSLA_VERSION}:{language_id}".encode())
    names = [ldefs, language["processorspec"]]
    names += [compiler["spec"] for compiler in language["compilers"]]
    if from_source:
        # Any source file of the folder may be included by the one compiled.
        digest.update(b"source")
        names += sorted(
            entry.name for entry in folder.iterdir() if entry.name.endswith((".slaspec", ".sinc"))
        )
    else:
        names.append(language["slafile"])
    for name in names:
        digest.update(folder.joinpath(name).read_bytes())
    stem = "".join(c if c.isalnum() else "-" for c in language_id)
    target = cache_dir() / f"{stem}-{digest.hexdigest()[:16]}.psla"
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        # Build beside the target and rename, so a reader never sees half a file.
        scratch = target.with_suffix(f".{os.getpid()}.tmp")
        try:
            compile_language(folder, ldefs, language_id, scratch, from_source)
            os.replace(scratch, target)
        finally:
            scratch.unlink(missing_ok=True)
    return target
