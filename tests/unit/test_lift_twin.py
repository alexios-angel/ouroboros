"""The compiled lifter against the Python's: every function as decoded, number for number.

`Heritage.begin` has the twin lift a function from the bytes of its blocks and go on
through every step of the pass. Here the twin is stopped before those steps, and must
have written what `lift_function` builds and `flat.write` writes of it; at each later
stop it must give what the compiled steps give for that. It must also ask the program
what the Python asks, in the Python's order.

Functions put together by hand, from a few bytes and the facts about them, stand for
what no function of the corpus does.

These tests need `tools/build_native.py` to have been run; without a build they are
skipped, and the Python is what every other test uses.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from tests.support import LEFT_TO_PYTHON, TRIM, corpus_functions, left_to_python, shape_of
from xdsl.dialects.builtin import IntAttr, ModuleOp
from xdsl.ir import Block, Operation

from ouroboros.analysis.session import Analysis
from ouroboros.core import native
from ouroboros.core.registry import registry
from ouroboros.dialects.pcode import (
    AT,
    BranchIndOp,
    BranchOp,
    CallIndOp,
    CallOp,
    CallOtherOp,
    CBranchOp,
    ConstOp,
    LoadOp,
    ReadOp,
    ReturnOp,
    StoreOp,
    WriteOp,
    int_type,
)
from ouroboros.emulation.vm import evaluate
from ouroboros.loaders.common import load_binary
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.frontends import Machine
from ouroboros.passes.pcode import flat, heritage, simplify
from ouroboros.passes.pcode.lift import Facts, lift_function
from ouroboros.passes.pcode.prototype import Calls
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.sleigh.context import ContextDatabase
from ouroboros.sleigh.decoder import DecodeError
from ouroboros.sleigh.types import CBRANCH, CONST_SPACE, COPY, RawPcodeOp, Varnode

pytestmark = pytest.mark.skipif(
    native.twin("lift") is None, reason="the compiled lifter is not built"
)

X86_64, X86_32, AARCH64 = "x86:LE:64:default", "x86:LE:32:default", "AARCH64:LE:64:v8A"
# Where a program put together by hand lies, and where its one function starts.
BASE = 0x1000
# The twin stopped before its first step, and after each.
STOPS = range(heritage.EVERY_STEP + 1)
# What lifting asks of a program besides its instructions.
QUESTIONS = ("callee", "no_return", "jumps", "userop")
# `ret`, and `mov rax, rbx` before it: a function with nothing to it.
RET = "c3"
PLAIN = "4889d8" + RET
# `ret` on AArch64.
RET_A64 = "c0035fd6"

Heard = list[tuple[Any, ...]]


def twin() -> Any:
    compiled = native.twin("lift")
    assert compiled is not None
    return compiled


def listen(monkeypatch: pytest.MonkeyPatch) -> Heard:
    """Have every question lifting asks of a program noted, with its answer."""
    heard: Heard = []

    def noting(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def asked(self: Facts, *arguments: Any) -> Any:
            answer = real(self, *arguments)
            heard.append((name, *arguments, answer))
            return answer

        return asked

    for name in QUESTIONS:
        monkeypatch.setattr(Facts, name, noting(name, getattr(Facts, name)))
    return heard


def lifted_by_both(analysis: Analysis, entry: int, heard: Heard | None = None) -> ModuleOp:
    """The function at `entry` as the Python lifts it, which the twin must lift the same.

    The twin is held against it as decoded and, after that, against what the compiled
    steps make of it at each stop. With `heard`, it must ask what the Python asked.
    """
    told = heritage.told_of(analysis.language, analysis.conventions)
    assert told is not None
    listened: Heard = [] if heard is None else heard
    listened.clear()
    module = lift_function(analysis, entry)
    by_python = list(listened)
    written = flat.write(body_of(module), told.spaces).numbers
    calls = heritage._NumberedCalls(Calls(analysis.program))
    for upto in STOPS:
        after = twin().heritage(written, told, calls, entry, upto, evaluate)
        # Stopped before the first step, the function is as it was decoded.
        assert upto or after == (False, written, None, None)
        listened.clear()
        # Where the compiled steps leave a function, so does the twin that lifts it.
        expected = None if isinstance(after, str) else after
        assert heritage.lift_by_twin(analysis, entry, upto) == expected, (hex(entry), upto)
        assert listened == by_python, (hex(entry), upto)
    return module


def printed(analysis: Analysis, entry: int) -> str:
    """What the pipeline prints for the function at `entry`, or what stopped it."""
    try:
        return PassPipeline().compute(analysis, entry).text
    except Exception as why:
        return f"{type(why).__name__}: {why}"


def printed_the_same(analysis: Analysis, entry: int, monkeypatch: pytest.MonkeyPatch) -> str:
    """Decompile the function with the twin lifting it and with the Python: one text."""
    described, left, faults = twin().lift_counts()
    by_twin = printed(analysis, entry)
    leaves = left_to_python(analysis, entry)
    assert twin().lift_counts() == (described + (not leaves), left + leaves, faults)
    with monkeypatch.context() as patch:
        patch.setattr(heritage, "lift_by_twin", lambda *_, **__: None)
        assert printed(analysis, entry) == by_twin
    return by_twin


def test_the_twin_lifts_what_the_python_lifts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    heard = listen(monkeypatch)
    described, left, faults = twin().lift_counts()
    met: Counter[str] = Counter()
    for analysis, entry in corpus_functions(tmp_path, whole_corpus=True):
        module = lifted_by_both(analysis, entry, heard)
        met["functions"] += 1
        met["functions left to the Python"] += left_to_python(analysis, entry)
        for held in {type(op) for op in body_of(module).walk()}:
            met[held.__name__] += 1
        for name, *arguments, answer in heard:
            if name == "callee":
                met["a call of the function it names"] += answer == arguments[0]
            elif name == "no_return":
                direct = "computed" if arguments[1] is None else "direct"
                met[f"a {direct} call that {'never comes' if answer else 'comes'} back"] += 1
            elif name == "jumps":
                met[f"a computed jump that leads {'somewhere known' if answer else 'away'}"] += 1
            else:
                kind = "a name" if isinstance(answer, str) else "a service"
                met[f"{kind} {'with' if arguments[2] else 'without'} a result"] += 1
    assert met["functions"] >= 600, met
    # What the corpus is a witness for. The functions made by hand below are for the rest.
    for what in (
        *(held.__name__ for held in (BranchIndOp, CallIndOp, CallOp, CallOtherOp, CBranchOp)),
        *(held.__name__ for held in (LoadOp, StoreOp, ReturnOp)),
        "a call of the function it names",
        "a direct call that comes back",
        "a direct call that never comes back",
        "a computed call that comes back",
        "a computed jump that leads somewhere known",
        "a computed jump that leads away",
        "a name with a result",
        "a name without a result",
        "a service without a result",
    ):
        assert met[what], (what, met)
    # The twin lifted every one of them itself, at every stop, but for those it leaves to
    # the Python, from the step that finds them on.
    left += LEFT_TO_PYTHON * (len(STOPS) - TRIM)
    runs = met["functions"] * len(STOPS) - LEFT_TO_PYTHON * (len(STOPS) - TRIM)
    assert met["functions left to the Python"] == LEFT_TO_PYTHON
    assert twin().lift_counts() == (described + runs, left, faults)


def test_the_pipeline_begins_with_the_twin_and_prints_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifted: list[int] = []
    by_python = Machine.lift

    def lift(self: Machine, analysis: Analysis, entry: int) -> ModuleOp:
        lifted.append(entry)
        return by_python(self, analysis, entry)

    monkeypatch.setattr(Machine, "lift", lift)
    functions = 0
    left = 0
    for analysis, entry in corpus_functions(tmp_path):
        lifted.clear()
        printed_the_same(analysis, entry, monkeypatch)
        # The front end lifted the function only where the twin was kept from it, or had
        # left it.
        assert lifted == [entry] * (1 + left_to_python(analysis, entry))
        left += left_to_python(analysis, entry)
        functions += 1
    assert functions >= 10 and left == 4


@contextmanager
def by_hand(
    folder: Path,
    code: str,
    blocks: Sequence[tuple[int, int]] = (),
    *,
    language: str = X86_64,
    base: int = BASE,
) -> Generator[Analysis]:
    """A program of the bytes `code` at `base`, with one function that starts there.

    `blocks` are the function's, as distances from `base`. Left out, the code is one block.
    """
    data = bytes.fromhex(code)
    folder.mkdir()
    binary = folder / "code.bin"
    binary.write_bytes(data)
    options: dict[str, str | int] = {"language": language, "base": base, "os": "linux"}
    with load_binary(binary, folder / "code.ouro", loader="raw", options=options) as program:
        program.add_function(base)
        for start, stop in blocks or [(0, len(data))]:
            row = (base + start, base + stop, base)
            program.execute("INSERT INTO blocks VALUES (?, ?, ?)", row)
        analysis = Analysis(program)
        try:
            yield analysis
        finally:
            analysis.close()


def operations(module: ModuleOp, held: type[Operation]) -> list[Any]:
    return [op for op in body_of(module).walk() if isinstance(op, held)]


def address_of(op: Operation) -> int | None:
    """The address of the instruction `op` came from, where it says."""
    noted = op.attributes.get(AT)
    return noted.data if isinstance(noted, IntAttr) else None


def noted_at(ops: Iterable[Operation]) -> set[int]:
    """The addresses of the instructions that `ops` came from."""
    return {address for op in ops if (address := address_of(op)) is not None}


def test_a_conditional_jump_out_of_the_function_is_a_call_in_a_block_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `jz` to an address the function has no block at, then `ret`.
    with by_hand(tmp_path / "p", "7410" + RET, [(0, 2), (2, 3)]) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        (split,) = operations(module, CBranchOp)
        taken, otherwise = split.successors
        assert [type(op) for op in taken.ops] == [CallOp, ReturnOp]
        assert taken.first_op.properties["target"].data == BASE + 0x12
        assert isinstance(otherwise.last_op, ReturnOp) and otherwise is not taken
        printed_the_same(analysis, BASE, monkeypatch)


# `cmpxchg byte ptr [rax], bl`, whose p-code jumps past its own last operation, and
# `getsec`, whose p-code does so on a condition.
PAST_THE_LAST = ("0fb018", "0f37")


@pytest.mark.parametrize("code", PAST_THE_LAST)
def test_a_branch_past_the_last_operation_goes_on_in_the_next_instruction(
    code: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    following = BASE + len(code) // 2
    with by_hand(tmp_path / "p", code + RET) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        last = body_of(module).blocks[-1]
        # The block the branch goes to holds the next instruction, though no block of
        # the function starts there.
        assert len(last.ops) > 1 and isinstance(last.last_op, ReturnOp)
        assert noted_at(last.ops) == {following}
        others = [block for block in body_of(module).blocks if block is not last]
        assert any(
            block.last_op is not None and last in block.last_op.successors for block in others
        )
        printed_the_same(analysis, BASE, monkeypatch)


@pytest.mark.parametrize("code", PAST_THE_LAST)
def test_a_block_nothing_fills_returns(
    code: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The function stops with the instruction, so nothing is lifted to where it jumps.
    with by_hand(tmp_path / "p", code) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        (only,) = body_of(module).blocks[-1].ops
        assert isinstance(only, ReturnOp) and not only.attributes
        printed_the_same(analysis, BASE, monkeypatch)


def test_a_block_nothing_fills_is_not_run_into_the_block_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `cmpxchg` jumps to the address after it, where no block of the function starts.
    # Two bytes further on a block does, with `ret`.
    with by_hand(tmp_path / "p", "0fb018" + "9090" + RET, [(0, 3), (5, 6)]) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        blocks = list(body_of(module).blocks)
        alone = [
            at
            for at, block in enumerate(blocks)
            if isinstance(block.first_op, ReturnOp) and not block.first_op.attributes
        ]
        assert alone == [len(blocks) - 2]
        assert noted_at(blocks[-1].ops) == {BASE + 5}
        printed_the_same(analysis, BASE, monkeypatch)


def test_a_block_that_is_filled_is_not_lifted_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The second block starts at the `ret` that the first one runs into.
    with by_hand(tmp_path / "p", PLAIN, [(0, 4), (3, 4)]) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        assert len(operations(module, ReturnOp)) == 1
        printed_the_same(analysis, BASE, monkeypatch)


def test_control_that_runs_off_a_block_goes_into_the_next_or_leaves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `mov` and nothing after it: the function returns where its code stops.
    with by_hand(tmp_path / "alone", "4889d8") as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        (leaves,) = operations(module, ReturnOp)
        assert address_of(leaves) == BASE
        printed_the_same(analysis, BASE, monkeypatch)
    # With a block after it, control goes on into that.
    with by_hand(tmp_path / "two", PLAIN, [(0, 3), (3, 4)]) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        _, first, second = body_of(module).blocks
        (goes_on,) = operations(module, BranchOp)[1:]
        assert goes_on is first.last_op and list(goes_on.successors) == [second]
        assert address_of(goes_on) == BASE
        printed_the_same(analysis, BASE, monkeypatch)
    # An instruction that runs past the end of its block is lifted whole, and what
    # comes after the block is not decoded.
    with by_hand(tmp_path / "cut", PLAIN, [(0, 2)]) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        assert operations(module, WriteOp) and noted_at(body_of(module).walk()) == {BASE}
        printed_the_same(analysis, BASE, monkeypatch)


@pytest.mark.parametrize(
    ("language", "code", "back"),
    [
        # `bsf eax, ebx` counts in a loop of its own p-code, and jumps back to go round.
        (X86_64, "0fbcc3" + RET, BranchOp),
        # `stzgm x0, [x0]` goes round two loops, each on a condition.
        (AARCH64, "000020d9" + RET_A64, CBranchOp),
    ],
)
def test_a_branch_back_inside_an_instruction_makes_a_loop_of_its_blocks(
    language: str,
    code: str,
    back: type[Operation],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with by_hand(tmp_path / "p", code, language=language) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        blocks: list[Block] = list(body_of(module).blocks)
        place = {block: at for at, block in enumerate(blocks)}
        goes_back = [
            block.last_op
            for block in blocks
            if block.last_op is not None
            and any(place[successor] <= place[block] for successor in block.last_op.successors)
        ]
        assert goes_back and all(type(op) is back for op in goes_back)
        printed_the_same(analysis, BASE, monkeypatch)


def test_an_instruction_with_no_p_code_is_named_unimplemented(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A word the AArch64 language names and gives no p-code for.
    with by_hand(tmp_path / "p", "ffdeffe7" + RET_A64, language=AARCH64) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        (named,) = operations(module, CallOtherOp)
        assert named.properties["userop"].data == "unimplemented"
        assert not named.operands and not named.results
        printed_the_same(analysis, BASE, monkeypatch)


def test_only_the_address_a_call_comes_back_to_is_not_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `callf [rax]` pushes the code segment as well, and that is stored.
    with by_hand(tmp_path / "far", "ff18" + RET) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        assert len(operations(module, StoreOp)) == 1 and len(operations(module, CallIndOp)) == 1
        printed_the_same(analysis, BASE, monkeypatch)
    # `call rax` pushes that address alone.
    with by_hand(tmp_path / "near", "ffd0" + RET) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        assert not operations(module, StoreOp) and len(operations(module, CallIndOp)) == 1
    # At 0x100 `callf [rax]` comes back to 0x102, and 0x102 is also where the code
    # segment register lies among the registers. It is a register and no address, so
    # it is stored all the same.
    with by_hand(tmp_path / "low", "ff18" + RET, base=0x100) as analysis:
        module = lifted_by_both(analysis, 0x100, listen(monkeypatch))
        (stored,) = operations(module, StoreOp)
        pushed = stored.value.owner
        assert isinstance(pushed, ReadOp) and pushed.varnode.key[1:] == (0x102, 2)


def test_a_call_goes_where_its_stub_passes_control_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Four calls, of addresses 0x100 apart, and `ret`.
    stubs = [BASE + 0x100 * (1 + at) for at in range(4)]
    calls = "".join(
        "e8" + (stub - (BASE + 5 * (at + 1))).to_bytes(4, "little").hex()
        for at, stub in enumerate(stubs)
    )
    with by_hand(tmp_path / "p", calls + RET) as analysis:
        program, language = analysis.program, analysis.language
        add = (
            "INSERT INTO trampolines (entry, kind, target, final, register) VALUES (?, ?, ?, ?, ?)"
        )
        # A stub that jumps to a function, one that jumps by a register, one nobody
        # followed, and one by a register the language has not.
        program.execute(add, (stubs[0], "jump", 0x2000, 0x2000, ""))
        program.execute(add, (stubs[1], "register", None, None, "RAX"))
        program.execute(add, (stubs[2], "pointer", None, None, ""))
        program.execute(add, (stubs[3], "register", None, None, "no such register"))
        heard = listen(monkeypatch)
        module = lifted_by_both(analysis, BASE, heard)
        rax = language.register("RAX")
        assert rax is not None
        assert [answer for name, *_, answer in heard if name == "callee"] == [
            0x2000,
            Varnode(*rax),
            stubs[2],
            stubs[3],
        ]
        made = [op for op in body_of(module).walk() if isinstance(op, CallOp | CallIndOp)]
        assert [type(op) for op in made] == [CallOp, CallIndOp, CallOp, CallOp]
        assert [op.properties["target"].data for op in operations(module, CallOp)] == [
            0x2000,
            stubs[2],
            stubs[3],
        ]
        # The register is read for the call that goes by it.
        (through,) = operations(module, CallIndOp)
        assert isinstance(through.operands[0].owner, ReadOp)
        printed_the_same(analysis, BASE, monkeypatch)


def test_nothing_follows_a_computed_call_that_never_comes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `call rax`, `nop`, `ret`: the call is through a slot that `abort` is imported into.
    with by_hand(tmp_path / "p", "ffd0" + "90" + RET) as analysis:
        analysis.program.add_xref(BASE, 0x3000, "slot")
        analysis.program.add_import(0x3000, "abort")
        heard = listen(monkeypatch)
        module = lifted_by_both(analysis, BASE, heard)
        assert ("no_return", BASE, None, True) in heard
        # What is decoded after it is not lifted.
        assert noted_at(body_of(module).walk()) == {BASE}
        assert len(operations(module, ReturnOp)) == 1
        printed_the_same(analysis, BASE, monkeypatch)
        # An answer counts by whether it is true, whatever it is.
        for answer, same in ((["never"], True), ("", False)):
            with monkeypatch.context() as patch:
                patch.setattr(Facts, "no_return", lambda *_, answer=answer: answer)
                again = shape_of(lifted_by_both(analysis, BASE))
                assert (again == shape_of(module)) is same, answer
    # `int3` is a call of its handler and a return after it, in one instruction. Where
    # that call never comes back, the return after it is not lifted either.
    with by_hand(tmp_path / "q", "cc" + RET) as analysis:
        analysis.program.add_xref(BASE, 0x3000, "slot")
        analysis.program.add_import(0x3000, "abort")
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        assert len(operations(module, CallIndOp)) == 1
        assert len(operations(module, ReturnOp)) == 1
        printed_the_same(analysis, BASE, monkeypatch)


def test_what_follows_a_jump_in_its_block_is_not_lifted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `jmp` to the next instruction, which starts no block of the function: a call of
    # that address and a return. Then `nop` and `ret`, in the same block.
    with by_hand(tmp_path / "p", "eb00" + "90" + RET) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        assert noted_at(body_of(module).walk()) == {BASE}
        (called,) = operations(module, CallOp)
        assert called.properties["target"].data == BASE + 2
        printed_the_same(analysis, BASE, monkeypatch)
    # The same with `bsf eax, ebx` after the jump, which branches inside itself: where
    # nothing gets to an instruction, it makes no blocks for its branches either.
    with by_hand(tmp_path / "q", "eb00" + "0fbcc3" + RET) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        assert noted_at(body_of(module).walk()) == {BASE}
        assert len(body_of(module).blocks) == 2
        printed_the_same(analysis, BASE, monkeypatch)


def test_a_jump_to_a_small_address_is_no_jump_inside_its_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # At address 0, `jmp` to address 1: an address, though the number is as small as
    # a count of operations. Then `nop` and `ret`, which nothing gets to.
    with by_hand(tmp_path / "p", "ebff" + "90" + RET, base=0) as analysis:
        module = lifted_by_both(analysis, 0, listen(monkeypatch))
        assert noted_at(body_of(module).walk()) == {0}
        (called,) = operations(module, CallOp)
        assert called.properties["target"].data == 1
        printed_the_same(analysis, 0, monkeypatch)


def test_a_computed_jump_goes_only_to_blocks_of_its_function(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `jmp rax`, and two blocks of a `ret` each.
    with by_hand(tmp_path / "p", "ffe0" + RET + RET, [(0, 2), (2, 3), (3, 4)]) as analysis:
        for target in (BASE + 3, 0x5000, BASE + 2):
            analysis.program.add_xref(BASE, target, "jump")
        # A reference of another kind is no place the jump leads.
        analysis.program.add_xref(BASE, BASE, "data")
        heard = listen(monkeypatch)
        module = lifted_by_both(analysis, BASE, heard)
        assert heard == [("jumps", BASE, [BASE + 2, BASE + 3, 0x5000])]
        (jump,) = operations(module, BranchIndOp)
        assert [target.data for target in jump.properties["targets"].data] == [BASE + 2, BASE + 3]
        assert len(jump.successors) == 2
        printed_the_same(analysis, BASE, monkeypatch)
        # The program may name the places in any order.
        in_order = Facts.jumps
        with monkeypatch.context() as patch:
            patch.setattr(Facts, "jumps", lambda self, address: in_order(self, address)[::-1])
            assert shape_of(lifted_by_both(analysis, BASE)) == shape_of(module)


def test_a_system_call_is_a_call_of_its_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Three of `syscall`, and `ret`.
    with by_hand(tmp_path / "p", "0f05" * 3 + RET) as analysis:
        # `write`, which takes three arguments; nobody knows which the second asks
        # for; and the third asks for a number that has no name.
        analysis.program.set_service(BASE, 1)
        analysis.program.set_service(BASE + 4, 0x9999)
        heard = listen(monkeypatch)
        module = lifted_by_both(analysis, BASE, heard)
        calls = operations(module, CallOtherOp)
        assert [op.properties["userop"].data for op in calls] == ["write", "syscall", "syscall"]
        assert [len(op.operands) for op in calls] == [3, 1, 1]
        assert all(len(op.results) == 1 for op in calls)
        assert all(not asked[3] and isinstance(asked[4], tuple) for asked in heard)
        printed_the_same(analysis, BASE, monkeypatch)


def test_an_interrupt_that_is_a_system_call_does_not_call_its_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two of `int 0x80` on 32-bit x86, whose p-code looks a handler up and calls it,
    # and `ret`. The first is known to ask for `write`.
    with by_hand(tmp_path / "p", "cd80" * 2 + RET, language=X86_32) as analysis:
        analysis.program.set_service(BASE, 4)
        heard = listen(monkeypatch)
        module = lifted_by_both(analysis, BASE, heard)
        assert [asked[3] for asked in heard if asked[0] == "userop"] == [True, True]
        assert [op.properties["userop"].data for op in operations(module, CallOtherOp)] == [
            "write",
            "swi",
        ]
        # Only the interrupt nobody knows the service of still calls a handler.
        (handler,) = operations(module, CallIndOp)
        assert address_of(handler) == BASE + 2
        printed_the_same(analysis, BASE, monkeypatch)


def test_an_address_is_as_wide_as_the_programs_pointers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On 32-bit x86: `call` of the instruction after it, which the language has as a
    # jump that pushes where it came from; `mov eax, [0x11223344]`; the same the other
    # way; `ret`.
    code = "e800000000" + "a144332211" + "a344332211" + RET
    with by_hand(tmp_path / "p", code, [(0, 5), (5, 16)], language=X86_32) as analysis:
        module = lifted_by_both(analysis, BASE, listen(monkeypatch))
        assert not operations(module, CallOp) and not operations(module, CallIndOp)
        # No operation of the first instruction calls, so what it pushes is stored
        # like any value.
        pushed, written = operations(module, StoreOp)
        assert address_of(pushed) == BASE
        (read,) = [
            load
            for load in operations(module, LoadOp)
            if isinstance(load.operands[0].owner, ConstOp)
        ]
        for address in (read.operands[0], written.operands[0]):
            assert isinstance(address.owner, ConstOp) and address.type == int_type(4)
        printed_the_same(analysis, BASE, monkeypatch)


def test_a_patched_instruction_is_lifted_as_patched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with by_hand(tmp_path / "p", PLAIN) as analysis:
        before = shape_of(lifted_by_both(analysis, BASE))
        # Three of `nop` over the `mov`.
        analysis.program.add_patch(BASE, bytes.fromhex("909090"))
        assert shape_of(lifted_by_both(analysis, BASE)) != before
        printed_the_same(analysis, BASE, monkeypatch)


def test_a_function_the_twin_cannot_be_shown_is_left_to_the_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    counts = twin().lift_counts()

    def left(analysis: Analysis, entry: int = BASE) -> bool:
        """Whether the twin is kept from the function, and not even asked."""
        return heritage.lift_by_twin(analysis, entry) is None and twin().lift_counts() == counts

    with by_hand(tmp_path / "plain", PLAIN) as analysis:
        program = analysis.program
        # The function every refusal below is shown on is one the twin lifts.
        assert heritage.lift_by_twin(analysis, BASE) is not None
        counts = twin().lift_counts()
        with monkeypatch.context() as patch:
            patch.setattr(native, "twin", lambda name: None)
            assert heritage.lift_by_twin(analysis, BASE) is None
        assert twin().lift_counts() == counts
        for name in ("twin_repeats", "told_of", "image_of"):
            with monkeypatch.context() as patch:
                patch.setattr(heritage, name, lambda *_: None)
                assert left(analysis), name
        # A front end of somebody else's lifts its functions itself.
        other = type("Other", (Machine,), {"name": "other"})()
        with monkeypatch.context() as patch:
            patch.setitem(registry._plugins["frontends"], "other", other)
            patch.setattr(analysis, "frontend", "other")
            assert left(analysis)
            assert shape_of(PassPipeline().begin(FunctionContext(analysis, BASE))) == shape_of(
                lift_function(analysis, BASE)
            )
        # Numbers the twin has no room for.
        with monkeypatch.context() as patch:
            patch.setattr(analysis, "pointer_size", 1 << 32)
            assert left(analysis)
        with monkeypatch.context() as patch:
            patch.setattr(analysis, "contexts", ContextDatabase(1 << 64))
            assert left(analysis)
        assert left(analysis, -1)
        assert heritage.lift_by_twin(analysis, BASE) is not None
        counts = twin().lift_counts()
        # A patch longer than a read looks back for.
        program.add_patch(BASE + 1, bytes(17))
        assert left(analysis)
    with by_hand(tmp_path / "context", PLAIN) as analysis:
        # An address that is decoded in a context of its own.
        analysis.contexts.set(BASE + 3, 0, 0)
        assert left(analysis)
    # A block that runs out of its segment.
    with by_hand(tmp_path / "long", PLAIN, [(0, 5)]) as analysis:
        assert left(analysis)


def test_a_function_the_twin_stops_at_is_left_to_the_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    described, left, faults = twin().lift_counts()
    # A byte that starts no instruction of 64-bit x86.
    with by_hand(tmp_path / "undecoded", "06" + RET) as analysis:
        assert heritage.lift_by_twin(analysis, BASE) is None
        with pytest.raises(DecodeError):
            lift_function(analysis, BASE)
        # The pipeline then meets what the twin stopped at.
        assert printed(analysis, BASE).startswith("DecodeError")
    # Sixteen prefixes and `nop`: an instruction longer than a decoder is shown.
    with by_hand(tmp_path / "long", "66" * 16 + "90" + RET) as analysis:
        assert heritage.lift_by_twin(analysis, BASE) is None
        with pytest.raises(DecodeError):
            lift_function(analysis, BASE)
    with by_hand(tmp_path / "plain", PLAIN) as analysis:
        # No block of a function starts where there is no function.
        assert heritage.lift_by_twin(analysis, BASE + 1) is None
        with pytest.raises(LookupError):
            lift_function(analysis, BASE + 1)
        assert twin().lift_counts() == (described, left + 4, faults)
    with by_hand(tmp_path / "call", "e8" + "00" * 4 + RET) as analysis:
        assert heritage.lift_by_twin(analysis, BASE) is not None
        for told in (-1, "nowhere", None, (1, 2), (1, 2, 3, 4)):
            # An answer the twin has no room for.
            with monkeypatch.context() as patch:
                patch.setattr(Facts, "callee", lambda *_, told=told: told)
                assert heritage.lift_by_twin(analysis, BASE) is None, told

        def failing(*_: object) -> int:
            raise RuntimeError("the program could not say")

        with monkeypatch.context() as patch:
            patch.setattr(Facts, "callee", failing)
            assert heritage.lift_by_twin(analysis, BASE) is None
            # The Python's own lifting meets the same failure.
            with pytest.raises(RuntimeError, match="could not say"):
                lift_function(analysis, BASE)
        assert twin().lift_counts() == (described + 1, left + 10, faults)

        def interrupted(*_: object) -> int:
            raise KeyboardInterrupt

        # What is no failure of the program's is not taken for one.
        with monkeypatch.context() as patch:
            patch.setattr(Facts, "callee", interrupted)
            with pytest.raises(KeyboardInterrupt):
                heritage.lift_by_twin(analysis, BASE)

        # The steps after lifting ask where each call goes, and it is the same with
        # what the program answers then.
        counts = twin().lift_counts()
        with monkeypatch.context() as patch:
            patch.setattr(Calls, "at", failing)
            assert heritage.lift_by_twin(analysis, BASE) is None
            # Stopped before the calls are cut down, the twin has nothing to ask.
            assert heritage.lift_by_twin(analysis, BASE, upto=6) is not None
            assert printed(analysis, BASE) == "RuntimeError: the program could not say"
        assert twin().lift_counts() == (counts[0] + 1, counts[1] + 2, counts[2])
        with monkeypatch.context() as patch:
            patch.setattr(Calls, "at", interrupted)
            with pytest.raises(KeyboardInterrupt):
                heritage.lift_by_twin(analysis, BASE)


def test_begin_says_that_it_began_and_apply_goes_on_from_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[str] = []
    by_twin, by_python = heritage._by_twin, heritage.into_ssa

    def compiled(*arguments: Any) -> bool:
        steps.append("compiled")
        return by_twin(*arguments)

    def python(*arguments: Any) -> None:
        steps.append("python")
        by_python(*arguments)

    monkeypatch.setattr(heritage, "_by_twin", compiled)
    monkeypatch.setattr(heritage, "into_ssa", python)
    first = registry.get("passes", "heritage")
    with by_hand(tmp_path / "p", PLAIN) as analysis:
        context = FunctionContext(analysis, BASE)
        module = PassPipeline().begin(context)
        # The function is in SSA form: no register is read or written by name.
        assert context.begun and not operations(module, ReadOp)
        # What the pass notes of a function is noted, and that the function is at rest.
        rested = frozenset((simplify.GROUP,))
        noted = dict(context.notes)
        assert set(noted) == {"signature", "parameters", "frame", "pairs"}
        assert context.left_at_rest == rested
        # The pipeline tells a pass what the one before it left, and takes from it what
        # it leaves. `apply` has nothing to do but to hand that on.
        context.found_at_rest, context.left_at_rest = context.left_at_rest, frozenset()
        first.apply(module, context)
        assert not context.begun and not steps
        assert context.left_at_rest == rested and context.notes == noted
        begun = shape_of(module)
        # A function somebody lifted is put into SSA form by `apply`.
        module = lift_function(analysis, BASE)
        assert operations(module, ReadOp)
        context = FunctionContext(analysis, BASE)
        first.apply(module, context)
        assert steps == ["compiled"] and shape_of(module) == begun
        assert context.left_at_rest == rested and context.notes == noted
        # And one the twin leaves is lifted by the front end, for `apply` as before.
        with monkeypatch.context() as patch:
            patch.setattr(heritage, "lift_by_twin", lambda *_, **__: None)
            module = PassPipeline().begin(context)
        assert not context.begun and operations(module, ReadOp)


def test_the_twin_begins_no_function_a_caller_takes_two_registers_from(tmp_path: Path) -> None:
    with by_hand(tmp_path / "p", PLAIN) as analysis:
        begin = registry.get("passes", "heritage").begin
        assert begin(FunctionContext(analysis, BASE)) is not None
        analysis.program.set_meta(f"pair.{BASE:x}", 1)
        context = FunctionContext(analysis, BASE)
        assert begin(context) is None and not context.begun


# `push rbp; mov rbp, rsp; mov [rbp - 8], rdi; lea rax, [rbp - 8]; and rax, 7; pop rbp`
# and `ret`: the address of a slot is used, but no address into it is worked out.
MASKED = "554889e548897df8488d45f84883e0075d" + RET


# `mov rax, rsp` and `ret`: the address of where the caller's stack begins.
TOP = "4889e0" + RET


def test_what_lies_above_the_return_address_is_declared_with_nothing_in_it(tmp_path: Path) -> None:
    with by_hand(tmp_path / "p", TOP) as analysis:
        text = PassPipeline(emitter="c-high").compute(analysis, BASE).text
    declared = "    uint8_t stack_0[2147483648];\n\n"
    returned = "    return (uint64_t)stack_0;\n"
    assert text == f"uint64_t FUN_00001000(void)\n{{\n{declared}{returned}}}\n"


def test_an_object_whose_address_is_only_masked_is_a_number(tmp_path: Path) -> None:
    with by_hand(tmp_path / "p", MASKED) as analysis:
        text = PassPipeline(emitter="c-high").compute(analysis, BASE).text
    assert "    uint64_t frame_10;\n" in text and "return (uint64_t)&frame_10 & 0x7;" in text


# What lifting makes of a copy from one register to another.
COPIED = ["pcode.read", "pcode.copy", "pcode.write"]


@pytest.mark.parametrize(
    ("first", "step", "expected", "taken"),
    [
        # Back to before the instruction's first operation: a block of that name, which
        # stands before the instruction's own and stays empty.
        (False, -2, [["pcode.return"], [*COPIED, "pcode.read", "pcode.cbranch"]], 1),
        # Back to the first operation of the second instruction of a block. The block
        # goes on through that operation, so no block starts there, and the branch
        # leads to a block of that name that nothing fills.
        (True, -1, [[*COPIED, *COPIED, "pcode.read", "pcode.cbranch"], ["pcode.return"]], 2),
    ],
)
def test_p_code_no_instruction_has_is_lifted_as_the_crates_tests_say(
    first: bool,
    step: int,
    expected: list[list[str]],
    taken: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The twin decodes for itself, so it cannot be shown p-code written by hand.

    Its own tests are (`a_block_nothing_fills_returns` and
    `a_branch_to_the_first_operation_starts_no_block_there` in the crate's `lift.rs`),
    and they say what the Python builds from the same p-code. Here the Python is shown
    it, and builds that.
    """
    with by_hand(tmp_path / "p", "90" * 8) as analysis:
        register = analysis.language.register
        rax, rbx, flag = (
            Varnode(*found) for name in ("RAX", "RBX", "ZF") if (found := register(name))
        )
        back = RawPcodeOp(CBRANCH, None, (Varnode(CONST_SPACE, step % (1 << 32), 4), flag))
        branching = [RawPcodeOp(COPY, rax, (rbx,)), back]
        # One instruction that branches back and is the block, or a plain one before it.
        scripted = {BASE: (8, branching)}
        if first:
            scripted = {
                BASE: (4, [RawPcodeOp(COPY, rax, (rbx,))]),
                BASE + 4: (4, [*branching, RawPcodeOp(COPY, rbx, (rax,))]),
            }
        monkeypatch.setattr(Analysis, "pcode", lambda _, address: scripted[address])
        module = lift_function(analysis, BASE)
        module.verify()
        blocks = list(body_of(module).blocks)
        names = [[op.name for op in block.ops] for block in blocks]
        # The block that enters comes first, and what the last operations make comes last.
        last = [[*COPIED, "pcode.return"]] if first else [["pcode.return"]]
        assert names == [["pcode.branch"], *expected, *last]
        (branch,) = operations(module, CBranchOp)
        assert list(branch.successors) == [blocks[taken], blocks[3]]
        assert [op.name for op in blocks[taken].ops] == ["pcode.return"]


@pytest.mark.parametrize("passes", [(), ("mba", "heritage")])
def test_a_pipeline_that_heritage_does_not_start_lifts_by_the_front_end(
    passes: tuple[str, ...], tmp_path: Path
) -> None:
    with by_hand(tmp_path / "p", PLAIN) as analysis:
        counts = twin().lift_counts()
        context = FunctionContext(analysis, BASE)
        module = PassPipeline(passes=passes).begin(context)
        assert not context.begun and twin().lift_counts() == counts
        assert shape_of(module) == shape_of(lift_function(analysis, BASE))
