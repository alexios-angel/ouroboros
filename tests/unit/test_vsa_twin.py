"""The compiled value sets against the Python's: the same state before every node.

`jump_targets` has the twin solve a function where it can. Here both solve it, and the
twin must leave before every node the state `ValueSets` leaves: each place with its set,
how often each was written, what is known to hold what, and what each truth value was
computed from, all in the Python's order. It must find the same jumps.

Functions put together by hand, and thousands made by a seeded generator, stand for
what no function of the corpus does. What the Python fails on the twin must leave to
it, and it may leave to it a number it has no room for.

These tests need `tools/build_native.py` to have been run; without a build they are
skipped, and the Python is what every other test uses.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from itertools import pairwise, product
from pathlib import Path
from random import Random
from types import SimpleNamespace
from typing import Any

import pytest
from tests.support import corpus_functions

from ouroboros.analysis.dataflow import engine
from ouroboros.analysis.dataflow.graph import Graph, Node, Point, function_graph
from ouroboros.analysis.vsa import EXACT, Known, State, ValueSet, ValueSets, jump_targets
from ouroboros.core import native
from ouroboros.emulation.vm import evaluate
from ouroboros.sleigh.types import CONST_SPACE, OPCODE_NUMBERS, OPCODES, RawPcodeOp, Varnode

pytestmark = pytest.mark.skipif(
    native.twin("valuesets") is None, reason="the compiled value sets are not built"
)

# How the twin starts the reason it leaves a function to the Python for.
LEFT = "left to the Python: "
# A number the twin has no room for, which the Python holds.
TOO_WIDE = "a number of more than sixteen bytes"
NOT_HELD = "the Python answered what the twin does not hold"
FAR = "an address or an offset that 64 bits do not hold"
TOO_MANY_OFFSETS = "more stack offsets than a set lists"
NO_ROOM = (TOO_WIDE, NOT_HELD, FAR, TOO_MANY_OFFSETS)
# An operation as no instruction has one. The twin leaves the function to the Python for
# it wherever it stands; the Python fails on it where a solve gets to it, or not at all.
NO_BYTES = "a place of no bytes"
TOO_MANY = "a computation of more than two inputs"
NOT_FITTING = "a number wider than the place it is read from"
NO_INSTRUCTION = (NO_BYTES, TOO_MANY, NOT_FITTING)
# What else the twin says it leaves a function to the Python for.
NO_NODE = "an entry or a successor that is no node"
NAMELESS = "an operation of a number that names none"
TOO_FEW = "an operation with fewer inputs than it reads"
NOT_TWO = "a comparison of other than two inputs"
NO_SUCH_SPACE = "a place in a space the language does not have"
STACKS_SPACE = "a place in a space the twin keeps for the stack"
UNREAD = "a graph or a language the twin does not read"
TOO_DEEP = "a test nested deeper than the twin follows"

# The spaces of a language made up for these tests; the last has its highest byte first.
UNIQUE, RAM, REGISTER, BIG = 2, 3, 4, 5
# Where its program has code, a table the file fixes, and data the program may change.
CODE, TABLE, DATA = 0x1000, 0x2000, 0x3000
# Functions of its program: two a library has, one that leaves memory as it is and one
# that writes it, and one of the program's own.
STRLEN, MEMCPY, OWN = 0x1F00, 0x1F10, 0x1F20
SP = Varnode(REGISTER, 0x20, 8)
A, B, C, D = (Varnode(REGISTER, at, 8) for at in (0x0, 0x8, 0x10, 0x18))
# Where a call of the made-up convention leaves its result.
RESULT = Varnode(REGISTER, 0x28, 8)
FLAGS = [Varnode(REGISTER, 0x200 + at, 1) for at in range(3)]
FLAG = FLAGS[0]
TEMPORARY = Varnode(UNIQUE, 0x100, 8)
# Registers of sixteen bytes, the widest number the twin holds, and of thirty-two.
WIDE, VAST = Varnode(REGISTER, 0x40, 16), Varnode(REGISTER, 0x80, 32)

Told = tuple[Point, list[RawPcodeOp], list[Point]]


def twin() -> Any:
    compiled = native.twin("valuesets")
    assert compiled is not None
    return compiled


@pytest.fixture(autouse=True)
def no_fault_of_the_twins_own() -> Iterator[None]:
    """The twin counts each fault of its own, and nothing here may be one."""
    before = twin().value_sets_counts()[2]
    yield
    assert twin().value_sets_counts()[2] == before


class Program:
    """A program made up for a test, as far as a solve asks one."""

    def __init__(self, table: bytes) -> None:
        self.table = table

    def segment_at(self, address: int) -> SimpleNamespace | None:
        if CODE <= address < TABLE:
            return SimpleNamespace(writable=False, executable=True)
        if TABLE <= address < TABLE + len(self.table):
            return SimpleNamespace(writable=False, executable=False)
        if DATA <= address < DATA + 0x1000:
            return SimpleNamespace(writable=True, executable=False)
        return None

    def read(self, address: int, size: int) -> bytes:
        if address >= DATA:
            # What the file starts the program's data with.
            return bytes([0x11]) * size
        # Its code is all zeros.
        return self.table[address - TABLE :][:size] if address >= TABLE else bytes(size)

    def function_at(self, address: int) -> SimpleNamespace | None:
        names = {STRLEN: "strlen", MEMCPY: "memcpy", OWN: None}
        return SimpleNamespace(thunk=names[address]) if address in names else None


def made_up(table: bytes = b"", extra_pop: int = 8, pointer: int = 8) -> Any:
    """An analysis made up for a test: a language, a convention and a program.

    Its addresses are `pointer` bytes wide. A call changes `A`, takes its argument in
    `B`, gives its result in `RESULT`, and pops the address it comes back to.
    """
    registers = {"SP": tuple(SP), "A": tuple(A), "B": tuple(B), "RESULT": tuple(RESULT)}
    language = SimpleNamespace(
        default_space=SimpleNamespace(index=RAM, size=pointer),
        spaces=[SimpleNamespace(bigendian=index == BIG) for index in range(BIG + 1)],
        bigendian=False,
        register=registers.get,
    )
    default = SimpleNamespace(
        killed_by_call=["A"],
        integer_arguments=["B"],
        integer_result="RESULT",
        extra_pop=extra_pop,
    )
    conventions = SimpleNamespace(stack_pointer="SP", default=default)
    return SimpleNamespace(language=language, conventions=conventions, program=Program(table))


def table_of(*entries: int) -> bytes:
    """A table of numbers of eight bytes each, as the file of a made-up program fixes it."""
    return b"".join(entry.to_bytes(8, "little") for entry in entries)


def op(name: str, out: Varnode | None, *inputs: Varnode) -> RawPcodeOp:
    return RawPcodeOp(OPCODE_NUMBERS[name], out, inputs)


def const(value: int, size: int = 8) -> Varnode:
    """A number of `size` bytes; one below nought as the bytes hold it."""
    return Varnode(CONST_SPACE, value & ((1 << 8 * size) - 1), size)


def memory(address: int, size: int = 8) -> Varnode:
    return Varnode(RAM, address, size)


def load(out: Varnode, address: Varnode) -> RawPcodeOp:
    return op("LOAD", out, const(RAM), address)


def store(address: Varnode, value: Varnode) -> RawPcodeOp:
    return op("STORE", None, const(RAM), address, value)


def graph_of(*nodes: Told, entry: Point | None = None) -> Graph:
    made = {label: Node(label, ops, successors) for label, ops, successors in nodes}
    return Graph(nodes[0][0] if entry is None else entry, made, [])


def lone(*ops: RawPcodeOp) -> Graph:
    """A function of one node."""
    return graph_of(((CODE, 0), list(ops), []))


# Where the first node of a function that branches leads.
WAYS = [(CODE + 4, 0), (CODE + 8, 0)]


def branching(*ops: RawPcodeOp) -> Graph:
    """A function whose first node leads two ways, to nodes with nothing in them."""
    return graph_of(((CODE, 0), list(ops), WAYS), (WAYS[0], [], []), (WAYS[1], [], []))


def handed(graph: Graph) -> list[Told]:
    """A graph as `jump_targets` hands it to the twin."""
    return [(label, node.ops, node.successors) for label, node in graph.nodes.items()]


def spelled_set(one: ValueSet) -> tuple[object, ...]:
    members = None if one.members is None else sorted(one.members)
    return (one.bits, one.stride, one.low, one.high, members, one.stack)


def spelled_test(test: tuple[Any, ...]) -> tuple[object, ...]:
    if test[0] == "cmp":
        _, name, key, version, number, first, moved = test
        return ("cmp", OPCODE_NUMBERS[name], tuple(key), version, number, first, moved)
    return (test[0], *map(spelled_test, test[1:]))


def spelled(state: State) -> tuple[object, ...]:
    """A state as the twin describes one: each of its dictionaries as its items, in order."""
    return (
        [(tuple(key), spelled_set(one)) for key, one in state.values.items()],
        [(tuple(key), count) for key, count in state.versions.items()],
        [
            (tuple(key), (tuple(base), version, add))
            for key, (base, version, add) in state.same.items()
        ],
        [(tuple(key), spelled_test(test)) for key, test in state.tests.items()],
    )


def asked(analysis: Any, graph: Graph, states: bool = True) -> Any:
    """What the twin answers for `graph`: the jumps and the states, or why it leaves it."""
    answer = twin().value_sets(handed(graph), graph.entry, Known(analysis), states)
    assert not isinstance(answer, str) or answer.startswith(LEFT), answer
    return answer


def same_states(graph: Graph, sets: ValueSets, answer: Any, which: str = "") -> None:
    """Require of the twin's answer the state the Python has before every node, and its jumps."""
    jumps, before = answer
    for label, state in zip(graph.nodes, before, strict=True):
        expected = spelled(sets.before[label]) if label in sets.before else None
        assert state == expected, f"{which} before {label[0]:#x}.{label[1]}"
    assert jumps == sets.candidates(), which


