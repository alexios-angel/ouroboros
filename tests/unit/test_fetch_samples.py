"""The wide sample list, and the check that decides whether a download is kept."""

from __future__ import annotations

import importlib.util
import re
import tomllib
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]


def fetcher():
    spec = importlib.util.spec_from_file_location("fetch", ROOT / "tools/corpus/fetch_samples.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_file_is_known_by_the_id_git_gives_it() -> None:
    """These two ids are what `git hash-object` prints for the same bytes."""
    blob_id = fetcher().blob_id
    assert blob_id(b"") == "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    assert blob_id(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a"


def test_the_list_names_pinned_plain_programs_only() -> None:
    """A collection's real malware goes by its hash, a wrapped sample by .cart, a driver by .sys."""
    sources = tomllib.loads((ROOT / "tools/corpus/samples.toml").read_text())["source"]
    assert sources
    for source in sources:
        assert re.fullmatch(r"[0-9a-f]{40}", source["commit"]), source["repo"]
        for entry in source["files"]:
            path = PurePosixPath(entry["path"])
            assert re.fullmatch(r"[0-9a-f]{40}", entry["blob"]), path
            assert not path.is_absolute() and ".." not in path.parts, path
            assert not re.fullmatch(r"[0-9a-fA-F]{32,}", path.stem), path
            assert path.suffix not in (".cart", ".sys"), path
