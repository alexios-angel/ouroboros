"""Work a compiler wrote out in place, written as a call of the function it came from."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from math import gcd
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from tests.support import CORPUS, analysed
from tests.unit.test_clike_passes import U8, U32, U64, Built, global_place, param
from tests.unit.test_machine_evaluate import main_given, printed, raised
from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.analysis.session import Analysis
from ouroboros.db.program import Function, ProgramDB
from ouroboros.dialects import clike, cs
from ouroboros.emulation.threads import STACK_TOP
from ouroboros.passes.clike.needs import Needs, Work, acts, subtree
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.machine import outline as outline_module
from ouroboros.passes.machine.arguments import Atoms, built, int_type, pairs
from ouroboros.passes.machine.evaluate import OWN_START, Answer, Machine, Memory, Ran
from ouroboros.passes.machine.likeness import (
    LARGEST,
    Index,
    acting,
    c_words,
    call_in,
    calls_in,
    calls_of,
    index_of,
    takeable,
    words_of,
)
from ouroboros.passes.machine.outline import (
    ARITY,
    GAIN,
    TESTS,
    Outliner,
    candidates,
    copied,
    spares,
    work_of,
    worth,
)
from ouroboros.passes.machine.probe import Impure, Probe, first_reads, stored
from ouroboros.passes.machine.seen import ENOUGH, Atom, Inputs, Seen, works_out
from ouroboros.passes.machine.spans import (
    Replay,
    Replayed,
    Span,
    alike,
    answered,
    call_statement,
    leaves,
    own_bytes,
    span_seen,
    spans,
    swept,
)
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.sleigh.types import OPCODES, Varnode

CODES = {name: code for code, name in OPCODES.items()}
# The first three argument registers of the System V convention, and the result's.
RDI = Varnode(2, 0x38, 8)
RSI = Varnode(2, 0x30, 8)
RDX = Varnode(2, 0x10, 8)
RAX = Varnode(2, 0, 8)
WORK = Counter({"branch": 2, "load": 1})


@pytest.fixture(scope="module")
def basic(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Analysis]:
    with analysed(tmp_path_factory.mktemp("outline"), CORPUS / "elf-x86_64" / "basic.O2") as found:
        yield found


@pytest.fixture(scope="module")
def data(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Analysis]:
    with analysed(tmp_path_factory.mktemp("outline"), CORPUS / "elf-x86_64" / "data.O2") as found:
        yield found


@pytest.fixture(scope="module")
def arm(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Analysis]:
    with analysed(tmp_path_factory.mktemp("outline"), CORPUS / "elf-aarch64" / "data.O1") as found:
        yield found


def outliner_of(analysis: Analysis, f: Built | None = None) -> Outliner:
    """An outliner of a function built by hand, standing where `main` of `analysis` is."""
    main = analysis.program.function_named("main")
    assert main is not None
    function = (f or Built()).function
    return Outliner(function, FunctionContext(analysis, main.entry, {}))


def named_in(analysis: Analysis, name: str) -> Function:
    found = analysis.program.function_named(name)
    assert found is not None
    return found


def fib(n: int) -> int:
    a, b = 0, 1
    for _ in range(n):
        a, b = b, a + b
    return a


def constants(*values: int) -> tuple[Atom, ...]:
    return tuple(Atom(("const", value, U32), (value,), 0) for value in values)


def function(thunk: str | None = None, noreturn: bool = False) -> Function:
    return Function(0x1000, "g", noreturn, thunk, None, None)


def made(f: Built, value: SSAValue) -> list[Operation]:
    """The operations made since the last were taken, ending in `value`'s."""
    return list(f.region(value).block.ops)


def op(name: str, output: Varnode | None, *inputs: Varnode) -> SimpleNamespace:
    """A p-code operation, as the decoder gives one."""
    return SimpleNamespace(opcode=CODES[name], inputs=list(inputs), output=output)


def test_a_function_stands_for_work_when_small_on_whole_numbers_and_doing_work() -> None:
    assert takeable(function(), 64, WORK) and takeable(function(), LARGEST, WORK)
    assert takeable(function(), 64, Counter(load=1))
    assert not takeable(function(thunk="h"), 64, WORK)
    assert not takeable(function(noreturn=True), 64, WORK)
    assert not takeable(function(), 0, WORK) and not takeable(function(), LARGEST + 1, WORK)
    assert not takeable(function(), 64, WORK + Counter(call=1)), "it calls another"
    assert not takeable(function(), 64, WORK + Counter(float=1)), "it works on floating point"
    assert not takeable(function(), 64, Counter(add=3)), "it only does arithmetic"


def test_work_is_worth_a_call_when_it_branches_or_reads_memory() -> None:
    f = Built()
    x = f.local("x")
    assert not worth(made(f, f.binary("*", f.read(x), f.const(3))))
    assert worth(made(f, f.binary("&&", f.read(x), f.const(3))))
    assert worth(made(f, f.read(global_place(f))))
    assert worth(made(f, f.select(f.read(x), f.const(1), f.const(2))))
    assert worth(made(f, f.read(f.deref(x))))


def test_work_that_is_all_a_function_does_is_a_copy_not_a_call() -> None:
    """`x = 5; return x * 3;`, the work being the product, and `y = 5 * 3; return;`."""
    f = Built(U32)
    x = f.local("x")
    f.statement(f.assign(x, f.const(5)))
    product = f.binary("*", f.read(x), f.const(3))
    f.returning(product)
    setter = next(op for op in f.body.ops if isinstance(op, clike.ExprOp))
    assert copied(product.owner, {setter}, f.function)
    assert not copied(product.owner, set(), f.function), "the setter is left beside the call"
    g = Built()
    y = g.local("y")
    product = g.binary("*", g.const(5), g.const(3))
    g.statement(g.assign(y, product))
    assert not copied(product.owner, set(), g.function), "what is left is no return"
    g.returning()
    setter = next(op for op in g.body.ops if isinstance(op, clike.ExprOp))
    assert not copied(product.owner, {setter}, g.function), "the return does not hold it"


def test_the_arguments_are_the_registers_read_before_they_are_written() -> None:
    registers = [RDI, RSI, RDX]
    summed = op("INT_ADD", RAX, RDI, RSI)
    assert first_reads(registers, [(0, [op("INT_XOR", RDX, RDX, RDX), summed])]) == 2
    assert first_reads(registers, [(0, [op("COPY", RAX, RDX)])]) == 3, "taken in order"
    assert first_reads(registers, [(0, [op("COPY", RAX, Varnode(2, 0x38, 4))])]) == 1
    assert first_reads(registers, [(0, [op("COPY", RAX, Varnode(1, 0x38, 8))])]) == 0
    written = [op("COPY", RDX, RAX), op("COPY", RAX, RDX)]
    assert first_reads(registers, [(0, written[:1]), (4, written[1:])]) == 0
    zeroed = [op("INT_SUB", RDX, RDX, RDX), op("COPY", RAX, RDX)]
    assert first_reads(registers, [(0, zeroed)]) == 0, "a register less itself is zero"


def test_a_statement_is_needed_when_what_a_caller_sees_depends_on_it() -> None:
    """`x = 1; y = 2; g = x; return;`"""
    f = Built()
    x = f.local("x")
    y = f.local("y")
    f.statement(f.assign(x, f.const(1)))
    f.statement(f.assign(y, f.const(2)))
    read = f.read(x)
    f.statement(f.assign(global_place(f), read))
    f.returning()
    set_x, set_y, stored, returned = [op for op in f.body.ops if not isinstance(op, clike.LocalOp)]
    needs = Needs(f.function)
    assert needs.needed(set()) == {set_x, stored, returned}
    assert needs.needed({read.owner}) == {stored, returned}, "the read of x is taken away"
    assert set_y in needs.needed(set(), [y]), "y is read by what takes the work's place"
    needs.sweep([set_x, set_y])
    assert set_y.parent is None and set_x.parent is not None
    assert [op for op in f.body.ops if isinstance(op, clike.LocalOp)] == [x.owner]


def jumping_on(case: str) -> Built:
    """`if (x) goto L1; y = 2; g = 1; L1: return;`, the same with `g = 1` left out where
    nothing is to be "passed", or before the `goto` where it is "beside", or
    `while (x) { g = 1; goto L1; } L1: return;`."""
    f = Built()
    x, y = f.local("x"), f.local("y")
    with f.loop(f.read(x)) if case == "a loop left" else f.branch(f.read(x)):
        if case in ("a loop left", "beside"):
            f.statement(f.assign(global_place(f), f.const(1)))
        f.leap("L1")
    if case != "a loop left":
        f.statement(f.assign(y, f.const(2)))
    if case == "passed":
        f.statement(f.assign(global_place(f), f.const(1)))
    f.label("L1")
    f.returning()
    return f


def test_a_jump_is_needed_with_its_label_where_it_passes_what_is_needed() -> None:
    for case in ("passed", "nothing passed", "a loop left", "beside"):
        f = jumping_on(case)
        needed, stays = Needs(f.function).needed(set()), case in ("passed", "a loop left")
        jumps = [op for op in f.function.walk() if isinstance(op, clike.GotoOp | clike.LabelOp)]
        assert [op in needed for op in jumps] == [stays] * 2, case
        swept(f.function, set(Needs(f.function).statements))
        left = [op for op in f.function.walk() if isinstance(op, clike.GotoOp | clike.LabelOp)]
        assert left == (jumps if stays else []), case