def agreed(analysis: Any, graph: Graph) -> ValueSets:
    """The Python's solve of `graph`, which the twin must have solved the same."""
    answer = asked(analysis, graph)
    assert not isinstance(answer, str), answer
    sets = ValueSets(analysis, graph)
    same_states(graph, sets, answer)
    # Asked for the jumps alone, the twin finds the same and describes no state.
    assert asked(analysis, graph, states=False) == (answer[0], None)
    # `jump_targets` asks the twin, and makes of its answer what the Python makes of its own.
    solved = twin().value_sets_counts()[0]
    assert jump_targets(analysis, graph) == sets.jump_targets()
    assert twin().value_sets_counts()[0] == solved + 1
    return sets


def note(seen: Counter[str], graph: Graph, sets: ValueSets) -> None:
    """Count what a solve held, so that a test can say its functions held every kind."""
    seen["functions"] += 1
    seen["nodes nothing leads to"] += len(graph.nodes) - len(sets.before)
    seen["jumps"] += len(sets.candidates())
    for state in sets.before.values():
        for one in state.values.values():
            kind = "offsets" if one.stack else "numbers"
            seen[f"{kind} {'listed' if one.members is not None else 'as an interval'}"] += 1
        seen["places that hold another's value"] += len(state.same)
        seen["of them moved"] += sum(bool(add) for _, _, add in state.same.values())
        for test in state.tests.values():
            seen[f"tests: {test[0]}"] += 1


