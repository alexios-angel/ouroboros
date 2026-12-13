#!/usr/bin/env -S uv run
"""Fetch the wide sample set into tests/corpus/wide, which git ignores.

samples.toml names each file by repository, commit and the id git gives its bytes. A download
is kept only when its bytes have that id, so what is analysed is exactly what was listed. The
files are written without the execute bit and are never run: `ouro` only reads them. Nothing
fetched is committed, and no gate needs it.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = Path(__file__).with_name("samples.toml")
WIDE = ROOT / "tests/corpus/wide"
LARGEST = 32 << 20


def blob_id(data: bytes) -> str:
    """The id git gives a file with these bytes."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def download(repo: str, commit: str, path: str) -> bytes:
    url = f"https://raw.githubusercontent.com/{repo}/{commit}/{urllib.parse.quote(path)}"
    with urllib.request.urlopen(url, timeout=60) as reply:
        return reply.read(LARGEST + 1)


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    refused = 0
    for source in tomllib.loads(SAMPLES.read_text())["source"]:
        folder = WIDE / source["repo"].rpartition("/")[2]
        for entry in source["files"]:
            target = folder / entry["path"]
            if target.is_file() and blob_id(target.read_bytes()) == entry["blob"]:
                continue
            try:
                data = download(source["repo"], source["commit"], entry["path"])
            except urllib.error.URLError as error:
                print(f"not fetched  {target.relative_to(WIDE)}: {error}")
                refused += 1
                continue
            if blob_id(data) != entry["blob"]:
                print(f"refused      {target.relative_to(WIDE)}: its bytes are not the listed ones")
                refused += 1
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            print(f"{len(data):>12} {target.relative_to(WIDE)}")
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
