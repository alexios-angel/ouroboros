"""Java methods for the tests, written out as their instructions."""

from __future__ import annotations

from collections.abc import Mapping

from xdsl.dialects import func
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Region

from ouroboros.dialects.bytecode import JvmFlow, JvmInstruction
from ouroboros.passes.bytecode.jvm_blocks import to_branches
from ouroboros.passes.bytecode.stack_values import to_values


def listed(code: str) -> dict[str, list[str]]:
    """The lines of each block by its name."""
    held: dict[str, list[str]] = {}
    name = ""
    for line in filter(None, map(str.strip, code.splitlines())):
        label, starts, rest = line.partition(": ")
        name = label if starts else name
        held.setdefault(name, []).append(rest.strip() if starts else line)
    return held


def lifted(code: str) -> dict[str, Block]:
    """The blocks of a method by their names, as they come out of a class file. Every
    instruction has a line; `name: ` stands before the first one of a block, and
    `-> one, other` after the last where it goes on to others."""
    held = listed(code)
    blocks = {name: Block() for name in held}
    offset = 0
    for name, (*texts, last) in held.items():
        for text in texts:
            blocks[name].add_op(JvmInstruction(text, offset))
            offset += 1
        text, _, ways = last.partition(" -> ")
        to = [blocks[way] for way in ways.split(", ") if way]
        blocks[name].add_op(JvmFlow(text, offset, to))
        offset += 1
    return blocks


def body_of(blocks: Mapping[str, Block]) -> Region:
    region = next(iter(blocks.values())).parent
    assert region is not None
    return region


def followed(code: str) -> dict[str, Block]:
    """The same blocks, once each instruction names the values it takes."""
    blocks = lifted(code)
    made = func.FuncOp("f", ((), ()), Region(list(blocks.values())))
    to_values(ModuleOp([made]), "jvm")
    return blocks


def branched(
    code: str, method: bytes = b"", at: Mapping[int, str] | None = None
) -> tuple[dict[str, Block], dict[Block, Block]]:
    """The same blocks ending in branches, and those that handle an exception, each with the
    one it is gone to from. For a `switch`, the bytes of the `method` have its cases, and the
    blocks are `at` the offsets they go to."""
    blocks = followed(code)
    places = {offset: blocks[name] for offset, name in (at or {}).items()}
    return blocks, to_branches(body_of(blocks), method, places)
