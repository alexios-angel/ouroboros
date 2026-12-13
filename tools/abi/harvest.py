#!/usr/bin/env -S uv run
"""Write a library's interface file from the library's own header and archive.

Three things are read, none of them typed in:
- the header, preprocessed by the C compiler, for what each function takes
  and gives back;
- the header's `#define`s, for the value of each named constant;
- a throwaway program with the whole static library linked in and its symbols
  kept, for the shape of each function's code (`analysis/fingerprints.py`).

The hints file says only what a header cannot: which constants form a group
and which parameter name takes which group. The result goes to
`src/ouroboros/abi/libraries/<library>.json`. The header, the archive and the
throwaway program are not committed.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from lark import Lark, Token, Transformer

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from ouroboros.analysis.fingerprints import features  # noqa: E402
from ouroboros.analysis.scheduler import Scheduler  # noqa: E402
from ouroboros.analysis.session import Analysis  # noqa: E402
from ouroboros.loaders.common import load_binary  # noqa: E402

GRAMMAR = r"""
    declaration: "extern" piece+ "(" [parameters] ")" attribute*
    parameters: parameter ("," parameter)* [VARIADIC]
    parameter: piece+ ARRAY?
    piece: WORD | STAR
    attribute: "__attribute__" "(" "(" anything* ")" ")"
    anything: WORD | STAR | NUMBER | "," | "(" anything* ")"

    VARIADIC: "," WS? "..."
    ARRAY: "[" "]"
    STAR: "*"
    WORD: /(?!__attribute__\b)[A-Za-z_][A-Za-z_0-9]*/
    NUMBER: /[0-9]+/
    %import common.WS
    %ignore WS
"""
# Words that end a type and so cannot be a parameter's name.
TYPE_WORDS = frozenset(
    [
        "void",
        "char",
        "short",
        "int",
        "long",
        "float",
        "double",
        "signed",
        "unsigned",
        "const",
        "volatile",
        "restrict",
    ]
)
# What the compiler and linker add to any program: not the library's.
STARTUP = frozenset(
    [
        "entry",
        "_start",
        "main",
        "_init",
        "_fini",
        "frame_dummy",
        "register_tm_clones",
        "deregister_tm_clones",
    ]
)


class _Read(Transformer[Token, dict[str, object]]):
    def piece(self, items: list[Token]) -> str:
        return str(items[0])

    def parameter(self, items: list[str | Token]) -> tuple[str, str]:
        words = [
            str(item) for item in items if not (isinstance(item, Token) and item.type == "ARRAY")
        ]
        array = len(words) != len(items)
        named = len(words) > 1 and words[-1] != "*" and words[-1] not in TYPE_WORDS
        name = words.pop() if named else ""
        return _spell([*words, *(["*"] if array else [])]), name.lstrip("_")

    def parameters(self, items: list[object]) -> tuple[list[tuple[str, str]], bool]:
        variadic = isinstance(items[-1], Token)
        found = [item for item in items if isinstance(item, tuple)]
        return ([] if found == [("void", "")] else found), variadic

    def attribute(self, items: list[object]) -> None:
        return None

    def anything(self, items: list[object]) -> None:
        return None

    def declaration(self, items: list[object]) -> dict[str, object]:
        words = [item for item in items if isinstance(item, str)]
        parameters, variadic = next((i for i in items if isinstance(i, tuple)), ([], False))
        return {
            "name": words[-1],
            "returns": _spell(words[:-1]),
            "parameters": [list(parameter) for parameter in parameters],
            "variadic": variadic,
        }


def _spell(words: list[str]) -> str:
    """A type as C writes it: `const char *`."""
    return " ".join(words).replace("* *", "**")


_PARSER = Lark(GRAMMAR, start="declaration", parser="earley")


def declaration(text: str) -> dict[str, object] | None:
    """One `extern` function declaration, read; None when it is not one this reads."""
    try:
        return _Read().transform(_PARSER.parse(text))
    except Exception:
        return None


def statements(preprocessed: str, header: str) -> list[str]:
    """The top-level statements that come from `header` itself, not from what it includes."""
    ours, kept = False, []
    for line in preprocessed.splitlines():
        if line.startswith("#"):
            # A line marker: `# 12 "/usr/include/zlib.h" 1 3 4`.
            ours = line.partition('"')[2].partition('"')[0].endswith("/" + header)
        elif ours:
            kept.append(line)
    found, depth, current = [], 0, ""
    for character in " ".join(kept):
        depth += character in "({"
        depth -= character in ")}"
        if character == ";" and depth == 0:
            found.append(" ".join(current.split()))
            current = ""
        else:
            current += character
    return found


def compiler(*arguments: str, stdin: str | None = None) -> str:
    return subprocess.run(
        ["gcc", *arguments], input=stdin, capture_output=True, text=True, check=True
    ).stdout


def constants(header: str, groups: dict[str, list[str]]) -> dict[str, dict[str, str]]:
    """Each group's constants by value, with the values the header defines."""
    defined = {}
    for line in compiler("-dM", "-E", "-", stdin=f"#include <{header}>\n").splitlines():
        _, name, *value = line.split(None, 2)
        defined[name] = value[0] if value else ""
    return {
        group: {str(int(defined[name].strip("()"), 0)): name for name in names}
        for group, names in groups.items()
    }


