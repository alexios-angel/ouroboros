"""Reads JavaScript newer than the built-in parser knows, with acorn inside QuickJS.

acorn (MIT) is a JavaScript parser written in JavaScript; its one file is
kept as data beside this package, with its licence. The optional `quickjs-ng`
package runs it. What runs in the engine is the parser: the program being
read is handed to it as text, and is never evaluated. This is the only module
that imports the engine.
"""

from __future__ import annotations

import json
from functools import cache
from importlib.resources import files
from importlib.util import find_spec
from typing import Any

# The engine may use this much memory and this many seconds on one file.
MEMORY = 256 * 1024 * 1024
SECONDS = 30

READ = """(function (text, kind) {
  var tree = acorn.parse(text, {ecmaVersion: "latest", sourceType: kind});
  return JSON.stringify(tree, function (key, value) {
    return typeof value === "bigint" ? value.toString() : value;
  });
})"""


def available() -> bool:
    return find_spec("quickjs") is not None


@cache
def _reader() -> Any:
    import quickjs

    context = quickjs.Context()
    context.set_memory_limit(MEMORY)
    context.set_time_limit(SECONDS)
    context.eval(files("ouroboros").joinpath("loaders", "_acorn", "acorn.js").read_text("utf-8"))
    return context.eval(READ)


def parse(text: str, kind: str) -> dict[str, Any]:
    """The tree of `text` read as a `script` or a `module`; `ValueError` when it is not one."""
    import quickjs

    try:
        tree: dict[str, Any] = json.loads(_reader()(text, kind))
    except quickjs.JSException as error:
        raise ValueError(str(error).splitlines()[0]) from None
    return tree
