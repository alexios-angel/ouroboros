"""The value sets of one function: the state before every node, and where its jumps go.

What a solve gives of each function of the corpus, and of thousands made by a seeded
generator, is held to a record. It was made while the solver in Python was there still,
which commit 40cb0b798230 has last, and which gave the same.

Functions put together by hand, with a language and a program made up for them, stand
for what no function of the corpus does.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from itertools import batched, pairwise
from math import gcd
from pathlib import Path
from random import Random
from types import SimpleNamespace
from typing import Any

import pytest
from tests.answers import recorded
from tests.support import corpus_functions

from ouroboros import _ouro
from ouroboros.analysis.dataflow.graph import Graph, Node, Point, function_graph
from ouroboros.analysis.vsa import Known, jump_targets
from ouroboros.sleigh.types import CONST_SPACE, OPCODE_NUMBERS, OPCODES, RawPcodeOp, Varnode

KEPT = recorded("value_sets")
# Above this many members a set is kept as an interval.
EXACT = 1024
# How often a node is visited before its state is given up.
VISITS = 40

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
# Registers of sixteen bytes, the widest number a solve holds, and of thirty-two.
WIDE, VAST = Varnode(REGISTER, 0x40, 16), Varnode(REGISTER, 0x80, 32)

Told = tuple[Point, list[RawPcodeOp], list[Point]]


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


# Where a function of one node goes on, with nothing there.
AFTER = (CODE + 4, 0)


def lone(*ops: RawPcodeOp) -> Graph:
    """A function of one node, and an empty one after it."""
    return graph_of(((CODE, 0), list(ops), [AFTER]), (AFTER, [], []))


# Where the first node of a function that branches leads.
WAYS = [(CODE + 4, 0), (CODE + 8, 0)]


def branching(*ops: RawPcodeOp) -> Graph:
    """A function whose first node leads two ways, to nodes with nothing in them."""
    return graph_of(((CODE, 0), list(ops), WAYS), (WAYS[0], [], []), (WAYS[1], [], []))


def numbers(listed: Iterable[int], bits: int = 64, stack: bool = False) -> tuple[Any, ...]:
    """The set of these numbers, as a solve describes one."""
    members = sorted(listed)
    low = members[0]
    stride = gcd(*(member - low for member in members))
    return (bits, stride, low, members[-1], members, stack)


class Solved:
    """What a solve gives of a function: its jumps, and the state before each node."""

    def __init__(self, analysis: Any, graph: Graph) -> None:
        self.asked = [(label, node.ops, node.successors) for label, node in graph.nodes.items()]
        known = Known(analysis)
        self.jumps, states = _ouro.value_sets(self.asked, graph.entry, known, states=True)
        # Asked for the jumps alone, it finds the same and describes no state.
        alone = _ouro.value_sets(self.asked, graph.entry, known, states=False)
        assert alone == (self.jumps, None)
        self.before = dict(zip(graph.nodes, states, strict=True))
        self.graph = graph

    def at(self, label: Point, place: Varnode) -> tuple[Any, ...] | None:
        """What `place` can hold before the node at `label`, where that is known."""
        return dict(self.before[label][0]).get(tuple(place))


def note(seen: Counter[str], solved: Solved) -> None:
    """Count what a solve held, so that a test can say its functions held every kind."""
    seen["functions"] += 1
    seen["jumps"] += len(solved.jumps)
    for state in solved.before.values():
        if state is None:
            seen["nodes nothing leads to"] += 1
            continue
        values, _, same, tests = state
        for _, (*_, members, stack) in values:
            kind = "offsets" if stack else "numbers"
            seen[f"{kind} {'listed' if members is not None else 'as an interval'}"] += 1
        seen["places that hold another's value"] += len(same)
        seen["of them moved"] += sum(bool(add) for _, (_, _, add) in same)
        for _, test in tests:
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


def test_every_function_of_the_corpus_is_solved_as_recorded(tmp_path: Path) -> None:
    seen: Counter[str] = Counter()
    for analysis, entry in corpus_functions(tmp_path, whole_corpus=True):
        solved = Solved(analysis, function_graph(analysis, entry))
        KEPT.hold(solved.asked, (solved.jumps, solved.before))
        note(seen, solved)
    assert seen["functions"] > 500 and all(seen[kind] for kind in HELD), seen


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


def answer_for(analysis: Any, graph: Graph, seen: Counter[str]) -> tuple[Any, ...] | None:
    """What a solve gives of a function. None for one with an operation no instruction has."""
    try:
        solved = Solved(analysis, graph)
    except _ouro.IrError:
        seen["malformed"] += 1
        return None
    note(seen, solved)
    return solved.jumps, solved.before


def test_functions_made_by_a_generator_are_solved_as_recorded() -> None:
    analysis, seen = made_up(ENTRIES), Counter[str]()
    for seeds in batched(range(GENERATED), 100):
        asked, given = [], []
        for seed in seeds:
            graph = generated(Random(seed))
            asked.append((graph.entry, graph.nodes))
            given.append(answer_for(analysis, graph, seen))
        KEPT.hold(asked, given)
    # Nearly every function is solved, and between them they hold every kind.
    assert seen["functions"] * 25 > GENERATED * 24, seen
    assert all(seen[kind] for kind in (*HELD, "tests: and", "malformed")), seen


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

    assert jump_targets(analysis, tested(3)) == {jump: [CODE + 0x40, CODE + 0x50, CODE + 0x60]}
    # The table's fourth entry is no code, so a jump that can read it is not one to code.
    assert Solved(analysis, tested(4)).jumps == [
        (jump, [CODE + 0x40, CODE + 0x50, CODE + 0x60, DATA])
    ]
    assert jump_targets(analysis, tested(4)) == {}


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
    assert Solved(made_up(), graph).jumps == [(CODE, [CODE + 0x70])]


@pytest.mark.parametrize("turns", [VISITS - 1, VISITS])
def test_a_loop_is_given_up_after_so_many_visits(turns: int) -> None:
    head, body, past = (CODE + 4, 0), (CODE + 8, 0), (CODE + 12, 0)
    tested = [op("INT_LESS", FLAG, C, const(turns)), op("CBRANCH", None, memory(body[0]), FLAG)]
    graph = graph_of(
        ((CODE, 0), [op("COPY", C, const(0))], [head]),
        (head, tested, [body, past]),
        (body, [op("INT_ADD", C, C, const(1))], [head]),
        (past, [], []),
    )
    sets = Solved(made_up(), graph)
    # The loop's start is come to once for each number the counter can be there, nought
    # to `turns`, and past the loop the counter is `turns`.
    counter, after = sets.at(head, C), sets.at(past, C)
    if turns + 1 > VISITS:
        assert counter is None
        assert after is not None and (after[2], after[4]) == (turns, None)
    else:
        assert counter == numbers(range(turns + 1))
        assert after == numbers([turns])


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
    read = Solved(made_up(), lone(*ops)).at(AFTER, C)
    assert (read == numbers(range(EXACT))) if listed else (read is None)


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
    sets = Solved(made_up(), lone(*ops))
    assert sets.at(AFTER, C) == numbers(range(EXACT), stack=True)
    assert sets.at(AFTER, D) == numbers(range(1, EXACT + 1), stack=True)
    assert sets.at(AFTER, TEMPORARY) is None and sets.at(AFTER, WIDE) is None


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
    sets = Solved(made_up(), lone(*ops))
    # The call changes the register it may use, the one its argument comes in and the
    # one its result comes back in, keeps the other, and pops where it comes back to.
    assert all(sets.at(AFTER, changed) is None for changed in (A, B, RESULT))
    assert sets.at(AFTER, C) == numbers([2])
    assert sets.at(AFTER, SP) == numbers([8], stack=True)
    # The frame is the function's own; what was stored in memory is kept by a function
    # known not to write any.
    assert sets.at(AFTER, D) == numbers([7])
    assert sets.at(AFTER, TEMPORARY) == (numbers([9]) if kept else None)
    # Under a convention whose calls pop nothing the stack pointer stays.
    stays = Solved(made_up(extra_pop=0), lone(*ops))
    assert stays.at(AFTER, SP) == numbers([0], stack=True)


def test_the_stack_pointer_is_an_offset_after_a_call_and_after_it_is_aligned() -> None:
    # Whatever number it held, a call leaves it an offset.
    called = lone(op("COPY", SP, const(0x100)), op("CALL", None, memory(OWN)))
    assert Solved(made_up(), called).at(AFTER, SP) == numbers([0x108], stack=True)
    # The frame is taken to be aligned to sixteen bytes already; another mask loses it.
    aligned = lone(op("INT_AND", SP, SP, const(-0x10)))
    assert Solved(made_up(), aligned).at(AFTER, SP) == numbers([0], stack=True)
    for other in (-0x20, -0x8):
        masked = lone(op("INT_AND", SP, SP, const(other)))
        assert Solved(made_up(), masked).at(AFTER, SP) is None


def test_the_stack_pointer_is_as_wide_as_an_address_whatever_its_register() -> None:
    # Addresses of four bytes, kept in a register of eight.
    sets = Solved(made_up(pointer=4), lone(op("COPY", A, SP)))
    assert sets.at((CODE, 0), SP) == numbers([0], 32, stack=True)
    assert sets.at(AFTER, A) == numbers([0], 32, stack=True)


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
    sets = Solved(made_up(), lone(*ops))
    assert sets.at(AFTER, either) == numbers([-0x10, -0xF], stack=True)
    assert sets.at(AFTER, C) is None and sets.at(AFTER, D) == numbers([7])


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
    assert jump_targets(made_up(), lone(*ops)) == {CODE: [CODE + 0x40]}
    assert jump_targets(made_up(extra_pop=0), lone(*ops)) == {}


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
    sets = Solved(analysis, lone(*ops))
    assert sets.at(AFTER, A) == numbers([7])
    assert all(sets.at(AFTER, unknown) is None for unknown in (B, C, D))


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
    sets = Solved(made_up(), lone(*ops))
    assert sets.at(AFTER, C) == numbers([5])
    assert sets.at(AFTER, D) is None and sets.at(AFTER, TEMPORARY) is None


def negated(times: int) -> list[RawPcodeOp]:
    """A test of a register, and the test of its opposite, `times` over."""
    flags = [FLAGS[at % 2] for at in range(times + 1)]
    turned = [op("BOOL_NEGATE", out, of) for of, out in pairwise(flags)]
    return [op("INT_LESS", FLAGS[0], A, const(5)), *turned]


# A jump to one place in the code.
JUMP = [op("COPY", TEMPORARY, const(CODE + 0x40)), op("BRANCHIND", None, TEMPORARY)]
# Operations that look wrong, or make a number or an address there is no room for. Each
# makes nothing known of its result, and the jump after it is found all the same.
TAKEN = [
    [op("CALLIND", None)],
    [op("BOOL_NEGATE", FLAG, FLAG, FLAG)],
    [op("INT_ADD", A, const(1), const(1), const(2))],
    [op("INT_EQUAL", FLAG, A, const(1), const(2))],
    # Places in a space the language does not have.
    [op("COPY", Varnode(BIG + 1, 0x0, 8), const(1))],
    [op("COPY", A, Varnode(BIG + 1, 0x0, 8))],
    # A number wider than its place.
    [op("COPY", A, Varnode(CONST_SPACE, 0x1FF, 1))],
    [op("INT_SLESS", FLAG, Varnode(CONST_SPACE, 0x1FF, 1), const(1, 1))],
    # Places of thirty-two bytes, one of them fixed by the file.
    [op("COPY", A, VAST)],
    [op("COPY", VAST, const(1, 32))],
    [op("COPY", VAST, memory(TABLE, 32))],
    [op("INT_EQUAL", FLAG, VAST, const(1, 32))],
    # A store and a load through an address that 64 bits do not hold.
    [op("PIECE", WIDE, const(1), const(0)), store(WIDE, const(7))],
    [op("PIECE", WIDE, const(1), const(0)), load(A, WIDE)],
    # A test too deep to note.
    negated(100),
]


@pytest.mark.parametrize("ops", TAKEN)
def test_what_there_is_no_room_for_is_not_known(ops: list[RawPcodeOp]) -> None:
    analysis, graph = made_up(bytes([0xFF]) * 64), lone(*ops, *JUMP)
    solved = Solved(analysis, graph)
    assert jump_targets(analysis, graph) == {CODE: [CODE + 0x40]}
    assert all(solved.at(AFTER, place) is None for place in (VAST, D))


def test_a_test_is_followed_as_deep_as_it_is_noted() -> None:
    def ways(depth: int) -> list[bool]:
        # The register is three, so below five, and the last flag says so or its opposite.
        ops = [op("COPY", A, const(3)), *negated(depth)]
        branch = op("CBRANCH", None, memory(WAYS[0][0]), FLAGS[depth % 2])
        solved = Solved(made_up(), branching(*ops, branch))
        return [solved.before[way] is not None for way in WAYS]

    # One of the two ways is not taken while the test is noted. Then both may be.
    assert ways(98) == [True, False] and ways(99) == [False, True]
    assert ways(100) == [True, True]


def test_a_branch_one_way_is_not_looked_at_for_what_it_tested() -> None:
    graph = graph_of(
        ((CODE, 0), [op("CBRANCH", None, memory(CODE + 4), FLAG)], WAYS[:1]), (WAYS[0], [], [])
    )
    assert Solved(made_up(), graph).before[WAYS[0]] is not None


def test_offsets_from_two_ways_too_many_to_list_are_not_known() -> None:
    many = [
        op("INT_AND", C, C, const(EXACT - 1)),
        op("INT_ADD", D, SP, C),
        op("CBRANCH", None, memory(CODE + 4), FLAG),
    ]
    solved = Solved(
        made_up(),
        graph_of(
            ((CODE, 0), many, WAYS),
            (WAYS[0], [op("INT_ADD", D, SP, const(5000))], WAYS[1:]),
            (WAYS[1], JUMP, []),
        ),
    )
    assert solved.at(WAYS[0], D) == numbers(range(EXACT), stack=True)
    assert solved.at(WAYS[1], D) is None
    assert solved.jumps == [(WAYS[1][0], [CODE + 0x40])]


NO_NODE = "its entry or a successor is no node"
NAMELESS = "an operation has a number that names none"
TOO_FEW = "an operation has too few inputs"
NO_BYTES = "a place has no bytes"
# What is not the graph of a function, and why.
MALFORMED = [
    (NO_NODE, graph_of(((CODE, 0), [], []), entry=(CODE + 4, 0))),
    (NO_NODE, graph_of(((CODE, 0), [], [(CODE + 4, 0)]))),
    (NAMELESS, lone(RawPcodeOp(45, A, (B,)))),
    (NAMELESS, lone(RawPcodeOp(45, None, (B,)))),
    (NAMELESS, lone(RawPcodeOp(max(OPCODES) + 1, A, (B,)))),
    (TOO_FEW, lone(op("COPY", A))),
    (TOO_FEW, lone(op("INT_ADD", A, B))),
    (TOO_FEW, lone(op("INT_EQUAL", FLAG, A))),
    (TOO_FEW, lone(op("LOAD", A, const(RAM)))),
    (TOO_FEW, lone(op("STORE", None, const(RAM), A))),
    (TOO_FEW, lone(op("CALL", None))),
    (TOO_FEW, lone(op("BRANCHIND", None))),
    # One that nothing leads to is looked at all the same.
    (TOO_FEW, graph_of(((CODE, 0), [], []), (WAYS[0], [op("BRANCHIND", None)], []))),
    (TOO_FEW, branching(op("CBRANCH", None, memory(CODE + 4)))),
    (NO_BYTES, lone(op("INT_ADD", A, B, Varnode(CONST_SPACE, 0, 0)))),
    (NO_BYTES, lone(op("COPY", Varnode(REGISTER, 0x0, 0), A))),
    (
        "a place is in the space kept for the stack",
        lone(op("COPY", A, Varnode(0xFFFFFFFF, 0x0, 8))),
    ),
]


@pytest.mark.parametrize(("why", "graph"), MALFORMED)
def test_what_is_not_the_graph_of_a_function_is_refused(why: str, graph: Graph) -> None:
    with pytest.raises(_ouro.IrError, match=f"^not the graph of a function: {why}$"):
        jump_targets(made_up(), graph)


@pytest.mark.parametrize("place", [(1 << 32, 0x0), (REGISTER, -8), (REGISTER, 1 << 64)])
def test_a_place_out_of_every_space_is_refused(place: tuple[int, int]) -> None:
    with pytest.raises(OverflowError):
        jump_targets(made_up(), lone(op("COPY", A, Varnode(*place, 8))))


def test_a_solve_says_what_it_cannot_read() -> None:
    analysis, node = made_up(), ((CODE, 0), [op("COPY", A, B)], [])
    solve, known = _ouro.value_sets, Known(analysis)
    with pytest.raises(_ouro.IrError, match="two nodes have one label"):
        solve([node, node], (CODE, 0), known, states=True)
    with pytest.raises(TypeError):
        solve(5, (CODE, 0), known, states=True)
    with pytest.raises(AttributeError, match="ram"):
        solve([node], (CODE, 0), object(), states=True)
    known.ram = 0xFFFFFFFF
    with pytest.raises(_ouro.IrError, match="its language has the space kept for the stack"):
        solve([node], (CODE, 0), known, states=True)


READ, CALLED = lone(op("COPY", A, memory(TABLE))), lone(op("CALL", None, memory(STRLEN)))


@pytest.mark.parametrize(
    ("question", "graph", "error"),
    [
        ("segment_at", READ, OSError("the file is gone")),
        # So is the user's Ctrl+C.
        ("segment_at", READ, KeyboardInterrupt()),
        ("function_at", CALLED, OSError("no such table")),
    ],
)
def test_what_the_program_raises_when_it_is_asked_is_raised_as_it_is(
    question: str, graph: Graph, error: BaseException
) -> None:
    def raising(address: int) -> None:
        raise error

    broken = made_up(table_of(1))
    setattr(broken.program, question, raising)
    with pytest.raises(type(error)) as raised:
        jump_targets(broken, graph)
    assert raised.value is error


def test_an_answer_of_another_kind_is_an_error() -> None:
    known = Known(made_up(table_of(1)))
    for question, graph, answer in (("fixed", READ, "1"), ("leaves_memory", CALLED, 1)):
        nodes = [(label, node.ops, node.successors) for label, node in graph.nodes.items()]
        setattr(known, question, lambda *_, answer=answer: answer)
        with pytest.raises(TypeError):
            _ouro.value_sets(nodes, graph.entry, known, states=False)


def test_the_operations_have_one_number_on_both_sides() -> None:
    assert dict(_ouro.OPCODES) == OPCODE_NUMBERS and len(OPCODE_NUMBERS) > 70
    # Every number up to the last names an operation, but one.
    assert set(OPCODES) == set(range(75)) - {45}
