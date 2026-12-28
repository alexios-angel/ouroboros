"""The compiled `heritage` against the Python's: one function after every step.

`heritage` has the twin take a function as decoded through every step of the pass. Here
the twin is stopped after each step, and must have written the function the Python then
has, number for number: every operation, what it carries, and every value's readers in
their order. It must have asked of the program what the Python asked, in the Python's
order, and have found the signature and the stack frame the Python found.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple, cast

import pytest
from tests.support import (
    corpus_functions,
    every_form,
    heritage_steps,
    leave,
    noted,
    shape_of,
    small,
    ssa_steps,
    untouched,
)
from xdsl.dialects import cf, func
from xdsl.dialects.builtin import (
    ArrayAttr,
    IntAttr,
    IntegerAttr,
    ModuleOp,
    StringAttr,
    UnitAttr,
    i64,
)
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue
from xdsl.irdl import (
    AttrConstraint,
    IRDLOperation,
    OptPropertyDef,
    VarOperandDef,
    VarResultDef,
    VerificationContext,
)
from xdsl.traits import IsTerminator, Pure
from xdsl.utils.exceptions import VerifyException

from ouroboros.abi import prototypes
from ouroboros.abi.profiles import Conventions, Prototype
from ouroboros.analysis.session import Analysis
from ouroboros.core import native
from ouroboros.core.registry import registry
from ouroboros.dialects import high
from ouroboros.dialects.high import High
from ouroboros.dialects.pcode import (
    NUMBER_OF,
    BranchIndOp,
    CallIndOp,
    CallOp,
    CBranchOp,
    Compute,
    ConstOp,
    InputOp,
    LoadOp,
    Pcode,
    ReadOp,
    StoreOp,
    VarnodeAttr,
    WriteOp,
    branch,
    compute,
    constant,
)
from ouroboros.emulation.vm import evaluate
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode import flat, heritage, pairs, prototype, rebuild, rules
from ouroboros.passes.pcode import simplify as simplify_module
from ouroboros.passes.pcode.frame import FAR, depth
from ouroboros.passes.pcode.prototype import Called, Calls, integer_registers, stacked_of
from ouroboros.passes.pcode.reals import reals_of
from ouroboros.passes.pcode.ssa import STACK, register_key
from ouroboros.sleigh.types import OPCODE_NUMBERS

ADD = OPCODE_NUMBERS["INT_ADD"]
REG, TMP, RAM = "register", "unique", "ram"
STEPS = range(1, heritage.EVERY_STEP + 1)
# The step that ends `into_ssa`, the one that asks where calls go, and the two whose
# answers say what was found of the function.
IN_SSA, TRIM, SIGNATURE, FRAME = 6, 7, 9, 12
# What the twin says of a function it leaves to the Python.
RAISED = "left to the Python: the Python raised when it was asked"
NOT_HELD = "left to the Python: the Python answered what the twin does not hold"


def twin() -> Any:
    compiled = native.twin("heritage")
    assert compiled is not None
    return compiled


def told_by(language: Any, analysis: Any) -> heritage.Told | None:
    """`told_of`, for a language built by hand in the place of the analysis's own."""
    return heritage.told_of(
        cast("Any", SimpleNamespace(**{**vars(analysis), "language": language}))
    )


def told_for(analysis: Any) -> heritage.Told:
    told = heritage.told_of(analysis)
    assert told is not None
    return told


class Heard(Calls):
    """`Calls`, with every question noted beside its answer."""

    def __init__(self, program: Any) -> None:
        super().__init__(program)
        self.heard: list[tuple[Any, ...]] = []

    def _note(self, *asked: Any) -> Any:
        self.heard.append(asked)
        return asked[-1]

    def at(self, target: int) -> Called:
        return self._note("at", target, super().at(target))

    def through(self, slot: int) -> Called:
        return self._note("through", slot, super().through(slot))

    def nobody(self) -> Called:
        return self._note("nobody", super().nobody())

    def overwrites(self, target: int) -> list[tuple[int, int]] | None:
        return self._note("overwrites", target, super().overwrites(target))

    def conversions(self, address: int) -> int | None:
        return self._note("conversions", address, super().conversions(address))

    def takes(self, name: str, address: int, word: int, windows: bool) -> list[int] | None:
        asked = (name, address, word, windows)
        return self._note("takes", *asked, super().takes(*asked))


def asked_of(program: Any) -> Any:
    """What the twin asks where calls go, answered by `program`."""
    return heritage.Questions(Calls(program), int, bool)


class Stepped(NamedTuple):
    """A function taken through `heritage` by the Python, with the twin held against it."""

    # The function as written after each step, as decoded first.
    written: list[list[int]]
    # Whether each step left the function at rest. Only a `simplify` does.
    rested: list[bool]
    # What the steps asked of the program, with the answers.
    heard: list[tuple[Any, ...]]
    # What the pass notes of the function.
    found: dict[str, Any]


def keys_of(places: list[heritage.Place], told: heritage.Told) -> list[Any]:
    """Places as the Python has them: each by the name of its space."""
    return [(told.spaces[space], offset, size) for space, offset, size in places]


def found_by(answer: heritage.Answer, told: heritage.Told) -> dict[str, Any]:
    """What the twin found of a function up to the step it was stopped after, as the pass
    notes it: None is what was not looked for yet."""
    found = answer["signature"]
    return {
        "pairs": answer["pairs"],
        "signature": found and heritage.signature_of(found),
        "parameters": found and keys_of(found["registers"], told),
        "frame": answer["frame"],
    }


def step_by_step(analysis: Any, module: ModuleOp, entry: int = 0x1000) -> Stepped:
    """Take the function at `entry` through `heritage` by the Python, holding the twin
    against every step.

    The twin is given the function as decoded each time, and told where to stop.
    """
    compiled = twin()
    told = told_for(analysis)
    region = body_of(module)
    written = [flat.write(region, told.spaces).numbers]
    rested = [False]

    def by_twin(upto: int) -> tuple[Any, list[tuple[Any, ...]]]:
        asked = Heard(analysis.program)
        paired = partial(analysis.program.gives_pair, entry)
        questions = heritage.Questions(asked, partial(depth, analysis, entry), paired)
        return compiled.heritage(written[0], told, questions, entry, upto, evaluate), asked.heard

    # Stopped before its first step, the twin gives back what it was given.
    assert by_twin(0) == (untouched(written[0]), [])
    by_python = Heard(analysis.program)
    found: dict[str, Any] = {"pairs": [], "signature": None, "parameters": None, "frame": None}
    steps = heritage_steps(analysis, region, by_python, entry)
    for upto, step in zip(STEPS, steps, strict=True):
        made = step()
        if upto == SIGNATURE:
            found |= made
        elif upto == FRAME:
            found["frame"] = made
        # Only a `simplify` has such an answer of its own.
        rested.append(made is True)
        written.append(flat.write(region, told.spaces).numbers)
        answer, heard = by_twin(upto)
        assert (answer["rested"], answer["function"]) == (rested[-1], written[-1]), upto
        assert found_by(answer, told) == found, upto
        # The twin asked of the program what the Python asked, in the Python's order.
        assert heard == by_python.heard, upto
    # What the twin gave last is the function the Python has, made anew.
    before = shape_of(module)
    rebuild.build(region, written[-1], told.spaces)
    module.verify()
    assert shape_of(module) == before
    return Stepped(written, rested, by_python.heard, found)


# Each step is held against the Python on at least this many functions of the
# corpus that it changes. The fewest are changed by taking out the checks of the
# stack guard, which few functions have.
CHANGED_BY_AT_LEAST = dict.fromkeys(STEPS, 180) | {10: 9}


# The ways of counting arguments that functions of the corpus are witnesses for. The
# functions built by hand below are for the others: no signature is stored for a
# function before it is decompiled, and the corpus calls no library by its header.
WAYS_IN_THE_CORPUS = (prototype.EXACTLY, prototype.FORMATTED, prototype.AS_SET)

