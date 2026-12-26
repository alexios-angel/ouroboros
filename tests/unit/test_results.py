"""Results that are none on some way out, in small programs of x86 instructions."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import pytest

from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.dialects.pcode import ConstOp, compute
from ouroboros.loaders.common import load_binary
from ouroboros.passes.pcode.results import only_called, partly_set
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.sleigh.types import OPCODE_NUMBERS

BASE, CALLER = 0x1000, 0x1010
# `if (edi != 0) eax = 5; return;`: nothing is given back where `edi` is 0.
SOMETIMES = "85ff7405b805000000c3"
# The same with the argument given back there: `mov rax, rdi` comes first.
ALWAYS = "4889f885ff7405b805000000c3"
# `if (edi != 0) eax = itself(edi - 1) + 1; return;`, which reads what it gives.
ITSELF = "85ff740b83ef01e8f4ffffff83c001c3"
# `if (w0 != 0) w0 = 5; return;` for AArch64, whose first argument comes where a result goes.
SAME_PLACE = "40000034a0008052c0035fd6"
# `al = edi != 0; return;`, with the rest of `rax` as `mov rax, rsi` left it.
LOW_BYTE = "4889f085ff0f95c0c3"
# What the caller does after its call: `eax = 0`, or `eax += 1`, and `return`.
SETS, READS = "31c0c3", "83c001c3"


OPTIONS: dict[str, str | int] = {
    "language": "x86:LE:64:default",
    "compiler": "gcc",
    "base": BASE,
    "os": "linux",
    "entry": CALLER,
}


@contextmanager
def loaded(
    folder: Path, code: str, name: str = "first", **options: str | int
) -> Generator[Analysis]:
    """A program of the instructions `code`, analysed, with a function `name` at its start."""
    binary = folder / "code.bin"
    binary.write_bytes(bytes.fromhex(code))
    given = OPTIONS | options
    with load_binary(binary, folder / "code.ouro", loader="raw", options=given) as program:
        program.add_entry(BASE, name)
        analysis = Analysis(program)
        try:
            Scheduler(analysis).run()
            yield analysis
        finally:
            analysis.close()


def pair(
    folder: Path, first: str, after: str, name: str = "first"
) -> AbstractContextManager[Analysis]:
    """A program of a function and one that calls it, and then does what `after` says."""
    call = "e8" + (BASE - CALLER - 5 & 0xFFFFFFFF).to_bytes(4, "little").hex()
    return loaded(folder, first.ljust(2 * (CALLER - BASE), "0") + call + after, name)


def headings(analysis: Analysis) -> dict[int, str]:
    """The last text of each function up to its body, with every function done."""
    done = {at: str(text) for at, text in PassPipeline(emitter="c-high").run(analysis)}
    return {at: text.partition("\n{")[0].splitlines()[-1] for at, text in done.items()}


@pytest.mark.parametrize("first", [SOMETIMES, LOW_BYTE])
def test_a_function_that_leaves_something_over_gives_nothing(tmp_path: Path, first: str) -> None:
    with pair(tmp_path, first, SETS) as analysis:
        assert headings(analysis)[BASE].startswith("void first(uint")


@pytest.mark.parametrize("first", [SOMETIMES, LOW_BYTE])
def test_a_result_a_caller_reads_is_given_after_all(tmp_path: Path, first: str) -> None:
    with pair(tmp_path, first, READS) as analysis:
        assert not headings(analysis)[BASE].startswith("void")
        assert analysis.program.result_read(BASE)
        # Nothing is left to do over.
        assert not PassPipeline(emitter="c-high").enqueue(analysis)


@pytest.mark.parametrize(
    ("first", "name"), [(ALWAYS, "first"), (ITSELF, "first"), (SOMETIMES, "main")]
)
def test_other_results_stay(tmp_path: Path, first: str, name: str) -> None:
    with pair(tmp_path, first, SETS, name) as analysis:
        assert not headings(analysis)[BASE].startswith("void")


def test_an_argument_left_where_the_result_goes_is_one(tmp_path: Path) -> None:
    with loaded(tmp_path, SAME_PLACE, language="AARCH64:LE:64:v8A", entry=BASE) as analysis:
        assert not headings(analysis)[BASE].startswith("void")


def test_a_function_whose_address_is_taken_may_have_a_caller_nobody_sees(tmp_path: Path) -> None:
    with pair(tmp_path, SOMETIMES, SETS) as analysis:
        program = analysis.program
        assert only_called(program, BASE, 8)
        program.add_xref(CALLER, BASE, "data")
        assert not only_called(program, BASE, 8) and only_called(program, CALLER, 8)


def test_a_function_whose_address_is_held_in_data_may_too(tmp_path: Path) -> None:
    with pair(tmp_path, SOMETIMES, SETS) as analysis:
        program = analysis.program
        program.add_segment("data", 0x2000, 8, 0, 8, data=BASE.to_bytes(8, "little"))
        assert not only_called(program, BASE, 8) and only_called(program, CALLER, 8)


def test_a_number_made_of_two_halves_is_all_new() -> None:
    low, high, whole = ConstOp.of(1, 4), ConstOp.of(2, 4), ConstOp.of(3, 8)
    upper = compute(OPCODE_NUMBERS["SUBPIECE"], [whole.result, high.result], 4)
    joined, part_set = (
        compute(OPCODE_NUMBERS["PIECE"], [half, low.result], 8)
        for half in (high.result, upper.results[0])
    )
    assert not partly_set(joined.results[0])
    assert partly_set(part_set.results[0])
