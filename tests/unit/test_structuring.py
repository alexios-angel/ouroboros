"""What the structuring makes of a function, down to the order of every value's readers.

What has to come of each function is recorded. Those answers were first the ones of the same
steps in Python, which commit b16a307f8294 ("passes: lay every answer out in one way") has
last: `passes/graph/cfg_to_scf.py`, `passes/graph/loop_guards.py` and
`passes/pcode/tidy_scf.py`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest
from tests.answers import recorded
from tests.support import ADD, corpus_functions, leave, noted, shape_of
from xdsl.dialects import cf, func, scf, test
from xdsl.dialects.builtin import (
    ArrayAttr,
    DenseIntElementsAttr,
    ModuleOp,
    StringAttr,
    VectorType,
    i1,
)
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.core.registry import registry
from ouroboros.dialects.pcode import (
    AT,
    BoolOp,
    BranchIndOp,
    ConstOp,
    ReturnOp,
    StoreOp,
    compute,
    constant,
    int_type,
)
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode import structuring
from ouroboros.passes.pipeline import PassPipeline
from ouroboros.passes.roads import DEFAULT_PASSES

KEPT = recorded("structuring")
I4 = int_type(4)


def printed(module: ModuleOp) -> tuple[str, list[list[tuple[int, int]]]]:
    text, _, links = shape_of(module)
    return text, links


def structured(module: ModuleOp, context: FunctionContext) -> str:
    """Run the pass, hold what it leaves to what is recorded, and give its note."""
    before = printed(module)
    structuring.Structuring().apply(module, context)
    note = context.notes["structured"]
    KEPT.hold(before, (note, printed(module)))
    return note


def test_the_structuring_leaves_what_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At every function of the corpus."""
    for name in DEFAULT_PASSES:
        registry.get("passes", name)
    apply = structuring.Structuring.apply
    met: Counter[str] = Counter()

    def held(self: Any, module: ModuleOp, context: FunctionContext) -> None:
        before = printed(module)
        apply(self, module, context)
        left = printed(module)
        KEPT.hold(before, (context.notes["structured"], left))
        met[context.notes["structured"] or "structured"] += 1
        met["a loop"] += "scf.while" in left[0]
        met["a branch of several ways"] += "scf.index_switch" in left[0]

    monkeypatch.setattr(structuring.Structuring, "apply", held)
    pipeline = PassPipeline()
    for analysis, entry in corpus_functions(tmp_path, whole_corpus=True):
        module = registry.get("frontends", analysis.frontend).lift(analysis, entry)
        pipeline.run_passes(module, FunctionContext(analysis, entry))
    assert met["structured"] >= 600 and met["a loop"] >= 40, met
    assert met["a branch of several ways"] >= 15, met


# -- functions made up here ---------------------------------------------------------------