# What the functions of the corpus hold between them.
HELD = (
    "jumps",
    "nodes nothing leads to",
    "numbers listed",
    "numbers as an interval",
    "offsets listed",
    "places that hold another's value",
    "of them moved",
    "tests: cmp",
    "tests: not",
    "tests: or",
)


def test_every_function_of_the_corpus_is_solved_as_the_python_solves_it(tmp_path: Path) -> None:
    seen: Counter[str] = Counter()
    for analysis, entry in corpus_functions(tmp_path, whole_corpus=True):
        graph = function_graph(analysis, entry)
        answer = asked(analysis, graph)
        if isinstance(answer, str):
            assert answer.removeprefix(LEFT) in NO_ROOM, (hex(entry), answer)
            seen["left"] += 1
            continue
        sets = ValueSets(analysis, graph)
        same_states(graph, sets, answer)
        assert jump_targets(analysis, graph) == sets.jump_targets()
        note(seen, graph, sets)
    assert seen["functions"] > 500 and seen["left"] * 50 <= seen["functions"], seen
    assert all(seen[kind] for kind in HELD), seen


# What the generator below makes its functions of. A place is there as often as it is
# to be picked; some lie in others, and some where the highest byte comes first.
PARTS = [Varnode(REGISTER, at, size) for at, size in ((0x0, 4), (0x0, 1), (0x1, 1), (0x4, 4))]
PARTS += [Varnode(REGISTER, 0x8, 4), Varnode(REGISTER, 0x20, 4)]
HALVES = [WIDE, Varnode(REGISTER, 0x40, 8), Varnode(REGISTER, 0x48, 8)]
HIGH_FIRST = [Varnode(BIG, 0x0, 8), Varnode(BIG, 0x0, 4), Varnode(BIG, 0x4, 4)]
TEMPORARIES = [Varnode(UNIQUE, 0x100 * at, 8) for at in range(3)]
# The table of the generator's program: places in its code, then other numbers.
ENTRIES = table_of(*(CODE + 4 * at for at in range(8)), 3, 5, DATA, 0x5000, 1 << 63, 0, 1, 2)
CELLS = [Varnode(RAM, TABLE + 8 * at, 8) for at in range(4)]
CELLS += [Varnode(RAM, DATA, 8), Varnode(RAM, DATA + 8, 8), Varnode(RAM, DATA + 4, 4)]
# One that is not at an entry's start, and one that ends past the table.
CELLS += [Varnode(RAM, TABLE + 1, 2), Varnode(RAM, TABLE + len(ENTRIES) - 4, 8)]
PLACES = [A, B, C, D] * 6 + [SP] * 5 + TEMPORARIES * 3 + PARTS * 2 + HALVES + HIGH_FIRST + CELLS
NUMBERS = (0, 1, 2, 3, 4, 7, 8, 9, 0x10, 0x18, 0xFF, 0x3FF, 0x7FF, 0x1000, 0x10000)
NUMBERS += (TABLE, TABLE + 8, DATA, -1, -8, -0x10)
COMPARISONS = ("INT_EQUAL", "INT_NOTEQUAL", "INT_LESS", "INT_LESSEQUAL", "INT_SLESS")
COMPARISONS += ("INT_SLESSEQUAL",)
STEPS = ("INT_ADD", "INT_ADD", "INT_SUB", "INT_MULT", "INT_LEFT", "INT_RIGHT", "INT_AND", "INT_AND")
WIDTHS = ("INT_ZEXT", "INT_SEXT", "SUBPIECE", "PIECE", "POPCOUNT", "LZCOUNT", "INT_2COMP")
WIDTHS += ("INT_NEGATE",)
COMPUTED = [name for name in OPCODES.values() if name.startswith(("INT_", "BOOL_", "FLOAT_"))]
ENDS = (None, None, None, "BRANCH", "CBRANCH", "CBRANCH", "CBRANCH", "BRANCHIND", "RETURN")
# How many functions the generator is asked for.
GENERATED = 20_000


def place(random: Random, size: int | None = None) -> Varnode:
    """A place, most often one of `size` bytes."""
    fitting = [one for one in PLACES if one.size == size]
    return random.choice(fitting if fitting and random.random() < 0.9 else PLACES)


def number(random: Random, size: int) -> Varnode:
    value = random.choice((*NUMBERS, 1 << (8 * size - 1), random.getrandbits(64)))
    # A place's offset has eight bytes, however wide the number is said to be.
    return const(value, min(size, 8))._replace(size=size)


def odd(random: Random) -> RawPcodeOp:
    """An operation as no instruction has one."""
    places = [place(random) for _ in range(random.randrange(4))]
    strange = (Varnode(REGISTER, 0x0, 0), Varnode(BIG + 2, 0x0, 8), Varnode(CONST_SPACE, 0x1FF, 1))
    if places and random.random() < 0.3:
        places[0] = random.choice(strange)
    code = random.choice((*OPCODES, 45, 75, 80))
    return RawPcodeOp(code, random.choice((None, place(random))), tuple(places))


def comparison(random: Random, flag: Varnode) -> RawPcodeOp:
    """A place compared with a number, on either side of it."""
    tested = place(random)
    sides = [tested, number(random, tested.size)]
    if random.random() < 0.2:
        sides.reverse()
    return op(random.choice(COMPARISONS), flag, *sides)


