"""Work a compiler wrote out in place, written as a call of the function it came from."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.support import CORPUS, analysed
from tests.unit.test_c_eval import main_given, printed, raised
from tests.unit.test_c_passes import U32, Built, global_place
from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.analysis.session import Analysis
from ouroboros.db.program import Function, ProgramDB
from ouroboros.dialects import c
from ouroboros.emulation.threads import STACK_TOP
from ouroboros.passes import c_outline
from ouroboros.passes.c_eval import Answer, Machine, Memory, Ran
from ouroboros.passes.c_outline import (
    ARITY,
    LARGEST,
    TESTS,
    Atom,
    Atoms,
    Index,
    Inputs,
    Needs,
    Outliner,
    Probe,
    Seen,
    Work,
    _Impure,
    built,
    c_words,
    candidates,
    copied,
    first_reads,
    index_of,
    int_type,
    pairs,
    stored,
    subtree,
    takeable,
    words_of,
    work_of,
    worth,
)
from ouroboros.passes.context import FunctionContext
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
    setter = next(op for op in f.body.ops if isinstance(op, c.ExprOp))
    assert copied(product.owner, {setter}, f.function)
    assert not copied(product.owner, set(), f.function), "the setter is left beside the call"
    g = Built()
    y = g.local("y")
    product = g.binary("*", g.const(5), g.const(3))
    g.statement(g.assign(y, product))
    assert not copied(product.owner, set(), g.function), "what is left is no return"
    g.returning()
    setter = next(op for op in g.body.ops if isinstance(op, c.ExprOp))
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
    set_x, set_y, stored, returned = [op for op in f.body.ops if not isinstance(op, c.LocalOp)]
    needs = Needs(f.function)
    assert needs.needed(set()) == {set_x, stored, returned}
    assert needs.needed({read.owner}) == {stored, returned}, "the read of x is taken away"
    assert set_y in needs.needed(set(), [y]), "y is read by what takes the work's place"
    needs.sweep([set_x, set_y])
    assert set_y.parent is None and set_x.parent is not None
    assert [op for op in f.body.ops if isinstance(op, c.LocalOp)] == [x.owner]


def test_an_if_a_sweep_leaves_empty_is_taken_out() -> None:
    """`if (x) y = 2; return;`"""
    f = Built()
    x = f.local("x")
    y = f.local("y")
    arm = Block()
    with f.inside(arm):
        f.statement(f.assign(y, f.const(2)))
    f.block.add_op(c.IfOp(regions=[f.region(f.read(x)), Region(arm), Region(Block())]))
    f.returning()
    Needs(f.function).sweep(list(arm.ops))
    assert [type(op) for op in f.body.ops] == [c.ReturnOp], "x is read by nothing left"


def test_an_operation_with_a_constant_on_its_right_is_a_pair() -> None:
    f = Built()
    x = f.local("x")
    total = f.binary("+", f.binary("%", f.read(x), f.const(8)), f.read(x))
    below = f.binary("<", f.read(x), f.const(3))
    assert pairs(made(f, f.binary("&&", total, below))) == {("%", 8)}


def test_a_constant_argument_is_as_wide_as_its_value_needs() -> None:
    narrow = c.IntType.of(32, True)
    wide = c.IntType.of(64, True)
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
    p = f.local("p", c.PointerType(U32))
    total = f.binary("+", f.read(x), f.const(1))
    f.statement(f.assign(x, total))
    properties = {"op": StringAttr("+")}
    step = c.BinaryOp(
        operands=[f.read(p), f.const(4)], properties=properties, result_types=[c.PointerType(U32)]
    )
    f.statement(f.assign(p, f.add(step)))
    with f.loop(f.binary("<", f.read(x), f.const(9))):
        f.statement(f.assign(x, f.binary("*", f.read(x), f.const(2))))
    f.returning(f.read(x))
    found = [op for op in candidates(f.function) if isinstance(op, c.BinaryOp)]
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
        p = f.local("p", c.PointerType(U32))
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
    with pytest.raises(_Impure):
        stored(None, 0x10_0000_0000, 8)


def test_a_call_that_changes_nothing_of_a_function_of_the_program_is_run(basic: Analysis) -> None:
    """`return gcd(x);`, the call marked as changing nothing and not; and a call given an
    argument the run does not know, which is not followed even where `gcd` never reads it."""
    for pure, wanted in ((True, 6), (False, 77)):
        f = Built(U32)
        x = f.local("x")
        properties = {"callee": StringAttr("gcd")} | ({"pure": IntAttr(1)} if pure else {})
        call = c.CallOp(operands=[[f.read(x)]], properties=properties, result_types=[U32])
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
    frame = Built().local("frame", c.ArrayType(U32, IntAttr(4)))
    (read,) = built(("read", frame))
    assert read.results[0].type == c.PointerType(U32)


def test_arguments_tried_are_the_variables_numbers_and_globals_the_work_could_use(
    basic: Analysis,
) -> None:
    """`x = 9; y = 70000; &v; stack_8; return x % 8 + g;`"""
    f = Built(U32)
    x = f.local("x")
    v = f.local("v", c.IntType.of(32, True))
    f.statement(f.assign(x, f.const(9)))
    f.statement(f.assign(f.local("y"), f.const(70000)))
    f.statement(f.add(c.AddrOp(operands=[v], result_types=[c.PointerType(c.held(v))])))
    stack = c.NameOp(properties={"text": StringAttr("stack_8")}, result_types=[c.LValueType(U32)])
    f.statement(f.read(f.add(stack)))
    top = f.binary("+", f.binary("%", f.read(x), f.const(8)), f.read(global_place(f)))
    f.returning(top)
    machine = Machine(f.function, basic.program, 8, {})
    memory = Memory(basic.program, False, 0)
    gone = subtree(top.owner)
    atoms = Atoms(
        None,
        Work(top.owner, gone, [], len(gone)),
        Seen([0], [0], [{}], [memory], [set()], [1]),
        machine,
        Needs(f.function),
    )
    recipes = dict(atoms.recipes())
    assert recipes[("op", x, "%", 8)] == 1, "the work's own operation and constant"
    assert ("const", 3, int_type(3)) in recipes, "a small number"
    assert ("const", 70000, int_type(70000)) not in recipes, "a number too big to be a count"
    assert ("addr", "g", U32) in recipes
    assert not any(recipe[0] == "addr" and recipe[1] == "stack_8" for recipe in recipes)
    memory.store(machine.homes[v][0], 4, -1)
    assert atoms.read(v, 0) == -1, "as its type holds it"


def test_the_call_that_takes_the_works_place_changes_nothing(basic: Analysis) -> None:
    f = Built(U32)
    x = f.local("x")
    top = f.binary("+", f.read(x), f.const(1))
    f.returning(top)
    gone = subtree(top.owner)
    work = Work(top.owner, gone, [], len(gone))
    outliner_of(basic, f).replace(work, named_in(basic, "gcd"), (Atom(("read", x), (0,), 0),))
    (call,) = [op for op in f.function.walk() if isinstance(op, c.CallOp)]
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
        c_outline.Outline().apply(ModuleOp([f.function]), context)
        assigned = any(isinstance(op, c.AssignOp) for op in f.function.walk())
        assert assigned is not found, "folded only where something was outlined"


def fib_is_77(made: Answer) -> Answer:
    """`made`, but for `fib`, which calls itself and so is not followed."""
    return lambda key, kind: 77 if key[1] == "fib" else made(key, kind)


def test_the_outlined_main_prints_what_its_source_works_out(basic: Analysis) -> None:
    """`main` with its copies of four functions written as calls, which a run follows into
    the emulator; `fib` calls itself, so it is answered with a number."""
    function = raised(basic, "main", "c_outline")
    pure = [op for op in function.walk() if isinstance(op, c.CallOp) and op.pure is not None]
    assert {op.callee.data for op in pure if op.callee} == {"gcd", "classify", "sum_to", "collatz"}
    machine = Machine(function, basic.program, basic.pointer_size, {})
    outliner = Outliner(function, FunctionContext(basic, named_in(basic, "main").entry, {}))
    for argc, n in [(1, 10), (2, 0), (2, 1), (2, 5), (2, 7), (2, 12), (2, 100)]:
        given = outliner.answer(machine, fib_is_77(main_given(argc, n)))
        found = machine.run(given, Memory(basic.program, False, 7))
        calls = [event for event in found.events if event[0] == "call"]
        values = [value for value, _, _ in calls[-1][2][2:]]
        assert found.finished and values == [*printed(n)[:1], 77, *printed(n)[1:]], (argc, n)


def test_a_function_with_a_goto_is_left_as_it_is(
    basic: Analysis, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Made(Exception):
        """An outliner was made."""

    def made_one(*given: object) -> None:
        raise Made

    monkeypatch.setattr(c_outline, "Outliner", made_one)
    context = FunctionContext(basic, named_in(basic, "main").entry, {})
    f = Built()
    f.returning()
    with pytest.raises(Made):
        c_outline.Outline().apply(ModuleOp([f.function]), context)
    g = Built()
    g.block.add_op(c.LabelOp(properties={"label": StringAttr("out")}))
    g.returning()
    c_outline.Outline().apply(ModuleOp([g.function]), context)