@dataclass
class Shape:
    """A function of blocks named by a letter each, the first of them where it begins.

    `ways` names for each block the blocks it leads to. With none it leaves the
    function, by a return unless `ends` says how. With one it goes there. With two it
    goes to the first when the function's own number is set. With more it goes by a
    switch on that number.

    Every block stores a number of its own, so that no two do the same, and makes a
    sum of its own. A block in `takes` takes a value, stores it, and is handed the sum
    of whichever block leads to it. `reads` names for a block the blocks whose sums it
    stores besides, and `numbers` those whose own numbers it stores. `tests` names for
    a block with two ways the earlier block whose flag it goes by, in place of one of
    its own.
    """

    ways: dict[str, str]
    takes: str = ""
    reads: dict[str, str] = field(default_factory=dict)
    ends: dict[str, Callable[[], Operation]] = field(default_factory=dict)
    numbers: dict[str, str] = field(default_factory=dict)
    tests: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.blocks = {
            name: Block(arg_types=[I4] if name in self.takes else []) for name in self.ways
        }
        self.given = next(iter(self.blocks.values())).insert_arg(I4, 0)
        self.owns: dict[str, SSAValue] = {}
        self.sums: dict[str, SSAValue] = {}
        self.flags: dict[str, SSAValue] = {}

    def module(self) -> ModuleOp:
        """The function, with its blocks in the order they were named in."""
        for number, (name, block) in enumerate(self.blocks.items(), 1):
            own = ConstOp.of(number, 4)
            total = compute(ADD, (self.given, own.result), 4)
            block.add_ops([own, total, StoreOp.of(self.given, own.result)])
            self.owns[name], self.sums[name] = own.result, total.result
        for name, block in self.blocks.items():
            block.add_ops(StoreOp.of(self.given, value) for value in self.stored(name))
            block.add_op(self.way_on(name))
        return ModuleOp([func.FuncOp("f", ((I4,), ()), Region(list(self.blocks.values())))])

    def stored(self, name: str) -> list[SSAValue]:
        """What a block stores besides its own number."""
        taken = [value for value in self.blocks[name].args if value is not self.given]
        sums = [self.sums[other] for other in self.reads.get(name, "")]
        return taken + sums + [self.owns[other] for other in self.numbers.get(name, "")]

    def way_on(self, name: str) -> Operation:
        """What a block ends with."""
        to = [self.blocks[other] for other in self.ways[name]]
        handed = [[self.sums[name]] if other in self.takes else [] for other in self.ways[name]]
        match to:
            case []:
                return self.ends.get(name, leave)()
            case [only]:
                return cf.BranchOp(only, *handed[0])
            case [then, other]:
                return cf.ConditionalBranchOp(self.flag(name), then, handed[0], other, handed[1])
        cases = len(to) - 1
        numbers = DenseIntElementsAttr.from_list(VectorType(I4, [cases]), range(cases))
        return cf.SwitchOp(self.given, to[0], handed[0], numbers, to[1:], handed[1:])

    def flag(self, name: str) -> SSAValue:
        """What a block with two ways goes by."""
        if name not in self.tests:
            made = BoolOp.create(operands=(self.given,), result_types=(i1,))
            self.blocks[name].add_op(made)
            self.flags[name] = made.result
        return self.flags[self.tests.get(name, name)]


def from_place(address: int, way_out: Callable[[], Operation]) -> Callable[[], Operation]:
    """A way out that says which instruction it came from."""
    return lambda: noted(address, way_out())[0]


def saying(note: str) -> Callable[[], Operation]:
    """A return that carries what `ouro-ir` knows nothing of."""

    def way_out() -> Operation:
        left = leave()
        left.attributes["note"] = StringAttr(note)
        return left

    return way_out


# What stands for each operation that holds regions in what `flow` shows.
HOLDS: dict[type, str] = {scf.IfOp: "if", scf.WhileOp: "while", scf.IndexSwitchOp: "switch"}


def flow(region: Region, names: str) -> str:
    """How control flows through a region, in a line.

    There is a word for each operation that says something of it, in their order. A letter
    stands where the block of that name stores its number, `return` for a return and `stop`
    for the one a loop that nothing leaves is given. An operation that holds regions has
    what is in each in braces. A branch that is left says which blocks it leads to, by their
    places, and those blocks are listed after each other.
    """
    blocks = list(region.blocks)
    words = ((word(op, blocks, names) for op in block.ops) for block in blocks)
    return "; ".join(" ".join(filter(None, said)) for said in words)


def word(op: Operation, blocks: list[Block], names: str) -> str:
    """What `flow` says of one operation, if anything."""
    if op.regions:
        return HOLDS[type(op)] + "".join(f"{{{flow(inner, names)}}}" for inner in op.regions)
    if op.successors:
        return "to " + " or ".join(str(blocks.index(to)) for to in op.successors)
    if isinstance(op, StoreOp) and (number := constant(op.value)) is not None:
        return names[number - 1]
    if isinstance(op, ReturnOp):
        return "return"
    return "stop" if isinstance(op, func.ReturnOp) else ""


DIAMOND = dict(a="bc", b="d", c="d", d="")
LOOP = dict(a="h", h="bx", b="h", x="")
TWO_OUT = dict(a="h", h="bx", b="hy", x="z", y="z", z="")
TWO_IN = dict(a="bc", b="c", c="bx", x="")

