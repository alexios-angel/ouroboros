"""Every operand of every corpus instruction, and of instructions of random bytes and chosen
ones, shows what Ghidra's `getOpObjects` gives, and the instruction prints as Ghidra's
`Instruction.toString` writes it."""

from __future__ import annotations

import gzip
import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from ouroboros.api.ghidra.addresses import Address, AddressSpace
from ouroboros.sleigh.decoder import DecodeError, Decoder, Language
from ouroboros.sleigh.operands import Scalar, instruction_text, operand_objects
from ouroboros.sleigh.specs import psla_path

GOLDEN = Path(__file__).resolve().parents[1] / "corpus" / "golden" / "operands"
LANGUAGES = {"elf-x86_64": "x86:LE:64:default", "elf-aarch64": "AARCH64:LE:64:v8A"}
FILES = sorted(GOLDEN.glob("*.jsonl.gz"))


@cache
def language(language_id: str, from_source: bool) -> tuple[Language, int]:
    """A language, and the context it starts in."""
    lang = Language(language_id, psla_path(language_id, from_source))
    return lang, lang.default_context()


def described(thing: Scalar | int | str) -> list[Any]:
    """`thing` written as `tools/golden/dump_operands.py` writes what Ghidra gives."""
    if isinstance(thing, Scalar):
        return ["s", thing.bits, thing.signed, thing.value]
    if isinstance(thing, int):
        return ["a", thing]
    return ["x" if thing.startswith("<") else "r", thing]


def shown(lang: Language, context: int, want: dict[str, Any]) -> Any:
    """What `ouro` shows of the instruction a golden's line is of: each operand's objects
    and the instruction's text, or why it decodes nothing."""
    try:
        data = bytes.fromhex(want["b"]) + bytes(16)
        decoded = Decoder(lang).decode(data, want["a"], context)
    except DecodeError as error:
        return str(error)
    space = AddressSpace(lang.default_space)
    objects = [[described(thing) for thing in found] for found in operand_objects(lang, decoded)]
    text = instruction_text(lang, decoded, lambda at: "0x" + Address(at, space).toString(False))
    return [objects, text]


# Each language is read twice: from the `.sla` file Ghidra's compiler wrote, and from
# the SLEIGH source compiled here.
@pytest.mark.parametrize("from_source", [False, True], ids=["sla", "source"])
@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name.removesuffix(".jsonl.gz"))
def test_operands_match_ghidra(path: Path, from_source: bool) -> None:
    wrong = []
    total = 0
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            want = json.loads(line)
            # The samples name their language; a corpus program's is its folder's.
            lang, context = language(
                want.get("l") or LANGUAGES[path.name.split(".")[0]], from_source
            )
            total += 1
            if want["o"] is None:
                # Ghidra decodes nothing there; what `ouro` makes of it is the p-code tests'.
                continue
            got = shown(lang, context, want)
            if got != [want["o"], want["t"]]:
                wrong.append(
                    f"{want['a']:#x} {want['b']} {want['t']}\n  want {want['o']}\n  got  {got}"
                )
    assert total > 0
    summary = "\n".join(wrong[:8])
    assert not wrong, f"{len(wrong)} of {total} instructions differ; first:\n{summary}"