# What the functions of the corpus hold between them.
IN_THE_CORPUS = (
    "a computed jump",
    "a computed call",
    "a branch two ways",
    "the stack moved by a call",
    "nothing moved by a call",
    *(f"step {upto} left it at rest" for upto in (IN_SSA, 8, 11, 13)),
    # A `simplify` that only dropped what nobody read has not seen the function
    # as it left it.
    "step 11 left it unsettled",
    "a format with its text",
    "a format asked how wide its values are",
    *(f"a callee asked {question}" for question in ("at", "through", "nobody")),
    "a callee with a name",
    "a callee of no name",
    *(f"arguments counted the way {way}" for way in WAYS_IN_THE_CORPUS),
    "a function that hands a value back",
    "a function that hands nothing back",
    "a function that reads a parameter",
    "a floating-point parameter",
    "a floating-point result",
    "a result of two registers",
    "a call that gives two registers",
    "a function whose every write is known",
    "a function that may write anything",
    "an object left in memory",
    "a frame of variables alone",
    "a call cut down that stays a call",
    "a slot read as the caller left it",
)


def count_questions(heard: list[tuple[Any, ...]], met: Counter[str]) -> None:
    """Count into `met` what was asked of the program, and what it answered."""
    for question, *_, answer in heard:
        if question == "conversions":
            met[f"a format {'with' if answer is not None else 'without'} its text"] += 1
        elif question == "overwrites":
            # A program that was only analysed has no signature that says it.
            assert answer is None
        elif question == "takes":
            met["a format asked how wide its values are"] += answer is not None
        else:
            met[f"a callee asked {question}"] += 1
            met[f"a callee {'with a' if answer.name is not None else 'of no'} name"] += 1
            met[f"arguments counted the way {answer.way}"] += 1


def count_found(found: dict[str, Any], met: Counter[str]) -> None:
    """Count into `met` what was found of a function."""
    signature = found["signature"]
    met["a function that hands a value back"] += signature["returns"]
    met["a function that hands nothing back"] += not signature["returns"]
    met["a function that reads a parameter"] += signature["params"] > 0
    met["a floating-point parameter"] += "reals" in signature
    met["a floating-point result"] += "returns_real" in signature
    met["a result of two registers"] += "pair" in signature
    met["a call that gives two registers"] += bool(found["pairs"])
    met["a function whose every write is known"] += "overwrites" in signature
    met["a function that may write anything"] += "overwrites" not in signature
    met["an object left in memory"] += bool(found["frame"])
    met["a frame of variables alone"] += not found["frame"]


def test_each_step_leaves_the_function_the_python_leaves(tmp_path: Path) -> None:
    compiled = twin()
    described, left, faults = compiled.heritage_counts()
    met: Counter[str] = Counter()
    for analysis, entry in corpus_functions(tmp_path, whole_corpus=True):
        module = registry.get("frontends", analysis.frontend).lift(analysis, entry)
        held = {type(op) for op in body_of(module).walk()}
        stepped = step_by_step(analysis, module, entry)
        written = stepped.written
        met["functions"] += 1
        for upto in STEPS:
            met[f"changed by step {upto}"] += written[upto] != written[upto - 1]
        met["a computed jump"] += BranchIndOp in held
        met["a computed call"] += CallIndOp in held
        met["a branch two ways"] += CBranchOp in held
        met["the stack moved by a call"] += bool(analysis.conventions.default.extra_pop)
        met["nothing moved by a call"] += not analysis.conventions.default.extra_pop
        for upto in (IN_SSA, 8, 11, 13):
            met[f"step {upto} left it {'at rest' if stepped.rested[upto] else 'unsettled'}"] += 1
        count_questions(stepped.heard, met)
        count_found(stepped.found, met)
        after = {type(op) for op in body_of(module).walk()}
        met["a call cut down that stays a call"] += bool(after & {CallOp, CallIndOp})
        met["a slot read as the caller left it"] += any(
            isinstance(op, InputOp) and op.varnode.key[0] == STACK for op in body_of(module).walk()
        )
    assert met["functions"] >= 580, met
    # Every step has work on many functions, so none is held against nothing.
    for upto, least in CHANGED_BY_AT_LEAST.items():
        assert met[f"changed by step {upto}"] >= least, (upto, met)
    for what in IN_THE_CORPUS:
        assert met[what], (what, met)
    # The twin did every one of them itself.
    runs = met["functions"] * (len(STEPS) + 1)
    assert compiled.heritage_counts() == (described + runs, left, faults)


class Space(NamedTuple):
    name: str
    bigendian: bool = False


class Registers:
    """A language of four spaces and a few registers, for functions built by hand."""

    def __init__(
        self,
        bigendian: bool = False,
        memory_bigendian: bool = False,
        **registers: tuple[int, int, int],
    ) -> None:
        memory = Space(RAM, memory_bigendian)
        self.spaces = [Space("const"), Space(TMP), Space(REG, bigendian), memory]
        self.register_space = self.spaces[2]
        self.default_space = memory
        self.registers = {
            **{"a0": (2, 0, 8), "a1": (2, 8, 8), "r0": (2, 0, 8), "f0": (2, 64, 16)},
            **{"s0": (2, 16, 8), "sp": (2, 32, 8), "a2": (2, 96, 8), "a3": (2, 104, 8)},
            **registers,
        }

    def register(self, name: str) -> tuple[int, int, int] | None:
        return self.registers.get(name)


# Where the bytes of a format lie in the program built by hand, and where bytes lie
# that no NUL ends.
TEXT, CUT = 0x6000, 0x6010
# Text that asks for one value.
SHORT = 0x6020
# The function a compiler calls when its stack guard was overwritten.
GUARD = 0x3070
# One that gives back a number of two registers, one that leaves the second of them as it
# was, and the compiler's own that divides such numbers.
PAIR, KEEPS, DIVIDES = 0x30A0, 0x30B0, 0x30C0
# One known to overwrite the result register and half of one more, and one known to leave
# the result register as it was.
SPARES, SILENT = 0x30E0, 0x30F0


class Program:
    """What `Calls` reads of a program: its functions, its imports, its bytes and its notes."""

    def __init__(self, **known: dict[Any, Any]) -> None:
        # Each function's name and the signature stored for it.
        self.functions: dict[int, tuple[str | None, str | None]] = {
            0x3000: ("takes_one", '{"params": 1, "returns": true}'),
            0x3010: ("puts", None),
            0x3020: ("printf", None),
            0x3030: ("snprintf", None),
            0x3040: ("curl_easy_setopt", None),
            0x3050: ("BZ2_bzCompressEnd", None),
            0x3060: ("_Z3addii", None),
            GUARD: ("__stack_chk_fail", None),
            0x3080: (None, '{"params": 3, "returns": false}'),
            PAIR: ("gives_two", '{"params": 1, "returns": true, "pair": true}'),
            KEEPS: ("leaves_it", '{"params": 1, "returns": true, "keeps": true}'),
            DIVIDES: ("__udivti3", None),
            SPARES: ("spares", '{"params": 1, "returns": true, "overwrites": [[0, 8], [96, 100]]}'),
            SILENT: ("silent", '{"params": 0, "returns": false, "overwrites": [[200, 208]]}'),
            0x30D0: ("free", None),
            0x3090: ("renamed", None),
            **known.get("functions", {}),
        }
        self.imports: dict[int, str] = {0x5000: "puts", **known.get("imports", {})}
        self.texts: dict[int, bytes] = {TEXT: b"%d and %s\0", CUT: b"no end to it"}
        self.texts[SHORT] = b"%d\0"
        self.noted: dict[str, str] = {"cname.renamed": "written_as", "mangled.renamed": "_Z3addii"}

    def function_at(self, entry: int) -> Any:
        found = self.functions.get(entry)
        return None if found is None else SimpleNamespace(name=found[0], signature=found[1])

    def import_at(self, slot: int) -> str | None:
        return self.imports.get(slot)

    def meta(self, key: str, default: Any = None) -> Any:
        return self.noted.get(key, default)

    def gives_pair(self, entry: int) -> bool:
        return bool(self.meta(f"pair.{entry:x}"))

    def read(self, address: int, size: int) -> bytes:
        return self.texts.get(address, b"")[:size]


def machine(
    extra_pop: int | None = None,
    arguments: tuple[str, ...] = ("a0", "a1", "nowhere"),
    program: Program | None = None,
    result: str | None = "r0",
    second: str | None = None,
    stack: int | None = None,
    **language: Any,
) -> Any:
    """A language, a calling convention and a program: what `heritage` reads of an analysis."""
    prototype = Prototype(
        name="made up",
        integer_arguments=arguments,
        float_arguments=("f0",),
        stack_arguments=stack,
        integer_result=result,
        float_result="f0",
        second_result=second,
        unaffected=frozenset({"s0", "sp"}),
        killed_by_call=frozenset(),
        extra_pop=extra_pop,
    )
    return SimpleNamespace(
        language=Registers(**language),
        conventions=Conventions(prototype, {}, "sp"),
        program=program or Program(),
        pointer_size=8,
    )