def operation(random: Random) -> RawPcodeOp:
    out = place(random)
    size, kind = out.size, random.randrange(200)
    flag, other = random.choice(FLAGS), random.choice(FLAGS)
    if kind < 30:
        return op("COPY", out, random.choice((number(random, size), place(random, size))))
    if kind < 75:
        # A step, a scale or a mask, most often of the place itself.
        source = out if random.random() < 0.5 else place(random, size)
        return op(random.choice(STEPS), out, source, number(random, size))
    if kind < 100:
        return comparison(random, flag)
    if kind < 108:
        return op("BOOL_NEGATE", flag, other)
    if kind < 118:
        return op(random.choice(("BOOL_AND", "BOOL_OR")), flag, other, random.choice(FLAGS))
    if kind < 130:
        return load(out, place(random, 8))
    if kind < 142:
        return store(place(random, 8), random.choice((place(random), number(random, 8))))
    if kind < 150:
        callee = memory(random.choice((STRLEN, MEMCPY, OWN, CODE)))
        calls = (op("CALL", None, callee), op("CALLIND", None, place(random, 8)))
        return random.choice((*calls, op("CALLOTHER", out, const(3, 4), place(random))))
    if kind < 165:
        name = random.choice(WIDTHS)
        first = place(random, random.choice((1, 4, 8)))
        if name in ("SUBPIECE", "PIECE"):
            second = const(random.randrange(9), 4) if name == "SUBPIECE" else place(random, 8)
            return op(name, out, first, second)
        return op(name, out, first)
    if kind < 198:
        second = random.choice((place(random, size), number(random, size)))
        return op(random.choice(COMPUTED), out, place(random, size), second)
    return odd(random)


def generated(random: Random) -> Graph:
    """A small function: its nodes with their operations, and where each leads.

    What a function of a real program does, in little: registers that lie in one
    another, numbers tested and branched on, loops, a frame, a table the file fixes,
    calls. Now and then an operation is made as no instruction has one.
    """
    count = random.randint(1, 7)
    ends = [random.choice(ENDS) for _ in range(count)]
    bodies = [[operation(random) for _ in range(random.randint(0, 6))] for _ in range(count)]
    # It starts by putting numbers into some registers, so that there is something to follow.
    started = random.sample((A, B, C, D), random.randrange(5))
    bodies[0][:0] = [op("COPY", register, number(random, 8)) for register in started]
    flags = [random.choice(FLAGS) for _ in range(count)]
    for body, end, flag in zip(bodies, ends, flags, strict=True):
        # Most branches go by a test made just before them.
        if end == "CBRANCH" and random.random() < 0.8:
            body.append(comparison(random, flag))
    labels: list[Point] = []
    address, index = CODE, 0
    for at in range(count):
        length = len(bodies[at - 1]) + bool(ends[at - 1]) if at else 0
        # Now and then a node goes on in the instruction of the one before it.
        if length and random.random() < 0.3:
            index += length
        elif at:
            address, index = address + 4, 0
        labels.append((address, index))
    nodes: list[Told] = []
    for at, (label, ops, end) in enumerate(zip(labels, bodies, ends, strict=True)):
        # Where control goes when it runs off the end of the node.
        leads = labels[at + 1 : at + 2] if random.random() < 0.9 else [random.choice(labels)]
        if end == "CBRANCH":
            taken = random.choice(labels)
            if taken[0] == label[0] and random.random() < 0.9:
                # A branch inside its instruction says how many operations on it goes.
                target = const(taken[1] - (label[1] + len(ops)), 4)
            else:
                target = memory(taken[0])
            leads = [taken, *(one for one in leads if one != taken)]
            if random.random() < 0.1:
                leads.reverse()
            if random.random() < 0.05:
                leads.append(random.choice(labels))
            tested = flags[at] if random.random() < 0.95 else place(random)
            ops.append(op("CBRANCH", None, target, tested))
        elif end == "BRANCH":
            leads = [random.choice(labels)]
            ops.append(op("BRANCH", None, memory(leads[0][0])))
        elif end == "BRANCHIND":
            ops.append(op("BRANCHIND", None, place(random, 8)))
            leads = random.sample(labels, min(count, random.randrange(4)))
        elif end == "RETURN":
            ops.append(op("RETURN", None, place(random, 8)))
            leads = []
        nodes.append((label, ops, leads))
    entry = labels[0] if random.random() < 0.97 else random.choice(labels)
    return graph_of(*nodes, entry=entry)


def test_functions_made_by_a_generator_are_solved_as_the_python_solves_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    analysis, seen = made_up(ENTRIES), Counter[str]()
    widen = ValueSets._widen

    def counting(old: State, new: State) -> State:
        seen["states given up"] += 1
        return widen(old, new)

    monkeypatch.setattr(ValueSets, "_widen", staticmethod(counting))
    for seed in range(GENERATED):
        graph = generated(Random(seed))
        answer = asked(analysis, graph)
        try:
            sets = ValueSets(analysis, graph)
            sets.candidates()
        except (IndexError, KeyError, ValueError):
            # Whatever the Python fails on, the twin leaves to it.
            assert isinstance(answer, str), f"the function of seed {seed}"
            seen["the Python fails"] += 1
            continue
        if isinstance(answer, str):
            assert answer.removeprefix(LEFT) in (*NO_ROOM, *NO_INSTRUCTION), (seed, answer)
            seen["left"] += 1
            continue
        same_states(graph, sets, answer, f"the function of seed {seed}")
        note(seen, graph, sets)
        seen["ways not taken"] += sum(
            successor not in sets.before
            for label in sets.before
            for successor in graph.nodes[label].successors
        )
    # Nearly every function is solved by both, and between them they hold every kind.
    assert seen["functions"] * 25 > GENERATED * 24, seen
    kinds = (*HELD, "tests: and", "ways not taken", "states given up", "the Python fails", "left")
    assert all(seen[kind] for kind in kinds), seen


def through_the_table(index: Varnode) -> list[RawPcodeOp]:
    """A jump through the program's table: the index times eight, plus where the table
    is, read, and jumped to."""
    return [
        op("INT_MULT", TEMPORARY, index, const(8)),
        op("INT_ADD", TEMPORARY, TEMPORARY, const(TABLE)),
        load(TEMPORARY, TEMPORARY),
        op("BRANCHIND", None, TEMPORARY),
    ]