def test_an_if_a_sweep_leaves_empty_is_taken_out() -> None:
    """`if (x) y = 2; return;`"""
    f = Built()
    x = f.local("x")
    y = f.local("y")
    arm = Block()
    with f.inside(arm):
        f.statement(f.assign(y, f.const(2)))
    f.block.add_op(clike.IfOp(regions=[f.region(f.read(x)), Region(arm), Region(Block())]))
    f.returning()
    Needs(f.function).sweep(list(arm.ops))
    assert [type(op) for op in f.body.ops] == [clike.ReturnOp], "x is read by nothing left"


def test_an_operation_with_a_constant_on_its_right_is_a_pair() -> None:
    f = Built()
    x = f.local("x")
    total = f.binary("+", f.binary("%", f.read(x), f.const(8)), f.read(x))
    below = f.binary("<", f.read(x), f.const(3))
    assert pairs(made(f, f.binary("&&", total, below))) == {("%", 8)}


def test_a_constant_argument_is_as_wide_as_its_value_needs() -> None:
    narrow = clike.IntType.of(32, True)
    wide = clike.IntType.of(64, True)
    assert [int_type(n) for n in (-(1 << 31), (1 << 31) - 1)] == [narrow, narrow]
    assert [int_type(n) for n in (1 << 31, -(1 << 31) - 1)] == [wide, wide]


def test_the_functions_digest_changes_with_what_outlining_may_name(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "program.ouro") as program:
        program.add_function(0x1000, "f")
        seen = [program.functions_digest()]
        program.set_function(0x1000, signature="int f(void)")
        assert program.functions_digest() == seen[0], "a signature is no name"
        program.rename_function(0x1000, "g")
        seen.append(program.functions_digest())
        program.set_function(0x1000, thunk="h")
        seen.append(program.functions_digest())
        program.set_function(0x1000, noreturn=True)
        seen.append(program.functions_digest())
        program.add_function(0x2000, "k")
        seen.append(program.functions_digest())
        assert len(set(seen)) == len(seen)
        program.remove_function(0x2000)
        assert program.functions_digest() == seen[-2]


def test_a_rename_changes_what_outlined_output_is_made_from(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "program.ouro") as program:
        program.add_function(0x1000, "f")
        program.add_function(0x2000, "g")
        analysis = SimpleNamespace(program=program)
        pipelines = (PassPipeline(emitter="c-high"), PassPipeline())
        before = [pipeline.fingerprint(analysis, 0x1000) for pipeline in pipelines]
        program.rename_function(0x2000, "h")
        after = [pipeline.fingerprint(analysis, 0x1000) for pipeline in pipelines]
        assert before[0] != after[0], "the call it may be given names g"
        assert before[1] == after[1], "plain C names no function it does not call"


def test_the_index_is_made_again_when_a_function_is_renamed(basic: Analysis) -> None:
    kept = index_of(basic)
    assert index_of(basic) is kept and "gcd" in kept.named and "main" not in kept.named
    gcd = basic.program.function_named("gcd")
    assert gcd is not None
    basic.program.rename_function(gcd.entry, "greatest")
    made = index_of(basic)
    basic.program.rename_function(gcd.entry, "gcd")
    assert made is not kept and "greatest" in made.named and "gcd" not in made.named


def test_machine_code_counts_its_kinds_of_work_but_pushes_and_pops() -> None:
    """A store at the stack pointer, a load, an addition, one of floating point, a branch
    back and two forward."""
    stack = Varnode(2, 0x20, 8)
    ram = Varnode(1, 0, 8)
    flag = Varnode(2, 0x200, 1)
    code = [
        (0x1000, [op("STORE", None, ram, stack, RAX), op("LOAD", RAX, ram, RDI)]),
        (0x1004, [op("INT_ADD", RAX, RAX, RDI), op("FLOAT_ADD", RAX, RAX, RAX)]),
        (0x1008, [op("CBRANCH", None, Varnode(1, 0x1000, 8), flag)]),
        (0x100C, [op("CBRANCH", None, Varnode(1, 0x2000, 8), flag)]),
        (0x1010, [op("CBRANCH", None, Varnode(1, 0x3000, 8), flag)]),
    ]
    assert words_of(code, stack) == Counter(load=1, add=1, float=1, branch=3, loop=1)


def test_c_counts_a_choice_as_a_branch_and_a_call_as_a_call() -> None:
    f = Built()
    x = f.local("x")
    chosen = f.select(f.read(x), f.call("g", f.read(x)), f.const(1))
    assert c_words(made(f, chosen)) == Counter(branch=1, call=1)


def test_the_likest_function_shares_the_rarest_kinds_of_work_and_little_else() -> None:
    """Of work that loads and exclusive-ors: `b` shares the rare exclusive-or; `c` shares
    only the load most have; `e` shares both and does five kinds more."""
    counts = [
        Counter(load=1, add=1),
        Counter(xor=1, add=1),
        Counter(load=1),
        Counter(load=1, branch=1),
        Counter(["load", "xor", "add", "branch", "mul", "shift", "or"]),
    ]
    functions = [
        Function(0x1000 * n, name, False, None, None, None) for n, name in enumerate("abcde")
    ]
    index = Index(functions, [64] * len(functions), counts)
    assert [found.name for found in index.nearest(Counter(load=1, xor=1), 1, 100)] == ["b"]
    assert index.nearest(Counter(load=1, xor=1), 1, 64) == [], "a function as big is a copy"


def test_values_outside_loops_are_candidates_and_addresses_too() -> None:
    """`x = x + 1; p = p + 4; while (x < 9) x = x * 2; return x;`"""
    f = Built(U32)
    x = f.local("x")
    p = f.local("p", clike.PointerType(U32))
    total = f.binary("+", f.read(x), f.const(1))
    f.statement(f.assign(x, total))
    properties = {"op": StringAttr("+")}
    step = clike.BinaryOp(
        operands=[f.read(p), f.const(4)],
        properties=properties,
        result_types=[clike.PointerType(U32)],
    )
    f.statement(f.assign(p, f.add(step)))
    with f.loop(f.binary("<", f.read(x), f.const(9))):
        f.statement(f.assign(x, f.binary("*", f.read(x), f.const(2))))
    f.returning(f.read(x))
    found = [op for op in candidates(f.function) if isinstance(op, clike.BinaryOp)]
    assert found == [total.owner, step]


def test_what_works_out_a_value_is_what_only_it_reads_in_its_own_block() -> None:
    """`(s * 2) - s` with `s = x + 1`, and `y + 1`."""
    f = Built()
    x = f.local("x")
    shared = f.binary("+", f.read(x), f.const(1))
    inner = f.binary("*", shared, f.const(2))
    f.statement(f.binary("-", inner, shared))
    assert subtree(inner.owner) == [inner.owner, inner.owner.operands[1].owner]
    y = f.local("y")
    alone = f.binary("+", f.read(y), f.const(1))
    f.statement(alone)
    assert y.owner not in subtree(alone.owner) and len(subtree(alone.owner)) == 3


def test_work_must_save_more_than_the_call_costs() -> None:
    """`y = 2; return *p + 1;`: a call of one argument is two operations, so the five of
    `*p + 1` save three, too few; `*p + 1 + 2` saves five."""
    for wanted, more in ((False, 0), (True, 1)):
        f = Built(U32)
        p = f.local("p", clike.PointerType(U32))
        f.statement(f.assign(f.local("y"), f.const(2)))
        top = f.binary("+", f.read(f.deref(p)), f.const(1))
        for _ in range(more):
            top = f.binary("+", top, f.const(2))
        f.returning(top)
        needs = Needs(f.function)
        assert (work_of(top.owner, needs, needs.needed(set())) is not None) == wanted


def test_made_up_addresses_differ_by_what_is_asked_and_by_test() -> None:
    pointer = (64, False, 4)
    first, second = (Inputs(Built().function).answer(test) for test in (0, 1))
    asked = (first(("param", 0), pointer), first(("param", 1), pointer))
    assert len({*asked, second(("param", 0), pointer)}) == 3


def test_a_run_notes_the_bytes_it_reads_that_a_test_makes_up(basic: Analysis) -> None:
    probe = Probe(basic)
    probe.read = set()
    probe._memory = Memory(basic.program, False, 0)
    segments = basic.program.segments()
    text = next(segment for segment in segments if segment.name == ".text").start
    written = next(segment for segment in segments if segment.writable).start
    for address in (STACK_TOP - 16, text, written):
        probe.read_memory(address, 4)
    assert probe.read == set(range(written, written + 4))


def test_a_run_may_store_on_its_own_stack_only() -> None:
    stored(None, STACK_TOP - 8, 8)
    with pytest.raises(Impure):
        stored(None, 0x10_0000_0000, 8)


def test_a_call_that_changes_nothing_of_a_function_of_the_program_is_run(basic: Analysis) -> None:
    """`return gcd(x);`, the call marked as changing nothing and not; and a call given an
    argument the run does not know, which is not followed even where `gcd` never reads it."""
    for pure, wanted in ((True, 6), (False, 77)):
        f = Built(U32)
        x = f.local("x")
        properties = {"callee": StringAttr("gcd")} | ({"pure": IntAttr(1)} if pure else {})
        call = clike.CallOp(operands=[[f.read(x)]], properties=properties, result_types=[U32])
        f.returning(f.add(call))
        machine = Machine(f.function, basic.program, 8, {})
        given = outliner_of(basic, f).answer(machine, lambda key, kind: 77)
        assert given(("call", "gcd", 0, (12, 18)), (32, False, 0)) == wanted
        assert given(("call", "gcd", 0, (12, 18, None)), (32, False, 0)) == 77


