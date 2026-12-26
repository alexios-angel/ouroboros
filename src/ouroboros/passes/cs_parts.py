"""Takes the deep parts of a function out of it, each to be a function of its own.

Work that stands several loops and branches deep is hard to follow where it stands, as
whoever reads it has to keep all that is around it in mind. People give such work a name
and a function. This pass does so where the work is told little and tells little: it is
handed a few variables at the most, and sets few that are read after it. The work becomes
a function that takes the first and gives one of the last back, and a call of that stands
in its place. The others it sets it is told the address of.

What this saves is counted as cognitive complexity counts it: each loop, choice and
branch costs one more for each other it stands in, so work taken out of three of them
saves three for each it holds. The work that saves the most, less one for each two
variables the call names, is taken first, and what is left and what was taken are then
looked through again.

The work is a run of statements that control enters at the first and leaves at the last, or
in one other way: what jumps to one label, leaves or goes on with one loop, or returns from
the function. The function then gives back whether it came to that, and the caller does it:
`if (part(x)) goto out;`. What there is to return is set where the caller says, unless it
is one number: `if (part(x, &result)) return result;`. Work that always returns is a
function whose value the caller returns. An array, a structure, and a variable whose
address is taken are handed over by address. An array that only the work uses, and clears
before it does, is declared in the function that is made.
"""

from __future__ import annotations

from collections.abc import Iterator, Set
from dataclasses import dataclass, replace
from functools import partial
from itertools import chain, count
from typing import cast

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue, Use
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import c
from ouroboros.passes.c_build import TreeBuilder
from ouroboros.passes.c_convert import UNSET
from ouroboros.passes.c_idioms import LOOPS, expression, jumps, number, target, variable
from ouroboros.passes.c_pointers import size_of
from ouroboros.passes.c_variables import (
    NOTHING,
    Jumps,
    Live,
    Lives,
    Unfollowed,
    away,
    endless,
    fold,
    hoisted,
    last_calls,
    returned,
    statement_blocks,
)
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.cs_loops import declared

# The most variables a function made here is handed: as many as fit in registers on x86-64.
HANDED = 6
# The most of them that are handed over by where they are, for the part to set.
POINTED = 2
# What taking work out has to save at the least, less one for each two variables the call
# names, and what the work has to cost at the least as a function by itself.
SAVED = 2
ALONE = 3
# What the variable is called that a function's parts set to what it is to return.
RESULT = "local_result"
# How many parts are tried as the first to be taken out.
TRIED = 12
# Functions that are about the one that calls them: its stack, or a place in it to come back
# to.
CALLER = {"alloca", "setjmp", "_setjmp", "__sigsetjmp", "vfork"}


@dataclass(frozen=True, slots=True)
class Part:
    """Statements in a row that could be a function."""

    ops: list[Operation]
    # The variables it is handed, and the one it gives back, if any.
    handed: list[SSAValue]
    given: SSAValue | None
    # The other variables it sets that are read after it: handed over by where they are.
    pointed: Live
    # Twice what taking it out saves, less one for each variable the call names.
    saved: int
    # What in it goes elsewhere than on to what stands after it, whether it also goes on, and
    # the type of what it gives back.
    exits: tuple[Operation, ...]
    falls: bool
    returns: Attribute

    # Whether the caller has to be told what to return.
    carries: bool = False

    @property
    def tells(self) -> bool:
        """Whether it gives back if it went elsewhere."""
        return self.falls and bool(self.exits)


def nests(op: Operation) -> bool:
    """Whether an operation costs one more for each it stands in, and what it holds stands
    one deeper. The `if` of an `else if` does not: it goes on with the first."""
    if isinstance(op, c.IfOp):
        block = op.parent_block()
        holder = None if block is None else block.parent_op()
        alone = op.prev_op is None and op.next_op is None
        return not (alone and isinstance(holder, c.IfOp) and block is holder.otherwise.block)
    return isinstance(op, (*LOOPS, c.SwitchOp, c.SelectOp))


