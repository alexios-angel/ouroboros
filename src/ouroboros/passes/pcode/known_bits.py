"""Works out which bits of a value are settled, and what follows from that.

Three things come of it. A test whose answer cannot vary, an opaque predicate,
becomes a constant, and the branch on it becomes a plain jump. A load from
memory the program cannot write becomes the number stored there. And a
computed jump whose target is read from such a table, behind a test that
bounds the index, becomes a switch.
"""

from __future__ import annotations

from xdsl.dialects import cf
from xdsl.dialects.builtin import DenseIntElementsAttr, ModuleOp, VectorType
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    BoolOp,
    BranchIndOp,
    CallIndOp,
    CallOp,
    CallOtherOp,
    Compute,
    ConstOp,
    LoadOp,
    StoreOp,
    constant,
    opcode_of,
    size_of,
)
from ouroboros.emulation.vm import evaluate
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.graph.simplify_regions import erase_unreachable_blocks
from ouroboros.passes.pcode.dataflow import propagate_constants
from ouroboros.passes.pcode.rebuild import laid_out
from ouroboros.passes.pcode.rules import TRUTH, Builder, match, rule
from ouroboros.passes.pcode.simplify import (
    EVERY,
    RESTED,
    apart,
    repeated_by_twin,
    simplify_and_look,
    simplify_held,
)
from ouroboros.passes.pcode.simplify import GROUP as SIMPLIFY
from ouroboros.sleigh.types import OPCODE_NUMBERS, OPCODES

GROUP = "known_bits"
# The name, where a pass says what it left at rest, of the folding `settle` does
# besides running rules. No rule group has it.
FOLDS = "the folds of settle"
# How far back through the computations of a value the bits are followed.
DEPTH = 8
# The most cases a recovered switch may have.
MOST_CASES = 4096
# Bits of what `simplify_and_look` answers. Each says that one fold of `settle` would
# look over the function as `simplify` left it and find nothing: `fold_loads`,
# `recover_switches`, `fold_branches` and `propagate_constants`. The compiled twin
# sets them (`folds.rs` of the crate `ouro-ir`), and a test holds its numbers
# against these.
NO_LOADS, NO_SWITCHES, NO_BRANCHES, NO_CONSTANTS = 2, 4, 8, 16
NOTHING_TO_FOLD = NO_LOADS | NO_SWITCHES | NO_BRANCHES | NO_CONSTANTS

Bits = tuple[int, int]
NOTHING: Bits = (0, 0)
# What is known of one value when it is followed back through no computation, through
# one, through two and so on: entry `d` is the answer at depth `d`.
Depths = tuple[Bits, ...]
# Nothing known at any depth.
FLAT: Depths = (NOTHING,) * (DEPTH + 1)
# The computations whose bits are followed back through their inputs.
FOLLOWED = frozenset(
    OPCODE_NUMBERS[name]
    for name in (
        "COPY", "INT_AND", "INT_OR", "INT_XOR", "INT_NEGATE", "INT_ZEXT", "INT_SEXT",
        "SUBPIECE", "PIECE", "INT_LEFT", "INT_RIGHT", "INT_ADD", "INT_SUB", "INT_MULT",
    )
)  # fmt: skip


def _trailing(known: int) -> int:
    """How many bits, counted from the lowest, are set in `known` without a gap."""
    return (~known & (known + 1)).bit_length() - 1


def _apart_by_odd(a: SSAValue, b: SSAValue) -> bool:
    for one, other in ((a, b), (b, a)):
        sides = match(one, "INT_ADD") or match(one, "INT_SUB")
        if sides is not None and sides[0] is other and (constant(sides[1]) or 0) & 1:
            return True
    return False


def known_bits(
    value: SSAValue, depth: int = DEPTH, kept: dict[SSAValue, Depths] | None = None
) -> Bits:
    """The bits of `value` known to be zero and those known to be one, as two masks.

    `kept` holds what was found before, for a function that has not changed since. With
    it a value's computations are followed back once, and not again for every value
    that is worked out from it.
    """
    if kept is None or depth > DEPTH:
        return _followed_back(value, depth)
    return _by_depth(value, depth, kept)[depth]


