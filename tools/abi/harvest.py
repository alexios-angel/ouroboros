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
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from lark import Lark, Token, Transformer
from lark.exceptions import LarkError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from ouroboros.analysis.fingerprints import features  # noqa: E402
from ouroboros.analysis.scheduler import Scheduler  # noqa: E402
from ouroboros.analysis.session import Analysis  # noqa: E402
from ouroboros.loaders.common import load_binary  # noqa: E402

GRAMMAR = r"""
    variable: "extern" piece+ ARRAY?
    declaration: "extern" piece+ [bracketed] "(" [parameters] ")"
    bracketed: "(" WORD ")"
    parameters: parameter ("," parameter)* [VARIADIC]
    parameter: piece+ ARRAY?
        | piece+ "(" STAR WORD? ")" "(" [parameters] ")" -> callback
    piece: WORD | STAR

    VARIADIC: "," WS? "..."
    ARRAY: "[" NUMBER? "]"
    STAR: "*"
    WORD: /[A-Za-z_][A-Za-z_0-9]*/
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

    def callback(self, items: list[Any]) -> tuple[str, str]:
        star = next(at for at, item in enumerate(items) if isinstance(item, Token))
        name = items[star + 1] if isinstance(items[star + 1], Token) else ""
        taken, variadic = items[-1] or ([], False)
        types = [kind for kind, _ in taken] + ["..."] * variadic
        returned = _spell([*items[:star], "(*)"]).replace("* (", "*(")
        return f"{returned}({', '.join(types) or 'void'})", name.lstrip("_")

    def parameters(self, items: list[object]) -> tuple[list[tuple[str, str]], bool]:
        variadic = isinstance(items[-1], Token)
        found = [item for item in items if isinstance(item, tuple)]
        return ([] if found == [("void", "")] else found), variadic

    def bracketed(self, items: list[Token]) -> str:
        return str(items[0])

    def variable(self, items: list[str | Token]) -> dict[str, object]:
        *words, last = [str(item) for item in items]
        name, count = (words.pop(), last) if last.endswith("]") else (last, "")
        return {"name": name, "type": _spell(words) + count}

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


_PARSER = Lark(GRAMMAR, start=["declaration", "variable"], parser="earley")


# Words a compiler accepts in a declaration that say nothing of its types.
NOISE = frozenset(
    {"__extension__", "__restrict", "__restrict__", "restrict", "__inline", "__inline__", "inline"}
    | {"_Noreturn", "__const", "__signed__", "__volatile__"}
)


def symbol_of(text: str) -> str:
    """The symbol a declaration gives its function where it is not the function's name:
    `scanf` is `__asm__("" "__isoc99_scanf")`."""
    _, marker, rest = text.partition("__asm__")
    return "".join(rest.partition(")")[0].split('"')[1::2]) if marker else ""


def without_annotations(text: str) -> str:
    """A declaration with its `__attribute__((...))` and `__asm__(...)` parts taken out."""
    for marker in ("__attribute__", "__asm__", "__declspec"):
        while (at := text.find(marker)) >= 0:
            stop = text.find("(", at)
            depth = 0
            while stop < len(text):
                depth += text[stop] == "("
                depth -= text[stop] == ")"
                stop += 1
                if depth == 0:
                    break
            text = f"{text[:at]} {text[stop:]}"
    return " ".join(word for word in text.replace("*", " * ").split() if word not in NOISE)


def declaration(text: str, kind: str = "declaration") -> dict[str, object] | None:
    """One `extern` declaration of a function, or of a `variable`, read; None when it is not
    one this reads."""
    try:
        return _Read().transform(_PARSER.parse(without_annotations(text), start=kind))
    except LarkError:
        return None


def variables_of(statements: list[str]) -> dict[str, dict[str, Any]]:
    """The variables some statements declare, by name."""
    read = [one for text in statements if (one := declaration(text, "variable")) is not None]
    return {str(one.pop("name")): one for one in read}


def statements(preprocessed: str, own: list[str]) -> list[str]:
    """The top-level statements that come from the library's own headers.

    `own` holds pieces of path; a line belongs to the library when the file it
    came from has one of them in its path.
    """
    ours, kept = False, []
    for line in preprocessed.splitlines():
        if line.startswith("#"):
            # A line marker: `# 12 "/usr/include/zlib.h" 1 3 4`.
            path = line.partition('"')[2].partition('"')[0]
            ours = any(piece in path for piece in own)
        elif ours:
            kept.append(line)
    return split_up(" ".join(kept))


def by_header(preprocessed: str, headers: list[str]) -> dict[str, list[str]]:
    """The top-level statements each of `headers` brings: its own, and those of the private
    files it includes."""
    texts: dict[str, list[str]] = {header: [] for header in headers}
    # The files being read, each included by the one before it.
    stack: list[str] = []
    for line in preprocessed.splitlines():
        inner = next((header for header in reversed(stack) if header in texts), None)
        if line.startswith("#"):
            follow(line, stack, headers)
        elif inner is not None:
            texts[inner].append(line)
    return {header: split_up(" ".join(lines)) for header, lines in texts.items()}


def follow(marker: str, stack: list[str], headers: list[str]) -> None:
    """Keeps `stack` up to the line that says which file the text after it is from. One of
    `headers` goes by its name, a private file by its path."""
    _, path, flags = [*marker.split('"'), "", ""][:3]
    named = [header for header in headers if path.endswith(f"/{header}")]
    private = not named or "/bits/" in path
    if "2" in flags.split():
        stack.pop()
    elif "1" in flags.split():
        stack.append(path if private else max(named, key=len))


def split_up(text: str) -> list[str]:
    """The top-level statements of a piece of preprocessed C."""
    found, depth, current = [], 0, ""
    for character in text:
        depth += character in "({"
        depth -= character in ")}"
        if character == ";" and depth == 0:
            found.append(" ".join(current.split()))
            current = ""
        else:
            current += character
    return found


class Compiler:
    """The C compiler, pointed at where the library's headers and archive are."""

    def __init__(self, headers: list[str], prefix: Path | None, defines: list[str]) -> None:
        self.includes = "".join(f"#include <{header}>\n" for header in headers)
        self.flags = [f"-D{define}" for define in defines]
        if prefix is not None:
            self.flags += [f"-I{prefix / 'include'}", f"-L{prefix / 'lib'}"]

    def run(self, *arguments: str, stdin: str | None = None) -> str:
        return subprocess.run(
            ["gcc", *self.flags, *arguments],
            input=stdin,
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def values(self, names: list[str], scratch: Path) -> dict[str, int]:
        """What the compiler says each constant is worth; a name it refuses is left out."""
        if not names:
            return {}
        lines = "".join(f'    printf("{name} %lld\\n", (long long)({name}));\n' for name in names)
        source = f"#include <stdio.h>\n{self.includes}int main(void) {{\n{lines}    return 0;\n}}\n"
        program = scratch / "values"
        try:
            self.run("-w", "-x", "c", "-o", str(program), "-", stdin=source)
        except subprocess.CalledProcessError:
            if len(names) == 1:
                return {}
            # One of them is not a number: find which by halves.
            half = len(names) // 2
            return {**self.values(names[:half], scratch), **self.values(names[half:], scratch)}
        printed = subprocess.run([str(program)], capture_output=True, text=True, check=True).stdout
        return {name: int(value) for name, value in (line.split() for line in printed.splitlines())}


def functions_of(statements: list[str]) -> tuple[dict[str, dict[str, Any]], int]:
    """The functions some statements declare, by name, and how many this does not read."""
    functions, skipped = {}, 0
    for statement in statements:
        statement = statement.removeprefix("__extension__ ")
        plain = not statement.startswith(("extern", "typedef", "static", "struct", "union", "enum"))
        if plain and "(" in statement and "{" not in statement:
            # Many headers leave `extern` out; a declaration is one all the same.
            statement = f"extern {statement}"
        if not statement.startswith("extern") or "(" not in statement:
            continue
        read = declaration(statement)
        if read is None:
            skipped += 1
            continue
        if symbol := symbol_of(statement):
            read["symbols"] = [symbol]
        functions[str(read.pop("name"))] = read
    return functions, skipped


def kinds_of(compiler: Compiler, functions: dict[str, Any], scratch: Path) -> dict[str, str]:
    """What the machine takes each type of `functions` for, the pointers written with a star
    left out: a letter (`i` and `u` a whole number, `f` a floating-point number, `p` an
    address, `s` anything else) and how many bytes."""
    types = {one["returns"] for one in functions.values()}
    types |= {kind for one in functions.values() for kind, _ in one["parameters"]}
    signed = ", ".join(
        f"{kind}: 'i'" for kind in ("char", "signed char", "short", "int", "long", "long long")
    )
    lines = "".join(
        f'    printf("{kind}\\t%c%zu\\n", LETTER({kind}), sizeof({kind}));\n'
        for kind in sorted(types)
        if "*" not in kind and kind != "void"
    )
    source = (
        f"{compiler.includes}#include <stdio.h>\n"
        "#define LETTER(T) (__builtin_classify_type(*(T *)0) == 1 ? _Generic(*(T *)0, "
        f"{signed}, default: 'u') : __builtin_classify_type(*(T *)0) == 5 ? 'p' : "
        "__builtin_classify_type(*(T *)0) == 8 ? 'f' : 's')\n"
        f"int main(void) {{\n{lines}    return 0;\n}}\n"
    )
    program = scratch / "kinds"
    compiler.run("-w", "-x", "c", "-o", str(program), "-", stdin=source)
    printed = subprocess.run([str(program)], capture_output=True, text=True, check=True).stdout
    return dict(line.split("\t") for line in printed.splitlines())


def words_of(text: str) -> list[str]:
    """The identifiers in a piece of C, in the order they appear."""
    spaced = "".join(
        character if character.isalnum() or character == "_" else " " for character in text
    )
    return [word for word in spaced.split() if not word[0].isdigit()]


def constants(
    compiler: Compiler, groups: dict[str, object], own: list[str], scratch: Path
) -> dict[str, dict[str, Any]]:
    """Each group's constants by value. A group is a list of names, or a
    prefix its names share and whether they are bits that combine."""
    defined = [
        line.split()[1]
        for line in compiler.run("-dM", "-E", "-", stdin=compiler.includes).splitlines()
        if len(line.split()) > 2 and "(" not in line.split()[1]
    ]
    declared = words_of(" ".join(statements(compiler.run("-E", "-", stdin=compiler.includes), own)))
    found: dict[str, dict[str, Any]] = {}
    for group, wanted in groups.items():
        if isinstance(wanted, dict):
            prefix = wanted["prefix"]
            names = [
                name for name in dict.fromkeys([*declared, *defined]) if name.startswith(prefix)
            ]
            names = [name for name in names if name not in wanted.get("except", [])]
        else:
            assert isinstance(wanted, list)
            names = wanted
        bits = isinstance(wanted, dict) and bool(wanted.get("bits"))
        values: dict[str, str] = {}
        for name, value in compiler.values(names, scratch).items():
            # The first name of a value is kept; later ones are its aliases.
            if not (bits and value == 0):
                values.setdefault(str(value), name)
        found[group] = {"bits": bits, "values": values}
    return found


def profiles_of(compiler: Compiler, link: list[str], scratch: Path) -> dict[str, dict[str, object]]:
    """A profile of every function of the library, from a build that keeps its names."""
    source = scratch / "whole.c"
    source.write_text(f"{compiler.includes}int main(void) {{ return 0; }}\n")
    binary = scratch / "whole"
    whole = ["-Wl,--whole-archive", "-Wl,-Bstatic", *link, "-Wl,-Bdynamic"]
    compiler.run("-O1", "-o", str(binary), str(source), *whole, "-Wl,--no-whole-archive", "-lm")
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


# The flags under which a library's headers declare more functions, by what is said of a
# function that only they bring.
MORE = {"": [], "gnu": ["-D_GNU_SOURCE"], "checked": ["-O2", "-D_FORTIFY_SOURCE=3"]}


def declared_by(
    compiler: Compiler, headers: list[str]
) -> Iterator[tuple[dict[str, str], list[str]]]:
    """What each header declares under each set of flags, after what is to be said of it: the
    header, and what brings it."""
    for needs, flags in MORE.items():
        text = compiler.run(*flags, "-E", "-", stdin=compiler.includes)
        for header, declared in by_header(text, headers).items():
            yield {"header": header} | ({"needs": needs} if needs else {}), declared


def whole_library(
    compiler: Compiler, hints: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], int]:
    """The functions and the variables of a library of many headers, each with the header a
    program includes for it. A function whose name ends in one of the hints' `without` is left
    out."""
    without = tuple(hints.get("without", ()))
    functions: dict[str, Any] = {}
    variables: dict[str, Any] = {}
    skipped = 0
    for said, declared in declared_by(compiler, hints["headers"]):
        found, unread = functions_of(declared)
        skipped += unread
        keep(functions, {n: read | said for n, read in found.items() if not n.endswith(without)})
        keep(variables, {n: read | said for n, read in variables_of(declared).items()})
    return functions, variables, skipped