def test_a_call_followed_has_steps_enough_for_a_long_loop(basic: Analysis) -> None:
    memory = Memory(basic.program, False, 0)
    found = outliner_of(basic).follow(named_in(basic, "gcd"), (fib(31), fib(30)), memory)
    assert found == 1, "1,063 steps"


def test_a_call_followed_is_kept_only_where_it_read_nothing_made_up(data: Analysis) -> None:
    outliner = outliner_of(data)
    max_of = named_in(data, "max_of")
    given = [Memory(data.program, False, seed) for seed in (0, 1)]
    found = [outliner.follow(max_of, (0x10_0000_0000, 3), memory) for memory in given]
    assert found[0] != found[1]


def test_a_function_agrees_with_work_within_the_steps_the_work_took(basic: Analysis) -> None:
    """With one statement run, 564 steps: `gcd` takes 343 for two Fibonacci numbers and
    1,063 for two larger ones. `classify` gives -1 as 32 bits of an int."""
    outliner = outliner_of(basic)
    memory = Memory(basic.program, False, 0)

    def seen(value: int) -> Seen:
        return Seen([0], [value], [{}], [memory], [set()], [1])

    gcd = named_in(basic, "gcd")
    assert outliner.agrees(gcd, constants(fib(11), fib(10)), seen(1), (32, False, 0))
    assert not outliner.agrees(gcd, constants(fib(31), fib(30)), seen(1), (32, False, 0))
    assert outliner.agrees(named_in(basic, "classify"), constants(9), seen(-1), (32, True, 0))


def test_a_function_that_stores_outside_its_stack_gives_nothing(data: Analysis) -> None:
    memory = Memory(data.program, False, 0)
    assert outliner_of(data).called(named_in(data, "apply"), [0, 3, 4], memory, 10_000)[0] is None