def on(**told: Any) -> Callable[[Any], Any]:
    """Say which machine a function built by hand is for, where it is not the plain one."""

    def mark(build: Any) -> Any:
        build.told = told
        return build

    return mark


def machine_for(build: Any, **told: Any) -> Any:
    return machine(**{**getattr(build, "told", {}), **told})


def function(*blocks: Block) -> ModuleOp:
    return ModuleOp([func.FuncOp("f", ((), ()), Region(list(blocks)))])


def call_of(target: int) -> CallOp:
    return CallOp.build(operands=[[]], properties={"target": IntAttr(target)}, result_types=[[]])


def call_through(callee: SSAValue) -> CallIndOp:
    return CallIndOp.build(operands=[callee, []], result_types=[[]])


def split(flag: ReadOp, taken: Block, otherwise: Block) -> CBranchOp:
    return CBranchOp.build(operands=[flag.result], successors=[taken, otherwise])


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
    ops = noted(0x1000, kept, lost, beyond, around, call_of(0x2000))
    ops += noted(0x1005, call_through(lost.result), WriteOp.of(REG, 36, 8, beyond.result))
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
    head.add_ops(noted(0x1008, split(flag, left, right)))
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


# Where each of the four argument registers of `counted` lies among the registers.
ARGUMENT = (0, 8, 96, 104)
# The calls of `counted`, each after the argument registers set for it, and what the
# call then passes: the name it is called by, or its class where it has none, and how
# many arguments. After a call the first register holds what the call gave back, which
# counts as set, and the others hold nothing known.
COUNTED: list[tuple[dict[int, int], int, tuple[str, int]]] = [
    # Its own stored signature says one, whatever is set.
    ({0: 1, 1: 1, 2: 1, 3: 1}, 0x3000, ("takes_one", 1)),
    # The table of library functions says one.
    ({}, 0x3010, ("puts", 1)),
    # A format of two conversions: one and two more.
    ({0: TEXT}, 0x3020, ("printf", 3)),
    # No text is where the format points, so what was set is gone by: three.
    ({0: CUT, 1: 1, 2: 1}, 0x3020, ("printf", 3)),
    # The format is no constant, and one register is set.
    ({}, 0x3020, ("printf", 1)),
    # Three and one more are four, and those are all the registers there are.
    ({2: SHORT}, 0x3030, ("snprintf", 4)),
    # A library's header says two and that more may follow: the fourth register is set.
    ({3: 1}, 0x3040, ("curl_easy_setopt", 4)),
    # The same, with one register set: the header's two.
    ({}, 0x3040, ("curl_easy_setopt", 2)),
    # A header says one, and no more may follow.
    ({1: 1, 2: 1}, 0x3050, ("BZ2_bzCompressEnd", 1)),
    # A C++ name says two, and one more is kept when one more is set.
    ({1: 1, 2: 1}, 0x3060, ("_Z3addii", 3)),
    ({}, 0x3060, ("_Z3addii", 2)),
    # Nobody knows the function: the two that are set.
    ({1: 1}, 0x2000, ("pcode.call", 2)),
    # A function of no name stays a call of its address, with the three of its signature.
    ({}, 0x3080, ("pcode.call", 3)),
    # The program writes it under another name, and notes how it is mangled: two.
    ({}, 0x3090, ("written_as", 2)),
    # A header says that it gives nothing.
    ({}, 0x30D0, ("free", 1)),
]


@on(arguments=("a0", "a1", "a2", "a3"))
def counted() -> ModuleOp:
    """Calls whose arguments are counted each another way, among registers set or not."""
    lost = ReadOp.of(REG, 24, 8)
    ops: list[Operation] = [lost]
    at = 0x1000
    for sets, target, _ in COUNTED:
        values = {register: ConstOp.of(value, 8) for register, value in sets.items()}
        writes = [
            WriteOp.of(REG, ARGUMENT[register], 8, value.result)
            for register, value in values.items()
        ]
        ops += noted(at, *values.values(), *writes, call_of(target))
        at += 8
    # Through a slot `puts` is imported into, through one nothing is, and by a register.
    slot, empty, one = ConstOp.of(0x5000, 8), ConstOp.of(0x5008, 8), ConstOp.of(1, 8)
    imported, unknown = LoadOp.of(slot.result, 8), LoadOp.of(empty.result, 8)
    ops += noted(at, slot, imported, call_through(imported.result))
    ops += noted(at + 8, empty, unknown, call_through(unknown.result))
    ops += noted(at + 16, one, WriteOp.of(REG, 8, 8, one.result), call_through(lost.result))
    return function(Block([*ops, *noted(at + 24, leave())]))


COMPUTED = [("puts", 1), ("pcode.callind", 1), ("pcode.callind", 2)]


def counted_past_the_registers() -> ModuleOp:
    """One and two more are three, and two registers are all there are."""
    where = ConstOp.of(TEXT, 8)
    ops = noted(0x1000, where, WriteOp.of(REG, 0, 8, where.result), call_of(0x3020), leave())
    return function(Block(ops))


def a_call_that_gives_two() -> ModuleOp:
    return function(Block(noted(0x1000, call_of(PAIR), leave())))


def a_call_that_leaves_the_second() -> ModuleOp:
    return function(Block(noted(0x1000, call_of(KEEPS), leave())))


@on(arguments=("a0", "a1", "a2", "a3"))
def a_call_that_divides_in_two_registers() -> ModuleOp:
    return function(Block(noted(0x1000, call_of(DIVIDES), leave())))


@on(second="a1")
def the_second_register_read_after_a_call() -> ModuleOp:
    out, held = ConstOp.of(0x4000, 8), ReadOp.of(REG, 8, 8)
    ops = [call_of(0x2000), held, out, StoreOp.of(out.result, held.result), leave()]
    return function(Block(noted(0x1000, *ops)))


@on(second="a1", arguments=("a0", "a1", "a2"))
def the_second_register_passed_on() -> ModuleOp:
    """After a call the second register counts as not set, so only the first is passed
    on, and after one that gives one register back both hold nothing known."""
    ops = [call_of(0x2000), call_of(0x2000), call_of(0x3050), call_of(0x3080), leave()]
    return function(Block(noted(0x1000, *ops)))


def kept_over_calls() -> ModuleOp:
    """The result register and three more, read after a call known to overwrite two of
    them, after one known to overwrite none, and after one of the function itself."""
    ops: list[Operation] = []
    for at, target in enumerate((SPARES, SILENT, 0x1000)):
        ops.append(call_of(target))
        for offset in (0, 8, 24, 96):
            held, out = ReadOp.of(REG, offset, 8), ConstOp.of(0x4000 + 128 * at + offset, 8)
            ops += [held, out, StoreOp.of(out.result, held.result)]
    known = ConstOp.of(7, 8)
    ops += [known, WriteOp.of(REG, 24, 8, known.result), leave()]
    return function(Block(noted(0x1000, *ops)))


@on(arguments=("a0", "a1", "a2", "a3"))
def set_on_some_ways() -> ModuleOp:
    """Registers set on both ways into a block, on one of them, and handed round a loop."""
    entry, left, right, after, head, body, done = (Block() for _ in range(7))
    one, two = ConstOp.of(1, 8), ConstOp.of(2, 8)
    flag, again = ReadOp.of(REG, 120, 1), ReadOp.of(REG, 121, 1)
    entry.add_ops(noted(0x1000, one, two, flag, again, split(flag, left, right)))
    # The second register is set on both ways, and the third on one.
    left.add_ops(noted(0x1010, WriteOp.of(REG, 8, 8, one.result)))
    left.add_ops(noted(0x1014, WriteOp.of(REG, 96, 8, one.result), branch(after)))
    right.add_ops(noted(0x1020, WriteOp.of(REG, 8, 8, two.result), branch(after)))
    after.add_ops(noted(0x1030, call_of(0x2000), WriteOp.of(REG, 8, 8, one.result)))
    after.add_ops(noted(0x1038, WriteOp.of(REG, 96, 8, two.result), branch(head)))
    # Round the loop the second and the third change places, so each arrives from the
    # other, which arrives from it.
    head.add_ops(noted(0x1040, split(again, body, done)))
    second, third = ReadOp.of(REG, 8, 8), ReadOp.of(REG, 96, 8)
    body.add_ops(noted(0x1050, second, third, WriteOp.of(REG, 8, 8, third.result)))
    body.add_ops(noted(0x1058, WriteOp.of(REG, 96, 8, second.result), branch(head)))
    done.add_ops(noted(0x1060, call_of(0x2000), leave()))
    return function(entry, left, right, after, head, body, done)


