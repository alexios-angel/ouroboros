"""What the tests share: where the corpus is, how to get one of its binaries analysed,
and how to hold two functions of the decompiler against each other."""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from xdsl.dialects import cf, func
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Region

from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import registry
from ouroboros.db.program import ProgramDB
from ouroboros.dialects.pcode import ConstOp, compute, int_type
from ouroboros.loaders.common import load_binary
from ouroboros.passes import flat
from ouroboros.passes import simplify as simplify_module
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pipeline import DEFAULT_PASSES, PassPipeline
from ouroboros.sleigh.types import OPCODE_NUMBERS

ADD = OPCODE_NUMBERS["INT_ADD"]

CORPUS = Path(__file__).resolve().parent / "corpus"


@contextmanager
def analysed(scratch: Path, binary: Path) -> Iterator[Analysis]:
    """Load `binary` into a project under `scratch` and run the analyzers over it."""
    project = scratch / f"{binary.name}.ouro"
    if not project.exists():
        load_binary(binary, project).close()
    with ProgramDB(project, binary) as program:
        analysis = Analysis(program)
        try:
            Scheduler(analysis).run()
            yield analysis
        finally:
            analysis.close()


def decompile_binaries() -> list[Path]:
    """The corpus binaries whose decompiled C is kept as goldens."""
    found = [
        path
        for folder in (
            "elf-x86_64",
            "obf-x86_64",
            "elf-aarch64",
            "os-elf-x86_64",
            "os-elf-aarch64",
            "mt-elf-x86_64",
            "mt-elf-aarch64",
            "sym-elf-x86_64",
            "sym-elf-aarch64",
            "lib-elf-x86_64",
            "lib-elf-aarch64",
        )
        for path in sorted((CORPUS / folder).iterdir())
        if path.suffix in (".O0", ".O1", ".O2", ".stripped")
    ]
    return found


def golden_c(binary: Path) -> Path:
    return CORPUS / "golden" / "c" / f"{binary.parent.name}.{binary.name}.c"


def golden_names(binary: Path) -> Path:
    """The stored name suggestions for a corpus binary."""
    return CORPUS / "golden" / "names" / f"{binary.parent.name}.{binary.name}.json"


def golden_named(binary: Path) -> Path:
    """The C of a corpus binary with those suggestions applied."""
    return CORPUS / "golden" / "c-named" / f"{binary.parent.name}.{binary.name}.c"


def unchanged(numbers: Sequence[int], rested: bool = False) -> list[int]:
    """The answer that describes a written function exactly as it was written.

    It is made from the numbers alone, as the twin makes its answers, so it also shows
    that the numbers hold all an answer needs.
    """
    read = iter(numbers)
    take = read.__next__
    assert take() == flat.VERSION
    widths = [take() for _ in range(take())]
    for _ in range(take()):
        take(), take()
    blocks: list[tuple[list[int], list[int]]] = []
    wiring: list[tuple[list[int], list[int]]] = []
    values = ops = 0
    for _ in range(take()):
        count = take()
        for _ in range(count):
            take()
        arguments = list(range(values, values + count))
        values += count
        own = []
        for _ in range(take()):
            kind = take()
            operands = [take() for _ in range(take())]
            results = [take() for _ in range(take())]
            values += len(results)
            successors = [take() for _ in range(take())]
            if kind == flat.CONST:
                for _ in range(flat.words_of(widths[results[0]])):
                    take()
            own.append(ops)
            ops += 1
            wiring.append((operands, successors))
        blocks.append((arguments, own))
    answer = [1, int(rested), 0, 0, 0, len(blocks)]
    for number, (arguments, own) in enumerate(blocks):
        answer += [number, len(arguments), *arguments, len(own), *own]
    for operands, successors in wiring:
        answer += [len(operands), *operands, len(successors), *successors]
    # Who reads each value and who leads to each block are in the same order in both.
    return answer + list(read)