def profiles_of(header: str, link: list[str], scratch: Path) -> dict[str, dict[str, object]]:
    """A profile of every function of the library, from a build that keeps its names."""
    source = scratch / "whole.c"
    source.write_text(f"#include <{header}>\nint main(void) {{ return 0; }}\n")
    binary = scratch / "whole"
    whole = [
        "-Wl,--whole-archive",
        "-Wl,-Bstatic",
        *link,
        "-Wl,-Bdynamic",
        "-Wl,--no-whole-archive",
    ]
    compiler("-O1", "-o", str(binary), str(source), *whole)
    profiles: dict[str, dict[str, object]] = {}
    with load_binary(binary, scratch / "whole.ouro") as program:
        analysis = Analysis(program)
        try:
            Scheduler(analysis).run()
            names = {function.entry: function.name for function in program.functions()}
            for entry, name in sorted(names.items()):
                if name in STARTUP or name.startswith(("FUN_", "__")) or not name.isidentifier():
                    continue
                seen = features(analysis, entry)
                profiles[name] = {
                    "shape": seen.shape,
                    "size": seen.size,
                    "operations": dict(sorted(seen.operations.items())),
                    "constants": sorted(seen.constants),
                    "calls": [names[target] for target in seen.calls if target in names],
                }
        finally:
            analysis.close()
    return dict(sorted(profiles.items()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hints", type=Path, help="the library's hints file, tools/abi/hints/*.toml")
    parser.add_argument("--no-fingerprints", action="store_true", help="read the header only")
    args = parser.parse_args()
    hints = tomllib.loads(args.hints.read_text())
    header = hints["header"]

    text = compiler("-E", "-", stdin=f"#include <{header}>\n")
    functions, skipped = {}, 0
    for statement in statements(text, header):
        if not statement.startswith("extern") or "(" not in statement:
            continue
        read = declaration(statement)
        if read is None:
            skipped += 1
            continue
        functions[str(read.pop("name"))] = read
    out = ROOT / "src" / "ouroboros" / "abi" / "libraries" / f"{hints['library']}.json"
    # The analysis below reads every file in that folder; the one being
    # rewritten must not be among them.
    out.unlink(missing_ok=True)
    shapes: dict[str, dict[str, object]] = {}
    if not args.no_fingerprints:
        with tempfile.TemporaryDirectory() as scratch:
            shapes = profiles_of(header, hints["link"], Path(scratch))
    described = {
        "library": hints["library"],
        "header": header,
        "functions": dict(sorted(functions.items())),
        "constants": constants(header, hints["constants"]),
        "parameters": hints["parameters"],
        "profiles": shapes,
    }
    out.write_text(json.dumps(described, indent=1) + "\n")
    print(
        f"{out.relative_to(ROOT)}: {len(functions)} functions, {skipped} declarations not read, "
        f"{len(shapes)} function profiles"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