def depth(block: Block) -> int:
    """How many loops, choices and branches a block of statements stands in."""
    found = 0
    holder = block.parent_op()
    while holder is not None:
        found += nests(holder)
        holder = holder.parent_op()
    return found


def stuck(op: Operation, statement: Operation) -> bool:
    """Whether an operation of a statement is about the very function it stands in, or jumps
    to or from where only that can."""
    if isinstance(op, c.CallOp):
        return op.callee is not None and op.callee.data in CALLER
    if isinstance(op, c.NameOp):
        return op.address is None and op.text.data.startswith(UNSET)
    if isinstance(op, c.GotoOp):
        return bool(op.value.blocks)
    return op is statement and isinstance(op, c.LabelOp)


def way_out(op: Operation, statement: Operation) -> str | None:
    """Where an operation of a statement goes on, if that is neither in the statement nor
    right after it."""
    if isinstance(op, c.BreakOp | c.ContinueOp):
        caught = target(op)
        return None if caught is not None and statement.is_ancestor(caught) else op.name
    if isinstance(op, c.GotoOp):
        labels = (to.label.data for to in statement.walk() if isinstance(to, c.LabelOp))
        return None if op.label.data in labels else f"{op.name} {op.label.data}"
    if not isinstance(op, c.ReturnOp):
        return None
    value = c.expression_of(op.value) if op.value.blocks else None
    known = None if value is None else number(value)
    return f"{op.name} {'x' if value is not None and known is None else known}"


class Onward(Lives):
    """`Lives` that keeps what is read from where each jump goes, and takes `live` to be read
    from where those that are `out` of the statements it walks do."""

    def __init__(
        self,
        places: Live,
        ends: Set[Operation],
        out: Set[Operation] = frozenset(),
        live: Live = NOTHING,
    ) -> None:
        super().__init__(places, ends)
        self.out, self.live = out, live
        self.goes: dict[Operation, Live] = {}

    def statement(self, op: Operation, live: Live, jumps: Jumps) -> Live:
        if op not in self.out:
            found = super().statement(op, live, jumps)
        elif isinstance(op, c.ReturnOp):
            return self.expression(op.value, self.live)
        else:
            found = self.live
        if isinstance(op, c.GotoOp | c.BreakOp | c.ContinueOp):
            self.goes[op] = found
        return found


@dataclass(frozen=True, slots=True)
class Told:
    """What statements in a row are told, and what they do with it."""

    # The variables they use at all, those they may set, those they read before they set
    # them, and those they set on each way through.
    used: Live = NOTHING
    sets: Live = NOTHING
    asked: Live = NOTHING
    sure: Live = NOTHING
    # How many loops, choices and branches they hold, and what these cost in a function of
    # their own.
    held: int = 0
    cost: int = 0
    # The jumps out of them, and where these go.
    exits: tuple[Operation, ...] = ()
    ways: frozenset[str] = frozenset()

    def then(self, after: Told) -> Told:
        """These statements and those right after them."""
        return Told(
            self.used | after.used,
            self.sets | after.sets,
            self.asked | (after.asked - self.sure),
            self.sure | after.sure,
            self.held + after.held,
            self.cost + after.cost,
            self.exits + after.exits,
            self.ways | after.ways,
        )

    def returns(self, falls: bool) -> bool:
        """Whether each way through them returns from the function; `falls` is whether what
        stands after them may run."""
        return (
            bool(self.exits) and not falls and all(isinstance(op, c.ReturnOp) for op in self.exits)
        )

    def carries(self, falls: bool) -> bool:
        """Whether the ways out of them are to return from the function, with what is not
        one number."""
        one = len(self.ways) == 1 and not any(way.endswith(" x") for way in self.ways)
        return bool(self.ways) and falls and not one and self.returns(False)

    def told_apart(self, falls: bool) -> bool:
        """Whether a function can tell the ways out of them apart: one from going on, or all
        by what it returns itself."""
        return len(self.ways) <= 1 or self.returns(False)

    def saves(self, deep: int, falls: bool) -> int:
        """What taking them out of so many loops, choices and branches saves. A test of which
        way they went, and one jump there, stay behind."""
        test = 1 + deep if falls and self.exits else 0
        return deep * self.held + max(self.leaps - 1, 0) - test

    @property
    def leaps(self) -> int:
        """How many `goto` out of them there are, each a `return` in a function of its own."""
        return sum(isinstance(op, c.GotoOp) for op in self.exits)


