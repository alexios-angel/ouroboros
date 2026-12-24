"""Applies suggested names to decompiled C, and takes them off again.

A suggester only proposes. This module decides: each proposed name is checked
and kept or dropped, and a dropped one changes nothing. Names are put on by
replacing identifiers in the printed text, so the code under them is never
touched, and taking them off gives back the text they were put on.

A proposal belongs to one function and is tied to a hash of that function's
unnamed text. When the function's text changes, its proposals are ignored.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from lark import Lark

from ouroboros.core.grammar import compiled
from ouroboros.db.program import ProgramDB

# Raised whenever the request sent to a suggester, or what is asked of it, changes.
PROMPT_VERSION = 1
SIDECAR_VERSION = 1
# The names the decompiler makes up. The first two are known to every function.
GLOBAL_PREFIXES = ("FUN_", "DAT_")
LOCAL_PREFIXES = ("param_", "local_", "frame_")
COMMENT_LIMIT = 200

_RESERVED_WORDS = (
    "auto break case char const continue default do double else enum extern float for goto"
    " if inline int long register restrict return short signed sizeof static struct switch"
    " typedef union unsigned void volatile while bool true false NULL code"
    " int8_t int16_t int32_t int64_t uint8_t uint16_t uint32_t uint64_t size_t ssize_t"
    " intptr_t uintptr_t ptrdiff_t float32_t float64_t"
)
RESERVED = frozenset(_RESERVED_WORDS.split())

_C_TOKENS = r"""
start: (IDENT | NUMBER | STRING | COMMENT | SPACE | MARK)*
STRING: ESCAPED_STRING
COMMENT: C_COMMENT
SPACE: WS
MARK: ";" | "=" | "(" | ")" | "{" | "}" | "*" | "+" | "," | ">" | "<" | "-" | "!" | "&" | "%"
    | ":" | "|" | "[" | "]" | "/" | "." | "^" | "~" | "?" | "#" | "'" | "\\" | "@" | "$" | "`"