def _followed_back(value: SSAValue, depth: int) -> Bits:
    mask = (1 << (8 * size_of(value))) - 1
    owner = value.owner
    if isinstance(owner, ConstOp):
        return ~owner.number & mask, owner.number
    if not isinstance(owner, Compute) or depth == 0:
        return NOTHING
    number = opcode_of(owner)
    assert number is not None
    if number in TRUTH:
        return mask & ~1, 0
    inputs = owner.inputs
    first = _followed_back(inputs[0], depth - 1)
    second = _followed_back(inputs[1], depth - 1) if len(inputs) > 1 else NOTHING
    return _through(owner, number, mask, first, second)


def _by_depth(value: SSAValue, depth: int, kept: dict[SSAValue, Depths]) -> Depths:
    """What `_followed_back` gives for `value` at each depth from none to `depth`.

    The answer at one depth comes from the inputs' answers at the depth before, so the
    whole row is made from the inputs' rows, and a value is looked at once however many
    values are worked out from it and however deep each of them is asked about.
    """
    before = kept.get(value)
    if before is not None and len(before) > depth:
        return before
    mask = (1 << (8 * size_of(value))) - 1
    owner = value.owner
    found = FLAT
    if isinstance(owner, ConstOp):
        found = ((~owner.number & mask, owner.number),) * (DEPTH + 1)
    elif isinstance(owner, Compute):
        number = opcode_of(owner)
        assert number is not None
        if number in TRUTH:
            found = (NOTHING, *(((mask & ~1, 0),) * DEPTH))
        elif number in FOLLOWED:
            found = _row(owner, number, mask, depth, kept)
    kept[value] = found
    return found


def _row(
    owner: Compute, number: int, mask: int, depth: int, kept: dict[SSAValue, Depths]
) -> Depths:
    row = [NOTHING]
    if depth:
        inputs = owner.inputs
        first = _by_depth(inputs[0], depth - 1, kept)
        second = _by_depth(inputs[1], depth - 1, kept) if len(inputs) > 1 else FLAT
        last = None
        seen = None
        for pair in zip(first[:depth], second[:depth], strict=True):
            # Most rows say the same at every depth, and that is worked out once.
            if pair != seen:
                seen, last = pair, _through(owner, number, mask, *pair)
            assert last is not None
            row.append(last)
    return tuple(row)