class Parts:
    """Looks for the parts of one function. One that was `made` here has to stay worth a
    function without the part, so that none is left with a test and a call alone. `ends`
    are the calls that never come back."""

    def __init__(self, function: c.FuncOp, made: bool, ends: Set[Operation]) -> None:
        self.function = function
        self.ends = ends
        self.order = [
            op.results[0] for op in function.body.block.ops if isinstance(op, c.ParamOp | c.LocalOp)
        ]
        self.places = frozenset(self.order)
        self.apart = frozenset(place for place in self.order if stays(place))
        self.cleared = frozenset(place for place in self.apart if indexed(place))
        self.lives = Onward(frozenset(place for place in self.order if variable(place)), ends)
        self.most = sum(costs(op, 0)[1] for op in function.body.block.ops) - made * ALONE

    def best(self) -> list[Part]:
        """Of the parts that begin with one statement the one that saves the most, and of those
        that save as much the shortest, for each statement, the best of them first."""
        found: dict[Operation, Part] = {}
        try:
            self.lives.walked(list(self.function.body.block.ops))
            for part in (
                at for block in statement_blocks(self.function) for at in self.parts(block)
            ):
                before = found.setdefault(part.ops[0], part)
                found[part.ops[0]] = max(before, part, key=worth)
        except Unfollowed:
            return []
        return sorted(found.values(), key=worth, reverse=True)

    def parts(self, block: Block) -> Iterator[Part]:
        """The runs of statements of a block that could be functions."""
        deep = depth(block)
        ops = list(block.ops) if deep else []
        told = [self.told(op, deep) for op in ops]
        for first in range(len(ops)):
            yield from self.begun(ops[first:], told[first:], deep)

    def begun(self, ops: list[Operation], told: list[Told | None], deep: int) -> Iterator[Part]:
        """Those that begin with the first of these statements."""
        run = Told()
        for last, one in enumerate(told, 1):
            if one is None:
                return
            run = run.then(one)
            handed = run.asked | (run.used & self.apart)
            # What stands after them only adds to both.
            if len(handed) > HANDED or run.cost + deep * run.held > self.most:
                return
            part = self.part(ops[:last], run, handed, deep)
            if part is not None:
                yield part

    def told(self, statement: Operation, deep: int) -> Told | None:
        """What a statement is told and does; None for one that has to stay."""
        ops = list(statement.walk())
        if any(stuck(op, statement) for op in ops):
            return None
        ways = {op: way for op in ops if (way := way_out(op, statement)) is not None}
        used = self.places.intersection(value for op in ops for value in op.operands)
        sets = used.intersection(
            value for op in ops if not isinstance(op, c.ReadOp) for value in op.operands
        )
        # What is read after a statement is needed before it where some way through does not
        # set it.
        places = self.lives.places
        asked, onward = (
            Onward(places, self.ends, ways.keys(), live).walked([statement], live)
            for live in (NOTHING, places)
        )
        sure, spent = places - onward, costs(statement, deep)
        return Told(used, sets, asked, sure, *spent, tuple(ways), frozenset(ways.values()))

    def begins(self, place: SSAValue, ops: list[Operation]) -> bool:
        """Whether an array is used by these statements alone, the first of which to do so
        clears it, so that it can as well be theirs."""
        if place not in self.cleared:
            return False
        using = [op for op in ops if any(op.is_ancestor(use.operation) for use in place.uses)]
        held = all(any(op.is_ancestor(use.operation) for op in using) for use in place.uses)
        return held and clears(using[0], place)

    def read_after(self, last: Operation, run: Told, falls: bool) -> Live:
        """What is read after statements, wherever they go on."""
        after = self.lives.after[last] if falls else NOTHING
        return after.union(*(self.lives.goes.get(op, NOTHING) for op in run.exits))

    def part(self, ops: list[Operation], run: Told, handed: Live, deep: int) -> Part | None:
        """Statements in a row as a part, where they are told and tell little enough and
        that saves enough."""
        falls = goes_on(ops[-1], self.ends)
        if not run.told_apart(falls):
            return None
        set_here = run.sets & self.read_after(ops[-1], run, falls)
        handed |= {place for place in set_here if by_address(place) or place not in run.sure}
        # Best given back is one that need not be handed over as well.
        back = self.sorted(frozenset(place for place in set_here if not by_address(place)))
        given = min(back, key=lambda place: place in handed, default=None)
        if falls and run.exits:
            given = None
        pointed = frozenset(place for place in back if place is not given)
        handed |= pointed
        handed -= {place for place in handed if self.begins(place, ops)}
        carries = run.carries(falls)
        saved = 2 * run.saves(deep, falls) - len(handed) - carries - (given is not None)
        if saved < 2 * SAVED or run.cost - run.leaps < ALONE or len(handed) + carries > HANDED:
            return None
        if len(pointed) + carries > POINTED or any(read_beside(place, ops) for place in run.used):
            return None
        returns = self.gives(run, given, falls)
        return Part(
            ops, self.sorted(handed), given, pointed, saved, run.exits, falls, returns, carries
        )

    def gives(self, run: Told, given: SSAValue | None, falls: bool) -> Attribute:
        """The type of what a part gives back."""
        if given is not None:
            return c.held(given)
        if falls and run.exits:
            return c.BOOL
        return self.function.returns if run.returns(falls) else c.VoidType()

    def sorted(self, places: Live) -> list[SSAValue]:
        """Variables in the order the function declares them in."""
        return [place for place in self.order if place in places]