def guarded() -> ModuleOp:
    """Checks of the stack guard, each another way round, and a branch that is none."""
    entry, early, check, fails, join, says, plain, fails_too, last, first, second = (
        Block() for _ in range(11)
    )
    one, two = ConstOp.of(1, 8), ConstOp.of(2, 8)
    flags = [ReadOp.of(REG, 120 + at, 1) for at in range(5)]
    entry.add_ops(noted(0x1000, one, two, *flags, WriteOp.of(REG, 8, 8, one.result)))
    entry.add_ops(noted(0x1008, split(flags[0], early, check)))
    early.add_ops(noted(0x1010, WriteOp.of(REG, 8, 8, two.result), branch(join)))
    # The way taken reports the guard, and the other is handed the register on its way.
    check.add_ops(noted(0x1020, split(flags[1], fails, join)))
    fails.add_ops(noted(0x1030, call_of(GUARD), leave()))
    # A block that starts with a call of another name reports nothing.
    join.add_ops(noted(0x1040, call_of(0x2000), split(flags[2], says, plain)))
    says.add_ops(noted(0x1050, call_of(0x3010), branch(plain)))
    # The way not taken reports the guard.
    plain.add_ops(noted(0x1060, split(flags[3], last, fails_too)))
    fails_too.add_ops(noted(0x1070, call_of(GUARD), leave()))
    # Both ways report it: the first goes, and the second is where the branch leads.
    last.add_ops(noted(0x1080, split(flags[4], first, second)))
    first.add_ops(noted(0x1090, call_of(GUARD), leave()))
    second.add_ops(noted(0x10A0, call_of(GUARD), leave()))
    return function(entry, early, check, fails, join, says, plain, fails_too, last, first, second)


def framed() -> ModuleOp:
    """Stack slots that become variables, and objects that stay in memory."""
    pointer, saved, thread = (ReadOp.of(REG, offset, 8) for offset in (32, 16, 112))
    one, out, canary = ConstOp.of(1, 8), ConstOp.of(0x4000, 8), ConstOp.of(0x28, 8)
    two = ConstOp.of(2, 2)
    ops: list[Operation] = [pointer, saved, thread, one, out, canary, two]

    def slot(offset: int) -> SSAValue:
        step = ConstOp.of(offset % (1 << 64), 8)
        address = compute(ADD, (pointer.result, step.result), 8)
        ops.extend((step, address))
        return address.result

    def shown(address: SSAValue, size: int) -> SSAValue:
        """Load from `address`, and store what was loaded among the program's globals,
        so that the load is of use."""
        loaded = LoadOp.of(address, size)
        ops.extend((loaded, StoreOp.of(out.result, loaded.result)))
        return loaded.result

    low, wide, kept, local, guard = (slot(offset) for offset in (-8, -16, -24, -64, -72))
    held, across, inside, further = (slot(offset) for offset in (-48, -45, -40, -32))
    buffer, within, above, beyond = (slot(offset) for offset in (-80, -78, 8, 16))
    # A slot only stored to and loaded from is a variable. Eight bytes are stored in
    # the next and four of them loaded: one variable, read in part.
    ops.append(StoreOp.of(low, one.result))
    ops.append(StoreOp.of(wide, shown(low, 8)))
    shown(wide, 4)
    # A register as the caller left it is kept above the locals, and so is the stack
    # guard, which is loaded from where the thread keeps it.
    where = compute(ADD, (thread.result, canary.result), 8)
    kept_guard = LoadOp.of(where.result, 8)
    ops += [StoreOp.of(kept, saved.result), where, kept_guard]
    ops.append(StoreOp.of(guard, kept_guard.result))
    # The addresses of two slots are handed to a call. Each is an object in memory from
    # there up to what is kept next, and the slot between the two stays a variable.
    ops += [WriteOp.of(REG, 0, 8, held), WriteOp.of(REG, 8, 8, buffer), call_of(0x2000)]
    ops.append(StoreOp.of(local, one.result))
    shown(local, 8)
    # What is loaded from within an object stays a load, and what is stored a store.
    # Such a slot is as wide as the widest that is done with it, whichever comes first,
    # and ends where the next begins.
    shown(held, 8)
    shown(across, 8)
    shown(inside, 4)
    shown(inside, 2)
    shown(further, 1)
    ops.append(StoreOp.of(further, two.result))
    shown(within, 4)
    # Above the stack pointer on entry lies what the caller passed. An object there has
    # no end that is known. Its address is stored, for whoever reads it there.
    passed = LoadOp.of(above, 8)
    ops += [passed, WriteOp.of(REG, 0, 8, passed.result), StoreOp.of(out.result, beyond)]
    return function(Block(noted(0x1000, *ops, call_of(0x2000), leave())))


# The object at -80 runs on to what is kept at -72, and that at -48 to what is kept at -24.
FRAME_BUILT = [(-80, 8), (-48, 24), (16, FAR - 16)]


def the_pointer_handed_on() -> ModuleOp:
    """The stack pointer is indexed, and a slot lies as far off as no object reaches."""
    pointer, index = ReadOp.of(REG, 32, 8), ReadOp.of(REG, 16, 8)
    out, far = ConstOp.of(0x4000, 8), ConstOp.of(FAR, 8)
    # Added to what is no constant, the pointer is used as no address of a slot is.
    indexed = compute(ADD, (pointer.result, index.result), 8)
    distant = compute(ADD, (pointer.result, far.result), 8)
    ops: list[Operation] = [pointer, index, out, far, indexed, distant]
    ops += [StoreOp.of(out.result, indexed.result), StoreOp.of(out.result, distant.result)]
    return function(Block(noted(0x1000, *ops, leave())))


POINTER_FRAME = [(0, FAR), (FAR, 1)]


def spanned() -> ModuleOp:
    """Two objects whose addresses are handed to a call, and a store of sixteen bytes
    that reaches from the one into the other."""
    pointer, wide = ReadOp.of(REG, 32, 8), ConstOp.of(5, 16)
    ops: list[Operation] = [pointer, wide]
    slots = []
    for offset in (-32, -24, -16):
        step = ConstOp.of(offset % (1 << 64), 8)
        address = compute(ADD, (pointer.result, step.result), 8)
        ops += [step, address]
        slots.append(address.result)
    ops.append(StoreOp.of(slots[1], wide.result))
    ops += [WriteOp.of(REG, 0, 8, slots[0]), WriteOp.of(REG, 8, 8, slots[2]), call_of(0x2000)]
    return function(Block(noted(0x1000, *ops, leave())))


def off(ops: list[Operation], base: SSAValue, offset: int) -> SSAValue:
    """`base` plus a constant, worked out after `ops`."""
    step = ConstOp.of(offset, 8)
    ops += [step, compute(ADD, (base, step.result), 8)]
    return ops[-1].results[0]


def going_along(done: Block) -> Block:
    """A loop that stores to where a register points, nine bytes further each time."""
    head = Block()
    at, flag = ReadOp.of(REG, 0, 8), ReadOp.of(REG, 120, 1)
    ops: list[Operation] = [at, flag, StoreOp.of(at.result, at.result)]
    ops.append(WriteOp.of(REG, 0, 8, off(ops, at.result, 9)))
    head.add_ops(noted(0x1100, *ops, split(flag, head, done)))
    return head


def rows() -> ModuleOp:
    """Two tables with rows of nine bytes: one reached by an index, whose address is worked
    out from further up in the frame, and one a loop goes along."""
    done = Block(noted(0x1200, leave()))
    pointer, index = ReadOp.of(REG, 32, 8), ReadOp.of(REG, 8, 8)
    eight, out = ConstOp.of(8, 8), ConstOp.of(0x4000, 8)
    times = compute(OPCODE_NUMBERS["INT_MULT"], (index.result, eight.result), 8)
    nine = compute(ADD, (times.result, index.result), 8)
    ops: list[Operation] = [pointer, index, eight, out, times, nine]
    row = compute(ADD, (off(ops, pointer.result, -16), nine.result), 8)
    ops.append(row)
    ops.append(StoreOp.of(off(ops, row.result, -104), index.result))
    # Two later rows of the first table, the second table with one of its rows, and what
    # lies behind that.
    for at in (-111, -93, -80, -64):
        ops.append(StoreOp.of(out.result, off(ops, pointer.result, at)))
    ops.append(WriteOp.of(REG, 0, 8, off(ops, pointer.result, -88)))
    ops.append(branch(going_along(done)))
    return function(Block(noted(0x1000, *ops)), ops[-1].successors[0], done)