def test_a_jump_through_a_table_goes_where_a_tested_index_can_reach() -> None:
    analysis = made_up(table_of(CODE + 0x40, CODE + 0x50, CODE + 0x60, DATA))
    jump = CODE + 8

    def tested(below: int) -> Graph:
        # The index is a copy of the register that is tested.
        first = [op("COPY", C, B), op("INT_LESS", FLAG, B, const(below))]
        return graph_of(
            ((CODE, 0), [*first, op("CBRANCH", None, memory(jump), FLAG)], [(jump, 0), WAYS[0]]),
            (WAYS[0], [op("RETURN", None, A)], []),
            ((jump, 0), through_the_table(C), []),
        )

    sets = agreed(analysis, tested(3))
    assert sets.jump_targets() == {jump: [CODE + 0x40, CODE + 0x50, CODE + 0x60]}
    # The table's fourth entry is no code, so a jump that can read it is not one to code.
    sets = agreed(analysis, tested(4))
    assert sets.candidates() == [(jump, [CODE + 0x40, CODE + 0x50, CODE + 0x60, DATA])]
    assert sets.jump_targets() == {}


def test_a_jump_is_looked_at_from_the_last_node_of_its_instruction_before_it() -> None:
    def set_to(target: int) -> RawPcodeOp:
        return op("COPY", TEMPORARY, const(target))

    # The jump is the third operation of its instruction. A node starts between the
    # start of the jump's own node and the jump, and that node is the one replayed.
    jump = op("BRANCHIND", None, TEMPORARY)
    graph = graph_of(
        ((CODE, 0), [set_to(CODE + 0x40), set_to(CODE + 0x50), jump], [(CODE, 1)]),
        ((CODE, 1), [set_to(CODE + 0x70), set_to(CODE + 0x80)], []),
    )
    assert agreed(made_up(), graph).candidates() == [(CODE, [CODE + 0x70])]


@pytest.mark.parametrize("turns", [engine.VISITS - 1, engine.VISITS])
def test_a_loop_is_given_up_at_the_visit_the_python_gives_it_up_at(turns: int) -> None:
    head, body, past = (CODE + 4, 0), (CODE + 8, 0), (CODE + 12, 0)
    tested = [op("INT_LESS", FLAG, C, const(turns)), op("CBRANCH", None, memory(body[0]), FLAG)]
    graph = graph_of(
        ((CODE, 0), [op("COPY", C, const(0))], [head]),
        (head, tested, [body, past]),
        (body, [op("INT_ADD", C, C, const(1))], [head]),
        (past, [], []),
    )
    sets = agreed(made_up(), graph)
    # The loop's start is come to once for each number the counter can be there, nought
    # to `turns`, and past the loop the counter is `turns`.
    counter, after = sets.at(head, C), sets.at(past, C)
    if turns + 1 > engine.VISITS:
        assert counter is None
        assert after is not None and (after.low, after.members) == (turns, None)
    else:
        assert counter == ValueSet.of(set(range(turns + 1)), 64)
        assert after == ValueSet.of({turns}, 64)


@pytest.mark.parametrize(("other", "listed"), [(5, True), (5000, False)])
def test_a_read_through_addresses_is_known_while_what_they_hold_can_be_listed(
    other: int, listed: bool
) -> None:
    ops = [
        # One cell holds one of 1,024 numbers, and the cell after it one number.
        op("INT_AND", A, A, const(EXACT - 1)),
        store(const(DATA), A),
        store(const(DATA + 8), const(other)),
        # The address read through is that of the one or of the other.
        op("INT_AND", B, B, const(1)),
        op("INT_MULT", B, B, const(8)),
        op("INT_ADD", B, B, const(DATA)),
        load(C, B),
    ]
    read = agreed(made_up(), lone(*ops)).at((CODE, len(ops)), C)
    assert (read == ValueSet.of(set(range(EXACT)), 64)) if listed else (read is None)


def test_a_stack_address_moved_by_numbers_is_one_while_the_numbers_can_be_listed() -> None:
    unknown = Varnode(REGISTER, 0x60, 8)
    ops = [
        op("INT_AND", A, A, const(EXACT - 1)),
        op("INT_ADD", C, SP, A),
        # One number more, and the offsets are too many to list.
        op("INT_ADD", D, C, const(1)),
        op("INT_AND", B, B, const(1)),
        op("INT_ADD", TEMPORARY, C, B),
        # A number of an interval moves it to nowhere known.
        op("INT_AND", unknown, unknown, const(2 * EXACT - 1)),
        op("INT_ADD", WIDE, SP, unknown),
    ]
    sets = agreed(made_up(), lone(*ops))
    after = (CODE, len(ops))
    assert sets.at(after, C) == ValueSet.of(set(range(EXACT)), 64, stack=True)
    assert sets.at(after, D) == ValueSet.of(set(range(1, EXACT + 1)), 64, stack=True)
    assert sets.at(after, TEMPORARY) is None and sets.at(after, WIDE) is None


