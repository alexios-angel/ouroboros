"""Compiled twins of this package's modules: found, and used only while true to them.

`native/` holds Rust that repeats some modules of this package step for step.
`tools/build_native.py` builds it into `build/native/` as the extension module
`_ouro`, and writes beside it the digests of the Rust it was built from and of
the Python it repeats. `twin` hands the module out only while those digests
still hold, so a stale build never answers in place of edited code.

Nothing needs a twin. With nothing built, with `OURO_PURE` set, under another
Python than the one the module was built for, and in the zipapp, `twin` gives
None and the Python answers.
"""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Final

_HERE: Final = Path(__file__).resolve()
PACKAGE: Final = _HERE.parents[1]
# The checkout this package runs from. An installed package and the zipapp have none.
ROOT: Final = _HERE.parents[3] if len(_HERE.parents) > 3 else _HERE.parent
BUILT: Final = ROOT / "build" / "native"
MANIFEST: Final = BUILT / "ouro.json"
_SIMPLIFY: Final = (
    "core/bits.py",
    "passes/pcode/simplify.py",
    "passes/pcode/rules.py",
    "passes/pcode/known_bits.py",
    "passes/pcode/mba.py",
    "passes/pcode/double_prec.py",
    "passes/pcode/dataflow.py",
    "passes/graph/simplify_regions.py",
    "passes/graph/dominance.py",
    "passes/graph/edges.py",
    "passes/graph/cfg_to_scf.py",
    "passes/pcode/flat.py",
    "passes/pcode/rebuild.py",
    "dialects/pcode.py",
    "sleigh/types.py",
)
# The Python each twin repeats, as paths under this package.
_DECODER: Final = (
    "core/bits.py",
    "sleigh/decoder.py",
    "sleigh/language.py",
    "sleigh/types.py",
    "sleigh/image.py",
)
# `heritage` runs `simplify` between its steps, and makes operations of the `high` dialect.
_HERITAGE: Final = (
    "passes/pcode/heritage.py",
    "passes/pcode/ssa.py",
    "passes/pcode/prototype.py",
    "passes/pcode/pairs.py",
    "passes/pcode/reals.py",
    "passes/pcode/lanes.py",
    "passes/pcode/frame.py",
    "dialects/high.py",
    *_SIMPLIFY,
)
TWINS: Final = {
    "decoder": _DECODER,
    "simplify": _SIMPLIFY,
    "heritage": _HERITAGE,
    # Structuring begins with the clean-ups of `simplify`, and makes operations of
    # the dialects of structured control flow.
    "structure": (
        "passes/pcode/structuring.py",
        "passes/graph/loop_guards.py",
        "passes/pcode/tidy_scf.py",
        "dialects/upstream.py",
        *_SIMPLIFY,
    ),
    # Lifting decodes the function's instructions from the program's bytes, and goes
    # on into those steps.
    "lift": (
        "passes/pcode/lift.py",
        "analysis/session.py",
        "sleigh/context.py",
        "db/program.py",
        *_DECODER,
        *_HERITAGE,
    ),
    # The value sets run on the worklist engine and ask the emulator what a
    # computation of numbers comes to.
    "valuesets": (
        "core/bits.py",
        "analysis/vsa.py",
        "analysis/dataflow/engine.py",
        "analysis/dataflow/graph.py",
        "emulation/vm.py",
        "sleigh/types.py",
    ),
}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rust_unchanged(digests: Mapping[str, str]) -> bool:
    """Whether each Rust file a build was made from, by its path under `native/`, is still that.

    One edited file makes a whole build stale: a rebuild is one command.
    """
    return all(digest(ROOT / "native" / part) == was for part, was in digests.items())


@cache
def _module() -> tuple[ModuleType, dict[str, str]] | None:
    """The extension module, with the digests of the Python it was built to repeat."""
    if os.environ.get("OURO_PURE"):
        return None
    try:
        manifest = json.loads(MANIFEST.read_text())
        name: str = manifest["module"]
        # A module built for another Python is not this one's to load.
        if not name.endswith(importlib.machinery.EXTENSION_SUFFIXES[0]):
            return None
        if not rust_unchanged(manifest["rust"]):
            return None
        loader = importlib.machinery.ExtensionFileLoader("_ouro", str(BUILT / name))
        spec = importlib.util.spec_from_loader("_ouro", loader)
        if spec is None:
            return None
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module, dict(manifest["python"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError):
        return None


@cache
def twin(name: str) -> ModuleType | None:
    """The extension module, while it is built and the Python twin `name` repeats is unchanged."""
    found = _module()
    if found is None:
        return None
    module, digests = found
    try:
        if all(digest(PACKAGE / part) == digests[part] for part in TWINS[name]):
            return module
    except (OSError, KeyError):
        pass
    return None


def forget() -> None:
    """Look again at what is built, the next time a twin is asked for."""
    _module.cache_clear()
    twin.cache_clear()