def test_work_is_matched_only_where_enough_tests_know_its_value(basic: Analysis) -> None:
    f = Built(U32)
    top = f.binary("+", f.read(f.local("x")), f.const(1))
    f.returning(top)
    outliner = outliner_of(basic, f)
    work = Work(top.owner, [top.owner], [], 1)
    memory = Memory(basic.program, False, 0)

    def runs(known: int) -> list[Ran]:
        return [Ran(seen={top.owner: (n, {}, memory)} if n < known else {}) for n in range(TESTS)]

    assert outliner.seen(work, runs(TESTS // 3)) is None, "a third of the tests is not enough"
    found = outliner.seen(work, runs(TESTS // 2))
    assert found is not None and found.tests == list(range(TESTS // 2))


def test_a_function_of_more_arguments_than_a_call_is_given_is_not_tried(
    basic: Analysis, monkeypatch: pytest.MonkeyPatch
) -> None:
    outliner = outliner_of(basic)
    gcd = named_in(basic, "gcd")
    monkeypatch.setattr(outliner, "agrees", lambda *given: True)
    seen = Seen([0], [1], [{}], [Memory(basic.program, False, 0)], [set()], [1])
    outliner.arities[gcd.entry] = ARITY + 1
    assert outliner.search(gcd, list(constants(1, 2)), seen, (32, False, 0)) is None
    outliner.arities[gcd.entry] = ARITY
    assert outliner.search(gcd, list(constants(1, 2)), seen, (32, False, 0)) is not None


def test_an_array_given_as_an_argument_is_read_as_a_pointer_to_its_first_element() -> None:
    frame = Built().local("frame", clike.ArrayType(U32, IntAttr(4)))
    (read,) = built(("read", frame))
    assert read.results[0].type == clike.PointerType(U32)


def kept(kind: Attribute) -> clike.NameOp:
    """The global `g`, which the program has at 0x2000, read as a `kind`."""
    properties = {"text": StringAttr("g"), "address": IntAttr(0x2000)}
    return clike.NameOp(properties=properties, result_types=[clike.LValueType(kind)])


@pytest.mark.parametrize("kind", [U32, clike.ArrayType(U32, IntAttr(4))])
def test_a_global_given_as_an_argument_is_named_as_the_work_names_it(kind: Attribute) -> None:
    name = kept(kind)
    again, taken = built(("addr", name))
    assert again is not name and again.is_structurally_equivalent(name)
    # The name of an array is its address already.
    assert isinstance(taken, clike.AddrOp if kind == U32 else clike.ReadOp)
    assert taken.results[0].type == clike.PointerType(U32)


def test_arguments_tried_are_the_variables_numbers_and_globals_the_work_could_use(
    basic: Analysis,
) -> None:
    """`x = 9; y = 70000; &v; stack_8; return x % 8 + g;`"""
    f = Built(U32)
    x = f.local("x")
    v = f.local("v", clike.IntType.of(32, True))
    f.statement(f.assign(x, f.const(9)))
    f.statement(f.assign(f.local("y"), f.const(70000)))
    f.statement(f.add(clike.AddrOp(operands=[v], result_types=[clike.PointerType(clike.held(v))])))
    stack = clike.NameOp(
        properties={"text": StringAttr("stack_8")}, result_types=[clike.LValueType(U32)]
    )
    f.statement(f.read(f.add(stack)))
    f.statement(f.read(f.add(kept(U8))))
    top = f.binary("+", f.binary("%", f.read(x), f.const(8)), f.read(f.add(kept(U32))))
    f.returning(top)
    machine = Machine(f.function, basic.program, 8, {})
    memory = Memory(basic.program, False, 0)
    gone = subtree(top.owner)
    atoms = Atoms(
        Work(top.owner, gone, [], len(gone)),
        Seen([0], [0], [{}], [memory], [set()], [1]),
        machine,
        Needs(f.function),
    )
    recipes = dict(atoms.recipes())
    assert recipes[("op", x, "%", 8)] == 1, "the work's own operation and constant"
    assert ("const", 3, int_type(3)) in recipes, "a small number"
    assert ("const", 70000, int_type(70000)) not in recipes, "a number too big to be a count"
    # The global, once for each type it is read as, and nothing of the caller's stack.
    assert [
        (r[1].text.data, clike.held(r[1].result), atoms.value(r, 0))
        for r in recipes
        if r[0] == "addr"
    ] == [("g", U8, 0x2000), ("g", U32, 0x2000)]
    memory.store(machine.homes[v][0], 4, -1)
    assert atoms.read(v, 0) == -1, "as its type holds it"


@pytest.mark.parametrize(
    ("kind", "wanted"),
    [
        (U32, ["%", "*", "+"]),
        (clike.PointerType(U32), ["+"]),
        (clike.FloatType.of(64), ["*", "+"]),
    ],
)
def test_an_argument_takes_no_operation_that_the_type_of_a_variable_has_not(
    basic: Analysis, kind: Attribute, wanted: list[str]
) -> None:
    """`p` beside `k % 11 + k * 3 + (k + 5)`: there is no `p % 11` where `p` is a pointer."""
    f = Built(U32)
    p, k = param(f, "p", kind), param(f, "k", U32)
    f.statement(f.read(p))
    terms = [
        f.binary(symbol, f.read(k), f.const(n)) for symbol, n in (("%", 11), ("*", 3), ("+", 5))
    ]
    top = f.binary("+", f.binary("+", terms[0], terms[1]), terms[2])
    f.returning(top)
    atoms = arguments_of(basic, f, top)
    atoms.inputs = [p]
    assert sorted(r[2] for r, _ in atoms.recipes() if r[0] == "op") == wanted
    assert atoms.made()


def test_the_call_that_takes_the_works_place_changes_nothing(basic: Analysis) -> None:
    f = Built(U32)
    x = f.local("x")
    top = f.binary("+", f.read(x), f.const(1))
    f.returning(top)
    gone = subtree(top.owner)
    work = Work(top.owner, gone, [], len(gone))
    outliner_of(basic, f).replace(work, named_in(basic, "gcd"), (Atom(("read", x), (0,), 0),))
    (call,) = [op for op in f.function.walk() if isinstance(op, clike.CallOp)]
    assert call.callee is not None and call.callee.data == "gcd" and call.pure is not None


def test_what_outlining_leaves_read_once_is_written_where_it_is_read(
    basic: Analysis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`x = 7; return x;`, after outlining that found something and that found nothing."""
    context = FunctionContext(basic, named_in(basic, "main").entry, {})
    for found in (True, False):
        answers = iter([found, False])
        monkeypatch.setattr(Outliner, "once", lambda self, answers=answers: next(answers))
        f = Built(U32)
        x = f.local("x")
        f.statement(f.assign(x, f.const(7)))
        f.returning(f.read(x))
        outline_module.Outline().apply(ModuleOp([f.function]), context)
        assigned = any(isinstance(op, clike.AssignOp) for op in f.function.walk())
        assert assigned is not found, "folded only where something was outlined"


def fib_is_77(made: Answer) -> Answer:
    """`made`, but for `fib`, which calls itself and so is not followed."""
    return lambda key, kind: 77 if key[1] == "fib" else made(key, kind)


def test_the_outlined_main_prints_what_its_source_works_out(basic: Analysis) -> None:
    """`main` with its copies of four functions written as calls, which a run follows into
    the emulator; `fib` calls itself, so it is answered with a number."""
    function = raised(basic, "main", "outline")
    pure = [op for op in function.walk() if isinstance(op, clike.CallOp) and op.pure is not None]
    assert {op.callee.data for op in pure if op.callee} == {"gcd", "classify", "sum_to", "collatz"}
    machine = Machine(function, basic.program, basic.pointer_size, {})
    outliner = Outliner(function, FunctionContext(basic, named_in(basic, "main").entry, {}))
    for argc, n in [(1, 10), (2, 0), (2, 1), (2, 5), (2, 7), (2, 12), (2, 100)]:
        given = outliner.answer(machine, fib_is_77(main_given(argc, n)))
        found = machine.run(given, Memory(basic.program, False, 7))
        calls = [event for event in found.events if event[0] == "call"]
        values = [value for value, _, _ in calls[-1][2][2:]]
        assert found.finished and values == [*printed(n)[:1], 77, *printed(n)[1:]], (argc, n)


def test_a_function_with_a_jump_back_is_left_as_it_is(
    basic: Analysis, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Made(Exception):
        """An outliner was made."""

    def made_one(*given: object) -> None:
        raise Made

    monkeypatch.setattr(outline_module, "Outliner", made_one)
    context = FunctionContext(basic, named_in(basic, "main").entry, {})
    f = Built()
    f.leap("L1")
    f.label("L1")
    f.returning()
    with pytest.raises(Made):
        outline_module.Outline().apply(ModuleOp([f.function]), context)
    g = Built()
    g.label("L1")
    g.leap("L1")
    outline_module.Outline().apply(ModuleOp([g.function]), context)


# Statements that act


def test_a_function_stands_for_statements_when_small_on_whole_numbers_and_acting() -> None:
    calls, stores = Counter(call=1), Counter(store=1)
    assert acting(function(), 64, calls) and acting(function(), LARGEST, stores)
    assert not acting(function(), 64, WORK), "it only works out a value"
    assert not acting(function(thunk="h"), 64, calls)
    assert not acting(function(noreturn=True), 64, calls)
    assert not acting(function(), 0, calls) and not acting(function(), LARGEST + 1, calls)
    assert not acting(function(), 64, calls + Counter(float=1)), "it works on floating point"


def test_a_call_acts_unless_it_changes_nothing_and_a_store_unless_to_a_variable() -> None:
    f = Built()
    x, p = f.local("x"), f.local("p", clike.PointerType(U32))
    properties = {"callee": StringAttr("g"), "pure": IntAttr(1)}
    pure = f.add(clike.CallOp(operands=[[]], properties=properties, result_types=[U32]))
    assert not acts(made(f, f.assign(x, pure)))
    assert acts(made(f, f.assign(x, f.call("g"))))
    assert acts(made(f, f.assign(f.deref(p), f.const(1))))


def test_the_calls_of_machine_code_are_named_as_c_names_them(
    basic: Analysis, arm: Analysis
) -> None:
    assert calls_of(arm, named_in(arm, "reverse").entry) == {"strlen"}, "a stub by its import"
    assert calls_of(arm, named_in(arm, "apply").entry) == {"*"}, "a call through a pointer"
    assert calls_of(arm, named_in(arm, "dot").entry) == frozenset()
    assert calls_of(basic, named_in(basic, "fib").entry) == {"fib"}


def test_a_jump_is_a_call_where_it_leaves_the_function(arm: Analysis) -> None:
    """A call through a pointer is one of `*`, and so is a computed jump to none of the
    function's own code; a jump out of it is a call of where it goes, and a jump within
    the p-code of one instruction is none."""
    program = arm.program
    switch = SimpleNamespace(xrefs_from=lambda _: [SimpleNamespace(target=8, kind="jump")])
    jumps = cast(ProgramDB, switch)
    out, within = (lambda _: False), (lambda _: True)
    assert call_in(program, 0, op("CALLIND", None, RAX), out) == "*"
    assert call_in(jumps, 0, op("BRANCHIND", None, RAX), out) == "*"
    assert call_in(jumps, 0, op("BRANCHIND", None, RAX), within) is None, "a switch"
    reverse = Varnode(arm.language.default_space, named_in(arm, "reverse").entry, 8)
    assert call_in(program, 0, op("BRANCH", None, reverse), out) == "reverse"
    assert call_in(program, 0, op("CBRANCH", None, reverse, RAX), within) is None
    assert call_in(program, 0, op("BRANCH", None, Varnode(0, 2, 8)), out) is None, "relative"


def test_the_calls_of_c_are_named_by_their_callee_or_as_through_a_pointer() -> None:
    f = Built()
    x = f.local("x")
    through = f.add(clike.CallOp(operands=[[f.read(x)]], result_types=[U32]))
    assert calls_in(made(f, f.call("g", through))) == {"g", "*"}


def test_only_functions_that_make_the_same_calls_stand_for_statements() -> None:
    functions = [
        Function(0x1000 * n, name, False, None, None, None) for n, name in enumerate("abc")
    ]
    calls = [frozenset({"strlen"}), frozenset({"strlen", "printf"}), frozenset({"*"})]
    index = Index(functions, [64] * 3, [Counter(call=1)] * 3, calls)
    assert [found.name for found in index.nearest(Counter(call=1), 3, 100, calls[0])] == ["a"]
    assert len(index.nearest(Counter(call=1), 3, 100)) == 3, "any, where no calls are given"
    assert index.callsets == set(calls)


def test_a_run_of_statements_that_acts_and_sets_one_variable_read_after_it_is_a_span() -> None:
    """`x = g(1); y = x + 1; *p = y; return y;`. A run with the `return` leaves early;
    the first three are all the function does; the addition alone acts on nothing."""
    f = Built(U32)
    x, y, p = f.local("x"), f.local("y"), f.local("p", clike.PointerType(U32))
    f.statement(f.assign(x, f.call("g", f.const(1))))
    f.statement(f.assign(y, f.binary("+", f.read(x), f.const(1))))
    f.statement(f.assign(f.deref(p), f.read(y)))
    f.returning(f.read(y))
    statements = list(f.body.ops)[3:]
    found = {
        (tuple(statements.index(op) for op in span.statements), span.live, span.calls)
        for span in spans(f.function)
    }
    assert found == {
        ((0,), x, frozenset({"g"})),
        ((0, 1), y, frozenset({"g"})),
        ((1, 2), y, frozenset()),
        ((2,), None, frozenset()),
    }


def test_a_run_that_sets_two_variables_read_after_it_or_is_in_a_loop_is_no_span() -> None:
    """`x = g(); y = h(); while (x) { k(); break; } return x + y;`. The loop's own body
    is no span, and its `break` leaves it, but not the loop."""
    f = Built(U32)
    x, y = f.local("x"), f.local("y")
    f.statement(f.assign(x, f.call("g")))
    f.statement(f.assign(y, f.call("h")))
    with f.loop(f.read(x)):
        f.statement(f.call("k"))
        f.jump(clike.BreakOp)
    f.returning(f.binary("+", f.read(x), f.read(y)))
    statements = list(f.body.ops)[2:]
    found = {
        (tuple(statements.index(op) for op in span.statements), span.live)
        for span in spans(f.function)
    }
    assert found == {((0,), x), ((1,), y), ((2,), None), ((1, 2), y)}
    loop = statements[2]
    body = [inner for op in loop.regions[1].block.ops for inner in op.walk()]
    assert leaves(body, set(body)) and not leaves(list(loop.walk()), set(loop.walk()))


def test_a_run_a_jump_enters_or_leaves_is_no_span() -> None:
    """`if (g(1)) goto L1; h(); L1: k(); m(); return;`. All before the `return` is all the
    function does."""
    f = Built()
    with f.branch(f.call("g", f.const(1))):
        f.leap("L1")
    f.statement(f.call("h"))
    f.label("L1")
    f.statement(f.call("k"))
    f.statement(f.call("m"))
    f.returning()
    statements = list(f.body.ops)
    found = {tuple(statements.index(op) for op in span.statements) for span in spans(f.function)}
    assert found == {(0, 1, 2), (0, 1, 2, 3), (1,), (3,), (3, 4), (4,)}


def test_a_call_must_save_more_than_it_costs_over_the_statements() -> None:
    f = Built()
    x = f.local("x")
    one = constants(1)
    assert spares(Span([], Block(), None, frozenset(), 3 + GAIN), one)
    assert not spares(Span([], Block(), None, frozenset(), 2 + GAIN), one)
    assert not spares(Span([], Block(), x, frozenset(), 3 + GAIN), one), "an assignment too"


def replayed(arm: Analysis, chosen: Callable[[Span], bool]) -> tuple[Replayed, Span, Seen, Machine]:
    """What the largest run of statements of AArch64 `main` that `chosen` takes did."""
    function = raised(arm, "main", "copies")
    span = max((span for span in spans(function) if chosen(span)), key=lambda s: s.size)
    machine = Machine(function, arm.program, arm.pointer_size, {})
    seen = span_seen(span, runs_of_main(arm, span, machine), arm.program)
    assert seen is not None
    return Replayed(arm, span, seen, machine), span, seen, machine


def runs_of_main(arm: Analysis, span: Span, machine: Machine) -> list[Ran]:
    context = FunctionContext(arm, named_in(arm, "main").entry, {})
    watched = frozenset([span.statements[0], span.end])
    return Outliner(machine.function, context).tested(machine, watched)


Event = tuple[Any, ...]


def of_kind(kind: str, change: Callable[[Event], list[Event]]) -> Callable[[Event], list[Event]]:
    """`change` made of each event of `kind`, and the others kept."""
    return lambda event: change(event) if event[0] == kind else [event]


# What statements did, made otherwise in a way a function that does what they did does not.
OTHERWISE: dict[str, Callable[[Event], list[Event]]] = {
    "no store": of_kind("store", lambda e: []),
    "nothing at all": lambda e: [],
    "a call given back another value": of_kind("call", lambda e: [(*e[:3], 1, *e[4:])]),
    "a call of another function": of_kind("call", lambda e: [(e[0], "puts", *e[2:])]),
    "a store in place of the call": of_kind("call", lambda e: [("store", *e[1:])]),
    "more arguments than registers": of_kind("call", lambda e: [(*e[:2], e[2] * 5, *e[3:])]),
    "a store elsewhere": of_kind("store", lambda e: [("store", e[1] + 4, *e[2:])]),
    "a store of another value": of_kind("store", lambda e: [(*e[:3], 1 + (e[3] or 0))]),
    "a call more": of_kind("call", lambda e: [e, e]),
}


def test_a_function_stands_for_statements_that_make_its_calls_and_stores(arm: Analysis) -> None:
    """`counter++; local_10 = (*table[argc % 3])(6, 7);`, a copy of `apply` in `main`."""
    found, span, seen, machine = replayed(arm, lambda span: span.calls == {"*"})
    given = argc_and(seen, machine, 6, 7)
    apply = named_in(arm, "apply")
    assert span.live is not None and found.agrees(apply, given)
    assert all(seen.reads), "it reads `counter` and the table, which the file does not fix"
    assert not found.agrees(apply, (given[0], given[2], given[1])), "handed other values"
    assert not found.agrees(apply, raised_after_the_first_test(given)), (
        "handed the same in the first test only"
    )
    for why, change in OTHERWISE.items():
        other = replace(
            seen, events=[[new for event in each for new in change(event)] for each in seen.events]
        )
        assert not Replayed(arm, span, other, machine).agrees(apply, given), why
    runs = runs_of_main(arm, span, machine)
    assert span_seen(span, runs[: ENOUGH - 1], arm.program) is None, "too few tests"


def test_a_function_reads_what_the_statements_read_but_for_what_an_argument_reads(
    arm: Analysis,
) -> None:
    _, span, seen, machine = replayed(arm, lambda span: span.calls == {"*"})
    first, *rest = argc_and(seen, machine, 6, 7)
    more = replace(seen, reads=[reads | {0x10} for reads in seen.reads])
    replay = Replayed(arm, span, more, machine)
    assert not replay.agrees(named_in(arm, "apply"), (first, *rest))
    reading = replace(first, reads=({0x10},) * len(seen.tests))
    assert replay.agrees(named_in(arm, "apply"), (reading, *rest))


def raised_after_the_first_test(given: tuple[Atom, ...]) -> tuple[Atom, ...]:
    """`given`, with its first argument one more in every test but the first."""
    first, *rest = given[0].values
    return (replace(given[0], values=(first, *(cast(int, v) + 1 for v in rest))), *given[1:])


def argc_and(seen: Seen, machine: Machine, *numbers: int) -> tuple[Atom, ...]:
    """`argc`, then `numbers`, as arguments in each test seen."""
    argc = next(op.results[0] for op in machine.function.walk() if isinstance(op, clike.ParamOp))
    read = Atom(("read", argc), tuple(variables[argc] for variables in seen.variables), 0)
    count = len(seen.tests)
    return (read, *(replace(atom, values=atom.values * count) for atom in constants(*numbers)))


def called_first(span: Span) -> bool:
    """Whether a run of statements calls `strlen` first, and sets no variable read after."""
    first = span.statements[0].walk()
    return (
        span.calls == {"strlen"}
        and span.live is None
        and any(isinstance(op, clike.CallOp) for op in first)
    )


def test_a_function_stands_for_statements_only_where_it_leaves_memory_as_they_did(
    arm: Analysis,
) -> None:
    """The copy of `reverse` in `main`, which swaps the bytes of `main`'s own array."""
    found, span, seen, machine = replayed(arm, called_first)
    frame = next(place for place in machine.homes if isinstance(clike.held(place), clike.ArrayType))
    given = (Atom(("read", frame), (machine.homes[frame][0],) * len(seen.tests), 0),)
    reverse = named_in(arm, "reverse")
    assert span.live is None and found.agrees(reverse, given)
    shifted = (replace(given[0], values=tuple(v + 1 for v in given[0].values)),)
    assert not found.agrees(reverse, shifted), "a byte further on"
    other = replace(seen, after=[after | {machine.homes[frame][0]: 0x100} for after in seen.after])
    assert not Replayed(arm, span, other, machine).agrees(reverse, given)


def test_two_values_are_alike_to_their_width_and_an_unknown_only_to_an_unknown() -> None:
    assert alike(-1, 0xFFFF_FFFF, 32) and alike(1, 1 + (1 << 32), 32)
    assert not alike(1 << 31, 0, 32) and not alike(1, 2, 8)
    assert alike(None, None, 32) and not alike(None, 0, 32) and not alike(0, None, 32)


def test_a_call_in_a_replay_is_answered_as_the_statements_call_was(basic: Analysis) -> None:
    """On x86-64: it gives back what theirs gave, leaves the argument registers unknown,
    takes the return address off the stack, and forgets what it was handed a pointer
    into where theirs changed memory; and what it gives back is read as their type."""
    conventions = basic.conventions
    first, second = conventions.default.integer_arguments[:2]
    result = conventions.default.integer_result
    assert result is not None
    home = (OWN_START + 0x1000, 16)
    word = (64, False, 0)
    vm = Replay(basic)
    vm.memory = Memory(basic.program, False, 1)
    vm.memory.store(home[0], 4, 7)
    vm.events = [("call", "gcd", [(home[0] + 4, word, None), (18, word, None)], 6, True)]
    vm.at, vm.homes = 0, [home]
    for name, value in ((first, home[0] + 4), (second, 18), (conventions.stack_pointer, 0x7000)):
        vm.set_register(name, value)
    assert answered(vm, named_in(basic, "gcd").entry)
    assert vm.get_register(result) == 6 and vm.get_register(second) is None
    assert vm.get_register(conventions.stack_pointer) == 0x7008
    assert vm.memory.load(home[0], 4) is None
    vm.set_register(result, (1 << 32) + 5)
    assert vm.result((32, True, 0)) == 5


def test_a_call_with_more_arguments_than_registers_is_not_answered(basic: Analysis) -> None:
    # Those past the registers are on the stack, where a replay does not hold them to
    # the statements' call: it refuses the call rather than compare some of them.
    registers = basic.conventions.default.integer_arguments
    vm = Replay(basic)
    for name in registers:
        vm.set_register(name, 0)
    vm.events = [("call", "gcd", [(0, (64, False, 0), None)] * (len(registers) + 1), 0, False)]
    vm.at = 0
    with pytest.raises(Impure):
        answered(vm, named_in(basic, "gcd").entry)


def test_a_runs_own_memory_is_compared_but_for_the_emulators_stack(basic: Analysis) -> None:
    memory = Memory(basic.program, False, 0)
    memory.update({OWN_START + 0x1000: 1, STACK_TOP - 8: 2, 0x2000: 3})
    assert own_bytes(memory) == {OWN_START + 0x1000: 1}


def test_the_call_put_in_is_handed_its_arguments_in_order_and_sets_the_variable() -> None:
    f = Built()
    x = f.local("x")
    ops = list(call_statement(function(), constants(6, 7), x).value.block.ops)
    call = next(op for op in ops if isinstance(op, clike.CallOp))
    assert call.callee is not None and call.callee.data == "g"
    assert [cast(clike.ConstOp, value.owner).value.data for value in call.arguments] == [6, 7]
    assignment = next(op for op in ops if isinstance(op, clike.AssignOp))
    assert assignment.operands[0] is x and assignment.operands[1] is call.results[0]


def test_a_sweep_takes_away_only_what_was_needed_before_and_is_not_now() -> None:
    """`x = 1; y = 2; return 2;` where only `y = 2` was needed before: it goes, and `y`
    with it, and `x = 1` stays."""
    f = Built(U32)
    x, y = f.local("x"), f.local("y")
    f.statement(f.assign(x, f.const(1)))
    f.statement(f.assign(y, f.const(2)))
    f.returning(f.const(2))
    set_x, set_y, returned = [op for op in f.body.ops if not isinstance(op, clike.LocalOp)]
    swept(f.function, {set_y})
    assert list(f.body.ops) == [x.owner, set_x, returned]


def test_runs_of_statements_are_tried_largest_first(
    arm: Analysis, monkeypatch: pytest.MonkeyPatch
) -> None:
    tried: list[int] = []
    monkeypatch.setattr(Outliner, "outlined", lambda *_: False)
    monkeypatch.setattr(Outliner, "stood_for", lambda _, span, *__: tried.append(span.size))
    function = raised(arm, "main", "copies")
    Outliner(function, FunctionContext(arm, named_in(arm, "main").entry, {})).once()
    assert len(set(tried)) > 1 and tried == sorted(tried, reverse=True)


def test_a_function_stands_for_statements_of_a_larger_caller_where_it_saves_enough(
    arm: Analysis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy of `apply` in `main` is written as the call, but not were `main` no larger
    than `apply`, nor were a call to save more than the copy holds. Where something in it
    came out one way in every run it is run more often, and is the call still."""
    function = raised(arm, "main", "copies")
    span = max((span for span in spans(function) if span.calls == {"*"}), key=lambda s: s.size)
    machine = Machine(function, arm.program, arm.pointer_size, {})
    needs = Needs(function)
    before = needs.needed(set())

    value = next(
        op for op in span.ops() if op.results and not isinstance(op, clike.ConstOp)
    ).results[0]

    def stands(caller: str) -> tuple[bool, int]:
        outliner = Outliner(function, FunctionContext(arm, named_in(arm, caller).entry, {}))
        outliner.watched = frozenset([span.statements[0], span.end])
        runs = outliner.tested(machine, outliner.watched)
        for run in runs:
            run.ways[value] = {True}
        return outliner.stood_for(span, runs, machine, needs, before), len(runs)

    assert stands("apply") == (False, 32)
    with monkeypatch.context() as patched:
        patched.setattr(outline_module, "GAIN", span.size)
        assert stands("main") == (False, 32)
    assert stands("main") == (True, 256)


# Algorithms


@pytest.fixture(scope="module")
def stripped(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Analysis]:
    place = tmp_path_factory.mktemp("outline")
    with analysed(place, CORPUS / "elf-x86_64" / "basic.stripped") as found:
        yield found


ABSTRACT = {"outline": {"abstractions": True}}


def gcd_of_copies(name: str, acting: bool = True) -> Built:
    """`g(); x = a; y = b; while (y != 0) { t = x % y; x = y; y = t; } return x;`, named
    `name`: with `g()`, a function that does more than the loop, which the outliner never
    writes as one call; without it, one that is all the loop."""
    f = Built(U32)
    f.function.properties["sym_name"] = StringAttr(name)
    a, b = param(f, "a"), param(f, "b")
    x, y, t = f.local("x"), f.local("y"), f.local("t")
    if acting:
        f.statement(f.call("g"))
    f.statement(f.assign(x, f.read(a)))
    f.statement(f.assign(y, f.read(b)))
    with f.loop(f.binary("!=", f.read(y), f.const(0))):
        f.statement(f.assign(t, f.binary("%", f.read(x), f.read(y))))
        f.statement(f.assign(x, f.read(y)))
        f.statement(f.assign(y, f.read(t)))
    f.returning(f.read(x))
    return f


def gcd_in_place() -> Built:
    """`while (b != 0) { t = a % b; a = b; b = t; } return a;`, which works on its
    parameters themselves."""
    f = Built(U32)
    a, b = param(f, "a"), param(f, "b")
    t = f.local("t")
    with f.loop(f.binary("!=", f.read(b), f.const(0))):
        f.statement(f.assign(t, f.binary("%", f.read(a), f.read(b))))
        f.statement(f.assign(a, f.read(b)))
        f.statement(f.assign(b, f.read(t)))
    f.returning(f.read(a))
    return f


def applied_in(function: clike.FuncOp) -> list[cs.ApplyOp]:
    return [op for op in function.walk() if isinstance(op, cs.ApplyOp)]


def test_work_no_function_gives_is_an_algorithm_where_the_output_asks(data: Analysis) -> None:
    """The O2 data program has no `gcd`, so a loop that works one out is the abstraction,
    of the two values it starts from, where abstractions are asked for, and not in a
    function of that name, which would then read as a call of itself."""
    entry = named_in(data, "main").entry
    found: list[cs.ApplyOp] = []
    for options, name, wanted in (({}, "f", 0), (ABSTRACT, "gcd", 0), (ABSTRACT, "f", 1)):
        f = gcd_of_copies(name)
        outline_module.Outline().apply(
            ModuleOp([f.function]), FunctionContext(data, entry, options)
        )
        found = applied_in(f.function)
        loops = [op for op in f.function.walk() if isinstance(op, clike.WhileOp)]
        assert (len(found), len(loops)) == (wanted, 1 - wanted), (options, name)
    (made,) = found
    assert made.abstraction.data == "gcd"
    places = [cast(clike.ReadOp, value.owner).place.owner for value in made.arguments]
    assert sorted(cast(clike.ParamOp, place).sym_name.data for place in places) == ["a", "b"]


def given_names(made: cs.ApplyOp) -> list[str]:
    """The parameters each argument of `made` reads, by name."""
    places = [cast(clike.ReadOp, value.owner).place.owner for value in made.arguments]
    return sorted(cast(clike.ParamOp, place).sym_name.data for place in places)


def test_a_function_that_is_all_an_algorithm_is_that_algorithm_of_what_it_was_given(
    data: Analysis,
) -> None:
    """A function that is all a gcd, worked on its parameters or on copies of them, is
    `return gcd(a, b);` where abstractions are asked for, of the parameters as they were
    given, though the loop leaves them otherwise; and is left where they are not."""
    entry = named_in(data, "main").entry
    for options, f in (
        ({}, gcd_in_place()),
        (ABSTRACT, gcd_in_place()),
        (ABSTRACT, gcd_of_copies("f", acting=False)),
    ):
        outline_module.Outline().apply(
            ModuleOp([f.function]), FunctionContext(data, entry, options)
        )
        found = applied_in(f.function)
        loops = [op for op in f.function.walk() if isinstance(op, clike.WhileOp)]
        if not options:
            assert (len(found), len(loops)) == (0, 1)
            continue
        (made,) = found
        assert not loops and given_names(made) == ["a", "b"]
        assert isinstance(made.parent_op(), clike.ReturnOp)


def test_the_parameters_all_a_function_does_sets_are_still_its_likeliest_arguments(
    data: Analysis,
) -> None:
    """`gcd_in_place` sets both its parameters, but all it does starts from them, as it
    was given them: they rank with what the work reads that is set before it."""
    f = gcd_in_place()
    outliner = Outliner(f.function, FunctionContext(data, named_in(data, "main").entry, ABSTRACT))
    needs = Needs(f.function)
    (work,) = [w for op in candidates(f.function) if (w := work_of(op, needs, needs.needed(set())))]
    machine = Machine(f.function, data.program, data.pointer_size, {})
    seen = outliner.seen(work, outliner.tested(machine, frozenset([work.top])))
    assert work.whole and seen is not None
    atoms = Atoms(work, seen, machine, needs).made()
    reads = [atom for atom in atoms if atom.recipe[0] == "read"]
    assert sorted(cast(clike.ParamOp, atom.recipe[1].owner).sym_name.data for atom in reads) == [
        "a",
        "b",
    ]
    assert {atom.rank for atom in reads} == {0}


def test_a_programs_own_function_comes_before_an_algorithm_but_not_for_a_copy(
    basic: Analysis,
) -> None:
    """The O2 basic program has `gcd`: a loop that works one out, in a function that does
    more, is a call of it even where abstractions are asked for. A function that is all
    the loop is a copy of it, not its caller: it is the abstraction where they are asked
    for, and left where they are not."""
    entry = named_in(basic, "main").entry
    for options, more, wanted in ((ABSTRACT, True, (1, 0)), ({}, False, (0, 0))):
        f = gcd_of_copies("f", more)
        outline_module.Outline().apply(
            ModuleOp([f.function]), FunctionContext(basic, entry, options)
        )
        calls = [op for op in f.function.walk() if isinstance(op, clike.CallOp) and op.callee]
        mine = [op for op in calls if op.callee and op.callee.data == "gcd"]
        assert (len(mine), len(applied_in(f.function))) == wanted, (options, more)
    f = gcd_of_copies("f", acting=False)
    outline_module.Outline().apply(ModuleOp([f.function]), FunctionContext(basic, entry, ABSTRACT))
    calls = [op for op in f.function.walk() if isinstance(op, clike.CallOp)]
    assert not calls and [op.abstraction.data for op in applied_in(f.function)] == ["gcd"]


@pytest.fixture(scope="module")
def flattened(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Analysis]:
    place = tmp_path_factory.mktemp("outline")
    with analysed(place, CORPUS / "obf-x86_64" / "flatten.O1") as found:
        yield found


def test_a_flattened_gcd_is_the_algorithm_of_what_it_reads_of_its_parameters(
    flattened: Analysis,
) -> None:
    """`flat_gcd`, a gcd whose flow is flattened into a loop over states, has its second
    parameter in a register of 64 bits, of which it works on the 32 `narrow` later
    leaves it: it is `return gcd(param_1, (uint32_t)param_2);`, and answers so."""
    function = raised(flattened, "flat_gcd", "outline", "c-abstract")
    (made,) = applied_in(function)
    first, second = (value.owner for value in made.arguments)
    assert isinstance(first, clike.ReadOp) and isinstance(second, clike.CastOp)
    assert second.results[0].type == clike.IntType.of(32, False)
    machine = Machine(function, flattened.program, flattened.pointer_size, {})
    for a, b in ((12, 18), (7, 0), (0, 9), (48, (1 << 32) + 36)):
        given = {("param", 0): a, ("param", 1): b}
        memory = Memory(flattened.program, False, 0)
        found = machine.run(lambda key, kind, given=given: given[key], memory)
        assert found.finished and found.value == gcd(a, b % (1 << 32)), (a, b)


def agreed(name: str, values: list[int], *given: tuple[int, int], read: Sequence[int] = ()) -> bool:
    """Whether an algorithm of numbers that are `given` in two tests gives these values, where
    the work `read` memory in the first."""
    seen = Seen([0, 1], values, [{}, {}], [], [set(read), set()], [1, 1])
    atoms = tuple(Atom(("const", 0, U64), each, 0) for each in given)
    return works_out(cs.ABSTRACTIONS[name], seen, (32, False, 0), atoms)


def test_an_algorithm_agrees_on_the_values_seen_and_stands_for_no_copy() -> None:
    a, b = (12, 8), (18, 12)
    assert agreed("gcd", [6, 4], a, b)
    assert not agreed("gcd", [6, 5], a, b)
    assert not agreed("gcd", [6, 4], a, b, read=[0x1000])
    # `a` itself in each test: what a copy of `a` gives, which gcd of `a` and `a` or of `a`
    # and 0 would give as well.
    assert not agreed("gcd", [12, 8], a, a)
    assert not agreed("gcd", [12, 8], a, (0, 0))
    # A copy may leave out the high half.
    assert not agreed("gcd", [12, 8], (12, (1 << 32) + 8), (0, 0))
    # A truth has as many ones as it is.
    assert agreed("popcount", [1, 0], (2, 0))
    assert not agreed("popcount", [1, 0], (1, 0))


BYTES = clike.PointerType(U8)


def number(f: Built, value: int, kind: clike.IntType) -> SSAValue:
    return f.add(clike.ConstOp(properties={"value": IntAttr(value)}, result_types=[kind]))


def stepped(f: Built, place: SSAValue) -> None:
    """`place++;`"""
    properties = {"op": StringAttr("+"), "post": IntAttr(1)}
    f.statement(
        f.add(
            clike.StepOp(operands=[place], properties=properties, result_types=[clike.held(place)])
        )
    )


def measured() -> Built:
    """`n = 0; while (s[n] != 0) n++; return n;`, the length of the string `s`."""
    f = Built(U64)
    s = param(f, "s", BYTES)
    n = f.local("n", U64)
    f.statement(f.assign(n, number(f, 0, U64)))
    byte = f.add(
        clike.SubscriptOp(operands=[f.read(s), f.read(n)], result_types=[clike.LValueType(U8)])
    )
    with f.loop(f.binary("!=", f.read(byte), number(f, 0, U8))):
        stepped(f, n)
    f.returning(f.read(n))
    return f


def hashing(f: Built, p: SSAValue) -> SSAValue:
    """`h = 0x811c9dc5; while (*p != 0) { h = (h ^ *p) * 0x1000193; p++; }`, which leaves
    the FNV-1a hash of 32 bits of the string `p` in the variable this gives."""
    h = f.local("h", U32)
    f.statement(f.assign(h, number(f, 0x811C9DC5, U32)))
    first = f.add(clike.DerefOp(operands=[f.read(p)], result_types=[clike.LValueType(U8)]))
    with f.loop(f.binary("!=", f.read(first), number(f, 0, U8))):
        byte = f.add(clike.DerefOp(operands=[f.read(p)], result_types=[clike.LValueType(U8)]))
        widened = f.add(clike.CastOp(operands=[f.read(byte)], result_types=[U32]))
        mixed = f.binary("^", f.read(h), widened)
        f.statement(f.assign(h, f.binary("*", mixed, number(f, 0x01000193, U32))))
        stepped(f, p)
    return h


def hashed() -> Built:
    """`return` of the hash of `p`, a parameter."""
    f = Built(U32)
    p = param(f, "p", BYTES)
    f.returning(f.read(hashing(f, p)))
    return f


@pytest.mark.parametrize(
    ("built", "name", "given"), [(measured, "strlen", "s"), (hashed, "fnv1a32", "p")]
)
def test_a_string_walked_to_its_zero_is_the_algorithm_of_it_where_the_output_asks(
    data: Analysis, built: Callable[[], Built], name: str, given: str
) -> None:
    """A loop that counts or hashes the bytes of a string up to its zero is
    `return strlen(s);` or `return fnv1a32(p);` where abstractions are asked for, and is
    left where they are not; the two give one answer for the strings memory makes up."""
    entry = named_in(data, "main").entry
    for options, wanted in (({}, 0), (ABSTRACT, 1)):
        f = built()
        outline_module.Outline().apply(
            ModuleOp([f.function]), FunctionContext(data, entry, options)
        )
        loops = [op for op in f.function.walk() if isinstance(op, clike.WhileOp)]
        assert (len(applied_in(f.function)), len(loops)) == (wanted, 1 - wanted), options
    (made,) = applied_in(f.function)
    assert made.abstraction.data == name and given_names(made) == [given]
    answer_alike(data, built(), f)


def answer_alike(data: Analysis, *built: Built) -> None:
    """Whether functions of a pointer give one number for the memory each test makes up."""
    machines = [Machine(f.function, data.program, data.pointer_size, {}) for f in built]
    for seed in range(4):
        pointer = {("param", 0): 0x10_0000_0000 + seed * 0x1000}
        runs = [
            machine.run(
                lambda key, kind, pointer=pointer: pointer.get(key),
                Memory(data.program, False, seed),
                200_000,
            )
            for machine in machines
        ]
        assert all(run.finished for run in runs) and len({run.value for run in runs}) == 1, seed


def hashed_first(noted: bool, moved: bool) -> Built:
    """`p = *names;` and the hash of `p`; where `noted`, after a call of `note`, so that the
    hash is not all the function does; where `moved`, with `names++;` after `p` is set."""
    f = Built(U32)
    names = param(f, "names", clike.PointerType(BYTES))
    p = f.local("p", BYTES)
    if noted:
        f.statement(f.call("note"))
    first = f.add(clike.DerefOp(operands=[f.read(names)], result_types=[clike.LValueType(BYTES)]))
    f.statement(f.assign(p, f.read(first)))
    if moved:
        stepped(f, names)
    f.returning(f.read(hashing(f, p)))
    return f


@pytest.mark.parametrize(
    ("noted", "moved", "wanted"),
    [(False, False, 1), (False, True, 1), (True, False, 1), (True, True, 0)],
)
def test_a_string_walked_in_place_is_given_as_what_the_walk_starts_at(
    data: Analysis, noted: bool, moved: bool, wanted: int
) -> None:
    """The walk leaves `p` at the string's end, so the hash is of `*names`, which the call
    then reads itself. `*names` is another string once `names` has moved on, unless the hash
    is all the function does, and nothing is left that moves it."""
    f = hashed_first(noted, moved)
    context = FunctionContext(data, named_in(data, "main").entry, ABSTRACT)
    outline_module.Outline().apply(ModuleOp([f.function]), context)
    loops = [op for op in f.function.walk() if isinstance(op, clike.WhileOp)]
    assert (len(applied_in(f.function)), len(loops)) == (wanted, 1 - wanted)
    for made in applied_in(f.function):
        (read,) = (cast(clike.ReadOp, value.owner) for value in made.arguments)
        assert isinstance(read.place.owner, clike.DerefOp), "of `*names`"
    answer_alike(data, hashed_first(noted, moved), f)


def arguments_of(basic: Analysis, f: Built, top: SSAValue) -> Atoms:
    """The arguments for all that `f` does before it returns `top`."""
    needs, gone = Needs(f.function), subtree(top.owner)
    work = Work(top.owner, gone, needs.statements[:-1], len(gone))
    outliner = outliner_of(basic, f)
    machine = Machine(f.function, basic.program, basic.pointer_size, {})
    seen = outliner.seen(work, outliner.tested(machine, frozenset([top.owner])))
    assert seen is not None
    return Atoms(work, seen, machine, needs)


def test_an_operation_on_a_variable_is_tried_before_what_a_variable_starts_at(
    basic: Analysis,
) -> None:
    """`y = x * 12;` makes `x * 12` an argument both ways; the first has no cast a compiler
    put around it."""
    f = Built(U32)
    x, y = param(f, "x", U32), f.local("y", U32)
    f.statement(f.assign(y, f.binary("*", f.read(x), f.const(12))))
    top = f.binary("%", f.read(y), f.const(7))
    f.returning(top)
    atoms = arguments_of(basic, f, top)
    kinds = [recipe[0] for recipe, _ in atoms.recipes() if atoms.value(recipe, 0) not in (None, 0)]
    assert "start" in kinds and "start" not in {atom.recipe[0] for atom in atoms.made()}


@pytest.mark.parametrize("always", [True, False])
def test_a_variable_some_way_leaves_unset_is_no_argument(basic: Analysis, always: bool) -> None:
    """`if (x != 0x12345678) y = g();` sets `y` in every test there is, and with `y = 1`
    before it on every way."""
    f = Built(U32)
    x, y = param(f, "x", U32), f.local("y", U32)
    if always:
        f.statement(f.assign(y, f.const(1)))
    with f.branch(f.binary("!=", f.read(x), f.const(0x12345678))):
        f.statement(f.assign(y, f.call("g")))
    top = f.binary("%", f.read(x), f.const(7))
    f.returning(top)
    atoms = arguments_of(basic, f, top)
    assert atoms.value(("read", y), 0) is not None
    assert any(y in atom.places() for atom in atoms.made()) == always


def test_an_operation_on_a_narrow_variable_makes_an_argument_as_narrow(basic: Analysis) -> None:
    """`x + 255` of an 8-bit `x` is written as 8 bits, so it is never more than they hold."""
    f = Built(U32)
    x = param(f, "x", clike.IntType.of(8))
    top = f.binary("%", f.binary("+", f.read(x), f.const(255)), f.const(7))
    f.returning(top)
    atoms = arguments_of(basic, f, top)
    known = [atoms.value(("read", x), index) for index in range(len(atoms.seen.tests))]
    given = [atoms.value(("op", x, "+", 255), index) for index in range(len(known))]
    assert given == [(value + 255) % 256 for value in known]


def test_what_a_variable_starts_at_is_no_argument_where_it_changes_something(
    basic: Analysis,
) -> None:
    """Of `y = x + 1; y = x++; y = g();` the first alone can be worked out once more."""
    f = Built(U32)
    x, y = param(f, "x", U32), f.local("y", U32)
    first = f.binary("+", f.read(x), f.const(1))
    f.statement(f.assign(y, first))
    properties = {"op": StringAttr("+"), "post": IntAttr(1)}
    moved = f.add(clike.StepOp(operands=[x], properties=properties, result_types=[U32]))
    f.statement(f.assign(y, moved))
    f.statement(f.assign(y, f.call("g")))
    top = f.read(y)
    f.returning(top)
    assert [ops[-1] for ops in arguments_of(basic, f, top).starts()] == [first.owner]


def test_an_argument_costs_what_it_works_out_and_keeps_what_it_reads() -> None:
    f = Built(U32)
    x, y = f.local("x"), f.local("y")
    ops = tuple(made(f, f.binary("+", f.read(x), f.binary("*", f.read(y), f.const(3))))[:-1])
    recipes: list[tuple[tuple[Any, ...], list[SSAValue], int]] = [
        (("start", *ops), [x, y], 5),
        (("read", x), [x], 1),
        (("op", x, "+", 1), [x], 3),
        (("cast", x, U8), [x], 3),
        (("const", 1, U32), [], 1),
        (("addr", kept(U32)), [], 3),
    ]
    for recipe, places, size in recipes:
        atom = Atom(recipe, (1,), 0)
        assert (atom.places(), atom.size()) == (places, size), recipe[0]


def test_a_byte_an_argument_reads_itself_is_not_asked_of_what_it_is_given_to(
    basic: Analysis,
) -> None:
    """Work that reads a byte is no `gcd`, which reads none, of the program or as an
    algorithm, unless the byte is one that an argument of the call reads."""
    memory = Memory(basic.program, False, 0)
    seen, kind = Seen([0], [6], [{}], [memory], [{0x10}], [1]), (32, False, 0)
    a, b = constants(12, 18)
    for first, wanted in ((a, False), (replace(a, reads=({0x10},)), True)):
        found = outliner_of(basic).agrees(named_in(basic, "gcd"), (first, b), seen, kind)
        assert found == wanted == works_out(cs.ABSTRACTIONS["gcd"], seen, kind, (first, b))


def counted(asking: Callable[[Built, SSAValue], SSAValue] | None = None) -> Built:
    """`n = 0; i = 0; while (i < 32) { n += (x >> i) & 1; i++; } return n;`, the count of
    the ones of `x`, taken bit by bit; with `asking`, `if (asking) n = 0;` before the end,
    or `n = lost;` of a variable nothing sets where `asking` is `odd`."""
    f = Built(U32)
    x = param(f, "x", U32)
    n, i = f.local("n", U32), f.local("i", U32)
    f.statement(f.assign(n, number(f, 0, U32)))
    f.statement(f.assign(i, number(f, 0, U32)))
    with f.loop(f.binary("<", f.read(i), number(f, 32, U32))):
        bit = f.binary("&", f.binary(">>", f.read(x), f.read(i)), number(f, 1, U32))
        f.statement(f.assign(n, bit, "+"))
        stepped(f, i)
    if asking is not None:
        lost = f.read(f.local("lost", U32)) if asking is odd else number(f, 0, U32)
        with f.branch(asking(f, x)):
            f.statement(f.assign(n, lost))
    f.returning(f.read(n))
    return f


def zeros(f: Built, x: SSAValue) -> SSAValue:
    """`x == 0 && y == 0`, for a second parameter `y`."""
    y = param(f, "y", U32)
    return f.binary("&&", *(f.binary("==", f.read(p), number(f, 0, U32)) for p in (x, y)))


def hidden(f: Built, x: SSAValue) -> SSAValue:
    """`x * 3 == 123456789`."""
    tripled = f.binary("*", f.read(x), number(f, 3, U32))
    return f.binary("==", tripled, number(f, 123456789, U32))


def odd(f: Built, x: SSAValue) -> SSAValue:
    """`x & 1`."""
    return f.binary("&", f.read(x), number(f, 1, U32))


def test_an_algorithm_stands_for_work_only_where_all_it_asks_came_out_both_ways(
    data: Analysis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`if (x == 0 && y == 0) n = 0;` after a count of the ones of `x` changes nothing,
    which more tests show; what `if (x * 3 == 123456789) n = 0;` does no test shows, nor
    what `if (x & 1) n = lost;` does, as none knows `lost`, and the count does not stand
    for work that holds either."""
    more, asked = Outliner.further, []

    def further(self: Outliner, machine: Machine, runs: list[Ran]) -> bool:
        asked.append(more(self, machine, runs))
        return asked[-1]

    monkeypatch.setattr(Outliner, "further", further)
    entry = named_in(data, "main").entry
    for asking, wanted in ((zeros, 1), (hidden, 0), (odd, 0)):
        asked.clear()
        f = counted(asking)
        outline_module.Outline().apply(
            ModuleOp([f.function]), FunctionContext(data, entry, ABSTRACT)
        )
        assert len(applied_in(f.function)) == wanted and asked[0], asking
        assert wanted or asked == [True, True, True, False], "32 runs, doubled up to 256"


def test_a_loop_that_counts_each_bit_is_the_count_of_ones_where_the_output_asks(
    data: Analysis,
) -> None:
    """A loop that adds up each bit of a number is `return popcount32(x);` where
    abstractions are asked for, though no pattern of `cs` finds it, and is left where they
    are not."""
    entry = named_in(data, "main").entry
    for options, wanted in (({}, 0), (ABSTRACT, 1)):
        f = counted()
        outline_module.Outline().apply(
            ModuleOp([f.function]), FunctionContext(data, entry, options)
        )
        loops = [op for op in f.function.walk() if isinstance(op, clike.WhileOp)]
        assert (len(applied_in(f.function)), len(loops)) == (wanted, 1 - wanted), options
    (made,) = applied_in(f.function)
    assert made.abstraction.data == "popcount" and given_names(made) == ["x"]


STARTS = (0x10_0000_0000, 0x10_0000_1000)


def strings_seen(data: Analysis, *texts: bytes) -> Seen:
    """What tests saw of work that read each of `texts`, at `STARTS`, to its zero byte and
    gave its length."""
    starts = STARTS[: len(texts)]
    memories = [Memory(data.program, False, 0) for _ in texts]
    for memory, start, text in zip(memories, starts, texts, strict=True):
        memory.update(zip(range(start, start + len(text)), text, strict=True))
    reads = [
        set(range(start, start + len(text))) for start, text in zip(starts, texts, strict=True)
    ]
    values = [len(text) - 1 for text in texts]
    return Seen(
        list(range(len(texts))), values, [{} for _ in texts], memories, reads, [1] * len(texts)
    )


def test_an_algorithm_that_reads_memory_reads_every_byte_the_work_read(data: Analysis) -> None:
    """`strlen` of the strings the tests left agrees where the work read each string to
    its zero byte and nothing else, and not where it read past it, read nothing, gave
    another value, or read a byte nobody knows."""
    length, kind = cs.ABSTRACTIONS["strlen"], (64, False, 0)
    seen = strings_seen(data, b"abc\0", b"hello\0")
    s = Atom(("const", 0, U64), STARTS, 0)
    assert works_out(length, seen, kind, (s,))
    assert not works_out(length, replace(seen, values=[3, 4]), kind, (s,))
    assert not works_out(length, replace(seen, reads=[set(), set()]), kind, (s,))
    past = [seen.reads[0] | {STARTS[0] + 9}, seen.reads[1]]
    assert not works_out(length, replace(seen, reads=past), kind, (s,))
    reading = replace(s, reads=({STARTS[0] + 9}, set()))
    assert works_out(length, replace(seen, reads=past), kind, (reading,)), "its argument did"
    # Bytes read up to one nobody knows, where `strlen` stops with no answer.
    seen.memories[1][STARTS[1] + 2] = None
    cut = [seen.reads[0], set(range(STARTS[1], STARTS[1] + 3))]
    assert not works_out(length, replace(seen, reads=cut), kind, (s,))


def test_a_hash_kept_in_a_signed_variable_agrees_by_its_bits(data: Analysis) -> None:
    """A value is held to the work's as its type holds it: the hash of "a", kept in a
    signed variable, is a negative number."""
    seen = strings_seen(data, b"a\0")
    seen.values[0] = 0xE40C292C - (1 << 32)
    one = Atom(("const", 0, U64), STARTS[:1], 0)
    assert works_out(cs.ABSTRACTIONS["fnv1a32"], seen, (32, True, 0), (one,))


def test_the_stripped_main_gives_its_gcd_as_its_source_does(stripped: Analysis) -> None:
    """The stripped build has no `gcd`: the compiler wrote it out in `main` and left it
    out, so the abstract output's `main` holds the abstraction, and prints what its source
    works out; `FUN_001012e0`, which is `fib` and calls itself, is answered with 77."""
    function = raised(stripped, "main", "outline", "c-abstract")
    assert [op.abstraction.data for op in applied_in(function)] == ["gcd"]
    machine = Machine(function, stripped.program, stripped.pointer_size, {})
    for argc, n in [(1, 10), (2, 0), (2, 1), (2, 5), (2, 7), (2, 12), (2, 100)]:
        made = main_given(argc, n)
        found = machine.run(
            lambda key, kind, made=made: 77 if key[1] == "FUN_001012e0" else made(key, kind),
            Memory(stripped.program, False, 7),
        )
        calls = [event for event in found.events if event[0] == "call"]
        values = [value for value, _, _ in calls[-1][2][2:]]
        assert found.finished and values == [*printed(n)[:1], 77, *printed(n)[1:]], (argc, n)


def test_statements_a_compiler_wrote_out_in_place_are_written_as_the_calls(arm: Analysis) -> None:
    """`main` of the AArch64 build holds the work of `reverse` and of `apply`."""
    function = raised(arm, "main", "outline")
    calls = [op.callee.data for op in function.walk() if isinstance(op, clike.CallOp) and op.callee]
    assert calls == ["reverse", "apply", "printf"]
    assert not any(isinstance(op, clike.StepOp) for op in function.walk()), "counter++ went too"