def goes_on(op: Operation, ends: Set[Operation]) -> bool:
    """Whether what stands after a statement may run once it is done."""
    if isinstance(op, c.WhileOp) and endless(op):
        return bool(jumps(op, c.BreakOp))
    return not away(op, ends)


def worth(part: Part) -> tuple[int, int]:
    return part.saved, -len(part.ops)


def costs(statement: Operation, deep: int) -> tuple[int, int]:
    """How many loops, choices and branches a statement holds, and what these cost where it
    begins a function, which stands in `deep` of them now."""
    found = [depth(block) for op in statement.walk() if nests(op) and (block := op.parent_block())]
    leaps = sum(isinstance(op, c.GotoOp) for op in statement.walk())
    return len(found), sum(found) + len(found) * (1 - deep) + leaps


def is_table(place: SSAValue) -> bool:
    return isinstance(place.owner, c.LocalOp) and place.owner.constant is not None


def read_beside(place: SSAValue, ops: list[Operation]) -> bool:
    """Whether a variable is a table that more than these statements read."""
    inside = {op for statement in ops for op in statement.walk()}
    return is_table(place) and any(use.operation not in inside for use in place.uses)


def cleared_by(use: Use) -> int:
    """How many bytes from the start of an array a call sets that is handed the array, by a
    use of its address."""
    call = use.operation
    while isinstance(call, c.CastOp) and call.result.uses.get_length() == 1:
        use = next(iter(call.result.uses))
        call = use.operation
    if not isinstance(call, c.CallOp) or call.callee is None or use.index:
        return 0
    return (number(call.arguments[2]) or 0) if call.callee.data == "memset" else 0


def indexed(place: SSAValue) -> bool:
    """Whether an array is only ever indexed or cleared, so that nothing keeps its address."""
    return is_array(place) and all(
        isinstance(op := use.operation, c.ReadOp)
        and all(
            (isinstance(at.operation, c.SubscriptOp) and not at.index) or cleared_by(at)
            for at in op.result.uses
        )
        for use in place.uses
    )


def clears(statement: Operation, place: SSAValue) -> bool:
    """Whether all a statement does is to set the whole of an array."""
    if not isinstance(statement, c.ExprOp) or not isinstance(
        expression(statement.regions[0]), c.CallOp
    ):
        return False
    reads = [use.operation for use in place.uses if statement.is_ancestor(use.operation)]
    kind = c.held(place)
    assert isinstance(kind, c.ArrayType)
    size = kind.count.data * (size_of(kind.element) or 0)
    return len(reads) == 1 and any(cleared_by(use) >= size > 0 for use in reads[0].results[0].uses)