@pytest.mark.parametrize(
    ("call", "kept"),
    [
        (op("CALL", None, memory(STRLEN)), True),
        (op("CALL", None, memory(MEMCPY)), False),
        (op("CALL", None, memory(OWN)), False),
        # Nothing is known of a call to where no function is, to a place that is not
        # in memory, or through a register.
        (op("CALL", None, memory(CODE)), False),
        (op("CALL", None, Varnode(REGISTER, STRLEN, 8)), False),
        (op("CALLIND", None, memory(STRLEN)), False),
    ],
)
def test_a_call_changes_what_the_convention_says_and_memory_unless_it_is_known_not_to(
    call: RawPcodeOp, kept: bool
) -> None:
    slot = Varnode(UNIQUE, 0x200, 8)
    ops = [
        op("INT_SUB", slot, SP, const(0x10)),
        store(slot, const(7)),
        store(const(DATA), const(9)),
        op("COPY", A, const(1)),
        op("COPY", B, const(3)),
        op("COPY", RESULT, const(4)),
        op("COPY", C, const(2)),
        call,
        load(D, slot),
        load(TEMPORARY, const(DATA)),
    ]
    sets = agreed(made_up(), lone(*ops))
    after = (CODE, len(ops))
    # The call changes the register it may use, the one its argument comes in and the
    # one its result comes back in, keeps the other, and pops where it comes back to.
    assert all(sets.at(after, changed) is None for changed in (A, B, RESULT))
    assert sets.at(after, C) == ValueSet.of({2}, 64)
    assert sets.at(after, SP) == ValueSet.of({8}, 64, stack=True)
    # The frame is the function's own; what was stored in memory is kept by a function
    # known not to write any.
    assert sets.at(after, D) == ValueSet.of({7}, 64)
    assert sets.at(after, TEMPORARY) == (ValueSet.of({9}, 64) if kept else None)
    # Under a convention whose calls pop nothing the stack pointer stays.
    stays = agreed(made_up(extra_pop=0), lone(*ops))
    assert stays.at(after, SP) == ValueSet.of({0}, 64, stack=True)


def test_the_stack_pointer_is_an_offset_after_a_call_and_after_it_is_aligned() -> None:
    # Whatever number it held, a call leaves it an offset.
    called = lone(op("COPY", SP, const(0x100)), op("CALL", None, memory(OWN)))
    assert agreed(made_up(), called).at((CODE, 2), SP) == ValueSet.of({0x108}, 64, stack=True)
    # The frame is taken to be aligned to sixteen bytes already; another mask loses it.
    aligned = lone(op("INT_AND", SP, SP, const(-0x10)))
    assert agreed(made_up(), aligned).at((CODE, 1), SP) == ValueSet.of({0}, 64, stack=True)
    for other in (-0x20, -0x8):
        masked = lone(op("INT_AND", SP, SP, const(other)))
        assert agreed(made_up(), masked).at((CODE, 1), SP) is None


def test_the_stack_pointer_is_as_wide_as_an_address_whatever_its_register() -> None:
    # Addresses of four bytes, kept in a register of eight.
    sets = agreed(made_up(pointer=4), lone(op("COPY", A, SP)))
    assert sets.at((CODE, 0), SP) == ValueSet.of({0}, 32, stack=True)
    assert sets.at((CODE, 1), A) == ValueSet.of({0}, 32, stack=True)


def test_a_read_through_more_than_one_stack_address_is_not_known() -> None:
    slot, either = Varnode(UNIQUE, 0x200, 8), Varnode(UNIQUE, 0x208, 8)
    ops = [
        op("INT_SUB", slot, SP, const(0x10)),
        store(slot, const(7)),
        # The address read through is that slot's, or the one a byte above it.
        op("INT_AND", B, B, const(1)),
        op("INT_ADD", either, slot, B),
        load(C, either),
        load(D, slot),
    ]
    sets = agreed(made_up(), lone(*ops))
    after = (CODE, len(ops))
    assert sets.at(after, either) == ValueSet.of({-0x10, -0xF}, 64, stack=True)
    assert sets.at(after, C) is None and sets.at(after, D) == ValueSet.of({7}, 64)


def test_a_jump_read_from_the_stack_after_a_call_goes_by_what_the_call_pops() -> None:
    # The target is stored where the stack pointer points once the call has come back.
    slot = Varnode(UNIQUE, 0x200, 8)
    ops = [
        op("INT_ADD", slot, SP, const(8)),
        store(slot, const(CODE + 0x40)),
        op("CALL", None, memory(OWN)),
        load(TEMPORARY, SP),
        op("BRANCHIND", None, TEMPORARY),
    ]
    # `agreed` has `jump_targets` ask the twin, which must be told what a call pops.
    assert agreed(made_up(), lone(*ops)).jump_targets() == {CODE: [CODE + 0x40]}
    assert agreed(made_up(extra_pop=0), lone(*ops)).jump_targets() == {}


def test_only_what_the_file_fixes_whole_and_the_program_cannot_change_is_read() -> None:
    # A table of one number, and four bytes more.
    analysis = made_up(table_of(7) + bytes(4))
    ops = [
        op("COPY", A, memory(TABLE)),
        # Four of these eight bytes are past the end of what the file has.
        op("COPY", B, memory(TABLE + 8)),
        # What the program may change is not fixed, whatever the file starts it with.
        op("COPY", C, memory(DATA)),
        load(D, const(DATA)),
    ]
    sets = agreed(analysis, lone(*ops))
    after = (CODE, len(ops))
    assert sets.at(after, A) == ValueSet.of({7}, 64)
    assert all(sets.at(after, unknown) is None for unknown in (B, C, D))


def test_the_low_part_of_a_place_is_read_where_the_low_bytes_come_first() -> None:
    ops = [
        op("COPY", A, const(5)),
        op("INT_ZEXT", C, Varnode(REGISTER, 0x0, 4)),
        # The number does not fit the part.
        op("COPY", B, const(1 << 32)),
        op("INT_ZEXT", D, Varnode(REGISTER, 0x8, 4)),
        # Where the highest byte comes first, the first bytes are not the low ones.
        op("COPY", Varnode(BIG, 0x0, 8), const(5)),
        op("INT_ZEXT", TEMPORARY, Varnode(BIG, 0x0, 4)),
    ]
    sets = agreed(made_up(), lone(*ops))
    after = (CODE, len(ops))
    assert sets.at(after, C) == ValueSet.of({5}, 64)
    assert sets.at(after, D) is None and sets.at(after, TEMPORARY) is None


