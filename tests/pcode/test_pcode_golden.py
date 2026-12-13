"""Every instruction of every corpus binary lifts to the p-code Ghidra produced."""

from __future__ import annotations

import gzip
import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from ouroboros.sleigh.decoder import DecodeError, Decoder, Language
from ouroboros.sleigh.specs import psla_path
from ouroboros.sleigh.types import LOAD, OPCODES, STORE, Varnode

GOLDEN = Path(__file__).resolve().parents[1] / "corpus" / "golden" / "pcode"
# Which language the binaries of each corpus folder are in.
LANGUAGES = {
    "elf-x86_64": "x86:LE:64:default",
    "obf-x86_64": "x86:LE:64:default",
    "elf-aarch64": "AARCH64:LE:64:v8A",
    "os-elf-x86_64": "x86:LE:64:default",
    "os-elf-aarch64": "AARCH64:LE:64:v8A",
    "os-pe-x86_64": "x86:LE:64:default",
    "env-elf-x86_64": "x86:LE:64:default",
    "env-pe-x86_64": "x86:LE:64:default",
    "mt-elf-x86_64": "x86:LE:64:default",
    "mt-elf-aarch64": "AARCH64:LE:64:v8A",
    "sym-elf-x86_64": "x86:LE:64:default",
    "sym-elf-aarch64": "AARCH64:LE:64:v8A",
    "lib-elf-x86_64": "x86:LE:64:default",
    "lib-elf-aarch64": "AARCH64:LE:64:v8A",
}
FILES = sorted(GOLDEN.glob("*.jsonl.gz"))


@cache
def decoder(language_id: str, from_source: bool) -> tuple[Decoder, int]:
    language = Language(language_id, psla_path(language_id, from_source))
    return Decoder(language), language.default_context()


def lift(dec: Decoder, context: int, address: int, data: bytes) -> list[Any]:
    spaces = dec.language.spaces

    def varnode(vn: Varnode) -> list[Any]:
        return [spaces[vn.space].name, vn.offset, vn.size]

    ops = []
    for op in dec.decode(data + bytes(16), address, context).pcode():
        inputs = [varnode(vn) for vn in op.inputs]
        if op.opcode in (LOAD, STORE):
            inputs[0] = ["space", spaces[op.inputs[0].offset].name, op.inputs[0].size]
        ops.append([OPCODES[op.opcode], None if op.output is None else varnode(op.output), inputs])
    return ops


# Each language is lifted twice: from the `.sla` file Ghidra's compiler wrote, and
# from the SLEIGH source compiled here.
@pytest.mark.parametrize("from_source", [False, True], ids=["sla", "source"])
@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name.removesuffix(".jsonl.gz"))
def test_pcode_matches_ghidra(path: Path, from_source: bool) -> None:
    dec, context = decoder(LANGUAGES[path.name.split(".")[0]], from_source)
    wrong = []
    total = 0
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            want = json.loads(line)
            total += 1
            data = bytes.fromhex(want["b"])
            try:
                got = lift(dec, context, want["a"], data)
            except DecodeError as error:
                got = [str(error)]
            if got != want["p"]:
                wrong.append(
                    f"{want['a']:#x} {want['b']} {want['t']}\n  want {want['p']}\n  got  {got}"
                )
    assert total > 0
    summary = "\n".join(text[:600] for text in wrong[:5])
    assert not wrong, f"{len(wrong)} of {total} instructions differ; first:\n{summary}"