def keep(functions: dict[str, Any], found: dict[str, Any]) -> None:
    """Adds what a header declares to `functions`: one of them that is new, or only the
    symbols it goes by. A second name the headers use themselves, such as `__sqrt` or
    `__fgets_alias`, is left out. Other flags can give a name to another function, as they do
    `strerror_r`: the one the linker knows by that name keeps it, and the other goes by its
    symbol, which no header declares."""
    known = found | functions
    for name, read in found.items():
        plain = name.removeprefix("__")
        if plain != name and ("symbols" in read or plain in known):
            continue
        kept = functions.setdefault(name, read)
        new = [one for one in read.get("symbols", ()) if one != name]
        same = kept.get("returns") == read.get("returns")
        if same and new:
            kept["symbols"] = sorted({*kept.get("symbols", ()), *new})
        elif not same and not new:
            (symbol,) = kept.pop("symbols")
            functions |= {symbol: kept | {"needs": "checked"}, name: read}


def harvest(hints: dict[str, Any], prefix: Path | None, headers_only: bool) -> None:
    headers = hints["headers"]
    assert isinstance(headers, list)
    own = hints.get("own") or [f"/{header}" for header in headers]
    assert isinstance(own, list)
    defines = hints.get("defines", [])
    assert isinstance(defines, list)
    compiler = Compiler(headers, prefix, defines)
    out = ROOT / "src" / "ouroboros" / "abi" / "libraries" / f"{hints['library']}.json"
    shapes = json.loads(out.read_text())["profiles"] if out.exists() else {}
    # The analysis below reads every file in that folder; the one being
    # rewritten must not be among them.
    out.unlink(missing_ok=True)

    functions, skipped = functions_of(
        statements(compiler.run("-E", "-", stdin=compiler.includes), own)
    )
    variables: dict[str, Any] = {}
    if hints.get("by_header"):
        functions, variables, skipped = whole_library(compiler, hints)
        compiler.flags.append("-D_GNU_SOURCE")
    with tempfile.TemporaryDirectory() as scratch:
        kinds = kinds_of(compiler, functions, Path(scratch)) if hints.get("by_header") else {}
        groups = hints.get("constants", {})
        assert isinstance(groups, dict)
        valued = constants(compiler, groups, own, Path(scratch))
        if hints.get("profiles", True) and not headers_only:
            link = hints["link"]
            assert isinstance(link, list)
            shapes = profiles_of(compiler, link, Path(scratch))
    described = {
        "library": hints["library"],
        "headers": headers,
        "functions": dict(sorted(functions.items())),
        **({"variables": dict(sorted(variables.items()))} if variables else {}),
        "constants": valued,
        "parameters": hints.get("parameters", {}),
        "types": hints.get("types", {}),
        **({"kinds": kinds} if kinds else {}),
        "profiles": shapes,
    }
    out.write_text(json.dumps(described, indent=1) + "\n")
    print(
        f"{out.relative_to(ROOT)}: {len(functions)} functions, {skipped} declarations not read, "
        f"{sum(len(group['values']) for group in valued.values())} constants, "
        f"{len(shapes)} function profiles"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hints", type=Path, nargs="+", help="hints files, tools/abi/hints/*.toml")
    parser.add_argument("--prefix", type=Path, help="where the library is, if not the system's")
    parser.add_argument("--no-profiles", action="store_true", help="read the headers only")
    args = parser.parse_args()
    for path in args.hints:
        harvest(tomllib.loads(path.read_text()), args.prefix, args.no_profiles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