ROWS = [(-120, 32), (-88, 24), (-64, 64)]


def put_by() -> ModuleOp:
    """An address in a table that is kept in the frame before the last is added to it, by a
    function that keeps a register for its caller too."""
    pointer, index, saved = (ReadOp.of(REG, at, 8) for at in (32, 8, 16))
    ops: list[Operation] = [pointer, index, saved]
    ops.append(StoreOp.of(off(ops, pointer.result, -24), saved.result))
    row = compute(ADD, (off(ops, pointer.result, -16), index.result), 8)
    slot = off(ops, pointer.result, -200)
    again = LoadOp.of(slot, 8)
    ops += [row, StoreOp.of(slot, row.result), again]
    ops.append(StoreOp.of(off(ops, again.result, -104), index.result))
    return function(Block(noted(0x1000, *ops, leave())))


BUILT_BY_HAND = [
    rows,
    put_by,
    parts_of_a_register,
    places_that_overlap,
    calls,
    ways,
    a_computed_jump,
    unreached,
    folded,
    counted,
    set_on_some_ways,
    guarded,
    framed,
    the_pointer_handed_on,
    spanned,
    counted_past_the_registers,
    a_call_that_gives_two,
    a_call_that_leaves_the_second,
    a_call_that_divides_in_two_registers,
    the_second_register_read_after_a_call,
    the_second_register_passed_on,
    kept_over_calls,
]


@pytest.mark.parametrize("build", BUILT_BY_HAND)
@pytest.mark.parametrize(
    "told",
    [
        {},
        {"bigendian": True},
        {"memory_bigendian": True},
        {"extra_pop": 8},
        {"extra_pop": -8},
        {"sp": (2, 32, 32)},
        # A step below zero is cut to the pointer's width, however wide that is.
        {"extra_pop": -8, "sp": (2, 32, 32)},
        {"extra_pop": -8, "sp": (2, 32, 64)},
        # The bytes a callee keeps are those of a temporary, and of no register.
        {"s0": (1, 16, 8)},
        # No register is named for a result that is a whole number.
        {"result": None},
        # What a call may be passed on the stack is found from its pointer.
        {"stack": 8},
    ],
    ids=[
        "plain",
        "bigendian",
        "bigendian memory",
        "popping",
        "pushing",
        "a wide pointer",
        "pushing one",
        "the widest",
        "a temporary kept",
        "no result register",
        "arguments on the stack",
    ],
)
def test_what_few_corpus_functions_do_is_done_alike(build: Any, told: dict[str, Any]) -> None:
    step_by_step(machine_for(build, **told), build())


def test_every_form_of_what_is_carried_is_read_and_written_as_the_python_writes_it() -> None:
    """Stopped before its first step, the twin gives back the numbers it was given."""
    _, region = every_form()
    analysis = machine()
    told = told_for(analysis)
    numbers = flat.write(region, told.spaces).numbers
    asked = asked_of(analysis.program)
    answer = twin().heritage(numbers, told, asked, 0, 0, evaluate)
    assert answer == untouched(numbers)
    # Read from what the twin wrote, it is the same function still.
    assert twin().heritage(answer["function"], told, asked, 0, 0, evaluate) == answer


def place(space: str, offset: int, size: int) -> str:
    """A place as it is printed."""
    return f'#pcode.varnode<"{space}", #builtin.int<{offset}>, #builtin.int<{size}>>'


def texts(build: Any, **told: Any) -> list[str]:
    """A function built by hand as printed first, and after each of the Python's steps to
    values."""
    module = build()
    found = [str(module)]
    for step in ssa_steps(machine(**told), body_of(module), 0x1000)[:-1]:
        step()
        found.append(str(module))
    return found


def test_a_call_loses_only_what_it_is_known_to_overwrite() -> None:
    known = texts(kept_over_calls)
    # The first call loses one register, of which half is overwritten, and the second none.
    # The function itself overwrites what those it calls do and what it writes, so the third
    # loses that one and one more.
    assert known[4].count('"pcode.undef"') == 3
    # The second has no result to take either.
    written = [line for line in known[2].splitlines() if '"pcode.write"' in line]
    assert sum(place(REG, 0, 8) in line for line in written) == 2


def test_the_functions_built_by_hand_do_what_they_are_for() -> None:
    """Each is held against the Python only where the steps have something to do."""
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


def by_python(build: Any, analysis: Any, upto: int = heritage.EVERY_STEP) -> tuple[ModuleOp, Any]:
    """A function built by hand after the Python's first `upto` steps, and the last one's answer."""
    module = build()
    made = None
    for step in heritage_steps(analysis, body_of(module))[:upto]:
        made = step()
    return module, made


def passed(module: ModuleOp) -> list[tuple[str, int]]:
    """Every call of a function: its name, or its class where it has none, and how many
    arguments it passes."""
    found = []
    for op in body_of(module).walk():
        if isinstance(op, high.CallOp):
            found.append((op.callee.data, len(op.arguments)))
        elif isinstance(op, CallOp | CallIndOp):
            found.append((op.name, len(op.arguments)))
    return found


def test_the_calls_built_by_hand_are_counted_each_its_way() -> None:
    module, _ = by_python(counted, machine_for(counted), TRIM)
    assert passed(module) == [*(expected for *_, expected in COUNTED), *COMPUTED]
    # The second register arrives set on both ways and the third on one of them, so two
    # are passed. Round the loop each arrives from the other: three.
    module, _ = by_python(set_on_some_ways, machine_for(set_on_some_ways), TRIM)
    assert passed(module) == [("pcode.call", 2), ("pcode.call", 3)]
    # Every way of counting is among them, and every question.
    heard = Heard(Program())
    for step in heritage_steps(machine_for(counted), body_of(counted()), heard)[:TRIM]:
        step()
    asked = [question for question, *_ in heard.heard]
    assert asked.count("at") == len(COUNTED) and asked.count("through") == 2
    assert asked.count("nobody") == 1 and asked.count("conversions") == 3
    # What a callee overwrites is asked once, however often it is called.
    assert asked.count("overwrites") == len({target for _, target, _ in COUNTED})
    answers = [answer for *_, answer in heard.heard if isinstance(answer, Called)]
    ways_met = Counter(answer.way for answer in answers)
    assert ways_met == {
        prototype.EXACTLY: 6,
        prototype.FORMATTED: 4,
        prototype.AT_LEAST: 2,
        prototype.MANGLED: 3,
        prototype.AS_SET: 3,
    }
    told = [answer for question, *_, answer in heard.heard if question == "conversions"]
    assert told == [2, None, 1]


def test_the_checks_built_by_hand_go_and_the_branch_that_is_none_stays() -> None:
    def shape(module: ModuleOp) -> tuple[int, int, int]:
        ops = list(body_of(module).walk())
        return (
            len(body_of(module).blocks),
            sum(isinstance(op, cf.ConditionalBranchOp) for op in ops),
            sum(isinstance(op, high.CallOp) and op.callee.data == "__stack_chk_fail" for op in ops),
        )

    analysis = machine_for(guarded)
    # Three of the five branches check the guard. Each goes, with the block it led to.
    assert shape(by_python(guarded, analysis, 9)[0]) == (11, 5, 4)
    after, _ = by_python(guarded, analysis, 10)
    assert shape(after) == (8, 2, 1)
    # The way that is left is handed what the branch two ways handed it.
    assert "cf.br ^bb" in str(after) and str(after).count("cf.br") == 5


