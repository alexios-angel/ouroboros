#!/usr/bin/env -S uv run
"""Print how much of each Windows library the emulator has a model for.

The count is of exported names (the harvested export tables) that a model
answers. It says how wide the models are; how right they are is what
`tests/unit/test_wine_parity.py` measures.
"""

import argparse
import json
from pathlib import Path

import ouroboros.emulation.os.windows
from ouroboros.emulation.os.windows import Windows

EXPORTS = Path(ouroboros.emulation.os.windows.__file__).with_name("win32_exports.json")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top", type=int, default=16, help="how many libraries to list")
    top = parser.parse_args().top
    exports: dict[str, list[str]] = json.loads(EXPORTS.read_text())
    rows = sorted(
        (
            (sum(name in Windows.functions for name in names), len(names), dll)
            for dll, names in exports.items()
        ),
        reverse=True,
    )
    for got, count, dll in rows[:top]:
        print(f"{dll:<14} {got:>4} / {count:<5} {100 * got / count:5.1f}%")
    got, count = sum(row[0] for row in rows), sum(row[1] for row in rows)
    print(f"all {len(rows)} libraries: {got} / {count} = {100 * got / count:.1f}%")


if __name__ == "__main__":
    main()