# Each shape with what `flow` shows of it once it is structured.
SHAPES: dict[str, tuple[dict[str, Any], str]] = {
    "one block": (dict(ways=dict(a="")), "a return"),
    "blocks in a row": (dict(ways=dict(a="b", b="c", c="")), "a b c return"),
    "arms that meet": (dict(ways=DIAMOND), "a if{b}{c} d return"),
    "arms that meet and hand a value on": (dict(ways=DIAMOND, takes="d"), "a if{b}{c} d return"),
    "one arm": (dict(ways=dict(a="bc", b="c", c="")), "a if{b}{} c return"),
    "one arm that hands a value on": (
        dict(ways=dict(a="bc", b="c", c=""), takes="c"),
        "a if{b}{} c return",
    ),
    "an arm that goes on two ways": (
        dict(ways=dict(a="bd", b="cd", c="d", d="")),
        "a if{b if{c}{}}{} d return",
    ),
    "an arm that goes on two ways with values": (
        dict(ways=dict(a="bd", b="cd", c="d", d=""), takes="d"),
        "a if{b if{c}{}}{} d return",
    ),
    "arms that each leave": (dict(ways=dict(a="bc", b="", c="")), "a if{b}{c} return"),
    "an arm that leaves": (dict(ways=dict(a="bc", b="", c="d", d="")), "a if{b}{c d} return"),
    "arms that leave from two places": (
        dict(
            ways=dict(a="bc", b="", c=""),
            ends=dict(b=from_place(0x10, leave), c=from_place(0x20, leave)),
        ),
        "a if{b}{c} return",
    ),
    "arms that leave by another kind of way out": (
        dict(ways=dict(a="bc", b="", c=""), ends=dict(b=func.ReturnOp, c=func.ReturnOp)),
        "a if{b}{c} stop",
    ),
    "arms that leave with one note": (
        dict(ways=dict(a="bc", b="", c=""), ends=dict(b=saying("a"), c=saying("a"))),
        "a if{b}{c} return",
    ),
    "arms that leave with two notes": (
        dict(ways=dict(a="bc", b="", c=""), ends=dict(b=saying("a"), c=saying("b"))),
        "a to 1 or 2; b return; c return",
    ),
    "an arm that leaves with a note": (
        dict(ways=dict(a="bc", b="", c=""), ends=dict(c=saying("a"))),
        "a to 1 or 2; b return; c return",
    ),
    "a loop": (dict(ways=LOOP), "a while{h}{b} x return"),
    "a loop that carries a value": (dict(ways=LOOP, takes="h"), "a while{h}{b} x return"),
    "a loop of one block": (dict(ways=dict(a="h", h="hx", x="")), "a while{h}{} x return"),
    "a sum read after its loop": (dict(ways=LOOP, reads=dict(x="h")), "a while{h}{b} x return"),
    "two ways back": (
        dict(ways=dict(a="h", h="bx", b="hc", c="h", x="")),
        "a while{h if{b if{}{c}}{}}{} x return",
    ),
    "two ways back with values": (
        dict(ways=dict(a="h", h="bx", b="hc", c="h", x=""), takes="h"),
        "a while{h if{b if{}{c}}{}}{} x return",
    ),
    "two ways out to one block": (
        dict(ways=dict(a="h", h="bx", b="hx", x="")),
        "a while{h if{b if{}{}}{}}{} x return",
    ),
    "two ways out": (dict(ways=TWO_OUT), "a while{h if{b if{}{}}{}}{} switch{x}{y} z return"),
    "two ways out with values": (
        dict(ways=TWO_OUT, takes="xy"),
        "a while{h if{b if{}{}}{}}{} switch{x}{y} z return",
    ),
    "a sum not made on every way out": (
        dict(ways=TWO_OUT, reads=dict(y="b")),
        "a while{h if{b if{}{}}{}}{} switch{x}{y} z return",
    ),
    "three ways out": (
        dict(ways=dict(a="h", h="bx", b="cy", c="hz", x="e", y="e", z="e", e="")),
        "a while{h if{b if{c if{}{}}{}}{}}{} switch{x}{z}{y} e return",
    ),
    "a sum made in a loop before it branches": (
        dict(ways=dict(a="h", h="bc", b="d", c="d", d="hx", x=""), reads=dict(x="h")),
        "a while{h if{b}{c} d}{} x return",
    ),
    "two ways in": (dict(ways=TWO_IN), "a if{}{} while{switch{b}{c if{}{}}}{} x return"),
    "two ways in with values": (
        dict(ways=TWO_IN, takes="bc"),
        "a if{}{} while{switch{b}{c if{}{}}}{} x return",
    ),
    "two ways in, one with a value": (
        dict(ways=TWO_IN, takes="b"),
        "a if{}{} while{switch{b}{c if{}{}}}{} x return",
    ),
    "a loop in a loop": (
        dict(ways=dict(a="h", h="ix", i="ij", j="h", x="")),
        "a while{h}{while{i}{} j} x return",
    ),
    "a way out of two loops at once": (
        dict(ways=dict(a="h", h="ix", i="jy", j="ih", x="e", y="e", e="")),
        "a while{h if{while{i if{j if{}{}}{}}{}}{}}{} switch{x}{y} e return",
    ),
    "a loop after a loop": (
        dict(ways=dict(a="h", h="hi", i="ix", x="")),
        "a while{h}{} while{i}{} x return",
    ),
    "a loop in an arm": (
        dict(ways=dict(a="hc", h="hd", c="d", d="")),
        "a if{while{h}{}}{c} d return",
    ),
    "a branch in a loop": (
        dict(ways=dict(a="h", h="bc", b="d", c="d", d="hx", x="")),
        "a while{h if{b}{c} d}{} x return",
    ),
    "a branch in a loop on the loop's own flag": (
        dict(ways=dict(a="h", h="bx", b="cd", c="e", d="e", e="h", x=""), tests=dict(b="h")),
        "a while{h}{b if{c}{d} e} x return",
    ),
    "a number of a loop read after it": (
        dict(ways=LOOP, numbers=dict(x="h")),
        "a while{h}{b} x h return",
    ),
    "a number of a loop's work read after it": (
        dict(ways=LOOP, numbers=dict(x="b")),
        "a while{h}{b} x return",
    ),
    "a number of a loop left two ways read after it": (
        dict(ways=TWO_OUT, numbers=dict(x="h")),
        "a while{h if{b if{}{}}{}}{} switch{x h}{y} z return",
    ),
    "no way out": (dict(ways=dict(a="h", h="h")), "a while{h}{} stop"),
    "no way out of two blocks": (dict(ways=dict(a="h", h="b", b="h")), "a while{h b}{} stop"),
    "no way out beside a way out": (
        dict(ways=dict(a="hx", h="h", x="")),
        "a to 1 or 2; while{h}{} stop; x return",
    ),
    "no way out beside a return like the one it is given": (
        dict(ways=dict(a="hx", h="h", x=""), ends=dict(x=func.ReturnOp)),
        "a if{while{h}{}}{x} stop",
    ),
    "no way out beside a way out that takes a value": (
        dict(ways=dict(a="hx", h="h", x=""), takes="x"),
        "a to 1 or 2; while{h}{} stop; x return",
    ),
    "no way out beside arms that meet": (
        dict(ways=dict(a="hb", h="h", b="cd", c="e", d="e", e=""), takes="be"),
        "a to 1 or 2; while{h}{} stop; b if{c}{d} e return",
    ),
    "no way out beside a loop": (
        dict(ways=dict(a="hl", h="h", l="bx", b="l", x=""), takes="l", reads=dict(x="l")),
        "a to 1 or 2; while{h}{} stop; while{l}{b} x return",
    ),
    "two kinds of way out": (
        dict(ways=dict(a="bc", b="", c=""), ends=dict(c=func.ReturnOp)),
        "a to 1 or 2; b return; c stop",
    ),
    "another kind of way out from two places": (
        dict(
            ways=dict(a="bc", b="", c=""),
            ends=dict(b=from_place(0x10, func.ReturnOp), c=from_place(0x20, func.ReturnOp)),
        ),
        "a to 1 or 2; b stop; c stop",
    ),
    "two kinds of way out after a loop": (
        dict(ways=dict(a="h", h="bx", b="hy", x="", y=""), ends=dict(y=func.ReturnOp)),
        "a while{h if{b if{}{}}{}}{} to 1 or 2; x return; y stop",
    ),
    "a switch": (dict(ways=dict(a="bcd", b="e", c="e", d="e", e="")), "a switch{b}{c}{d} e return"),
    "a switch that hands on values": (
        dict(ways=dict(a="bcdc", b="e", c="e", d="e", e=""), takes="bce"),
        "a switch{b}{}{d}{} switch{c}{} e return",
    ),
    "a switch whose cases go on to its default": (
        dict(ways=dict(a="ebcd", b="e", c="b", d="e", e=""), takes="e"),
        "a switch{}{}{c}{d} switch{b}{} e return",
    ),
    "a switch in a loop": (
        dict(ways=dict(a="h", h="bx", b="cde", c="h", d="h", e="h", x=""), takes="h"),
        "a while{h if{b switch{c}{d}{e}}{}}{} x return",
    ),
    "a switch that leaves the function": (
        dict(ways=dict(a="bcd", b="", c="", d="")),
        "a switch{b}{c}{d} return",
    ),
}