def test_the_frames_built_by_hand_are_of_variables_and_objects() -> None:
    module, frame = by_python(framed, machine_for(framed), FRAME)
    assert frame == FRAME_BUILT
    ops = list(body_of(module).walk())

    def named(module: ModuleOp) -> list[tuple[int, int]]:
        found = [op for op in body_of(module).walk() if isinstance(op, high.VarOp)]
        return [(op.offset.data, op.size.data) for op in found]

    # Each object is named before all that was there, the last one first.
    assert named(module) == FRAME_BUILT[::-1]
    # Only what is loaded from within an object stays a load, and the guard besides,
    # which is no slot's. What is stored within one stays a store.
    loads = [op for op in ops if isinstance(op, LoadOp)]
    stores = [op for op in ops if isinstance(op, StoreOp)]

    def in_an_object(op: LoadOp | StoreOp) -> bool:
        made = op.address.owner
        base = made.operands[0].owner if isinstance(made, Compute) else made
        return isinstance(base, high.VarOp)

    assert sum(map(in_an_object, loads)) == 6
    assert len(loads) == 7 and len(stores) == 11
    assert sum(map(in_an_object, stores)) == 1
    # What the caller passed is a slot as it was on entry, and no other slot is read
    # before it is written.
    slots = [op.varnode.key for op in ops if isinstance(op, InputOp)]
    assert [key for key in slots if key[0] == STACK] == [(STACK, 8, 8)]
    # Which four of a slot's eight bytes were loaded goes by the order of memory's
    # bytes, and not by that of the registers'.
    little = shape_of(by_python(framed, machine_for(framed))[0])
    assert little == shape_of(by_python(framed, machine_for(framed, bigendian=True))[0])
    assert little != shape_of(by_python(framed, machine_for(framed, memory_bigendian=True))[0])

    # The pointer itself is an object from where it stands, and one that starts where
    # none may reach is a byte.
    module, frame = by_python(the_pointer_handed_on, machine(), FRAME)
    assert frame == POINTER_FRAME and named(module) == POINTER_FRAME[::-1]


def test_the_rows_of_a_table_are_one_object() -> None:
    module, frame = by_python(rows, machine(), FRAME)
    assert frame == ROWS
    # The index is added to where the table starts, which nothing named before.
    named = [op for op in body_of(module).walk() if isinstance(op, high.VarOp)]
    table = next(op for op in named if op.offset.data == -120)
    assert any(isinstance(use.operation, Compute) for use in table.result.uses)


def test_an_address_put_by_is_still_one_of_its_table() -> None:
    # The table ends where the caller's register is kept, though that is a variable by then.
    assert by_python(put_by, machine(), FRAME)[1] == [(-120, 96)]


def test_objects_an_access_reaches_across_are_one() -> None:
    module, frame = by_python(spanned, machine_for(spanned), FRAME)
    assert frame == [(-32, 32)]
    # An address within the one object is worked out from where it starts.
    ops = list(body_of(module).walk())
    var = next(op for op in ops if isinstance(op, high.VarOp))
    call = next(op for op in ops if isinstance(op, CallOp))
    store = next(op for op in ops if isinstance(op, StoreOp))
    assert call.operands[0].owner is var
    added = [value.owner for value in (call.operands[1], store.address)]
    assert [(op.operands[0].owner, constant(op.operands[1])) for op in added] == [
        (var, 16),
        (var, 8),
    ]


def after_apply(module: ModuleOp, analysis: Any, entry: int = 0) -> FunctionContext:
    """Run the pass on a lifted function. Gives what it left of the context."""
    context = FunctionContext(analysis, entry)
    registry.get("passes", "heritage").apply(module, context)
    return context


def test_the_twin_does_the_whole_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    compiled = twin()
    met: Counter[str] = Counter()
    for analysis, entry in corpus_functions(tmp_path):
        lift = registry.get("frontends", analysis.frontend).lift
        theirs, ours, stepped = (lift(analysis, entry) for _ in range(3))
        with monkeypatch.context() as patched:
            patched.setattr(heritage, "_by_twin", lambda *_: False)
            python = after_apply(theirs, analysis, entry)
        described = compiled.heritage_counts()[0]
        context = after_apply(ours, analysis, entry)
        assert compiled.heritage_counts()[0] == described + 1
        ours.verify()
        assert shape_of(ours) == shape_of(theirs)
        # The twin leaves of the context what the Python leaves, as it would be stored.
        assert context.notes == python.notes and set(context.notes) == NOTES
        assert json.dumps(context.notes["signature"]) == json.dumps(python.notes["signature"])
        assert context.left_at_rest == python.left_at_rest
        # The steps held against the twin above are the pass's own.
        for step in heritage_steps(analysis, body_of(stepped)):
            step()
        assert shape_of(stepped) == shape_of(theirs)
        met["functions"] += 1
        met["left at rest"] += bool(context.left_at_rest)
    assert met["functions"] >= 12 and met["left at rest"], met


# What the pass notes of a function for the passes after it.
NOTES = {"pairs", "signature", "parameters", "frame"}


def test_what_the_twin_answered_is_laid_onto_the_context() -> None:
    analysis = machine_for(framed)
    told = told_for(analysis)
    written = flat.write(body_of(framed()), told.spaces).numbers
    asked = asked_of(analysis.program)
    answer = twin().heritage(written, told, asked, 0, heritage.EVERY_STEP, evaluate)
    theirs, _ = by_python(framed, analysis)
    assert answer["rested"] is True
    # No function of the corpus is left unsettled by the last `simplify`, so the
    # answer is given both ways here.
    for rested in (True, False):
        module = framed()
        context = FunctionContext(analysis, 0)
        heritage._made(context, body_of(module), answer | {"rested": rested})
        module.verify()
        assert shape_of(module) == shape_of(theirs)
        # The signature is noted as the Python's own pass notes it: `types` adds
        # to it, and it is stored as it is written.
        assert json.dumps(context.notes) == json.dumps(
            {
                "pairs": [],
                "signature": {"params": 0, "returns": True},
                "parameters": [[REG, 0, 8], [REG, 8, 8]],
                "frame": [list(found) for found in FRAME_BUILT],
            }
        )
        assert context.notes["parameters"] == [(REG, 0, 8), (REG, 8, 8)]
        assert context.notes["frame"] == FRAME_BUILT
        settled = frozenset((simplify_module.GROUP,)) if rested else frozenset()
        assert context.left_at_rest == settled


def test_a_signature_says_only_what_the_function_has() -> None:
    found: heritage.Signature = {
        "params": 0,
        "returns": False,
        "real_result": None,
        "reals": [],
        "second": None,
        "registers": [],
        "overwrites": None,
    }
    plain = {"params": 0, "returns": False}
    assert heritage.signature_of(found) == plain
    assert heritage.signature_of({**found, "overwrites": [(0, 8)]}) == {
        **plain,
        "overwrites": [(0, 8)],
    }
    assert heritage.signature_of({**found, "overwrites": []}) == {**plain, "overwrites": []}
    for second in ("pair", "keeps"):
        assert heritage.signature_of({**found, "second": second}) == {**plain, second: True}
    # As it is stored, which goes by the order of the keys as well.
    real = heritage.signature_of(
        {**found, "params": 3, "real_result": 4, "reals": [(0, 8), (2, 4)], "overwrites": []}
    )
    assert json.dumps(real) == (
        '{"params": 3, "returns": false, "returns_real": true, "return_size": 4, '
        '"reals": [0, 2], "param_sizes": {"0": 8, "2": 4}, "overwrites": []}'
    )


def test_the_python_runs_where_the_twin_does_not(monkeypatch: pytest.MonkeyPatch) -> None:
    compiled = twin()
    analysis = machine(extra_pop=8)
    theirs, _ = by_python(calls, analysis)

    def begun(module: ModuleOp, language: Any = None) -> tuple[bool, tuple[int, int, int]]:
        shown = SimpleNamespace(**{**vars(analysis), "language": language or analysis.language})
        before = compiled.heritage_counts()
        went = heritage._by_twin(body_of(module), FunctionContext(shown, 0))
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
    assert told_by(twice, analysis) is None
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
    asked = asked_of(analysis.program)
    assert compiled.heritage(written, told, asked, 0, heritage.EVERY_STEP, evaluate) == left
    assert shape_of(module) == decoded
    assert begun(module) == (True, (1, 0, 0))
    assert shape_of(module) == shape_of(theirs)


def named_in(language: Any, *names: str | None) -> list[Any]:
    """The registers of these names, but for those a language has none of."""
    found = [register_key(language, name) for name in names if name]
    return [key for key in found if key is not None]


def check_registers(analysis: Analysis, told: heritage.Told) -> None:
    """The registers the twin is told of are those the Python goes by."""
    conventions, prototype = analysis.conventions, analysis.conventions.default
    keys, named = partial(keys_of, told=told), partial(named_in, analysis.language)
    # A call reads the stack pointer as well, and the second register of a result,
    # which both processors pass an argument in.
    arguments = (*prototype.integer_arguments, *prototype.float_arguments)
    assert keys(told.arguments) == named(*arguments, conventions.stack_pointer)
    assert prototype.second_result in arguments
    results = (prototype.integer_result, prototype.float_result, prototype.second_result)
    assert keys(told.results) == named(*results)
    assert sorted(keys(told.unaffected)) == sorted(named(*conventions.kept))
    assert conventions.kept - prototype.unaffected == {analysis.abi.thread_register}
    assert keys([told.pointer]) == named(conventions.stack_pointer)
    assert told.extra_pop == (prototype.extra_pop or 0)
    # The registers of whole numbers are those `recover_prototypes` goes by, and so are
    # those of floating-point numbers.
    integers, result = integer_registers(analysis.language, prototype)
    assert keys(told.integers) == integers and len(integers) >= 4
    assert told.integer_result is not None and keys([told.integer_result]) == [result]
    assert len(told.integers) < len(told.arguments) and len(told.results) == 3
    assert keys(told.reals) == reals_of(analysis).arguments and not told.by_place


