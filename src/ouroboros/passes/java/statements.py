"""The front end for Java source: a method's tree, as the loader keeps it, made into the syntax
tree of C's family.

The statements are here and the expressions in `expressions.py`. A statement stays what it
is in the source, but for those the shared tree has no operation for. A `for` is a `while`
with its step last, one over an array or a list counts or asks its iterator, and a jump out of
more than one statement goes to a label further down: the passes that every language of the
family shares know these, and write them as a person would. What is not read is refused by
name.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from xdsl.dialects.builtin import ArrayAttr, IntAttr, ModuleOp, StringAttr
from xdsl.ir import Block, Region, SSAValue

from ouroboros.analysis.session import Analysis
from ouroboros.core.interfaces import MachineModel
from ouroboros.core.registry import PluginError, register_frontend
from ouroboros.dialects import clike
from ouroboros.loaders.java_source import inside
from ouroboros.loaders.javac import Node
from ouroboros.passes.java.convert import INT
from ouroboros.passes.java.expressions import Expressions, plain, type_of

LOOPS = frozenset({"FOR_LOOP", "ENHANCED_FOR_LOOP", "WHILE_LOOP", "DO_WHILE_LOOP"})


class Statements(Expressions):
    """Makes the tree of one method."""

    def __init__(self) -> None:
        super().__init__()
        # Where `continue` goes in each loop around, innermost last, and by the loop's label.
        self.turns: list[str] = []
        self.turn_of: dict[str, str] = {}
        # The label of the turns of the loop that comes next, where the source names that loop.
        self.coming = ""
        # Where `break` with a label goes.
        self.after: dict[str, str] = {}
        self.jumped: set[str] = set()
        self.named: set[str] = set()

    def method(self, tree: Node) -> clike.FuncOp:
        for one in tree["parameters"]:
            properties = {"sym_name": StringAttr(one["name"])}
            kind = clike.LValueType(type_of(one["typed"]))
            made = clike.ParamOp(properties=properties, result_types=[kind])
            self.params.append(made)
            self.places[one["local"]] = made.result
        self.returns = type_of(tree["gives"])
        body = self.collected(lambda: self.statement(tree["body"]))
        statements = list(body.ops)
        for op in statements:
            op.detach()
        whole = Block([*self.params, *self.declared, *statements])
        return clike.FuncOp(
            properties={"sym_name": StringAttr(tree["name"]), "returns": self.returns},
            regions=[Region(whole)],
        )

    def statement(self, node: Node) -> None:
        made = getattr(self, f"s_{node['kind'].lower()}", None)
        if made is None:
            raise PluginError(f"{spoken(node)} in Java source is not read yet")
        made(node)

    def body(self, node: Node | None) -> Region:
        return Region(self.collected(lambda: self.statement(node) if node else None))

    def s_block(self, node: Node) -> None:
        for one in node["statements"]:
            self.statement(one)

    def s_empty_statement(self, _: Node) -> None:
        pass

    def s_expression_statement(self, node: Node) -> None:
        self.compute(lambda: self.expression(node["expression"]))

    def s_variable(self, node: Node) -> None:
        kind = type_of(node["typed"])
        place = self.declare(node["name"], kind)
        self.places[node["local"]] = place
        if "initializer" in node:
            self.set(place, lambda: self.taken(node["initializer"], kind))

    def set(self, place: SSAValue, value: Callable[[], SSAValue]) -> None:
        self.compute(lambda: self.assignment(place, value()))

    def s_return(self, node: Node) -> None:
        held = node.get("expression")
        value = self.expressed(lambda: self.taken(held, self.returns)) if held else Region()
        self.emit(clike.ReturnOp(regions=[value]))

    def s_throw(self, node: Node) -> None:
        value = self.expressed(lambda: self.expression(node["expression"]))
        self.emit(clike.ThrowOp(regions=[value]))

    def condition(self, node: Node) -> Region:
        return self.expressed(lambda: self.taken(node, clike.BOOL))

    def s_if(self, node: Node) -> None:
        # First the test, which may declare what the arms read.
        test = self.condition(node["condition"])
        arms = self.body(node["thenStatement"]), self.body(node.get("elseStatement"))
        self.emit(clike.IfOp(regions=[test, *arms]))

    # Jumps

    def label(self, wanted: str) -> str:
        """A name for a label that no other of the method has."""
        name, count = wanted, 1
        while name in self.named:
            count += 1
            name = f"{wanted}_{count}"
        self.named.add(name)
        return name

    def jump(self, label: str) -> None:
        self.jumped.add(label)
        self.emit(clike.GotoOp(properties={"label": StringAttr(label)}, regions=[Region()]))

    def landing(self, label: str) -> None:
        """Where the jumps to a label go, if there are any."""
        if label in self.jumped:
            self.emit(clike.LabelOp(properties={"label": StringAttr(label)}))

    def s_labeled_statement(self, node: Node) -> None:
        name, held = node["label"], node["statement"]
        after = self.label(name)
        self.after[name] = after
        if held["kind"] in LOOPS:
            self.coming = self.label(f"next_{name}")
            self.turn_of[name] = self.coming
        self.statement(held)
        self.landing(after)

    def s_break(self, node: Node) -> None:
        name = node.get("label")
        self.jump(self.after[name]) if name else self.emit(clike.BreakOp())

    def s_continue(self, node: Node) -> None:
        name = node.get("label")
        self.jump(self.turn_of[name] if name else self.turns[-1])

    # Loops

    def turn(
        self,
        node: Node,
        first: Callable[[], object] = lambda: None,
        last: Callable[[], object] = lambda: None,
    ) -> Region:
        """One turn of a loop: `first`, its body, and `last`, where `continue` goes."""
        end, self.coming = self.coming or self.label("next"), ""
        self.turns.append(end)

        def build() -> None:
            first()
            self.statement(node)
            self.landing(end)
            last()

        made = Region(self.collected(build))
        self.turns.pop()
        return made

    def s_while_loop(self, node: Node) -> None:
        test = self.condition(node["condition"])
        self.emit(clike.WhileOp(regions=[test, self.turn(node["statement"])]))

    def s_do_while_loop(self, node: Node) -> None:
        body = self.turn(node["statement"])
        self.emit(clike.DoOp(regions=[body, self.condition(node["condition"])]))

    def s_for_loop(self, node: Node) -> None:
        for one in node["initializer"]:
            self.statement(one)
        test = node.get("condition")
        asked = self.condition(test) if test else self.expressed(lambda: self.const(1, 1))
        steps = {"statements": node["update"]}
        body = self.turn(node["statement"], last=lambda: self.s_block(steps))
        self.emit(clike.WhileOp(regions=[asked, body]))

    def s_enhanced_for_loop(self, node: Node) -> None:
        if not node["each"]:
            raise PluginError("what a loop goes through is not known")
        over = plain(node["expression"])
        self.through(node, over) if over["typed"].endswith("[]") else self.asked(node, over)

    def each(self, node: Node, value: Callable[[], SSAValue]) -> Callable[[], None]:
        """What sets the variable of a loop to the next it goes through."""
        variable = node["variable"]
        kind, given = type_of(variable["typed"]), type_of(node["each"])
        place = self.declare(variable["name"], kind)
        self.places[variable["local"]] = place
        return lambda: self.set(place, lambda: self.converted(value(), given, kind))

    def steady(self, over: Node, body: Node) -> SSAValue | None:
        """The variable an array is in, where the loop over it does not put another there."""
        sets = (one["variable"] for one in inside(body) if one["kind"] == "ASSIGNMENT")
        if "local" not in over or any(one.get("local") == over["local"] for one in sets):
            return None
        return self.places[over["local"]]

    def through(self, node: Node, over: Node) -> None:
        """A loop over an array, by the numbers of its elements."""
        array = self.steady(over, node["statement"])
        if array is None:
            array = self.fresh(type_of(over["typed"]))
            self.set(array, lambda: self.expression(over))
        held, index = array, self.fresh(INT)
        self.set(index, lambda: self.const(0, 32, True))
        first = self.each(
            node, lambda: self.thrown(self.read(self.element(self.read(held), self.read(index))))
        )

        def last() -> None:
            step = {"op": StringAttr("+"), "post": IntAttr(1)}
            made = clike.StepOp(operands=[index], properties=step, result_types=[INT])
            self.compute(lambda: self.add(made))

        test = self.expressed(
            lambda: self.binary("<", self.read(index), self.length(self.read(held)), clike.BOOL)
        )
        self.emit(clike.WhileOp(regions=[test, self.turn(node["statement"], first, last)]))

    def asked(self, node: Node, over: Node) -> None:
        """A loop over anything else, by asking its iterator."""
        given = type_of(node["each"])
        kind = type_of(f"java.util.Iterator<{node['each']}>")
        iterator = self.fresh(kind)
        self.set(iterator, lambda: self.asks(self.expression(over), "iterator", [], kind))
        first = self.each(node, lambda: self.asks(self.read(iterator), "next", [], given))
        test = self.expressed(lambda: self.asks(self.read(iterator), "hasNext", [], clike.BOOL))
        self.emit(clike.WhileOp(regions=[test, self.turn(node["statement"], first)]))

    # `switch`

    def s_switch(self, node: Node) -> None:
        cases = [Case(one) for one in node["cases"]]
        blocks = [self.collected(lambda one=one: self.case(one)) for one in cases]
        cases, blocks = self.default_last(cases, blocks)
        numbers = self.numbers_of(cases)
        values, regions = self.arms(cases, blocks, numbers)
        value = self.expressed(lambda: self.chosen_by(node["expression"], cases, numbers))
        properties = {"values": ArrayAttr(values)}
        default = blocks[-1] if cases and cases[-1].default else Block()
        self.emit(clike.SwitchOp(properties=properties, regions=[value, Region(default), regions]))

    @staticmethod
    def arms(
        cases: list[Case], blocks: list[Block], numbers: dict[int, int]
    ) -> tuple[list[IntAttr], list[Region]]:
        """The numbers a `switch` tells apart, and what is done for each."""
        values: list[IntAttr] = []
        regions: list[Region] = []
        for case, block in zip(cases, blocks, strict=True):
            if case.default:
                continue
            # Of several values for one case, all but the last go on into the next.
            for at, label in enumerate(case.labels):
                values.append(IntAttr(numbers[id(label)]))
                last = at == len(case.labels) - 1
                regions.append(Region(block if last else Block()))
        return values, regions

    def case(self, case: Case) -> None:
        for one in case.statements:
            self.statement(one)
        if case.rule and not ends(self.statements):
            self.emit(clike.BreakOp())

    @staticmethod
    def default_last(cases: list[Case], blocks: list[Block]) -> tuple[list[Case], list[Block]]:
        """The cases with `default` after all others, where that changes nothing."""
        at = next((index for index, case in enumerate(cases) if case.default), None)
        if at is None or at == len(cases) - 1:
            return cases, blocks
        if not ends(blocks[at]) or (at and not ends(blocks[at - 1])):
            raise PluginError("a `default` that goes on into the next case is not read yet")
        if not ends(blocks[-1]):
            blocks[-1].add_op(clike.BreakOp())
        order = [*(index for index in range(len(cases)) if index != at), at]
        return [cases[index] for index in order], [blocks[index] for index in order]

    @staticmethod
    def numbers_of(cases: list[Case]) -> dict[int, int]:
        """The number of each label: its own, or its place among those that are none."""
        labels = [label for case in cases for label in case.labels]
        own = [constant(label) for label in labels]
        whole = [value for value in own if isinstance(value, int)]
        given = whole if len(whole) == len(own) else range(len(own))
        return {id(label): value for label, value in zip(labels, given, strict=True)}

    def chosen_by(self, node: Node, cases: list[Case], numbers: dict[int, int]) -> SSAValue:
        """What a `switch` goes by: a number, or the place among the labels of the one that is
        equal to a text or to a constant of an `enum`."""
        labels = [label for case in cases for label in case.labels]
        if all(isinstance(constant(label), int) for label in labels):
            return self.taken(node, INT)
        kind = type_of(plain(node)["typed"])
        place = self.fresh(kind)
        self.set(place, lambda: self.expression(node))
        made = self.const(-1, 32, True)
        for label in reversed(labels):
            is_it = self.asks(self.read(place), "equals", [self.expression(label)], clike.BOOL)
            number = self.const(numbers[id(label)], 32, True)
            made = self.add(clike.SelectOp(operands=[is_it, number, made], result_types=[INT]))
        return made


class Case:
    """One case of a `switch`: the values it is for, and what it does."""

    def __init__(self, node: Node) -> None:
        if "guard" in node:
            raise PluginError("a case with `when` in Java source is not read yet")
        kinds = {label["kind"] for label in node["labels"]}
        if not kinds <= {"CONSTANT_CASE_LABEL", "DEFAULT_CASE_LABEL"}:
            raise PluginError("a case for a pattern in Java source is not read yet")
        self.labels = [plain(one) for one in node["expressions"]]
        if any(label["kind"] == "NULL_LITERAL" for label in self.labels):
            raise PluginError("a case for `null` in Java source is not read yet")
        self.default = "DEFAULT_CASE_LABEL" in kinds or not kinds
        self.rule = node["caseKind"] == "RULE"
        self.statements: list[Node] = [node["body"]] if self.rule else node["statements"]


def constant(label: Node) -> object:
    """The value of a constant that a case is for; None for one that is worked out."""
    if label["kind"] == "UNARY_MINUS":
        value = constant(plain(label["expression"]))
        return -value if isinstance(value, int) else None
    return label.get("constant", label.get("value"))


def ends(block: Block) -> bool:
    """Whether nothing after a block runs."""
    return isinstance(block.last_op, clike.Leave)


def spoken(node: Node) -> str:
    """A kind of node in words: `LAMBDA_EXPRESSION` is a `lambda expression`."""
    return f"a `{node['kind'].lower().replace('_', ' ')}`"


@register_frontend
class JavaSource:
    """Java source, whose methods come as trees and need no raising."""

    name = "java"
    gives = "java"
    model = MachineModel(
        values="named variables, one set a call",
        memory="typed objects on a collected heap, reached by reference; no addresses",
        concurrency="threads that share the heap; every object has a monitor to lock",
    )
    passes: tuple[str, ...] = ()
    emitter = "java"

    def lift(self, analysis: Analysis, entry: int) -> ModuleOp:
        program = analysis.program
        ((start, stop),) = program.spans(entry)
        tree = json.loads(program.read(start, stop - start))
        return ModuleOp([Statements().method(tree)])