def stays(place: SSAValue) -> bool:
    """Whether a variable has to stay in the function it is in, whoever uses it: an array,
    or one whose address may be kept somewhere."""
    return not variable(place) and not is_table(place)


def by_address(place: SSAValue) -> bool:
    """Whether a variable that is handed over is handed by where it is. A structure is as
    well, which would be copied there and back."""
    return stays(place) or isinstance(c.bare(c.held(place)), c.StructType)


class Maker(TreeBuilder):
    """Makes a function of a part, and a call of it where the part was."""

    def __init__(self, part: Part) -> None:
        super().__init__()
        self.part = part
        self.ops = [op for statement in part.ops for op in statement.walk()]
        self.inside = set(self.ops)

    def made(self) -> tuple[c.FuncOp, c.CallOp]:
        part, first = self.part, self.part.ops[0]
        block = first.parent_block()
        assert block is not None
        region = self.expressed(self.called)
        block.insert_ops_before(self.instead(region), first)
        # In the order they are first used in, which is the order they are declared in.
        used = dict.fromkeys(value for op in self.ops for value in op.operands)
        inner = {place: self.parameter(place) for place in part.handed}
        for place in used:
            if place not in inner and isinstance(place.owner, c.ParamOp | c.LocalOp):
                inner[place] = self.own(place)
        for statement in part.ops:
            statement.detach()
            self.emit(statement)
        self.jumps_back(None if part.given is None else inner[part.given])
        properties = {"sym_name": StringAttr(""), "returns": part.returns}
        function = c.FuncOp(properties=properties, regions=[Region(self.statements)])
        return function, next(op for op in region.walk() if isinstance(op, c.CallOp))

    def jumps_back(self, given: SSAValue | None) -> None:
        """Have what goes elsewhere return to the caller, which then does so, as what goes on
        does."""
        for op in self.part.exits:
            if self.part.tells or not isinstance(op, c.ReturnOp):
                Rewriter.replace_op(op, self.answer(True, given))
        if self.part.falls:
            self.emit(self.answer(False, given))
        last = self.statements.last_op
        if isinstance(last, c.ReturnOp) and not last.value.blocks:
            Rewriter.erase_op(last)

    def answer(self, left: bool, given: SSAValue | None) -> c.ReturnOp:
        """Give the caller the variable it goes on with, or whether the work went elsewhere."""
        if given is not None:
            return c.ReturnOp(regions=[self.expressed(lambda: self.read(given))])
        if not self.part.tells:
            return c.ReturnOp(regions=[Region()])
        made = c.ConstOp(properties={"value": IntAttr(left)}, result_types=[c.BOOL])
        return c.ReturnOp(regions=[self.expressed(lambda: self.add(made))])

    def instead(self, call: Region) -> list[Operation]:
        """What stands where the work was: the call, and what its jumps did."""
        part = self.part
        if not part.exits:
            return [c.ExprOp(regions=[call])]
        way = part.exits[0]
        if isinstance(way, c.ReturnOp) and not part.falls and part.returns != c.VoidType():
            return [c.ReturnOp(regions=[call])]
        way = way.clone()
        if part.falls:
            return [c.IfOp(regions=[call, Region(Block([way])), Region(Block())])]
        return [c.ExprOp(regions=[call]), way]

    def called(self) -> SSAValue:
        """The call, set to the variable that is given back."""
        handed = [
            self.address(place) if self.far(place) and not is_array(place) else self.read(place)
            for place in self.part.handed
        ]
        properties = {"callee": StringAttr("")}
        call = c.CallOp(operands=[handed], properties=properties, result_types=[self.part.returns])
        value = self.add(call)
        return value if self.part.given is None else self.assignment(self.part.given, value)

    def far(self, place: SSAValue) -> bool:
        """Whether the part is told where a variable is, and not what it holds."""
        return by_address(place) or place in self.part.pointed

    def parameter(self, place: SSAValue) -> SSAValue:
        """A parameter that is what the part has as `place`, or holds where that is."""
        kind = c.held(place)
        if isinstance(kind, c.ArrayType):
            kind = c.PointerType(kind.element)
        elif self.far(place):
            kind = c.PointerType(kind)
        properties = {"sym_name": cast(c.ParamOp | c.LocalOp, place.owner).sym_name}
        param = c.ParamOp(properties=properties, result_types=[c.LValueType(kind)])
        self.emit(param)
        if self.far(place):
            for use in [use for use in place.uses if use.operation in self.inside]:
                self.reached(use, param.result)
        else:
            self.moved(place, param.result)
        return param.result

    def moved(self, place: SSAValue, to: SSAValue) -> None:
        """Have the part use a variable of the function that is made in place of `place`."""
        place.replace_uses_with_if(to, lambda use: use.operation in self.inside)

    def reached(self, use: Use, pointer: SSAValue) -> None:
        """Have what uses a variable of the calling function reach it through `pointer`."""
        op, block = use.operation, use.operation.parent_block()
        assert block is not None
        whole = isinstance(op, c.AddrOp) or is_array(op.operands[use.index])

        def through() -> SSAValue:
            return self.read(pointer) if whole else self.deref(self.read(pointer))

        made, value = self.built(through)
        ops = list(made.ops)
        for new in ops:
            new.detach()
        block.insert_ops_before(ops, op)
        if not whole:
            op.operands[use.index] = value
            return
        if value.type != op.results[0].type:
            shaped = c.CastOp(operands=[value], result_types=[op.results[0].type])
            block.insert_op_before(shaped, op)
            value = shaped.result
        op.results[0].replace_all_uses_with(value)
        Rewriter.erase_op(op)

    def own(self, place: SSAValue) -> SSAValue:
        """A variable of the function that is made: a table that only the part reads as it is,
        or a new one for a variable whose value does not come from outside."""
        local = cast(c.ParamOp | c.LocalOp, place.owner)
        if is_table(place):
            local.detach()
        else:
            properties = {"sym_name": local.sym_name}
            local = c.LocalOp(properties=properties, regions=[Region()], result_types=[place.type])
            self.moved(place, local.result)
        self.emit(local)
        return local.results[0]


