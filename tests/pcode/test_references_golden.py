"""Every instruction of the operand goldens, disassembled alone, has the flow type, the flows
and the references Ghidra gives it."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import pytest
from tests.pcode.test_operands_golden import LANGUAGES, language

from ouroboros.api.references import _Instruction
from ouroboros.sleigh.decoder import DecodeError, Decoder, Language

GOLDEN = Path(__file__).resolve().parents[1] / "corpus" / "golden" / "references"
FILES = sorted(GOLDEN.glob("*.jsonl.gz"))


def worked_out(lang: Language, context: int, want: dict[str, Any]) -> Any:
    """What `ouro` gives for the instruction of a golden line, as the line writes Ghidra's."""
    data = bytes.fromhex(want["b"]) + bytes(16)
    try:
        instruction = _Instruction(lang, Decoder(lang).decode(data, want["a"], context))
    except DecodeError as error:
        return str(error)
    refs = instruction.references()
    return {
        "f": instruction.flow.getName(),
        "w": instruction.flows,
        "r": [[ref.target, ref.type.getName(), ref.operand, ref.primary] for ref in refs],
    }


def decoded(path: Path) -> list[dict[str, Any]]:
    """The lines of a golden where Ghidra decoded an instruction. Where it decoded nothing, the
    operand goldens hold what `ouro` does."""
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        found = [json.loads(line) for line in lines]
    return [want for want in found if want["f"] is not None]


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name.removesuffix(".jsonl.gz"))
def test_references_match_ghidra(path: Path) -> None:
    wanted = decoded(path)
    wrong = []
    for want in wanted:
        lang, context = language(want.get("l") or LANGUAGES[path.name.split(".")[0]], False)
        expected = {key: want[key] for key in ("f", "w", "r")}
        got = worked_out(lang, context, want)
        if got != expected:
            wrong.append(f"{want['a']:#x} {want['b']}\n  want {expected}\n  got  {got}")
    assert wanted
    summary = "\n".join(wrong[:8])
    assert not wrong, f"{len(wrong)} of {len(wanted)} instructions differ; first:\n{summary}"
