"""Functions with the ways through them made straight: where their blocks then go to, and that
they give what they gave before."""

from collections.abc import Callable, Iterable
from pathlib import Path

from tests.unit.test_c_frontend import GIVEN
from tests.unit.test_c_lower import Runner, lowered
from tests.unit.test_c_source import needs_clang, written
from xdsl.dialects import cf
from xdsl.dialects.builtin import DenseIntElementsAttr, UnitAttr, VectorType, i32
from xdsl.ir import Block, Operation, Region

from ouroboros.db.program import ProgramDB
from ouroboros.dialects.pcode import BoolOp, ConstOp, ReturnOp, StoreOp, opcode_of, size_of
from ouroboros.passes.graph.edges import successor_edges
from ouroboros.passes.graph.simplify_regions import simplify_regions
from ouroboros.passes.pcode.straighten import straighten
from ouroboros.sleigh.types import OPCODES


def form(region: Region) -> str:
    """Which blocks each block of a function goes to, behind what it tests for that."""
    number = {block: str(index) for index, block in enumerate(region.blocks)}
    said = []
    for block in region.blocks:
        last = block.last_op
        assert last is not None
        ways = [number[to] for to in last.successors]
        if isinstance(last, cf.ConditionalBranchOp) and isinstance(last.cond.owner, BoolOp):
            tested = last.cond.owner.operands[0].owner
            assert isinstance(tested, Operation)
            ways.insert(0, OPCODES[opcode_of(tested) or 0])
        elif isinstance(last, cf.SwitchOp):
            ways.insert(0, "switch")
        said.append(" ".join(ways) or "return")
    return " | ".join(said)


def answers(program: ProgramDB, region: Region) -> list[object]:
    """What a function gives and writes for each pair of numbers, or None if it never ends."""
    found: list[object] = []
    for pair in GIVEN:
        runner = Runner(program)
        try:
            given = runner.run(region, [one & 0xFFFFFFFF for one in pair])
        except RuntimeError:
            found.append(None)
        else:
            found.append((given, runner.wrote))
    return found


def read_elsewhere(region: Region) -> bool:
    """Whether an operation that is not in a region reads a value of it."""
    ops = set(region.walk())
    made = [value for op in ops for value in op.results]
    given = [argument for block in region.blocks for argument in block.args]
    return any(use.operation not in ops for value in (*made, *given) for use in value.uses)


def changed(
    folder: Path, bodies: Iterable[str], change: Callable[[Region], object]
) -> dict[str, str]:
    """The form of each function with one of these bodies after a change to its blocks, which
    must leave what it gives as it was, and nothing that reads its values lying about."""
    bodies = list(bodies)
    functions = (f"long f{at}(int a, int b) {{ {body} }}\n" for at, body in enumerate(bodies))
    found = {}
    with written(folder, "int g = 4;\n" + "".join(functions)) as program:
        for at, body in enumerate(bodies):
            region = lowered(program, f"f{at}")
            before = answers(program, region)
            simplify_regions([region])
            change(region)
            assert answers(program, region) == before, body
            assert not read_elsewhere(region), body
            found[body] = form(region)
    return found


STRAIGHT = {
    # A block that makes a number, or hands on what it is handed, does nothing of its own.
    "int r; if (a) r = 1; else r = 2; return r * b;": "INT_NOTEQUAL 1 1 | return",
    "long r = a ? b ? 1 : 2 : 3; return r;": "INT_NOTEQUAL 1 2 | INT_NOTEQUAL 2 2 | return",
    # What it is handed may go on by way of the block after it.
    "long r = a ? 2 : 3; goto out; out: return r;": "INT_NOTEQUAL 1 1 | return",
    # One that hands something to a block further on is needed.
    "int r = a ? b : 3; again: if (b-- > 90) goto again; return r;": (
        "INT_NOTEQUAL 1 1 | 2 | INT_SLESS 2 3 | return"
    ),
    # So is what a case does before it goes on, and a loop of nothing.
    "switch (a) { case 1: b = 2; break; case 5: b = 3; break; case 100: b++; } return b;": (
        "switch 4 1 2 3 | 4 | 4 | 4 | return"
    ),
    # Of the cases that come to one place, those that hand it the same go straight there,
    "switch (a) { case 1: b = 7; break; case 5: b = 3; break; case 9: b = 7; break; default:"
    " b = 7; } return b;": "switch 2 2 1 2 | 2 | return",
    # past one that others go on into, which is left out then,
    "switch (a) { case 0: b += 2; case 1: case 5: break; default: b ^= 7; } return b;": (
        "switch 2 1 3 3 | 3 | 3 | return"
    ),
    # and a case that starts there does before one that hands it something.
    "switch (a) { case 1: b = 2; case 5: b *= 3; break; default: b = 7; } return b;": (
        "switch 3 1 2 | 2 | 3 | return"
    ),
    "if (b > 1) for (;;); return a;": "INT_SLESS 1 2 | 1 | return",
    # Blocks that only follow one another are one, whatever comes between their statements.
    "int n = a & 7, r = 0; do { r += n * b; n--; } while (n > 0); return r;": (
        "1 | INT_SLESS 1 2 | return"
    ),
    "goto two; one: return a; two: b++; three: return b;": "return",
    # A test that both sides of lead to one place with the same goes, and one that is left
    # with such sides by that.
    "int n; if (a > 1) n = 7; else n = 7; return n * b;": "return",
    "int n = 7; if (b & 1) { if (a > 1) { if (b > 1) n = 7; } } return n * b;": "return",
    "int n; if (a > 1) n = 7; else n = 8; return n * b;": "INT_SLESS 1 1 | return",
    # Two ways that end at returns of their own meet in one.
    "if (a > 5) return 1; if (b) return 2; return 3;": (
        "INT_SLESS 2 1 | INT_NOTEQUAL 2 2 | return"
    ),
}


