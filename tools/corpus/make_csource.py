#!/usr/bin/env -S uv run
"""Write the trees clang makes of the C fixtures, which the tests read in clang's place.

Clang calls each node by where it lay in its memory, which no two runs agree on. Here each
is called by a number, in the order they are met, so that one source gives one file. A tree
that exists is kept: to replace one, delete it first.
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
from pathlib import Path

from ouroboros.loaders.clang import tree_of

CORPUS = Path(__file__).resolve().parents[2] / "tests" / "corpus"


def numbered(text: str) -> str:
    """The text of a tree with a number for each node's name."""
    numbers: dict[str, str] = {}
    return re.sub(
        r'"0x[0-9a-f]+"',
        lambda found: numbers.setdefault(found[0], f'"{len(numbers) + 1:#x}"'),
        text,
    )


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    for source in [*sorted(CORPUS.glob("src/source/*.c")), CORPUS / "src/obf/mba.c"]:
        made = CORPUS / "csource" / f"{source.stem}.json.gz"
        if made.exists():
            print(f"kept   {made.name}")
            continue
        text = numbered(json.dumps(tree_of(source, "")))
        made.parent.mkdir(exist_ok=True)
        made.write_bytes(gzip.compress(text.encode(), mtime=0))
        print(f"wrote  {made.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