def test_what_the_twin_is_told_is_what_the_python_reads(tmp_path: Path) -> None:
    seen = set()
    for analysis, _ in corpus_functions(tmp_path, whole_corpus=True):
        language = analysis.language
        if analysis.program.meta("language") in seen:
            continue
        seen.add(analysis.program.meta("language"))
        told = told_for(analysis)
        check_registers(analysis, told)
        assert told.spaces == tuple(space.name for space in language.spaces)
        assert told.bigendian is language.register_space.bigendian
        assert told.register is not None and told.unique is not None
        assert told.spaces[told.register] == REG and told.spaces[told.unique] == TMP
        # Places put in order by `ranks` are in the order of the names of their spaces.
        by_rank = sorted(range(len(told.spaces)), key=told.ranks.__getitem__)
        assert [told.spaces[space] for space in by_rank] == sorted(told.spaces)
        # The arguments past the registers are where the Python looks for them.
        stacked = stacked_of(analysis)
        assert stacked is not None
        assert told.stack == (stacked.first, analysis.pointer_size, False)
        assert told.memory_bigendian is language.default_space.bigendian
        assert told.guards == sorted(heritage.GUARD_FAILURES)
        assert {name: tuple(at) for name, *at in told.writes} == prototypes.WRITES
    # The corpus has programs for two processors.
    assert len(seen) == 2, seen


def test_what_the_twin_cannot_be_told_is_left_to_the_python() -> None:
    plain = machine()
    assert told_by(Registers(), plain) is not None
    # No stack pointer: the Python has its say on that.
    nowhere = Registers()
    del nowhere.registers["sp"]
    assert told_by(nowhere, plain) is None
    # A place the twin's numbers do not hold, and a step they do not.
    assert told_by(Registers(a1=(2, 1 << 64, 8)), plain) is None
    assert told_by(Registers(a1=(2, 8, 1 << 32)), plain) is None
    assert told_by(Registers(a1=(2, (1 << 64) - 1, (1 << 32) - 1)), plain) is not None
    assert heritage.told_of(machine(extra_pop=1 << 63)) is None
    assert heritage.told_of(machine(extra_pop=-(1 << 63))) is None
    assert heritage.told_of(machine(extra_pop=1 - (1 << 63))) is not None
    # A language without one of the spaces whose places are variables is told as such.
    bare = Registers()
    bare.spaces[1] = Space("other")
    told = told_by(bare, plain)
    assert told is not None and told.unique is None and told.register == 2
    # The twin keeps the stack frame apart from every space, and the Python by a name.
    framed_too = Registers()
    framed_too.spaces.append(Space(STACK))
    assert told_by(framed_too, plain) is None
    # A convention may name no register for a result that is a whole number.
    told = told_for(machine())
    assert told.integer_result == (2, 0, 8) and told.stack is None and not told.by_place
    assert told.integers == [(2, 0, 8), (2, 8, 8)] and told.memory_bigendian is False
    told = told_for(machine(memory_bigendian=True, result=None, stack=24))
    assert told.integer_result is None and told.memory_bigendian is True
    assert told.stack == (24, 8, False)
    assert told.bigendian is False and told.results == [(2, 64, 16)]


# One of everything a property may hold, by the table's word for it.
SAMPLES: dict[str, Attribute] = {
    "flag": UnitAttr(),
    "int": IntAttr(-1),
    "address": IntAttr(1),
    "text": StringAttr("a"),
    "place": VarnodeAttr.of(REG, 0, 8),
    "places": ArrayAttr([VarnodeAttr.of(REG, 0, 8)]),
    "counts": ArrayAttr([IntAttr(-1)]),
    "addresses": ArrayAttr([IntAttr(1)]),
    "number": IntegerAttr(1, i64),
}
# xDSL has one attribute for a whole number, whatever the number is.
ALIKE = ({"int", "address"}, {"counts", "addresses"})


def accepts(constraint: AttrConstraint, held: Attribute) -> bool:
    try:
        constraint.verify(held, VerificationContext())
    except VerifyException:
        return False
    return True


def declared(made: type[IRDLOperation]) -> tuple[Any, ...]:
    """What a class says of itself, as the twin's table has it. What a property holds is
    given as the words for all that the class takes there."""
    of = made.get_irdl_definition()
    several = VarOperandDef | VarResultDef
    properties = [
        (
            name,
            {word for word, held in SAMPLES.items() if accepts(one.constr, held)},
            isinstance(one, OptPropertyDef),
        )
        for name, one in of.properties.items()
    ]
    ends, computes = made.has_trait(IsTerminator), made.has_trait(Pure)
    return (
        ["*" * isinstance(one, several) + name for name, one in of.operands],
        ["*" * isinstance(one, several) + name for name, one in of.results],
        properties,
        "ends" if ends else "computes" if computes else "acts",
    )


def test_the_twin_knows_each_class_as_the_python_declares_it() -> None:
    compiled = twin()
    known = {name: entry for name, *entry in compiled.OPERATIONS}
    assert len(known) == len(compiled.OPERATIONS)
    classes: list[Any] = [made for made in Pcode.operations if made not in NUMBER_OF]
    classes += High.operations
    # They come first in the table.
    assert sorted(made.name for made in classes) == sorted(list(known)[: len(classes)])
    for made in classes:
        operands, results, carries, does = known[made.name]
        held = [
            (name, next((words for words in ALIKE if what in words), {what}), optional)
            for name, what, optional in carries
        ]
        assert (operands, results, held, does) == declared(made), made.name


def test_a_step_that_is_none_is_refused() -> None:
    compiled, analysis = twin(), machine()
    with pytest.raises(ValueError, match="no such step"):
        asked = asked_of(analysis.program)
        compiled.heritage([], told_for(analysis), asked, 0, heritage.EVERY_STEP + 1, evaluate)


def test_a_function_that_is_not_written_whole_is_left() -> None:
    compiled = twin()
    analysis = machine()
    told, asked = told_for(analysis), asked_of(analysis.program)
    left = compiled.heritage_counts()[1]
    # Without what its operations carry, a function cannot be made anew.
    answer = compiled.heritage(flat.write(small()[1]).numbers, told, asked, 0, 0, evaluate)
    assert type(answer) is str and answer.startswith("left to the Python"), answer
    answer = compiled.heritage([flat.VERSION, 0], told, asked, 0, 0, evaluate)
    assert type(answer) is str and answer.startswith("not a written function"), answer
    assert compiled.heritage_counts()[1] == left + 2


def test_what_the_python_raises_when_asked_is_its_own_to_raise() -> None:
    compiled = twin()
    analysis = machine()
    told, calls = told_for(analysis), asked_of(analysis.program)
    written = flat.write(body_of(folded()), told.spaces).numbers
    asked = []

    def counting(*arguments: Any) -> int | None:
        asked.append(arguments[0])
        return evaluate(*arguments)

    assert type(compiled.heritage(written, told, calls, 0, IN_SSA, counting)) is dict
    assert ADD in asked

    def failing(*_: Any) -> int:
        raise ValueError("not this one")

    # An error is the Python's to raise again, when it runs on the function instead.
    assert compiled.heritage(written, told, calls, 0, IN_SSA, failing) == RAISED

    def stopped(*_: Any) -> int:
        raise KeyboardInterrupt

    # The user's Ctrl+C is no error of the function's, and goes on up.
    with pytest.raises(KeyboardInterrupt):
        compiled.heritage(written, told, calls, 0, IN_SSA, stopped)
    # Before the `simplify`, nothing is asked.
    assert type(compiled.heritage(written, told, calls, 0, IN_SSA - 1, stopped)) is dict


def one_call(target: int = 0x3000) -> ModuleOp:
    """A function that sets the first argument register, calls and returns."""
    where = ConstOp.of(TEXT, 8)
    ops = noted(0x1000, where, WriteOp.of(REG, 0, 8, where.result), call_of(target), leave())
    return function(Block(ops))