def result_of(function: c.FuncOp) -> SSAValue:
    """The variable of a function that its parts set to what it is to return."""
    places = {
        op.sym_name.data: op.results[0]
        for op in function.body.block.ops
        if isinstance(op, c.ParamOp | c.LocalOp)
    }
    for name in chain([RESULT], (f"{RESULT}_{nth}" for nth in count(1))):
        if name not in places:
            break
        if c.held(places[name]) == function.returns:
            return places[name]
    return declared(function, name, function.returns)


def converted(value: SSAValue, build: TreeBuilder, place: SSAValue) -> SSAValue:
    """A value as `place` holds it, which a `return` would convert by itself."""
    kinds = value.type, c.held(place)
    if kinds[0] == kinds[1]:
        return value
    made = c.CastOp(operands=[value], result_types=[kinds[1]])
    if not any(isinstance(c.bare(kind), c.PointerType) for kind in kinds):
        made.properties["implicit"] = IntAttr(1)
    return build.add(made)


def carried(part: Part, function: c.FuncOp) -> Part:
    """A part that sets a variable to what is to be returned, and then returns that."""
    place, exits = result_of(function), []
    for op in part.exits:
        assert isinstance(op, c.ReturnOp)
        given = c.expression_of(op.value)
        assert given is not None
        if isinstance(given.owner, c.ReadOp) and given.owner.place is place:
            exits.append(op)
            continue
        build, end = TreeBuilder(), given.owner.parent_block()
        assert end is not None and end.last_op is not None
        Rewriter.erase_op(end.last_op)
        build.expressions = end
        end.add_op(c.YieldOp(operands=[build.assignment(place, converted(given, build, place))]))
        setting = c.ExprOp(regions=[Region()])
        op.value.move_blocks(setting.value)
        ret = c.ReturnOp(regions=[build.expressed(partial(build.read, place))])
        Rewriter.replace_op(op, [setting, ret])
        exits.append(ret)
    handed = [other for other in part.handed if other is not place]
    pointed = part.pointed | {place}
    return replace(part, handed=[*handed, place], pointed=pointed, exits=tuple(exits))


