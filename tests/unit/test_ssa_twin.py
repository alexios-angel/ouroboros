"""The compiled steps that make SSA form against the Python's: one function after every step.

`heritage` has the twin take a function as decoded to the end of its first `simplify`.
Here the twin is stopped after each step, and must have written the function the Python
then has, number for number: every operation, what it carries, and every value's readers
in their order.

These tests need `tools/build_native.py` to have been run; without a build they are
skipped, and the Python is what every other test uses.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest
from tests.support import (
    corpus_functions,
    every_form,
    leave,
    noted,
    shape_of,
    small,
    ssa_steps,
)
from xdsl.dialects import func
from xdsl.dialects.builtin import ArrayAttr, IntAttr, ModuleOp
from xdsl.ir import Block, Operation, Region

from ouroboros.abi.profiles import Conventions, Prototype
from ouroboros.core import native
from ouroboros.core.registry import registry
from ouroboros.dialects.pcode import (
    BranchIndOp,
    CallIndOp,
    CallOp,
    CBranchOp,
    ConstOp,
    ReadOp,
    WriteOp,
    branch,
    compute,
)
from ouroboros.emulation.vm import evaluate
from ouroboros.passes import flat, heritage, rules
from ouroboros.passes import simplify as simplify_module
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.ssa import register_key
from ouroboros.sleigh.types import OPCODE_NUMBERS

pytestmark = pytest.mark.skipif(
    native.twin("heritage") is None, reason="the compiled heritage is not built"
)

ADD = OPCODE_NUMBERS["INT_ADD"]
REG, TMP, RAM = "register", "unique", "ram"
STEPS = range(1, heritage.EVERY_STEP + 1)


def twin() -> Any:
    compiled = native.twin("heritage")
    assert compiled is not None
    return compiled


def told_by(language: Any, conventions: Conventions) -> heritage.Told | None:
    """`told_of`, which a language built by hand may be given to as well."""
    return heritage.told_of(language, conventions)


def told_for(analysis: Any) -> heritage.Told:
    told = told_by(analysis.language, analysis.conventions)
    assert told is not None
    return told


def step_by_step(analysis: Any, module: ModuleOp) -> list[list[int]]:
    """Put a function into SSA form by the Python, holding the twin against every step.

    The twin is given the function as decoded each time, and told where to stop. Gives
    the function as written after each step, as decoded first.
    """
    compiled = twin()
    told = told_for(analysis)
    region = body_of(module)
    written = [flat.write(region, told.spaces).numbers]
    # Stopped before its first step, the twin gives back what it was given.
    assert compiled.heritage(written[0], told, 0, evaluate) == (False, written[0])
    for upto, step in zip(STEPS, ssa_steps(analysis, region), strict=True):
        # Only the last step, the `simplify`, has an answer of its own.
        rested = step() is True
        written.append(flat.write(region, told.spaces).numbers)
        answer = compiled.heritage(written[0], told, upto, evaluate)
        assert answer == (rested, written[-1]), (upto, answer if type(answer) is str else "")
    # What the twin gave last is the function the Python has, made anew.
    before = shape_of(module)
    flat.build(region, written[-1], told.spaces)
    module.verify()
    assert shape_of(module) == before
    return written


def test_each_step_leaves_the_function_the_python_leaves(tmp_path: Path) -> None:
    compiled = twin()
    described, left, faults = compiled.heritage_counts()
    met: Counter[str] = Counter()
    for analysis, entry in corpus_functions(tmp_path, whole_corpus=True):
        module = registry.get("frontends", analysis.frontend).lift(analysis, entry)
        held = {type(op) for op in body_of(module).walk()}
        written = step_by_step(analysis, module)
        met["functions"] += 1
        for upto in STEPS:
            met[f"changed by step {upto}"] += written[upto] != written[upto - 1]
        met["a computed jump"] += BranchIndOp in held
        met["a computed call"] += CallIndOp in held
        met["a branch two ways"] += CBranchOp in held
        met["the stack moved by a call"] += bool(analysis.conventions.default.extra_pop)
        met["nothing moved by a call"] += not analysis.conventions.default.extra_pop
    assert met["functions"] >= 600, met
    # Every step has work on many functions, so none is held against nothing.
    assert all(met[f"changed by step {upto}"] >= 100 for upto in STEPS), met
    for what in (
        "a computed jump",
        "a computed call",
        "a branch two ways",
        "the stack moved by a call",
        "nothing moved by a call",
    ):
        assert met[what], (what, met)
    # The twin did every one of them itself.
    runs = met["functions"] * (len(STEPS) + 1)
    assert compiled.heritage_counts() == (described + runs, left, faults)


class Space(NamedTuple):
    name: str
    bigendian: bool = False


class Registers:
    """A language of four spaces and a few registers, for functions built by hand."""

    def __init__(self, bigendian: bool = False, **registers: tuple[int, int, int]) -> None:
        self.spaces = [Space("const"), Space(TMP), Space(REG, bigendian), Space(RAM)]
        self.register_space = self.spaces[2]
        self.registers = {
            **{"a0": (2, 0, 8), "a1": (2, 8, 8), "r0": (2, 0, 8), "f0": (2, 64, 16)},
            **{"s0": (2, 16, 8), "sp": (2, 32, 8)},
            **registers,
        }

    def register(self, name: str) -> tuple[int, int, int] | None:
        return self.registers.get(name)


def machine(extra_pop: int | None = None, **language: Any) -> Any:
    """A language and a calling convention: what `heritage` reads of an analysis."""
    prototype = Prototype(
        name="made up",
        integer_arguments=("a0", "a1", "nowhere"),
        float_arguments=("f0",),
        stack_arguments=None,
        integer_result="r0",
        float_result="f0",
        unaffected=frozenset({"s0", "sp"}),
        killed_by_call=frozenset(),
        extra_pop=extra_pop,
    )
    return SimpleNamespace(
        language=Registers(**language), conventions=Conventions(prototype, {}, "sp")
    )


def function(*blocks: Block) -> ModuleOp:
    return ModuleOp([func.FuncOp("f", ((), ()), Region(list(blocks)))])


def parts_of_a_register() -> ModuleOp:
    """Bytes 0 to 8 of the register space are one place, read and written in parts."""
    low, middle, whole = ReadOp.of(REG, 0, 2), ReadOp.of(REG, 2, 4), ReadOp.of(REG, 0, 8)
    top = ConstOp.of(0xBEEF, 2)
    ops: list[Operation] = [low, middle, whole, top]
    ops += [
        WriteOp.of(REG, 6, 2, top.result),  # the highest bytes: only bytes below are kept
        WriteOp.of(REG, 0, 4, middle.result),  # the lowest: only bytes above are kept
        WriteOp.of(REG, 2, 2, low.result),  # the middle: bytes on both sides are kept
        WriteOp.of(REG, 0, 8, whole.result),  # all of it, which stays as it is
        leave(),
    ]
    return function(Block(noted(0x1000, *ops)))


def places_that_overlap() -> ModuleOp:
    """Two temporaries that share bytes are one place, and memory is no variable."""
    first, second = ReadOp.of(TMP, 0x100, 4), ReadOp.of(TMP, 0x102, 4)
    apart, held = ReadOp.of(TMP, 0x200, 1), ReadOp.of(RAM, 0x4000, 2)
    ops: list[Operation] = [first, second, apart, held]
    ops += [
        WriteOp.of(TMP, 0x101, 2, held.result),
        WriteOp.of(RAM, 0x4000, 4, first.result),
        WriteOp.of(TMP, 0x200, 1, apart.result),
        leave(second.result),  # a return that already hands a value back
    ]
    return function(Block(noted(0x1000, *ops)))


def calls() -> ModuleOp:
    """A call of an address and one of a value, among registers a callee keeps or loses."""
    kept, lost = ReadOp.of(REG, 16, 4), ReadOp.of(REG, 24, 8)
    # A place that reaches past the register a callee keeps, and one that holds more
    # than the register a result comes back in.
    beyond, around = ReadOp.of(REG, 40, 8), ReadOp.of(REG, 64, 32)
    known = CallOp.build(operands=[[]], properties={"target": IntAttr(0x2000)}, result_types=[[]])
    computed = CallIndOp.build(operands=[lost.result, []], result_types=[[]])
    ops = noted(0x1000, kept, lost, beyond, around, known)
    ops += noted(0x1005, computed, WriteOp.of(REG, 36, 8, beyond.result))
    return function(Block([*ops, *noted(0x1008, WriteOp.of(REG, 16, 4, kept.result), leave())]))


def ways() -> ModuleOp:
    """A loop, a branch two ways whose sides meet, and a register read before it is set."""
    entry, head, left, right, after = (Block() for _ in range(5))
    zero = ConstOp.of(0, 8)
    entry.add_ops(noted(0x1000, zero, WriteOp.of(REG, 8, 8, zero.result), branch(head)))
    count, one = ReadOp.of(REG, 8, 8), ConstOp.of(1, 8)
    more = compute(ADD, (count.result, one.result), 8)
    flag = ReadOp.of(REG, 0, 1)
    head.add_ops(noted(0x1004, count, one, more, WriteOp.of(REG, 8, 8, more.result), flag))
    head.add_ops(noted(0x1008, CBranchOp.build(operands=[flag.result], successors=[left, right])))
    left.add_ops(noted(0x100C, WriteOp.of(REG, 0, 8, more.result), branch(after)))
    right.add_ops(noted(0x1010, branch(head)))
    after.add_ops(noted(0x1014, leave()))
    return function(entry, head, left, right, after)


def a_computed_jump() -> ModuleOp:
    """A jump to one of two blocks, each of which sets the register the last block reads."""
    entry, first, second, after = (Block() for _ in range(4))
    where = ReadOp.of(REG, 8, 8)
    jump = BranchIndOp.build(
        operands=[where.result],
        successors=[[first, second, first]],
        properties={"targets": ArrayAttr([IntAttr(0x1010), IntAttr(0x1020), IntAttr(0x1010)])},
    )
    entry.add_ops(noted(0x1000, where, jump))
    one = ConstOp.of(1, 8)
    first.add_ops(noted(0x1010, one, WriteOp.of(REG, 0, 8, one.result), branch(after)))
    second.add_ops(noted(0x1020, WriteOp.of(REG, 0, 8, where.result), branch(after)))
    after.add_ops(noted(0x1030, leave()))
    return function(entry, first, second, after)


def unreached() -> ModuleOp:
    """A block nothing leads to, which sets the register that the block after it reads."""
    entry, dead, after = (Block() for _ in range(3))
    entry.add_ops(noted(0x1000, branch(after)))
    one = ConstOp.of(1, 8)
    dead.add_ops(noted(0x1004, one, WriteOp.of(REG, 0, 8, one.result), branch(after)))
    held = ReadOp.of(REG, 0, 8)
    after.add_ops(noted(0x1008, held, WriteOp.of(REG, 8, 8, held.result), leave()))
    return function(entry, dead, after)


def folded() -> ModuleOp:
    """One and two, added and returned: the `simplify` has a computation to ask for."""
    one, two = ConstOp.of(1, 8), ConstOp.of(2, 8)
    both = compute(ADD, (one.result, two.result), 8)
    return function(
        Block(noted(0x1000, one, two, both, WriteOp.of(REG, 0, 8, both.result), leave()))
    )


BUILT_BY_HAND = [
    parts_of_a_register,
    places_that_overlap,
    calls,
    ways,
    a_computed_jump,
    unreached,
    folded,
]


@pytest.mark.parametrize("build", BUILT_BY_HAND)
@pytest.mark.parametrize(
    "told",
    [
        {},
        {"bigendian": True},
        {"extra_pop": 8},
        {"extra_pop": -8},
        {"sp": (2, 32, 32)},
        # A step below zero is cut to the pointer's width, however wide that is.
        {"extra_pop": -8, "sp": (2, 32, 32)},
        {"extra_pop": -8, "sp": (2, 32, 64)},
        # The bytes a callee keeps are those of a temporary, and of no register.
        {"s0": (1, 16, 8)},
    ],
    ids=[
        "plain",
        "bigendian",
        "popping",
        "pushing",
        "a wide pointer",
        "pushing one",
        "the widest",
        "a temporary kept",
    ],
)
def test_what_few_corpus_functions_do_is_done_alike(build: Any, told: dict[str, Any]) -> None:
    step_by_step(machine(**told), build())


def test_every_form_of_record_is_read_and_written_as_the_python_writes_it() -> None:
    """Stopped before its first step, the twin gives back the numbers it was given."""
    _, region = every_form()
    told = told_for(machine())
    numbers = flat.write(region, told.spaces).numbers
    assert twin().heritage(numbers, told, 0, evaluate) == (False, numbers)
    # Read from what the twin wrote, it is the same function still.
    assert twin().heritage(numbers, told, 0, evaluate)[1] == numbers


def place(space: str, offset: int, size: int) -> str:
    """A place as it is printed."""
    return f'#pcode.varnode<"{space}", #builtin.int<{offset}>, #builtin.int<{size}>>'


def test_the_functions_built_by_hand_do_what_they_are_for() -> None:
    """Each is held against the Python only where the steps have something to do."""

    def texts(build: Any, **told: Any) -> list[str]:
        module = build()
        analysis = machine(**told)
        found = [str(module)]
        for step in ssa_steps(analysis, body_of(module))[:-1]:
            step()
            found.append(str(module))
        return found

    # Which bytes of a place a part is depends on the order of its bytes.
    little, big = texts(parts_of_a_register), texts(parts_of_a_register, bigendian=True)
    assert little[2] == big[2] and little[3] != big[3]
    assert little[3].count('"pcode.piece"') == 4 and little[3].count('"pcode.subpiece"') == 6
    # The two temporaries that overlap became one place of six bytes, and memory none.
    covered = texts(places_that_overlap)[3]
    assert covered.count(place(TMP, 0x100, 6)) == 4 and place(RAM, 0x4000, 2) in covered
    # A callee that takes its return address off the stack moves the stack pointer.
    plain, popping = texts(calls)[2], texts(calls, extra_pop=8)[2]
    assert plain.count('"pcode.int_add"') == 0 and popping.count('"pcode.int_add"') == 2
    # After each of the two calls the registers a callee may overwrite hold nothing
    # known. Here they are three places: the second argument's, the one the computed
    # call's address is in, and the one that reaches past the stack pointer. The place
    # inside a register that is kept is not among them, nor is one a result comes back
    # in, or in a part of.
    assert '"pcode.undef"' not in texts(calls)[3] and texts(calls)[4].count('"pcode.undef"') == 6
    # Where a callee keeps those same bytes of a temporary, the place in the register
    # is lost with the others, at each call.
    assert texts(calls, s0=(1, 16, 8))[4].count('"pcode.undef"') == 8
    # A block nothing leads to is gone before values are made, and what it wrote is
    # handed to nobody: the block after it reads what the register held on entry.
    reached = texts(unreached)
    assert reached[4].count("\n  ^bb") == 2 and reached[5].count("\n  ^bb") == 1
    assert '"pcode.input"' in reached[5] and '"pcode.const"' not in reached[5]
    # A block takes an argument where values meet, what a register held on entry is an
    # input, and a computed jump goes through blocks of its own.
    promoted = texts(ways)[5]
    assert promoted.count('"pcode.input"') == 2 and '"pcode.read"' not in promoted
    # Only the head of the loop takes one, and both ways into it hand it a value.
    assert "^bb1(%3: i64):" in promoted and promoted.count("):\n") == 1
    assert promoted.count("cf.br ^bb1(%") == 2
    assert len(body_of(a_computed_jump()).blocks) == 4
    module = a_computed_jump()
    ssa_steps(machine(), body_of(module))[0]()
    assert len(body_of(module).blocks) == 7


def test_heritage_is_begun_by_the_twin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    compiled = twin()
    whole = registry.get("passes", "heritage")
    met = 0
    for analysis, entry in corpus_functions(tmp_path):
        lift = registry.get("frontends", analysis.frontend).lift
        language, conventions = analysis.language, analysis.conventions
        theirs, ours, as_one = (lift(analysis, entry) for _ in range(3))
        for step in ssa_steps(analysis, body_of(theirs)):
            step()
        described = compiled.heritage_counts()[0]
        assert heritage._by_twin(body_of(ours), language, conventions) is True
        assert compiled.heritage_counts()[0] == described + 1
        ours.verify()
        assert shape_of(ours) == shape_of(theirs)
        # The steps held against the twin above are the pass's own.
        heritage.into_ssa(body_of(as_one), language, conventions)
        assert shape_of(as_one) == shape_of(theirs)

        # The rest of the pass makes of the twin's function what it makes of the Python's.
        theirs, ours = lift(analysis, entry), lift(analysis, entry)
        with monkeypatch.context() as patched:
            patched.setattr(heritage, "_by_twin", lambda *_: False)
            whole.apply(theirs, FunctionContext(analysis, entry))
        described = compiled.heritage_counts()[0]
        whole.apply(ours, FunctionContext(analysis, entry))
        assert compiled.heritage_counts()[0] == described + 1
        ours.verify()
        assert shape_of(ours) == shape_of(theirs)
        met += 1
    assert met >= 12


def by_python(build: Any, analysis: Any) -> ModuleOp:
    module = build()
    for step in ssa_steps(analysis, body_of(module)):
        step()
    return module


def test_the_python_runs_where_the_twin_does_not(monkeypatch: pytest.MonkeyPatch) -> None:
    compiled = twin()
    analysis = machine(extra_pop=8)
    language, conventions = analysis.language, analysis.conventions
    theirs = by_python(calls, analysis)

    def begun(module: ModuleOp, language: Any = language) -> tuple[bool, tuple[int, int, int]]:
        before = compiled.heritage_counts()
        went = heritage._by_twin(body_of(module), language, conventions)
        after = compiled.heritage_counts()
        return went, (after[0] - before[0], after[1] - before[1], after[2] - before[2])

    module = calls()
    assert begun(module) == (True, (1, 0, 0))
    assert shape_of(module) == shape_of(theirs)

    # Nothing is built, or it was built from other sources than these.
    module = calls()
    decoded = shape_of(module)
    with monkeypatch.context() as patched:
        patched.setattr(native, "twin", lambda name: None)
        assert begun(module) == (False, (0, 0, 0))
    assert shape_of(module) == decoded

    # A rule the twin knows nothing of joined the group its `simplify` asks.
    with monkeypatch.context() as patched:
        group = simplify_module.GROUP
        own = {number: list(found) for number, found in rules._GROUPS[group].items()}
        patched.setitem(rules._GROUPS, group, own)
        rules.rule(group, "INT_ADD")(lambda op, b: None)
        assert begun(module) == (False, (0, 0, 0))
    assert shape_of(module) == decoded

    # The twin knows a space by its place, and the Python by its name.
    twice = Registers()
    twice.spaces.append(Space(RAM))
    assert told_by(twice, conventions) is None
    assert begun(module, twice) == (False, (0, 0, 0))

    # An operation of a class that is not made anew.
    foreign = function(Block([func.ReturnOp()]))
    assert begun(foreign) == (False, (0, 0, 0))

    # What the twin would not do as the Python does, it leaves, and says why.
    nothing = function()
    assert begun(nothing) == (False, (0, 1, 0))
    told = told_for(analysis)
    written = flat.write(body_of(nothing), told.spaces).numbers
    left = "left to the Python: a function of no blocks"
    assert compiled.heritage(written, told, heritage.EVERY_STEP, evaluate) == left
    assert shape_of(module) == decoded
    assert begun(module) == (True, (1, 0, 0))
    assert shape_of(module) == shape_of(theirs)


def test_what_the_twin_is_told_is_what_the_python_reads(tmp_path: Path) -> None:
    seen = set()
    for analysis, _ in corpus_functions(tmp_path, whole_corpus=True):
        language, conventions = analysis.language, analysis.conventions
        if analysis.program.meta("language") in seen:
            continue
        seen.add(analysis.program.meta("language"))
        told = told_for(analysis)
        prototype = conventions.default

        def keys(places: list[heritage.Place], told: heritage.Told = told) -> list[Any]:
            return [(told.spaces[space], offset, size) for space, offset, size in places]

        def named(*names: str | None, language: Any = language) -> list[Any]:
            found = [register_key(language, name) for name in names if name]
            return [key for key in found if key is not None]

        assert told.spaces == tuple(space.name for space in language.spaces)
        assert told.bigendian is language.register_space.bigendian
        assert told.register is not None and told.unique is not None
        assert told.spaces[told.register] == REG and told.spaces[told.unique] == TMP
        # Places put in order by `ranks` are in the order of the names of their spaces.
        by_rank = sorted(range(len(told.spaces)), key=told.ranks.__getitem__)
        assert [told.spaces[space] for space in by_rank] == sorted(told.spaces)
        arguments = (*prototype.integer_arguments, *prototype.float_arguments)
        assert keys(told.arguments) == named(*arguments) and told.arguments
        results = (prototype.integer_result, prototype.float_result)
        assert keys(told.results) == named(*results) and told.results
        assert sorted(keys(told.unaffected)) == sorted(named(*prototype.unaffected))
        assert keys([told.pointer]) == named(conventions.stack_pointer)
        assert told.extra_pop == (prototype.extra_pop or 0)
    # The corpus has programs for two processors.
    assert len(seen) == 2, seen


def test_what_the_twin_cannot_be_told_is_left_to_the_python() -> None:
    conventions = machine().conventions
    assert told_by(Registers(), conventions) is not None
    # No stack pointer: the Python has its say on that.
    nowhere = Registers()
    del nowhere.registers["sp"]
    assert told_by(nowhere, conventions) is None
    # A place the twin's numbers do not hold, and a step they do not.
    assert told_by(Registers(a1=(2, 1 << 64, 8)), conventions) is None
    assert told_by(Registers(a1=(2, 8, 1 << 32)), conventions) is None
    assert told_by(Registers(a1=(2, (1 << 64) - 1, (1 << 32) - 1)), conventions) is not None
    assert told_by(Registers(), machine(extra_pop=1 << 63).conventions) is None
    assert told_by(Registers(), machine(extra_pop=-(1 << 63)).conventions) is None
    assert told_by(Registers(), machine(extra_pop=1 - (1 << 63)).conventions) is not None
    # A language without one of the spaces whose places are variables is told as such.
    bare = Registers()
    bare.spaces[1] = Space("other")
    told = told_by(bare, conventions)
    assert told is not None and told.unique is None and told.register == 2


def test_the_twin_knows_each_class_as_the_python_writes_it() -> None:
    compiled = twin()
    known = {name: (kind, hands, ends, dead) for name, kind, hands, ends, dead in compiled.CLASSES}
    assert len(known) == len(compiled.CLASSES)
    named: dict[Any, int] = flat._NAMED
    assert known == {
        made.name: (kind, *flat._GRANTED[made])
        for made, kind in named.items()
        if made in flat._GRANTED
    }
    with pytest.raises(ValueError, match="no such step"):
        compiled.heritage([], told_for(machine()), heritage.EVERY_STEP + 1, evaluate)


def test_a_function_that_is_not_written_whole_is_left() -> None:
    compiled = twin()
    told = told_for(machine())
    left = compiled.heritage_counts()[1]
    # Without what its operations carry, a function cannot be made anew.
    answer = compiled.heritage(flat.write(small()[1]).numbers, told, 0, evaluate)
    assert type(answer) is str and answer.startswith("left to the Python"), answer
    answer = compiled.heritage([flat.VERSION, 0], told, 0, evaluate)
    assert type(answer) is str and answer.startswith("not a written function"), answer
    assert compiled.heritage_counts()[1] == left + 2


def test_what_the_python_raises_when_asked_is_its_own_to_raise() -> None:
    compiled = twin()
    analysis = machine()
    told = told_for(analysis)
    written = flat.write(body_of(folded()), told.spaces).numbers
    asked = []

    def counting(*arguments: Any) -> int | None:
        asked.append(arguments[0])
        return evaluate(*arguments)

    assert type(compiled.heritage(written, told, 6, counting)) is tuple and ADD in asked

    def failing(*_: Any) -> int:
        raise ValueError("not this one")

    # An error is the Python's to raise again, when it runs on the function instead.
    answer = compiled.heritage(written, told, 6, failing)
    assert answer == "left to the Python: the Python raised when it was asked"

    def stopped(*_: Any) -> int:
        raise KeyboardInterrupt

    # The user's Ctrl+C is no error of the function's, and goes on up.
    with pytest.raises(KeyboardInterrupt):
        compiled.heritage(written, told, 6, stopped)
    # Before the `simplify`, nothing is asked.
    assert type(compiled.heritage(written, told, 5, stopped)) is tuple
