"""Lifting: one function made from the bytes of its blocks.

What it makes of a function as decoded is held to what the lifter in Python made of it,
which commit e37f1d99f762 has last, and so is what it asks of the program for that. At each later
stop of `heritage` it must give what the steps give that are shown the decoded function.

Functions put together by hand, from a few bytes and the facts about them, stand for
what no function of the corpus does.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from tests.answers import recorded
from tests.support import corpus_functions, shape_of, untouched, written_language
from xdsl.dialects.builtin import IntAttr, ModuleOp
from xdsl.ir import Block, Operation, Region

from ouroboros import _ouro
from ouroboros.analysis.session import WINDOW, Analysis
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
from ouroboros.loaders.common import load_binary
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.frontends import Machine
from ouroboros.passes.pcode import flat, heritage, rebuild, simplify
from ouroboros.passes.pcode.lift import Facts
from ouroboros.passes.pcode.prototype import Calls
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.sleigh.decoder import DecodeError, image_of
from ouroboros.sleigh.types import Varnode

X86_64, X86_32, AARCH64 = "x86:LE:64:default", "x86:LE:32:default", "AARCH64:LE:64:v8A"
# Where a program put together by hand lies, and where its one function starts.
BASE = 0x1000
# Stopped before the first step of `heritage`, and after each.
STOPS = range(heritage.EVERY_STEP + 1)
# What lifting asks of a program besides its instructions.
QUESTIONS = ("callee", "no_return", "jumps", "userop")
# `ret`, and `mov rax, rbx` before it: a function with nothing to it.
RET = "c3"
PLAIN = "4889d8" + RET
# `ret` on AArch64.
RET_A64 = "c0035fd6"

Heard = list[tuple[Any, ...]]
KEPT = recorded("lift")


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


def lift_function(analysis: Analysis, entry: int) -> ModuleOp:
    """The function at `entry` as decoded, as the front end gives it."""
    return registry.get("frontends", "machine").lift(analysis, entry)


def code_of(analysis: Analysis, entry: int) -> list[tuple[int, int, bytes]]:
    """The blocks of a function, each with its bytes."""
    spans = analysis.program.spans(entry)
    return [(start, stop, analysis.program.read(start, stop - start)) for start, stop in spans]


def lifted(analysis: Analysis, entry: int, heard: Heard) -> ModuleOp:
    """The function at `entry` as decoded, held to what is recorded of it, and so is what
    was asked of the program for it, which `listen` puts into `heard`.

    It is lifted again for each stop of `heritage`, and must be what the steps make of the
    decoded function. The program must be asked the same each time.
    """
    told = heritage.told_of(analysis)
    heard.clear()
    module = lift_function(analysis, entry)
    asked = list(heard)
    written = flat.write(body_of(module), told.spaces).numbers
    language = analysis.program.meta("language")
    KEPT.hold((language, entry, code_of(analysis, entry), asked), written)
    calls = heritage.questions_of(analysis, entry)
    for upto in STOPS:
        after = _ouro.heritage(written, told, calls, entry, upto)
        # Stopped before the first step, the function is as it was decoded.
        assert upto or after == untouched(written)
        heard.clear()
        assert heritage.lifted(analysis, entry, upto) == after, (hex(entry), upto)
        assert heard == asked, (hex(entry), upto)
    return module


def printed(analysis: Analysis, entry: int) -> str:
    """What the pipeline prints for the function at `entry`, or what stopped it."""
    try:
        return PassPipeline().compute(analysis, entry).text
    except Exception as why:
        return f"{type(why).__name__}: {why}"


def by_the_front_end(patch: pytest.MonkeyPatch) -> None:
    """Have `heritage` begin no function, so that the front end lifts each one for it."""
    patch.setattr(heritage.Heritage, "begin", lambda *_: None)


def printed_the_same(analysis: Analysis, entry: int, monkeypatch: pytest.MonkeyPatch) -> str:
    """Decompile the function as `heritage` begins it, and from what the front end lifts:
    one text."""
    begun = printed(analysis, entry)
    with monkeypatch.context() as patch:
        by_the_front_end(patch)
        assert printed(analysis, entry) == begun
    return begun


def kind_of(name: str, arguments: Sequence[Any], answer: Any) -> str:
    """What kind of question the program was asked, with its answer."""
    if name == "callee":
        return f"a call {'of' if answer == arguments[0] else 'not of'} the function it names"
    if name == "no_return":
        direct = "computed" if arguments[1] is None else "direct"
        return f"a {direct} call that {'never comes' if answer else 'comes'} back"
    if name == "jumps":
        return f"a computed jump that leads {'somewhere known' if answer else 'away'}"
    kind = "a name" if isinstance(answer, str) else "a service"
    return f"{kind} {'with' if arguments[2] else 'without'} a result"


def test_every_function_is_lifted_as_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    heard = listen(monkeypatch)
    met: Counter[str] = Counter()
    for analysis, entry in corpus_functions(tmp_path, whole_corpus=True):
        module = lifted(analysis, entry, heard)
        met["functions"] += 1
        met.update({type(op).__name__ for op in body_of(module).walk()})
        met.update(kind_of(name, arguments, answer) for name, *arguments, answer in heard)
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


def test_the_pipeline_begins_with_heritage_and_prints_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[int] = []
    front_ends = Machine.lift

    def lift(self: Machine, analysis: Analysis, entry: int) -> ModuleOp:
        asked.append(entry)
        return front_ends(self, analysis, entry)

    monkeypatch.setattr(Machine, "lift", lift)
    functions = 0
    for analysis, entry in corpus_functions(tmp_path):
        asked.clear()
        printed_the_same(analysis, entry, monkeypatch)
        # The front end lifted the function only where `heritage` was kept from it.
        assert asked == [entry]
        functions += 1
    assert functions >= 10


@contextmanager
def by_hand(
    folder: Path,
    code: str,
    blocks: Sequence[tuple[int, int]] = (),
    *,
    language: str = X86_64,
    base: int = BASE,
    compiler: str = "default",
) -> Generator[Analysis]:
    """A program of the bytes `code` at `base`, with one function that starts there.

    `blocks` are the function's, as distances from `base`. Left out, the code is one block.
    """
    data = bytes.fromhex(code)
    folder.mkdir()
    binary = folder / "code.bin"
    binary.write_bytes(data)
    options: dict[str, str | int] = {"language": language, "base": base, "os": "linux"}
    options["compiler"] = compiler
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
        module = lifted(analysis, BASE, listen(monkeypatch))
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
        module = lifted(analysis, BASE, listen(monkeypatch))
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
        module = lifted(analysis, BASE, listen(monkeypatch))
        (only,) = body_of(module).blocks[-1].ops
        assert isinstance(only, ReturnOp) and not only.attributes
        printed_the_same(analysis, BASE, monkeypatch)


def test_a_block_nothing_fills_is_not_run_into_the_block_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `cmpxchg` jumps to the address after it, where no block of the function starts.
    # Two bytes further on a block does, with `ret`.
    with by_hand(tmp_path / "p", "0fb018" + "9090" + RET, [(0, 3), (5, 6)]) as analysis:
        module = lifted(analysis, BASE, listen(monkeypatch))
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
        module = lifted(analysis, BASE, listen(monkeypatch))
        assert len(operations(module, ReturnOp)) == 1
        printed_the_same(analysis, BASE, monkeypatch)


def test_blocks_that_overlap_share_a_jump_out_of_the_function(tmp_path: Path) -> None:
    # `mov eax, 0x90909090`, a second block that starts inside it, then `jz` to an address
    # the function has no block at, and `ret`.
    code, blocks = "b8909090907410" + RET, [(0, 7), (1, 7), (7, 8)]
    with by_hand(tmp_path / "p", code, blocks) as analysis:
        text = printed(analysis, BASE)
        assert text.count("0x1017)()") == 1 and "return" in text, text


def test_control_that_runs_off_a_block_goes_into_the_next_or_leaves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `mov` and nothing after it: the function returns where its code stops.
    with by_hand(tmp_path / "alone", "4889d8") as analysis:
        module = lifted(analysis, BASE, listen(monkeypatch))
        (leaves,) = operations(module, ReturnOp)
        assert address_of(leaves) == BASE
        printed_the_same(analysis, BASE, monkeypatch)
    # With a block after it, control goes on into that.
    with by_hand(tmp_path / "two", PLAIN, [(0, 3), (3, 4)]) as analysis:
        module = lifted(analysis, BASE, listen(monkeypatch))
        _, first, second = body_of(module).blocks
        (goes_on,) = operations(module, BranchOp)[1:]
        assert goes_on is first.last_op and list(goes_on.successors) == [second]
        assert address_of(goes_on) == BASE
        printed_the_same(analysis, BASE, monkeypatch)
    # An instruction that runs past the end of its block is lifted whole, and what
    # comes after the block is not decoded.
    with by_hand(tmp_path / "cut", PLAIN, [(0, 2)]) as analysis:
        module = lifted(analysis, BASE, listen(monkeypatch))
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
        module = lifted(analysis, BASE, listen(monkeypatch))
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
        module = lifted(analysis, BASE, listen(monkeypatch))
        (named,) = operations(module, CallOtherOp)
        assert named.properties["userop"].data == "unimplemented"
        assert not named.operands and not named.results
        printed_the_same(analysis, BASE, monkeypatch)


def test_only_the_address_a_call_comes_back_to_is_not_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `callf [rax]` pushes the code segment as well, and that is stored.
    with by_hand(tmp_path / "far", "ff18" + RET) as analysis:
        module = lifted(analysis, BASE, listen(monkeypatch))
        assert len(operations(module, StoreOp)) == 1 and len(operations(module, CallIndOp)) == 1
        printed_the_same(analysis, BASE, monkeypatch)
    # `call rax` pushes that address alone.
    with by_hand(tmp_path / "near", "ffd0" + RET) as analysis:
        module = lifted(analysis, BASE, listen(monkeypatch))
        assert not operations(module, StoreOp) and len(operations(module, CallIndOp)) == 1
    # At 0x100 `callf [rax]` comes back to 0x102, and 0x102 is also where the code
    # segment register lies among the registers. It is a register and no address, so
    # it is stored all the same.
    with by_hand(tmp_path / "low", "ff18" + RET, base=0x100) as analysis:
        module = lifted(analysis, 0x100, listen(monkeypatch))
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
        module = lifted(analysis, BASE, heard)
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
        module = lifted(analysis, BASE, heard)
        assert ("no_return", BASE, None, True) in heard
        # What is decoded after it is not lifted.
        assert noted_at(body_of(module).walk()) == {BASE}
        assert len(operations(module, ReturnOp)) == 1
        printed_the_same(analysis, BASE, monkeypatch)
        # An answer counts by whether it is true, whatever it is.
        for answer, same in ((["never"], True), ("", False)):
            with monkeypatch.context() as patch:
                patch.setattr(Facts, "no_return", lambda *_, answer=answer: answer)
                again = shape_of(lifted(analysis, BASE, listen(patch)))
                assert (again == shape_of(module)) is same, answer
    # `int3` is a call of its handler and a return after it, in one instruction. Where
    # that call never comes back, the return after it is not lifted either.
    with by_hand(tmp_path / "q", "cc" + RET) as analysis:
        analysis.program.add_xref(BASE, 0x3000, "slot")
        analysis.program.add_import(0x3000, "abort")
        module = lifted(analysis, BASE, listen(monkeypatch))
        assert len(operations(module, CallIndOp)) == 1
        assert len(operations(module, ReturnOp)) == 1
        printed_the_same(analysis, BASE, monkeypatch)


def test_what_follows_a_jump_in_its_block_is_not_lifted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `jmp` to the next instruction, which starts no block of the function: a call of
    # that address and a return. Then `nop` and `ret`, in the same block.
    with by_hand(tmp_path / "p", "eb00" + "90" + RET) as analysis:
        module = lifted(analysis, BASE, listen(monkeypatch))
        assert noted_at(body_of(module).walk()) == {BASE}
        (called,) = operations(module, CallOp)
        assert called.properties["target"].data == BASE + 2
        printed_the_same(analysis, BASE, monkeypatch)
    # The same with `bsf eax, ebx` after the jump, which branches inside itself: where
    # nothing gets to an instruction, it makes no blocks for its branches either.
    with by_hand(tmp_path / "q", "eb00" + "0fbcc3" + RET) as analysis:
        module = lifted(analysis, BASE, listen(monkeypatch))
        assert noted_at(body_of(module).walk()) == {BASE}
        assert len(body_of(module).blocks) == 2
        printed_the_same(analysis, BASE, monkeypatch)


def test_a_jump_to_a_small_address_is_no_jump_inside_its_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # At address 0, `jmp` to address 1: an address, though the number is as small as
    # a count of operations. Then `nop` and `ret`, which nothing gets to.
    with by_hand(tmp_path / "p", "ebff" + "90" + RET, base=0) as analysis:
        module = lifted(analysis, 0, listen(monkeypatch))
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
        module = lifted(analysis, BASE, heard)
        assert heard == [("jumps", BASE, [BASE + 2, BASE + 3, 0x5000])]
        (jump,) = operations(module, BranchIndOp)
        assert [target.data for target in jump.properties["targets"].data] == [BASE + 2, BASE + 3]
        assert len(jump.successors) == 2
        printed_the_same(analysis, BASE, monkeypatch)
        # The program may name the places in any order.
        in_order = Facts.jumps
        with monkeypatch.context() as patch:
            patch.setattr(Facts, "jumps", lambda self, address: in_order(self, address)[::-1])
            assert shape_of(lifted(analysis, BASE, listen(patch))) == shape_of(module)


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
        module = lifted(analysis, BASE, heard)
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
        module = lifted(analysis, BASE, heard)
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
        module = lifted(analysis, BASE, listen(monkeypatch))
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
        heard = listen(monkeypatch)
        before = shape_of(lifted(analysis, BASE, heard))
        # Three of `nop` over the `mov`.
        analysis.program.add_patch(BASE, bytes.fromhex("909090"))
        assert shape_of(lifted(analysis, BASE, heard)) != before
        printed_the_same(analysis, BASE, monkeypatch)


def test_a_front_end_of_somebody_elses_lifts_its_functions_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = type("Other", (Machine,), {"name": "other"})()
    monkeypatch.setitem(registry._plugins["frontends"], "other", other)
    with by_hand(tmp_path / "p", PLAIN) as analysis:
        monkeypatch.setattr(analysis, "frontend", "other")
        context = FunctionContext(analysis, BASE)
        module = PassPipeline().begin(context)
        assert not context.begun and shape_of(module) == shape_of(lift_function(analysis, BASE))


def test_code_that_no_one_read_gives_is_read_by_the_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    heard = listen(monkeypatch)
    # A patch longer than a read looks back for: what a read gives of it depends on where
    # the read begins, and an instruction is what the read at its address gives.
    with by_hand(tmp_path / "patched", "90" * 24 + RET) as analysis:
        analysis.program.add_patch(BASE + 1, bytes.fromhex("4889d8" * 6))
        assert analysis.program.read_run(BASE, BASE + 25, WINDOW) is None
        module = lifted(analysis, BASE, heard)
        assert operations(module, WriteOp)
    # A block that runs out of its segment: there is nothing to decode past the end.
    with by_hand(tmp_path / "long", PLAIN, [(0, 5)]) as analysis:
        assert analysis.program.read_run(BASE, BASE + 5, WINDOW) is None
        with pytest.raises(DecodeError, match="at 0x1004 runs past the available bytes"):
            lift_function(analysis, BASE)


def test_an_instruction_is_read_in_the_context_of_its_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `mov rax, rbx` twice and `ret`. In 32-bit mode the first byte is an instruction of
    # its own, `dec eax`, and the other two are `mov eax, ebx`.
    with by_hand(tmp_path / "p", "4889d8" + PLAIN) as analysis:
        for name, value in (("longMode", 0), ("addrsize", 1), ("opsize", 1)):
            analysis.contexts.set(BASE + 3, *analysis.language.context_mask(name, value))
        analysis.contexts.set(BASE + 6, *analysis.language.context_mask("longMode", 1))
        module = lifted(analysis, BASE, listen(monkeypatch))
        sizes = [op.varnode.size.data for op in operations(module, WriteOp)]
        assert sizes[0] == 8 and 4 in sizes


def test_code_elsewhere_is_read_in_the_context_an_instruction_gives_it(tmp_path: Path) -> None:
    language = written_language("modes", tmp_path)
    # `jump` to the instruction after it, in whose context a zero byte is `halt`, a branch
    # to itself. In the context the program starts in it is `nop`, and the function returns.
    with by_hand(tmp_path / "p", "600000", [(0, 2), (2, 3)]) as analysis:
        contexts = _ouro.ContextDatabase(language.default_context())
        spaces = [space.name for space in language.spaces]
        decoding = heritage.Decoding(
            image_of(language), contexts, WINDOW, language.default_space.index, len(spaces), 4
        )
        asked = heritage.told_of(analysis), Facts(analysis), heritage.questions_of(analysis, BASE)
        blocks = [(BASE, BASE + 2, bytes.fromhex("600000")), (BASE + 2, BASE + 3, None)]
        answer = _ouro.lift(decoding, *asked, BASE, blocks, 0, False)
        rebuild.build(region := Region(), answer["function"], spaces)
        assert contexts.changes == 1 and contexts.get(BASE) != contexts.get(BASE + 2)
        halt = region.blocks[-1]
        assert isinstance(halt.last_op, BranchOp) and list(halt.last_op.successors) == [halt]
    language.close()


# A byte that starts no instruction of 64-bit x86, and sixteen prefixes before `nop`: an
# instruction longer than a decoder is shown.
@pytest.mark.parametrize("code", ["06", "66" * 16 + "90"])
def test_a_function_that_cannot_be_decoded_says_why(code: str, tmp_path: Path) -> None:
    with by_hand(tmp_path / "p", code + RET) as analysis:
        with pytest.raises(DecodeError) as why:
            analysis.pcode(BASE)
        with pytest.raises(DecodeError, match=re.escape(str(why.value))):
            lift_function(analysis, BASE)
        assert printed(analysis, BASE) == f"DecodeError: {why.value}"


def test_a_function_with_no_code_at_its_entry_says_so(tmp_path: Path) -> None:
    # No block of a function starts where there is no function.
    nowhere = pytest.raises(LookupError, match=r"at the function's entry, 0x1001$")
    with by_hand(tmp_path / "plain", PLAIN) as analysis, nowhere:
        lift_function(analysis, BASE + 1)


@pytest.mark.parametrize("raised", [RuntimeError, KeyboardInterrupt])
# `Calls` is asked by the steps after lifting.
@pytest.mark.parametrize(("held", "name"), [(Facts, "callee"), (Calls, "at")])
def test_what_the_program_raises_when_it_is_asked_is_raised_again(
    held: type,
    name: str,
    raised: type[BaseException],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing(*_: object) -> int:
        raise raised("the program could not say")

    monkeypatch.setattr(held, name, failing)
    with by_hand(tmp_path / "call", "e8" + "00" * 4 + RET) as analysis:
        with pytest.raises(raised, match="could not say"):
            heritage.lifted(analysis, BASE)
        # Stopped before the calls are cut down, nothing is asked of `Calls`.
        assert held is Facts or heritage.lifted(analysis, BASE, upto=6)
        if raised is RuntimeError:
            assert printed(analysis, BASE) == "RuntimeError: the program could not say"


@pytest.mark.parametrize("told", [-1, "nowhere", None, (1, 2), (1, 2, 3, 4)])
def test_an_answer_of_another_kind_is_an_error(
    told: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with by_hand(tmp_path / "call", "e8" + "00" * 4 + RET) as analysis:
        monkeypatch.setattr(Facts, "callee", lambda *_: told)
        with pytest.raises(_ouro.IrError, match="an answer of another kind than was asked for"):
            lift_function(analysis, BASE)


def test_begin_says_that_it_began_and_apply_goes_on_from_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worked: list[int] = []
    laid_out = heritage.laid_out

    def noting(module: ModuleOp, context: FunctionContext) -> Any:
        worked.append(context.entry)
        return laid_out(module, context)

    monkeypatch.setattr(heritage, "laid_out", noting)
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
        assert not context.begun and not worked
        assert context.left_at_rest == rested and context.notes == noted
        begun = shape_of(module)
        # A function somebody lifted is put into SSA form by `apply`.
        module = lift_function(analysis, BASE)
        assert operations(module, ReadOp)
        context = FunctionContext(analysis, BASE)
        first.apply(module, context)
        assert worked == [BASE] and shape_of(module) == begun
        assert context.left_at_rest == rested and context.notes == noted


# `mov rax, rdi; mov rdx, rsi` and `ret`: both registers of a result are set.
BOTH = "4889f84889f2" + RET


def test_a_function_a_caller_takes_two_registers_from_hands_back_both(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, code, second, kind in (
        ("both", BOTH, "pair", "uint128_t"),
        # The second register is as the caller left it, and the function gives one.
        ("one", PLAIN, "keeps", "uint64_t"),
    ):
        with by_hand(tmp_path / name, code, compiler="gcc") as analysis:
            begin = registry.get("passes", "heritage").begin
            assert printed_the_same(analysis, BASE, monkeypatch).startswith("uint64_t ")
            analysis.program.set_meta(f"pair.{BASE:x}", 1)
            context = FunctionContext(analysis, BASE)
            assert begin(context) is not None and context.notes["signature"][second] is True
            assert printed_the_same(analysis, BASE, monkeypatch).startswith(f"{kind} ")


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


@pytest.mark.parametrize("passes", [(), ("mba", "heritage")])
def test_a_pipeline_that_heritage_does_not_start_lifts_by_the_front_end(
    passes: tuple[str, ...], tmp_path: Path
) -> None:
    with by_hand(tmp_path / "p", PLAIN) as analysis:
        context = FunctionContext(analysis, BASE)
        module = PassPipeline(passes=passes).begin(context)
        assert not context.begun
        assert shape_of(module) == shape_of(lift_function(analysis, BASE))