def negated(times: int) -> list[RawPcodeOp]:
    """A test of a register, and the test of its opposite, `times` over."""
    flags = [FLAGS[at % 2] for at in range(times + 1)]
    turned = [op("BOOL_NEGATE", out, of) for of, out in pairwise(flags)]
    return [op("INT_LESS", FLAGS[0], A, const(5)), *turned]


# Operations that look wrong and that the Python takes in its stride.
TAKEN = [
    # Its number names nothing, and nothing asks for its name while it has no result.
    lone(RawPcodeOp(45, None, (B,))),
    lone(op("CALLIND", None)),
    lone(op("BOOL_NEGATE", FLAG, FLAG, FLAG)),
    # A branch one way is not looked at for what it tested.
    graph_of(((CODE, 0), [op("CBRANCH", None, memory(CODE + 4))], WAYS[:1]), (WAYS[0], [], [])),
    # A place the language has no space for is written without a look at the space.
    lone(op("COPY", Varnode(BIG + 1, 0x0, 8), const(1))),
    lone(op("COPY", A, Varnode(CONST_SPACE, 0x1FF, 1))),
    lone(op("COPY", A, VAST)),
    # A test as deep as the twin follows one.
    branching(*negated(99), op("CBRANCH", None, memory(CODE + 4), FLAGS[1])),
]


@pytest.mark.parametrize("graph", TAKEN)
def test_what_the_python_takes_in_its_stride_the_twin_takes_too(graph: Graph) -> None:
    agreed(made_up(), graph)


# What the Python fails on, with the reason the twin gives for leaving it.
FAILS = [
    (KeyError, NO_NODE, graph_of(((CODE, 0), [], []), entry=(CODE + 4, 0))),
    (KeyError, NO_NODE, graph_of(((CODE, 0), [], [(CODE + 4, 0)]))),
    (KeyError, NAMELESS, lone(RawPcodeOp(45, A, (B,)))),
    (KeyError, NAMELESS, lone(RawPcodeOp(max(OPCODES) + 1, A, (B,)))),
    (IndexError, TOO_FEW, lone(op("COPY", A))),
    (IndexError, TOO_FEW, lone(op("INT_ADD", A, const(1)))),
    (IndexError, TOO_FEW, lone(op("INT_ADD", A, B))),
    (IndexError, TOO_FEW, lone(op("INT_EQUAL", FLAG, const(1)))),
    (IndexError, TOO_FEW, lone(op("LOAD", A, const(RAM)))),
    (IndexError, TOO_FEW, lone(op("STORE", None, const(RAM), A))),
    (IndexError, TOO_FEW, lone(op("CALL", None))),
    (IndexError, TOO_FEW, lone(op("BRANCHIND", None))),
    # A jump nothing leads to is looked at all the same.
    (IndexError, TOO_FEW, graph_of(((CODE, 0), [], []), (WAYS[0], [op("BRANCHIND", None)], []))),
    (IndexError, TOO_FEW, branching(op("CBRANCH", None, memory(CODE + 4)))),
    (ValueError, NOT_TWO, lone(op("INT_EQUAL", FLAG, A))),
    (ValueError, TOO_MANY, lone(op("INT_EQUAL", FLAG, A, const(1), const(2)))),
    (ValueError, NO_BYTES, lone(op("INT_ADD", A, B, Varnode(CONST_SPACE, 0, 0)))),
    (IndexError, NO_SUCH_SPACE, lone(op("COPY", A, Varnode(BIG + 1, 0x0, 8)))),
    (IndexError, STACKS_SPACE, lone(op("COPY", A, Varnode(0xFFFFFFFF, 0x0, 8)))),
    (IndexError, UNREAD, lone(op("COPY", A, Varnode(1 << 32, 0x0, 8)))),
]


@pytest.mark.parametrize(("error", "why", "graph"), FAILS)
def test_what_the_python_fails_on_is_left_to_it(
    error: type[Exception], why: str, graph: Graph
) -> None:
    analysis = made_up()
    with pytest.raises(error):
        ValueSets(analysis, graph).candidates()
    assert asked(analysis, graph) == LEFT + why
    # `jump_targets` then has the Python solve it, and that fails as it did before.
    with pytest.raises(error):
        jump_targets(analysis, graph)


# A jump to one place in the code, for a function the twin leaves to the Python.
JUMP = [op("COPY", TEMPORARY, const(CODE + 0x40)), op("BRANCHIND", None, TEMPORARY)]
# What the Python solves and the twin leaves to it, with the twin's reason.
LEAVES = [
    (TOO_WIDE, lone(op("COPY", VAST, const(1, 32)), *JUMP)),
    (NOT_HELD, lone(op("COPY", VAST, memory(TABLE, 32)), *JUMP)),
    (FAR, lone(op("PIECE", WIDE, const(1), const(0)), store(WIDE, const(7)), *JUMP)),
    (FAR, lone(op("PIECE", WIDE, const(1), const(0)), load(A, WIDE), *JUMP)),
    (TOO_DEEP, lone(*negated(100), *JUMP)),
    (NO_BYTES, lone(op("COPY", A, Varnode(REGISTER, 0x0, 0)), *JUMP)),
    (TOO_MANY, lone(op("INT_ADD", A, const(1), const(1), const(2)), *JUMP)),
    (NOT_FITTING, lone(op("INT_SLESS", FLAG, Varnode(CONST_SPACE, 0x1FF, 1), const(1, 1)), *JUMP)),
    (UNREAD, lone(op("COPY", A, Varnode(REGISTER, -8, 8)), *JUMP)),
    (UNREAD, lone(op("COPY", A, Varnode(REGISTER, 1 << 64, 8)), *JUMP)),
    # Two ways meet with 1,025 offsets from the stack pointer between them.
    (
        TOO_MANY_OFFSETS,
        graph_of(
            (
                (CODE, 0),
                [
                    op("INT_AND", C, C, const(EXACT - 1)),
                    op("INT_ADD", D, SP, C),
                    op("CBRANCH", None, memory(CODE + 4), FLAG),
                ],
                WAYS,
            ),
            (WAYS[0], [op("INT_ADD", D, SP, const(5000))], WAYS[1:]),
            (WAYS[1], JUMP, []),
        ),
    ),
]