def is_array(place: SSAValue) -> bool:
    return isinstance(place.type, c.LValueType) and isinstance(c.held(place), c.ArrayType)


def taken_out(part: Part, holder: c.FuncOp, ends: Set[Operation]) -> tuple[c.FuncOp, c.CallOp]:
    """Make a function of a part of `holder`, which gives back what each way through it sets
    last, and put a call of it where the part was."""
    block = part.ops[0].parent_block()
    assert block is not None
    part = carried(part, holder) if part.carries else part
    function, call = Maker(part).made()
    fold(block)
    for op in [op for op in function.walk() if isinstance(op, c.ReturnOp)]:
        returned(op, function.returns, ends)
    for op in list(function.walk(region_first=True)):
        if isinstance(op, c.IfOp):
            hoisted(op, ends)
    return function, call


def in_order(
    function: c.FuncOp, calls: dict[Operation, c.FuncOp]
) -> Iterator[tuple[c.CallOp, c.FuncOp]]:
    """The functions taken out of one, each after those it calls itself, in the order they
    are called."""
    for op in function.walk():
        if isinstance(op, c.CallOp) and op in calls:
            yield from in_order(calls[op], calls)
            yield op, calls[op]


def names(function: c.FuncOp, program: ProgramDB) -> Iterator[str]:
    """Names for what is taken out of a function that nothing in the program has."""
    for nth in count(1):
        name = f"{function.sym_name.data}_part_{nth}"
        if not (program.function_named(name) or program.symbol_named(name)):
            yield name


def split(function: c.FuncOp, ends: Set[Operation], first: int = 0) -> dict[Operation, c.FuncOp]:
    """Take the parts out of a function, and out of what is made of them, the best of them
    each time but for the `first`: gives the functions made, by the calls of them."""
    calls: dict[Operation, c.FuncOp] = {}
    waiting = [function]
    while waiting:
        looked = waiting.pop()
        parts = Parts(looked, looked is not function, ends).best()
        if parts:
            made, call = taken_out(parts[0 if calls else first], looked, ends)
            calls[call] = made
            waiting += [made, looked]
    return calls


def left(function: c.FuncOp, ends: Set[Operation], first: int) -> int:
    """What a function and its parts cost, where the `first` best is taken out before all
    others. Each part costs what taking one out has to save."""
    tried = function.clone()
    pairs = zip(function.walk(), tried.walk(), strict=True)
    made = split(tried, {new for old, new in pairs if old in ends}, first)
    whole = (op for each in (tried, *made.values()) for op in each.body.block.ops)
    return sum(costs(op, 0)[1] for op in whole) + SAVED * len(made)


def first_part(function: c.FuncOp, ends: Set[Operation]) -> int:
    """Which part to take out first, for the least to be left in the end: the one that saves
    the most now may keep a deeper one from being worth it."""
    tries = range(min(len(Parts(function, False, ends).best()), TRIED))
    return min(tries, key=lambda first: left(function, ends, first)) if len(tries) > 1 else 0


@register_pass
class Split:
    """Takes the deep parts of a function out of it, each to be a function of its own that is
    called where the part stood. The functions made come after the one they are called by, in
    the order they are to be written: each after those it calls."""

    name = "cs_parts"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        program = context.analysis.program
        function = next(op for op in module.ops if isinstance(op, c.FuncOp))
        ends = last_calls(module, program)
        parts = in_order(function, split(function, ends, first_part(function, ends)))
        for (call, made), name in list(zip(parts, names(function, program), strict=False)):
            call.properties["callee"] = StringAttr(name)
            made.properties["sym_name"] = StringAttr(name)
            module.body.block.add_op(made)