@needs_clang
def test_every_way_goes_straight_to_where_something_is_done(tmp_path: Path) -> None:
    assert changed(tmp_path, STRAIGHT, straighten) == STRAIGHT


@needs_clang
def test_a_number_is_made_once_where_the_function_begins(tmp_path: Path) -> None:
    body = "long r = b; if (a > 7) r = 7; else if (b > 9) { r = 7; a = 9; } return r * a;"
    with written(tmp_path, f"long f(int a, int b) {{ {body} }}") as program:
        region = lowered(program, "f")
    simplify_regions([region])
    straighten(region)
    numbers = [op for op in region.walk() if isinstance(op, ConstOp)]
    assert sorted((op.number, size_of(op.result)) for op in numbers) == [(7, 4), (7, 8), (9, 4)]
    assert {op.parent for op in numbers} == {region.blocks[0]}


@needs_clang
def test_what_only_a_test_that_goes_reads_goes_with_it(tmp_path: Path) -> None:
    """What is worked out for it does, and what is stored on the way stays."""
    body = "int s[2] = {a, b}; if (a > 1) { if ((b ^ 7) > (s[1] = a)) ; } return s[a & 1];"
    with written(tmp_path, f"long f(int a, int b) {{ {body} }}") as program:
        region = lowered(program, "f")
        before = answers(program, region)
        simplify_regions([region])
        stores = [op for op in region.walk() if isinstance(op, StoreOp)]
        straighten(region)
        assert answers(program, region) == before
    assert form(region) == "INT_SLESS 1 2 | 2 | return"
    assert "INT_XOR" not in [OPCODES[opcode_of(op) or 0] for op in region.walk()]
    assert [op for op in region.walk() if isinstance(op, StoreOp)] == stores


@needs_clang
def test_a_test_that_changes_nothing_goes_from_the_first_block_too(tmp_path: Path) -> None:
    with written(tmp_path, "long f(int a, int b) { return a > 5 ? b : 3; }") as program:
        region = lowered(program, "f")
    straighten(region)
    one, other = successor_edges(region.blocks[0])
    other.assign(one.operands)
    straighten(region)
    assert form(region) == "return"


def test_a_return_of_another_kind_has_a_block_of_its_own() -> None:
    entry = Block(arg_types=[i32, i32])
    given, other = entry.args
    real = {"returns_real": UnitAttr()}
    kinds = [([], {}), ([given], {}), ([other], {}), ([given], real)]
    ends = [Block([ReturnOp.create(operands=values, properties=how)]) for values, how in kinds]
    numbers = DenseIntElementsAttr.from_list(VectorType(i32, [3]), [1, 2, 3])
    entry.add_op(cf.SwitchOp(given, ends[0], [], numbers, ends[1:], [[], [], []]))
    region = Region([entry, *ends])
    straighten(region)
    assert form(region) == "switch 3 2 2 1 | return | return | return"
    edges = successor_edges(entry)
    assert [edge.operands for edge in edges] == [(), (given,), (other,), (given,)]
    left = [edge.successor.last_op for edge in edges]
    assert [last is not None and last.properties for last in left] == [{}, {}, {}, real]
