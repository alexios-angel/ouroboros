"""Whether the compiled module `ouroboros._ouro` or the Python answers.

The module is built from the crates in `crates/` with the package, and is always there.
Some of what it does is written in Python as well, as modules of this package: with
`OURO_PURE` set in the environment those answer, so that a test can ask both the same.
"""

from __future__ import annotations

import os
from types import ModuleType

from ouroboros import _ouro


def twin(name: str) -> ModuleType | None:
    """The compiled module, for the part of it called `name`. None where the Python is to answer."""
    return None if os.environ.get("OURO_PURE") else _ouro