def well_linked(region: Region) -> None:
    """Every link of a region agrees with the link that is its other end."""
    read_by: dict[int, Any] = {}

    def walk(read: Any) -> None:
        before, use = None, read.first_use
        while use is not None:
            assert use._prev_use is before and id(use) not in read_by
            read_by[id(use)] = read
            before, use = use, use._next_use

    blocks = list(region.blocks)
    assert region._first_block is blocks[0] and region._last_block is blocks[-1]
    for at, block in enumerate(blocks):
        assert block.parent is region
        assert block._prev_block is (blocks[at - 1] if at else None)
        walk(block)
        for index, argument in enumerate(block._args):
            assert argument.block is block and argument.index == index
            walk(argument)
        ops = list(block.ops)
        assert block._first_op is (ops[0] if ops else None)
        assert block._last_op is (ops[-1] if ops else None)
        for index, op in enumerate(ops):
            assert op.parent is block and op._prev_op is (ops[index - 1] if index else None)
            for result in op.results:
                walk(result)
    slots = 0
    for block in blocks:
        for op in block.ops:
            for read, uses in (
                (op._operands, op._operand_uses),
                (op._successors, op._successor_uses),
            ):
                for index, (what, use) in enumerate(zip(read, uses, strict=True)):
                    assert use._operation is op and use._index == index
                    assert read_by[id(use)] is what
                    slots += 1
    # No list holds a reader that is not an operand or a successor of an operation here.
    assert slots == len(read_by)


def shape_of(module: ModuleOp) -> tuple[str, list[list[tuple[int, int]]]]:
    """A function as printed, and who reads each value and leads to each block, in order.

    Operations are counted, not named, so two functions built apart have one shape exactly
    when a pass that goes by either could not tell them apart.
    """
    region = body_of(module)
    well_linked(region)
    place = {op: at for at, op in enumerate(op for block in region.blocks for op in block.ops)}
    links = []
    for block in region.blocks:
        links.append([(place[use.operation], use.index) for use in block.uses])
        for value in (*block.args, *(result for op in block.ops for result in op.results)):
            links.append([(place[use.operation], use.index) for use in value.uses])
    return str(module), links


def small() -> tuple[ModuleOp, Region]:
    """Three blocks: the first adds five to its argument, doubles the sum for nobody and
    hands the sum to the third, which hands it to the second, which returns it."""
    entry = Block(arg_types=[int_type(4)])
    five = ConstOp.of(5, 4)
    total = compute(ADD, (entry.args[0], five.result), 4)
    double = compute(ADD, (total.result, total.result), 4)
    after = Block(arg_types=[int_type(4)])
    after.add_op(func.ReturnOp(after.args[0]))
    middle = Block(arg_types=[int_type(4)])
    middle.add_op(cf.BranchOp(after, middle.args[0]))
    entry.add_ops([five, total, double, cf.BranchOp(middle, total.result)])
    region = Region([entry, after, middle])
    return ModuleOp([func.FuncOp("f", ((int_type(4),), (int_type(4),)), region)]), region


Around = Callable[[ModuleOp, Region, tuple[str, ...], Callable[[], bool]], bool]
WANTED = (
    ("elf-x86_64/wide.O2", ("main", "mul128", "add128", "muldiv")),
    ("elf-x86_64/basic.O0", ("gcd", "classify", "main")),
    ("obf-x86_64/mba.O1", ("mba_long", "opaque_even", "opaque_square")),
    ("obf-x86_64/flatten.O1", ("flat_gcd", "flat_steps")),
)


def through_the_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, around: Around, whole_corpus: bool = False
) -> None:
    """Decompile functions of four programs, with `around` in place of every `simplify`.

    `around` is given the function, the region, the rule groups that were asked for and a
    call that runs that `simplify`, whichever pass asked. With `whole_corpus` it is every
    function of every program that has a C golden.
    """
    for name in DEFAULT_PASSES:
        registry.get("passes", name)
    whole = simplify_module.simplify
    now: list[ModuleOp] = []

    def watched(region: Region, groups: tuple[str, ...] = (simplify_module.GROUP,)) -> bool:
        return around(now[-1], region, groups, lambda: whole(region, groups))

    for name, held in list(sys.modules.items()):
        if name.startswith("ouroboros.") and getattr(held, "simplify", None) is whole:
            monkeypatch.setattr(held, "simplify", watched)
    programs: Sequence[tuple[Path, Sequence[str] | None]] = [
        (CORPUS / binary, names) for binary, names in WANTED
    ]
    if whole_corpus:
        programs = [(binary, None) for binary in decompile_binaries()]
    for binary, names in programs:
        scratch = tmp_path / f"{binary.parent.name}-{binary.name}"
        scratch.mkdir()
        with analysed(scratch, binary) as analysis:
            if names is None:
                entries = [function.entry for function in analysis.program.functions()]
            else:
                found = [analysis.program.function_named(name) for name in names]
                assert None not in found, (binary, names)
                entries = [function.entry for function in found if function is not None]
            frontend = registry.get("frontends", analysis.frontend)
            # The whole corpus is checked after every pass by the decompile tests.
            pipeline = PassPipeline(debug=not whole_corpus)
            for entry in entries:
                now.append(frontend.lift(analysis, entry))
                pipeline.run_passes(now[-1], FunctionContext(analysis, entry))