def _through(owner: Compute, number: int, mask: int, first: Bits, second: Bits) -> Bits:
    """What a computation makes known of its result, from what is known of its inputs."""
    name = OPCODES[number]
    inputs = owner.inputs
    za, oa = first
    zb, ob = second
    width = 8 * size_of(inputs[0])
    match name:
        case "COPY":
            return za, oa
        case "INT_AND":
            return za | zb, oa & ob
        case "INT_OR":
            return za & zb, oa | ob
        case "INT_XOR":
            known = (za | oa) & (zb | ob)
            return ~(oa ^ ob) & known, (oa ^ ob) & known
        case "INT_NEGATE":
            return oa, za
        case "INT_ZEXT":
            return za | (mask & ~((1 << width) - 1)), oa
        case "INT_SEXT":
            high = mask & ~((1 << width) - 1)
            sign = 1 << (width - 1)
            return za | (high if za & sign else 0), oa | (high if oa & sign else 0)
        case "SUBPIECE":
            shift = 8 * (constant(inputs[1]) or 0)
            return (za >> shift) & mask, (oa >> shift) & mask
        case "PIECE":
            low = 8 * size_of(inputs[1])
            return (za << low) | zb, (oa << low) | ob
        case "INT_LEFT" | "INT_RIGHT":
            shift = constant(inputs[1])
            if shift is None or shift >= width:
                return 0, 0
            if name == "INT_LEFT":
                return ((za << shift) | ((1 << shift) - 1)) & mask, (oa << shift) & mask
            return (za >> shift) | (mask & ~(mask >> shift)), oa >> shift
        case "INT_ADD" | "INT_SUB" | "INT_MULT":
            # The low bits of the answer depend only on the low bits of the inputs.
            settled = (1 << min(_trailing(za | oa), _trailing(zb | ob))) - 1
            low = evaluate(number, [oa & settled, ob & settled], [width // 8] * 2, width // 8)
            assert low is not None
            zeros, ones = ~low & settled, low & settled
            if name == "INT_MULT":
                zeros |= (1 << min(width, _trailing(za) + _trailing(zb))) - 1
                if _apart_by_odd(inputs[0], inputs[1]):
                    # Of two numbers an odd step apart one is even, and so is the product.
                    zeros |= 1
                elif inputs[0] is inputs[1]:
                    # A square is 0 or 1 modulo 4.
                    zeros |= 2
            return zeros, ones
    return 0, 0


def _kept(b: Builder) -> dict[SSAValue, Depths]:
    return b.kept.setdefault(GROUP, {})


@rule(GROUP, *EVERY)
def every_bit_is_known(op: Compute, b: Builder) -> SSAValue | None:
    zeros, ones = known_bits(op.result, kept=_kept(b))
    if zeros | ones != (1 << (8 * b.size)) - 1:
        return None
    return b.const(ones)


@rule(GROUP, "INT_AND")
def mask_that_clears_nothing(op: Compute, b: Builder) -> SSAValue | None:
    kept = constant(op.inputs[1])
    if kept is None:
        return None
    zeros, _ = known_bits(op.inputs[0], kept=_kept(b))
    return op.inputs[0] if kept | zeros == (1 << (8 * b.size)) - 1 else None


@rule(GROUP, "INT_EQUAL", "INT_NOTEQUAL")
def equal_to_what_it_cannot_be(op: Compute, b: Builder) -> SSAValue | None:
    wanted = constant(op.inputs[1])
    if wanted is None:
        return None
    zeros, ones = known_bits(op.inputs[0], kept=_kept(b))
    if not (wanted & zeros or ~wanted & ones):
        return None
    return b.const(int(match(op.result, "INT_NOTEQUAL") is not None))


def value_of(
    value: SSAValue, given: dict[SSAValue, int], program: ProgramDB, bigendian: bool
) -> int | None:
    """What `value` comes to when the values in `given` are as stated.

    Memory is read only where the program cannot write. None when the answer
    hangs on anything else.
    """
    if value in given:
        return given[value]
    owner = value.owner
    found: int | None = None
    if isinstance(owner, ConstOp):
        found = owner.number
    elif isinstance(owner, Compute):
        inputs = [value_of(v, given, program, bigendian) for v in owner.inputs]
        number = opcode_of(owner)
        if number is not None and None not in inputs:
            found = evaluate(
                number,
                [v for v in inputs if v is not None],
                [size_of(v) for v in owner.inputs],
                size_of(value),
            )
    elif isinstance(owner, LoadOp):
        address = value_of(owner.address, given, program, bigendian)
        if address is not None:
            found = read_only(program, address, size_of(value), bigendian)
    if found is not None:
        given[value] = found
    return found


# Sections the system's loader fills in once and then protects from writing.
SETTLED = (".got", ".data.rel.ro")


def read_only(program: ProgramDB, address: int, size: int, bigendian: bool) -> int | None:
    """The number stored at `address`, if the program cannot change it."""
    segment = program.segment_at(address)
    if segment is None or address + size > segment.stop:
        return None
    if segment.writable:
        # A slot of such a section that is not an import holds what the file
        # says, or what the loader's relocation made of it.
        if segment.name not in SETTLED or size != program.meta("pointer_size"):
            return None
        if program.import_at(address) is not None:
            return None
    stored = program.read_int(address, size, bigendian=bigendian)
    if segment.writable and (not stored or program.segment_at(stored) is None):
        # Empty, or not an address: something fills it in when the program starts.
        return None
    return stored


def fold_loads(region: Region, program: ProgramDB, bigendian: bool) -> bool:
    """Replace loads from memory that cannot change by what is stored there."""
    changed = False
    for op in tuple(region.walk()):
        if not isinstance(op, LoadOp):
            continue
        address = constant(op.address)
        if address is None:
            continue
        size = size_of(op.result)
        stored = read_only(program, address, size, bigendian)
        if stored is not None:
            Rewriter.replace_op(op, ConstOp.of(stored, size))
            changed = True
    return changed


def fold_branches(region: Region) -> bool:
    """Turn a branch on a settled test into a jump, and drop what it cuts off."""
    changed = False
    for block in tuple(region.blocks):
        last = block.last_op
        if not isinstance(last, cf.ConditionalBranchOp):
            continue
        flag = last.cond.owner
        settled = constant(flag.input) if isinstance(flag, BoolOp) else None
        if settled is None:
            continue
        if settled:
            made = cf.BranchOp(last.then_block, *last.then_arguments)
        else:
            made = cf.BranchOp(last.else_block, *last.else_arguments)
        made.attributes.update(last.attributes)
        Rewriter.replace_op(last, made)
        changed = True
    if changed:
        erase_unreachable_blocks([region])
    return changed


def _guard(block: Block) -> tuple[cf.ConditionalBranchOp, SSAValue, int, bool] | None:
    """The test that bounds the index of the computed jump ending `block`.

    Gives the branch, the index, the largest index let through and whether
    the branch's first way out is the one for indexes out of range.
    """
    before = {use.operation.parent for use in block.uses}
    if len(before) != 1 or block.args:
        return None
    last = next(iter(before)).last_op
    if not isinstance(last, cf.ConditionalBranchOp) or last.then_block is last.else_block:
        return None
    flag = last.cond.owner
    if not isinstance(flag, BoolOp):
        return None
    over = last.else_block is block
    sides = match(flag.input, "INT_LESS")
    if sides is None:
        return None
    low, high = constant(sides[0]), constant(sides[1])
    if low is not None and over:
        # bound < index leaves; the rest go on.
        return last, sides[1], low, True
    if high is not None and not over and high > 0:
        # index < bound goes on.
        return last, sides[0], high - 1, False
    return None


def _hops_to(block: Block, dest: Block) -> bool:
    hop = block.first_op
    return isinstance(hop, cf.BranchOp) and hop.successors[0] is dest and not hop.operands


def _read_again(index: SSAValue, block: Block) -> list[SSAValue]:
    """The reads in `block` of the memory `index` was read from, before anything could change it."""
    first = index.owner
    if not isinstance(first, LoadOp):
        return []
    found: list[SSAValue] = []
    for op in block.ops:
        if isinstance(op, StoreOp | CallOp | CallIndOp | CallOtherOp | high.CallOp):
            break
        if isinstance(op, LoadOp) and op.address is first.address and op.result.type == index.type:
            found.append(op.result)
    return found


def _masked(target: SSAValue, block: Block) -> tuple[SSAValue, int] | None:
    """The value `target` is computed from in `block` that a mask keeps below a power of two.

    Gives that value and the largest number it can be.
    """
    work, seen = [target], set()
    while work:
        value = work.pop()
        if (
            value in seen
            or not isinstance(value.owner, Operation)
            or value.owner.parent is not block
        ):
            continue
        seen.add(value)
        sides = match(value, "INT_AND")
        if sides is not None:
            for side in sides:
                mask = constant(side)
                if mask is not None and mask & (mask + 1) == 0 and 0 < mask < MOST_CASES:
                    return value, mask
        work.extend(value.owner.operands)
    return None


def _cases(
    jump: BranchIndOp, index: SSAValue, largest: int, program: ProgramDB, bigendian: bool
) -> dict[int, Block]:
    """Where a computed jump goes for each number it goes by, up to the first for which that is
    not known.

    An index is most often how far a number is from the least that has a case. Then the jump
    goes by that number, and the table may well be read by it: its address is where an entry
    for zero would be."""
    ways = {address.data: dest for address, dest in zip(jump.targets.data, jump.dests, strict=True)}
    block = jump.parent_block()
    assert block is not None
    value, added = apart(index)
    again = _read_again(value, block)
    cases: dict[int, Block] = {}
    for place in range(largest + 1):
        number = (place - added) % (1 << 8 * size_of(value))
        given = dict.fromkeys((value, *again), number)
        target = value_of(jump.target, given, program, bigendian)
        if target not in ways:
            break
        cases[number] = ways[target]
    return cases


def recover_switches(region: Region, program: ProgramDB, bigendian: bool) -> bool:
    """Turn computed jumps through a table into `cf.switch`."""
    changed = False
    for block in tuple(region.blocks):
        jump = block.last_op
        if not isinstance(jump, BranchIndOp):
            continue
        # ponytail: the index's range comes from a bounds test right before
        # the jump or from a mask in its block; value sets could give others.
        guard = _guard(block)
        masked = None if guard is not None else _masked(jump.target, block)
        if guard is not None and guard[2] < MOST_CASES:
            test, index, largest, first_leaves = guard
            # A table may be read by the number itself where the test looks at it widened.
            narrow = match(index, "INT_ZEXT")
            index = narrow[0] if narrow is not None else index
        elif masked is not None:
            test, (index, largest), first_leaves = None, masked, False
        else:
            continue
        cases = _cases(jump, index, largest, program, bigendian)
        if len(cases) != largest + 1:
            continue
        if test is None:
            # Every index has a case; the last one stands as the default.
            default, handed = cases.popitem()[1], ()
        elif first_leaves:
            default, handed = test.then_block, tuple(test.then_arguments)
        else:
            default, handed = test.else_block, tuple(test.else_arguments)
        # A case that only goes where the default goes is the default.
        kept = {n: case for n, case in cases.items() if not _hops_to(case, default)}
        numbers = DenseIntElementsAttr.from_list(  # ty: ignore[no-matching-overload]
            VectorType(index.type, [len(kept)]), list(kept)
        )
        made = cf.SwitchOp(
            apart(index)[0], default, handed, numbers, list(kept.values()), [[]] * len(kept)
        )
        made.attributes.update(jump.attributes)
        Rewriter.replace_op(jump, made)
        # The switch's default does what the test did.
        if test is not None:
            Rewriter.replace_op(test, cf.BranchOp(block))
        changed = True
    return changed


def settle(
    region: Region, context: FunctionContext, groups: tuple[str, ...], seen: int | None = None
) -> bool:
    """Fold everything that is settled, until nothing more is.

    True when the function came to rest: `simplify` did, and then no fold found
    anything. Run again on a function left like that, with the same groups or fewer,
    this would change nothing.

    `seen` is what `simplify_and_look` answered, where the function comes straight from
    it with these groups: the first round then begins after that.
    """
    program = context.analysis.program
    bigendian = context.analysis.language.bigendian
    for _ in range(8):
        if seen is None:
            seen = simplify_and_look(region, groups)
        # A fold is left out where the twin saw that it would find nothing. What it
        # saw holds only while the function is as `simplify` left it.
        changed = False
        if not seen & NO_LOADS:
            changed = fold_loads(region, program, bigendian)
        if changed or not seen & NO_SWITCHES:
            changed |= recover_switches(region, program, bigendian)
        if changed or not seen & NO_BRANCHES:
            changed |= fold_branches(region)
        # Constants that only hold because some path can never run.
        if changed or not seen & NO_CONSTANTS:
            changed |= propagate_constants(region)
        if not changed:
            return bool(seen & RESTED)
        seen = None
    return False


def settle_held(module: ModuleOp, context: FunctionContext, groups: tuple[str, ...]) -> bool:
    """`settle`, of a function the compiled twins may still hold.

    Its first `simplify` is then theirs, and the function stays with them where no fold
    has anything to look at. For a fold that has, and where the twins leave the function
    to the Python, it is laid out and settled like any other.
    """
    seen = None
    if context.held is not None:
        simplified = simplify_held(context.held, groups, look=True)
        if simplified is not None:
            seen, context.held = simplified
            if seen & NOTHING_TO_FOLD == NOTHING_TO_FOLD:
                return bool(seen & RESTED)
    return settle(laid_out(module, context), context, groups, seen)


@register_pass
class KnownBits:
    name = "known_bits"
    # A function the compiled twins hold is settled where it is.
    takes_held = True

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        if context.found_at_rest.issuperset((SIMPLIFY, GROUP, FOLDS)):
            # The pass before settled with these groups and more, and stopped because
            # nothing was left to do. Settling again would ask the same questions of
            # the same function and get the same answers.
            context.left_at_rest = context.found_at_rest
            return
        settle_held(module, context, (SIMPLIFY, GROUP))


repeated_by_twin(GROUP, 1)