@pytest.mark.parametrize(("why", "graph"), LEAVES)
def test_what_the_twin_has_no_room_for_is_left_to_the_python(why: str, graph: Graph) -> None:
    # The table's numbers are too wide for the twin when thirty-two bytes are read.
    analysis = made_up(bytes([0xFF]) * 64)
    sets = ValueSets(analysis, graph)
    assert asked(analysis, graph) == LEFT + why
    # `jump_targets` then gives what the Python finds.
    left = twin().value_sets_counts()[1]
    found = jump_targets(analysis, graph)
    assert twin().value_sets_counts()[1] == left + 1
    assert found == sets.jump_targets() and list(found.values()) == [[CODE + 0x40]]


def test_the_twin_says_what_it_cannot_read_and_hands_on_what_the_program_raises() -> None:
    analysis, node = made_up(table_of(1)), ((CODE, 0), [op("COPY", A, memory(TABLE))], [])
    solve = twin().value_sets
    assert solve([node, node], (CODE, 0), Known(analysis), True) == LEFT + "two nodes of one label"
    assert solve(5, (CODE, 0), Known(analysis), True) == LEFT + UNREAD
    assert solve([node], (CODE, 0), object(), True) == LEFT + UNREAD
    known = Known(analysis)
    known.ram = 0xFFFFFFFF
    why = "a language with a space the twin keeps for the stack"
    assert solve([node], (CODE, 0), known, True) == LEFT + why

    # What the program raises when it is asked, the Python's own solve raises too.
    def failing(error: BaseException, asked_for: str = "segment_at") -> Any:
        def raising(address: int) -> None:
            raise error

        broken = made_up(table_of(1))
        setattr(broken.program, asked_for, raising)
        return broken

    broken, graph = failing(OSError("the file is gone")), graph_of(node)
    assert asked(broken, graph) == LEFT + "the Python raised when it was asked"
    with pytest.raises(OSError, match="the file is gone"):
        jump_targets(broken, graph)
    # The user's Ctrl+C is no failure of a solve: the twin stops, and it is raised again.
    with pytest.raises(KeyboardInterrupt):
        asked(failing(KeyboardInterrupt()), graph)
    # So it is with what a call asks of its callee.
    broken, called = (
        failing(OSError("no such table"), "function_at"),
        lone(op("CALL", None, memory(STRLEN))),
    )
    assert asked(broken, called) == LEFT + "the Python raised when it was asked"
    with pytest.raises(OSError, match="no such table"):
        jump_targets(broken, called)
    # The Python takes any answer for yes or no; the twin only a truth value.
    known = Known(analysis)
    known.leaves_memory = lambda address: 1
    assert solve(handed(called), (CODE, 0), known, True) == LEFT + NOT_HELD


def test_the_twin_numbers_the_operations_as_the_python_does() -> None:
    named = twin().VALUE_SET_OPCODES
    assert len(named) > 40 and all(OPCODE_NUMBERS[name] == number for name, number in named)
    # It takes every number up to the last to name an operation, but one.
    assert set(OPCODES) == set(range(75)) - {45}


def test_one_computation_comes_to_what_the_python_works_out() -> None:
    compute, seen = twin().value_sets_evaluate, Counter[str]()

    def same(code: int, values: list[int], sizes: list[int], out: int) -> None:
        got = compute(code, values, sizes, out)
        asking = (OPCODES.get(code, code), values, sizes, out)
        try:
            expected = evaluate(code, values, sizes, out)
        except (IndexError, ValueError):
            # An input that is not there, or a number of no bytes read with its sign.
            assert isinstance(got, str), asking
            seen["the Python fails"] += 1
            return
        if not isinstance(got, str):
            assert got == expected, asking
            seen["unknown" if expected is None else "known"] += 1
            return
        # The twin says what it does not work out, and only where that is so.
        why, size = got.removeprefix(LEFT), sizes[0]
        seen[why] += 1
        assert (
            (why == NOT_FITTING and any(value >> (8 * size) for value in values))
            or (why == "a computation on a number of no bytes" and size == 0)
            or (why == TOO_WIDE and max(size, out) > 16)
        ), asking

    # Every p-code number and a few past the last.
    for code, size in product(range(max(OPCODES) + 4), (0, 1, 2, 4, 8, 15, 16)):
        full = (1 << 8 * size) - 1
        # The ends of what the bytes hold, around the sign bit, and what does not fit them.
        edges = {0, 1, 2, 9, full >> 1, (full >> 1) + 1, full - 1, full, full + 2}
        edges = sorted(edge for edge in edges if 0 <= edge < 1 << 128)
        for out, first, second in product(sorted({0, 1, size, 16}), edges, edges):
            same(code, [first, second], [size, size], out)
        # An input or a size that is not there, a low half of another size, a wider result.
        for values, sizes in (([], []), ([9], []), ([9], [size]), ([9, 2], [size]), ([9, 2], [])):
            same(code, values, sizes, size)
        same(code, [9, 2], [size, 1], 16)
        same(code, [9, 2], [size, size], 17)
    assert seen["known"] > 40_000 and seen["unknown"] > 40_000, seen
    kinds = ("the Python fails", NOT_FITTING, TOO_WIDE, "a computation on a number of no bytes")
    assert all(seen[kind] for kind in kinds), seen