def nowhere() -> FunctionContext:
    """What a pass is told of a function that is in no program."""
    return FunctionContext(cast("Any", None), 0)


@pytest.mark.parametrize("name", SHAPES)
def test_a_shape_no_corpus_function_need_have_is_structured(name: str) -> None:
    shape, shows = SHAPES[name]
    module = Shape(**shape).module()
    module.verify()
    assert structured(module, nowhere()) == ""
    module.verify()
    assert flow(body_of(module), "".join(shape["ways"])) == shows
    # A return no longer says which of them it was.
    returns = [op for op in body_of(module).walk() if isinstance(op, ReturnOp)]
    assert not any(AT in op.attributes for op in returns)


def ending_in(last: Operation) -> ModuleOp:
    """A function of two blocks that something reached by no way leads to, and that ends so."""
    module = Shape(dict(a="b", b="", c="b")).module()
    block = body_of(module).blocks[1]
    assert block.last_op is not None
    block.erase_op(block.last_op)
    block.add_op(last)
    return module


def test_a_computed_jump_nobody_resolved_leaves_the_blocks() -> None:
    """The function is cleaned: the block nothing reaches is gone, and the two are left."""
    given = ConstOp.of(0x1000, 4)
    properties = {"targets": ArrayAttr([])}
    jump = BranchIndOp.build(operands=[given.result], successors=[[]], properties=properties)
    module = ending_in(jump)
    last = body_of(module).blocks[1]
    last.insert_op_before(given, jump)
    assert structured(module, nowhere()) == "a computed jump is not resolved"
    module.verify()
    assert flow(body_of(module), "abc") == "a to 1; b"


def test_a_branch_of_an_unknown_kind_leaves_the_blocks() -> None:
    module = Shape(dict(a="b", b="", c="b")).module()
    first, second, _ = body_of(module).blocks
    assert first.last_op is not None
    first.erase_op(first.last_op)
    first.add_op(test.TestTermOp.create(successors=[second]))
    context = nowhere()
    structuring.Structuring().apply(module, context)
    assert context.notes["structured"] == "an unknown kind of branch"
    assert flow(body_of(module), "abc") == "a to 1; b return"


def test_a_function_whose_values_have_names_keeps_them() -> None:
    module = Shape(dict(a="h", h="bx", b="h", x="")).module()
    first = body_of(module).first_block
    assert first is not None
    first.args[0].name_hint = "number"
    assert structured(module, nowhere()) == ""
    assert "%number" in str(module)