class Answering:
    """Something for the twin to ask where calls go, which answers as it is told to."""

    def __init__(self, **answers: Any) -> None:
        self.answers = {"overwrites": None, "takes": None, "gives_pair": False, **answers}
        self.heard: list[tuple[Any, ...]] = []

    def __getattr__(self, question: str) -> Any:
        def answer(*arguments: Any) -> Any:
            self.heard.append((question, *arguments))
            told = self.answers[question]
            if isinstance(told, BaseException):
                raise told
            return told

        return answer


def test_what_the_program_says_a_call_overwrites_is_held_or_left() -> None:
    compiled, told = twin(), told_for(machine())
    written = flat.write(body_of(one_call()), told.spaces).numbers

    def answered(overwrites: Any) -> Any:
        asked = Answering(overwrites=overwrites)
        return compiled.heritage(written, told, asked, 0, IN_SSA, evaluate)

    for known in (None, [], [(1, 1 << 63)]):
        assert type(answered(known)) is dict, known
    for odd in (5, [(1,)], [(-1, 2)], [(1, 1 << 64)]):
        assert answered(odd) == NOT_HELD, odd
    assert answered(ValueError("the program could not say")) == RAISED


# The widest number the twin holds in an answer.
MOST = (1 << 32) - 1


def answered(upto: int = TRIM, **answers: Any) -> Any:
    """What the twin makes of `one_call` where the program answers this."""
    told = told_for(machine())
    written = flat.write(body_of(one_call()), told.spaces).numbers
    return twin().heritage(written, told, Answering(**answers), 0, upto, evaluate)


def left_as(answer: Any) -> tuple[str, int]:
    """What the one call is a call of once it is cut down, and how many arguments it was
    left with."""
    assert type(answer) is dict, answer
    module = one_call()
    rebuild.build(body_of(module), answer["function"], told_for(machine()).spaces)
    (found,) = passed(module)
    return found


def kept(answer: Any) -> int:
    name, count = left_as(answer)
    assert name == "pcode.call"
    return count


def test_what_the_program_answers_of_a_call_says_what_it_passes() -> None:
    # The widest numbers the twin holds, and the least.
    most = MOST
    assert kept(answered(at=Called(None, prototype.EXACTLY, most, 0))) == 2
    assert kept(answered(at=Called(None, prototype.EXACTLY, 0, most))) == 0
    # A callee with a name is called by it.
    named = Called("by_this_name", prototype.AS_SET, 0, 0)
    assert left_as(answered(at=named)) == ("by_this_name", 1)
    # A format the call does not reach as far as, and one whose text says how many.
    assert kept(answered(at=Called(None, prototype.FORMATTED, 1, most))) == 1
    formatted = Called(None, prototype.FORMATTED, 0, 0)
    assert kept(answered(at=formatted, conversions=2)) == 2
    # Values past the last register are nowhere, where the convention names no stack.
    assert kept(answered(at=formatted, conversions=3)) == 2
    assert kept(answered(at=formatted, conversions=most)) == 2
    # The two together are more than either holds.
    widest = Called(None, prototype.FORMATTED, most, 0)
    assert kept(answered(at=widest, conversions=1)) == 2
    assert kept(answered(at=formatted, conversions=0)) == 0
    # With no text there, what was set is gone by.
    assert kept(answered(at=formatted, conversions=None)) == 1


# What each part of a callee cannot be.
ODD: dict[str, tuple[Any, ...]] = {
    "name": (-1, MOST + 1, b"puts", "\ud800"),
    "way": (None, -1, 5),
    "count": (-1, MOST + 1),
    "format": (-1, MOST + 1),
    "reals": (None, ((-1, 8),), ((0, MOST + 1),), ((0,),)),
    "real_result": (None, -1, MOST + 1),
    "gives": (None, -1, pairs.UNKNOWN + 1),
}


@pytest.mark.parametrize("part", Called._fields)
def test_what_is_no_callee_leaves_the_function_to_the_python(part: str) -> None:
    """The Python makes of the same answer what it will."""
    plain = Called(None, prototype.EXACTLY, 0, 0)
    assert kept(answered(at=plain)) == 0
    for odd in ODD[part]:
        assert answered(at=plain._replace(**{part: odd})) == NOT_HELD, odd
    for odd in (None, "puts", tuple(plain)):
        assert answered(at=odd) == NOT_HELD, odd
    # Before the calls are cut down nothing is asked, whatever would be answered.
    assert type(answered(IN_SSA, at=None)) is dict


def test_what_is_no_answer_of_a_format_or_of_a_caller_leaves_the_function() -> None:
    printf = Called("printf", prototype.FORMATTED, 0, 0)
    for odd in (-1, MOST + 1, "two", (2,)):
        assert answered(at=printf, conversions=odd) == NOT_HELD, odd
    for odd in (5, [-1], [MOST + 1], ["wide"]):
        assert answered(at=printf, conversions=0, takes=odd) == NOT_HELD, odd
    for odd in (None, 1, "no"):
        assert answered(at=printf, conversions=0, gives_pair=odd) == NOT_HELD, odd


def test_what_the_program_raises_when_asked_of_a_call_is_its_own_to_raise() -> None:
    formatted = Called(None, prototype.FORMATTED, 0, 0)
    failed = ValueError("the program could not say")
    assert answered(at=failed) == RAISED
    assert answered(at=formatted, conversions=failed) == RAISED
    # The user's Ctrl+C is no error of the program's, and goes on up. So does what
    # ends the program.
    with pytest.raises(KeyboardInterrupt):
        answered(at=KeyboardInterrupt())
    with pytest.raises(SystemExit):
        answered(at=formatted, conversions=SystemExit())


def test_the_python_makes_what_it_will_of_an_answer_the_twin_does_not_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compiled = twin()
    # Where the program raises, the Python that runs then meets the same failure.
    bad = Program(functions={0x3000: ("takes_one", "{")})
    left = compiled.heritage_counts()[1]
    with pytest.raises(json.JSONDecodeError):
        after_apply(one_call(), machine(program=bad))
    assert compiled.heritage_counts()[1] == left + 1
    # A count the twin has no room for is the Python's to make something of.
    odd = Program(functions={0x3000: ("takes_one", '{"params": -1, "returns": true}')})
    left = compiled.heritage_counts()[1]
    module, ours = one_call(), one_call()
    after_apply(ours, machine(program=odd))
    assert compiled.heritage_counts()[1] == left + 1
    with monkeypatch.context() as patched:
        patched.setattr(heritage, "_by_twin", lambda *_: False)
        after_apply(module, machine(program=odd))
    assert shape_of(ours) == shape_of(module) and passed(ours) == [("takes_one", 1)]


def test_a_computed_call_is_asked_about_by_how_it_is_computed() -> None:
    """The three questions, and which values of a call's the twin asks them of."""
    compiled = twin()
    analysis = machine()
    told = told_for(analysis)
    named = Called(None, prototype.EXACTLY, 0, 0)

    def asked_for(*ops: Operation) -> list[tuple[Any, ...]]:
        module = function(Block([*noted(0x1000, *ops), leave()]))
        written = flat.write(body_of(module), told.spaces).numbers
        answering = Answering(at=named, through=named, nobody=named)
        answer = compiled.heritage(written, told, answering, 0, TRIM, evaluate)
        assert type(answer) is dict, answer
        *asked, last = answering.heard
        assert last == ("gives_pair",)
        return asked

    def through(address: Operation) -> list[Operation]:
        """A call of what is loaded from `address`."""
        loaded = LoadOp.of(address.results[0], 8)
        return [address, loaded, call_through(loaded.result)]

    assert asked_for(call_of(0x2000)) == [("overwrites", 0x2000), ("at", 0x2000)]
    # Loaded from a slot whose address is a constant, from one whose address is none,
    # and not loaded at all.
    assert asked_for(*through(ConstOp.of(0x5000, 8))) == [("through", 0x5000)]
    furthest = (1 << 64) - 1
    assert asked_for(*through(ConstOp.of(furthest, 8))) == [("through", furthest)]
    assert asked_for(*through(ReadOp.of(REG, 24, 8))) == [("nobody",)]
    value = ReadOp.of(REG, 24, 8)
    assert asked_for(value, call_through(value.result)) == [("nobody",)]
    # Nothing is imported further than 64 bits count to.
    assert asked_for(*through(ConstOp.of(1 << 64, 16))) == [("nobody",)]