%import common (WS, ESCAPED_STRING, C_COMMENT)
%import ouro.NAME -> IDENT
%import ouro.C_NUMBER -> NUMBER
"""


@cache
def _lexer() -> Lark:
    return compiled(_C_TOKENS, parser=None, lexer="basic")


def tokens(text: str) -> list[tuple[str, str]]:
    """The text as (kind, characters) pieces; joining the characters gives it back."""
    return [(token.type, str(token)) for token in _lexer().lex(text)]


def identifiers(text: str) -> list[str]:
    """Every identifier of the text once, in the order first met."""
    return list(dict.fromkeys(piece for kind, piece in tokens(text) if kind == "IDENT"))


def rename(text: str, names: Mapping[str, str]) -> str:
    """The text with each identifier in `names` replaced. Strings and comments are left."""
    if not names:
        return text
    return "".join(
        names.get(piece, piece) if kind == "IDENT" else piece for kind, piece in tokens(text)
    )


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def is_slot(name: str) -> bool:
    """Whether the decompiler made this name up, so that a better one may replace it."""
    prefix, _, rest = name.partition("_")
    made_up = f"{prefix}_" in GLOBAL_PREFIXES + LOCAL_PREFIXES
    return made_up and rest != "" and all(c in "0123456789abcdef" for c in rest)


def functions(text: str) -> list[str]:
    """The functions of a text, which ends with the one it is of. What was taken out of that
    stands before it, and the structures it uses before the first."""
    *before, last = text.split("\n}\n\n")
    return [*(f"{one}\n}}\n" for one in before), last]


def defined_name(text: str) -> str | None:
    """The name of the function a piece of C defines: the identifier before the first `(`."""
    last = None
    for kind, piece in tokens(functions(text)[-1]):
        if kind == "IDENT":
            last = piece
        elif piece == "(":
            return last
    return None


def request(text: str) -> dict[str, Any]:
    """What a suggester is given for one function. It gets nothing else."""
    found = identifiers(text)
    return {
        "prompt": PROMPT_VERSION,
        "function": defined_name(text),
        "code": text,
        "slots": [name for name in found if is_slot(name)],
        "answer_format": {"names": {"<slot>": "<new name>"}, "comment": "<one line, optional>"},
    }


@dataclass(frozen=True, slots=True)
class Suggestion:
    """One stored answer: which function it is for, what it was made from, and the raw text."""

    function: int
    hash: str
    model: str
    prompt: int
    answer: str


def valid_name(name: object) -> bool:
    return (
        isinstance(name, str)
        and name.isascii()
        and name.isidentifier()
        and name not in RESERVED
        and not is_slot(name)
        and not name.startswith("__")
        and len(name) <= 64
    )


def valid_comment(comment: object) -> bool:
    return (
        isinstance(comment, str)
        and 0 < len(comment) <= COMMENT_LIMIT
        and comment.isprintable()
        and "*/" not in comment
        and "/*" not in comment
        and comment == comment.strip()
    )


@dataclass(slots=True)
class Naming:
    """The names that passed, ready to put on or take off."""

    globals: dict[str, str] = field(default_factory=dict)
    locals: dict[int, dict[str, str]] = field(default_factory=dict)
    comments: dict[int, str] = field(default_factory=dict)
    dropped: list[str] = field(default_factory=list)

    def apply(self, function: int, text: str) -> str:
        named = rename(text, {**self.globals, **self.locals.get(function, {})})
        comment = self.comments.get(function)
        return named if comment is None else f"/* {comment} */\n{named}"

    def strip(self, function: int, text: str) -> str:
        comment = self.comments.get(function)
        if comment is not None:
            text = text.removeprefix(f"/* {comment} */\n")
        back = {new: old for old, new in self.globals.items()}
        back.update({new: old for old, new in self.locals.get(function, {}).items()})
        return rename(text, back)


def decide(texts: Mapping[int, str], suggestions: Iterable[Suggestion]) -> Naming:
    """Check every proposal against the unnamed text of each function.

    A name is kept when its slot exists in the function it was proposed for,
    it is a C identifier that is not a keyword, and nothing in its scope has
    that name already. A function may name itself, the globals it mentions and
    its own parameters and locals. Proposals are taken in function order, so
    the same input always gives the same names.
    """
    naming = Naming()
    present = {entry: set(identifiers(text)) for entry, text in texts.items()}
    own = {entry: defined_name(text) for entry, text in texts.items()}
    taken = set().union(*present.values()) if present else set()
    answers: list[tuple[Suggestion, dict[str, Any]]] = []
    for suggestion in sorted(suggestions, key=lambda s: (s.function, s.model, s.prompt)):
        text = texts.get(suggestion.function)
        if text is None or content_hash(text) != suggestion.hash:
            naming.dropped.append(f"{suggestion.function:#x}: the function has changed")
            continue
        try:
            answer = json.loads(suggestion.answer)
        except ValueError:
            answer = None
        if not isinstance(answer, dict) or not isinstance(answer.get("names", {}), dict):
            naming.dropped.append(f"{suggestion.function:#x}: the answer is not in the format")
            continue
        answers.append((suggestion, answer))

    def refuse(entry: int, slot: object, why: str) -> None:
        naming.dropped.append(f"{entry:#x}: {slot}: {why}")

    # Global names first: a local name must not hide any of them.
    for suggestion, answer in answers:
        entry = suggestion.function
        for slot, new in sorted(answer.get("names", {}).items()):
            if not isinstance(slot, str) or not slot.startswith(GLOBAL_PREFIXES):
                continue
            if slot not in present[entry]:
                refuse(entry, slot, "no such name in this function")
            elif slot.startswith("FUN_") and slot != own[entry]:
                refuse(entry, slot, "a function is named only from its own body")
            elif not valid_name(new):
                refuse(entry, slot, f"{new!r} is not a usable name")
            elif slot in naming.globals or new in taken:
                refuse(entry, slot, f"{new!r} is taken")
            else:
                naming.globals[slot] = new
                taken.add(new)
    for suggestion, answer in answers:
        entry = suggestion.function
        chosen = naming.locals.setdefault(entry, {})
        used = set(present[entry])
        for slot, new in sorted(answer.get("names", {}).items()):
            if not isinstance(slot, str) or slot.startswith(GLOBAL_PREFIXES):
                continue
            if not slot.startswith(LOCAL_PREFIXES) or slot not in present[entry]:
                refuse(entry, slot, "no such name in this function")
            elif not valid_name(new):
                refuse(entry, slot, f"{new!r} is not a usable name")
            elif slot in chosen or new in used or new in taken:
                refuse(entry, slot, f"{new!r} is taken")
            else:
                chosen[slot] = new
                used.add(new)
        comment = answer.get("comment")
        if comment is not None and entry not in naming.comments:
            if valid_comment(comment):
                naming.comments[entry] = comment
            else:
                refuse(entry, "comment", "not one plain line")
    return naming


# Storage.


def store(program: ProgramDB, suggestion: Suggestion) -> None:
    program.execute(
        "INSERT OR REPLACE INTO suggestions VALUES (?, ?, ?, ?, ?)",
        (suggestion.function, suggestion.hash, suggestion.model, suggestion.prompt,
         suggestion.answer),
    )  # fmt: skip


def stored(program: ProgramDB) -> list[Suggestion]:
    rows = program.execute("SELECT * FROM suggestions ORDER BY function, model, prompt")
    return [Suggestion(*row) for row in rows]


def write_sidecar(path: Path, suggestions: Iterable[Suggestion]) -> None:
    """Write the suggestions as JSON, sorted, so the same ones always give the same file."""
    records = [
        {"function": f"{s.function:#x}", "hash": s.hash, "model": s.model, "prompt": s.prompt,
         "answer": s.answer}
        for s in sorted(suggestions, key=lambda s: (s.function, s.model, s.prompt))
    ]  # fmt: skip
    body = {"version": SIDECAR_VERSION, "suggestions": records}
    path.write_text(json.dumps(body, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def read_sidecar(path: Path) -> list[Suggestion]:
    body = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(body, dict) or body.get("version") != SIDECAR_VERSION:
        raise ValueError(f"{path}: not a names file this program reads")
    return [
        Suggestion(int(r["function"], 16), r["hash"], r["model"], int(r["prompt"]), r["answer"])
        for r in body["suggestions"]
    ]
