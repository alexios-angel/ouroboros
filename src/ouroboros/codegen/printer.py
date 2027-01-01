"""Prints a function's IR as text in a C-like language: what C and Rust share.

`Printer` decides what is written where; a subclass (`c_printer`, `rust_printer`)
says how its language spells a type, a cast, a test or a loop. What the values a
statement needs are written as is in `expression_printer.py`.

Values a loop carries and values a branch hands back are variables, assigned at the
end of each turn or arm; the `merge` pass has already said which of them are the same.

A function whose control flow was not structured is printed block by block,
in whatever way the language has of jumping between blocks.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Sequence

from xdsl.dialects import cf, func, scf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.codegen.expression_printer import ExpressionPrinter, Pointer, is_poison
from ouroboros.codegen.spelling import INDENT, LOOSEST, UNARY, UNDEFINED
from ouroboros.core.text import Length
from ouroboros.dialects.pcode import BranchIndOp, ReturnOp, StoreOp, constant, fits
from ouroboros.passes.context import FunctionContext, ops_of
from ouroboros.passes.graph.edges import bits_of, identity_loop
from ouroboros.passes.pcode.statements import CALLS, fork_sides, real_places

_ENDS_A_BODY = fits(scf.YieldOp, scf.ConditionOp, func.ReturnOp)


class Printer(ExpressionPrinter):
    """Walks one function's IR and writes it out. A subclass says how its language spells things."""

    # Whether `x++` and a `for` with a start, a test and a step exist.
    increments: bool
    counted_loops: bool
    # The line that opens a loop with no test, and one that tests after it works.
    forever: str
    open_do: str

    def settle(self) -> None:
        """What is left to do to the lines and the declarations once all is printed."""

    @abstractmethod
    def open_if(self, test: str) -> str: ...

    @abstractmethod
    def break_if(self, test: str) -> str: ...

    @abstractmethod
    def open_while(self, test: str) -> str: ...

    @abstractmethod
    def close_do(self, test: str) -> list[str]:
        """The lines that end a loop which tests after it works."""

    @abstractmethod
    def computed_jump(self, text: str) -> str:
        """A jump to an address worked out as the program runs."""

    @abstractmethod
    def parameter(self, kind: str, name: str) -> str: ...

    @abstractmethod
    def heading(self, returned: str | None, name: str, parameters: list[str]) -> list[str]:
        """The lines that open the function."""

    @abstractmethod
    def declaration(self, name: str, declared: str) -> str:
        """The line that declares a local variable."""

    @abstractmethod
    def switch(self, op: scf.IndexSwitchOp) -> None:
        """Print a choice among numbered cases."""

    @abstractmethod
    def jump(self, op: Operation) -> None:
        """Print a branch between blocks of a function that was not structured."""

    @abstractmethod
    def blocks(self, region: Region) -> None:
        """Print a region of several blocks that branch to each other."""

    @abstractmethod
    def structures(self) -> list[str]:
        """The declarations of the structures this function's parameters point at."""

    def __init__(self, module: ModuleOp, context: FunctionContext) -> None:
        super().__init__(module, context)
        self.labels: dict[Block, str] = {}
        self.lines: list[str] = []
        self.length = Length()
        self.depth = 1

    # Statements

    def line(self, text: str) -> None:
        self.lines.append(self.length.of(INDENT * self.depth + text))

    def assign(self, name: str, text: str) -> None:
        """Write `name = text;`, as `name += x;` or `name++;` where that is what it is."""
        for symbol in ("+", "-", "*", "&", "|", "^", "<<", ">>"):
            lead = f"{name} {symbol} "
            if not text.startswith(lead):
                continue
            rest = text[len(lead) :]
            # Only `+` may swallow a longer tail: a + b - c is a + (b - c).
            # A sum of floating-point numbers is rounded at each step, so it may not.
            simple = " " not in rest or (rest[0] == "(" and rest.find(")") == len(rest) - 1)
            longer = symbol == "+" and name not in self.real_names
            if not simple and (not longer or any(c in rest for c in "*/%&|^<>?")):
                continue
            if rest == "1" and symbol in "+-" and self.increments:
                self.line(f"{name}{symbol}{symbol};")
            else:
                self.line(f"{name} {symbol}= {rest};")
            return
        self.line(f"{name} = {text};")

    def copies(self, pairs: Sequence[tuple[SSAValue, SSAValue]]) -> None:
        """Assign each target its source, all at once as far as anyone can tell."""
        pending: list[tuple[str, str, SSAValue]] = []
        for target, source in pairs:
            if is_poison(source):
                continue
            name = self.variable(target)
            known = constant(source)
            if known is not None and self.is_signed(target):
                text = self.literal(known, bits_of(source), signed=True)
            elif self.is_real(target):
                text = self.real(source, LOOSEST)
            else:
                text = self.bare(self.wrap(source, LOOSEST), bits_of(target))
            if text != name:
                pending.append((name, text, source))
        last: list[str] = []
        while pending:
            for index, (name, text, _source) in enumerate(pending):
                others = pending[:index] + pending[index + 1 :]
                if not any(self.mentions(other, name) for _, other, _ in others):
                    self.assign(name, text)
                    del pending[index]
                    break
            else:
                # Every target is still read by another copy: park one source.
                name, text, source = pending.pop(0)
                parked = self.fresh(bits_of(source), real=self.is_real(source))
                self.line(f"{parked} = {text};")
                last.append(f"{name} = {parked};")
        for text in last:
            self.line(text)

    @staticmethod
    def mentions(text: str, name: str) -> bool:
        at = text.find(name)
        while at >= 0:
            before = text[at - 1] if at else " "
            after = text[at + len(name)] if at + len(name) < len(text) else " "
            if not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_"):
                return True
            at = text.find(name, at + 1)
        return False

    def kept(self, op: Operation) -> None:
        """Assign what `op` works out to its variable, when it has one of its own."""
        if op.results and op.results[0] not in self.inline and op.results[0].uses:
            text = self.fitted(op, self.written(op)[0])
            self.assign(self.variable(op.results[0]), text)

    def fitted(self, op: Operation, text: str) -> str:
        """`text`, which works out the result of `op`, as the kind of number the variable
        it is kept in holds."""
        bits = bits_of(op.results[0])
        if isinstance(text, Pointer):
            text = self.cast(self.kind(bits), text)[0]
        wanted, given = self.is_real(op.results[0]), self.gives_real(op)
        if wanted == given:
            return text if wanted else self.bare(text, bits)
        convert = self.from_bits if wanted else self.to_bits
        return convert(text, bits)

    def bare(self, text: str, bits: int) -> str:
        """`text` without the cast to a number of `bits` bits that what it is written to
        makes anyway."""
        lead = f"({self.kind(bits)})("
        if not text.startswith(lead) or text[-1] != ")":
            return text
        inner = text[len(lead) : -1]
        depth = 0
        for char in inner:
            depth += (char == "(") - (char == ")")
            if depth < 0:
                return text
        return inner

    def statement(self, op: Operation) -> None:
        if not self.is_statement(op):
            self.kept(op)  # most operations, and none of the classes asked about below
        elif isinstance(op, StoreOp):
            real, bits = self.stores_real(op), bits_of(op.value)
            target, _ = self.place(op.address, bits, real)
            text = self.read(op.value, real)
            self.line(f"{target} = {text if real else self.bare(text, bits)};")
        elif isinstance(op, CALLS):
            used = [result for result in op.results if result.uses]
            if used:
                self.line(f"{self.variable(used[0])} = {self.fitted(op, self.call(op))};")
                for extra in used[1:]:
                    self.line(f"{self.variable(extra)} = {UNDEFINED};")
            else:
                self.line(f"{self.call(op)};")
        elif isinstance(op, ReturnOp):
            if not op.values:
                self.line(self.leave())
            elif not is_poison(op.values[0]):
                value, real = op.values[0], op.returns_real is not None
                text = self.read(value, real)
                self.line(f"return {text if real else self.bare(text, bits_of(value))};")
        elif isinstance(op, scf.IfOp):
            self.branch(op)
        elif isinstance(op, scf.IndexSwitchOp):
            self.switch(op)
        elif isinstance(op, scf.WhileOp):
            self.loop(op)
        elif isinstance(op, BranchIndOp):
            self.line(self.computed_jump(self.wrap(op.target, UNARY)))
        elif isinstance(op, cf.BranchOp | cf.ConditionalBranchOp | cf.SwitchOp):
            self.jump(op)
        else:
            self.kept(op)

    def body(self, block: Block, results: Sequence[SSAValue] = ()) -> None:
        """Print a block, then hand its yielded values to `results`."""
        for op in block.ops:
            if not _ENDS_A_BODY(type(op)):
                self.statement(op)
            elif isinstance(op, scf.YieldOp):
                self.copies([(r, v) for r, v in zip(results, op.operands, strict=True) if r.uses])

    def nested(self, region: Region, results: Sequence[SSAValue] = ()) -> list[str]:
        """The lines of a region printed one level in."""
        outer, self.lines = self.lines, []
        self.depth += 1
        block = region.blocks.first
        assert block is not None
        if block.next_block is None:
            self.body(block, results)
        else:
            self.blocks(region)
        self.depth -= 1
        inner, self.lines = self.lines, outer
        return inner

    def branch(self, op: scf.IfOp) -> None:
        then = self.nested(op.true_region, op.results)
        otherwise = self.nested(op.false_region, op.results)
        if not then and not otherwise:
            return
        sides = self.fork_sides(op.cond)
        if sides is not None:
            # After a fork the same code runs twice; the test tells which copy this is.
            indent = INDENT * (self.depth + 1)
            then = [f"{indent}/* in the {sides[0]} process */", *then]
            otherwise = [f"{indent}/* in the {sides[1]} process */", *otherwise]
        negate = not then
        if negate:
            then, otherwise = otherwise, []
        self.line(self.open_if(self.condition(op.cond, negate)[0]))
        self.lines += then
        if otherwise:
            self.line("} else {")
            self.lines += otherwise
        self.line("}")

    def fork_sides(self, cond: SSAValue) -> tuple[str, str] | None:
        return fork_sides(cond, getattr(self.context.analysis.abi, "forks", ()))

    def loop(self, op: scf.WhileOp) -> None:
        found = identity_loop(op)
        before = op.before_region.blocks.first
        assert before is not None
        if found is None:
            self.tested_loop(op)
            return
        _, closing = found
        carried = list(before.args)
        for result, variable in zip(op.results, carried, strict=True):
            self.names[result] = self.variable(variable)
        self.copies(list(zip(carried, op.arguments, strict=True)))
        self.line(self.open_do)
        self.depth += 1
        self.body(before)
        flag = closing.operands[0]
        text = self.condition(flag)[0]
        handed = [(c, v) for c, v in zip(carried, closing.operands[1:], strict=True)]
        moving = [self.variable(c) for c, v in handed if not is_poison(v) and v is not c]
        if any(self.mentions(text, name) for name in moving):
            # The copies below would change what the condition reads.
            kept = self.fresh(1)
            self.line(f"{kept} = {text};")
            text = kept
        self.copies(handed)
        self.depth -= 1
        for closing_line in self.close_do(text):
            self.line(closing_line)

    def tested_loop(self, op: scf.WhileOp) -> None:
        """Print a loop that tests before it works."""
        before, after = op.before_region.blocks.first, op.after_region.blocks.first
        assert before is not None and after is not None
        closing = before.last_op
        assert isinstance(closing, scf.ConditionOp)
        handed = closing.operands[1:]
        self.copies(list(zip(before.args, op.arguments, strict=True)))
        outer, self.lines = self.lines, []
        self.depth += 1
        self.body(before)
        head, self.lines = self.lines, []
        self.copies([(a, v) for a, v in zip(after.args, handed, strict=True) if a.uses])
        entering, self.lines = self.lines, []
        self.depth += 1
        self.copies([(r, v) for r, v in zip(op.results, handed, strict=True) if r.uses])
        leaving, self.lines = self.lines, outer
        self.depth -= 2
        work = self.nested(op.after_region, before.args)
        if not head and not leaving:
            test = self.condition(closing.operands[0])[0]
            step = work[-1].strip() if work else ""
            start = self.lines[-1].strip() if self.lines else ""
            counter = step.rstrip(";").removesuffix("++").removesuffix("--").split(" ")[0]
            stepped = step.endswith(("++;", "--;")) or f"{counter} += " in step
            if (
                self.counted_loops
                and stepped
                and counter.isidentifier()
                and self.mentions(test, counter)
                and start.startswith(f"{counter} = ")
                and not entering
            ):
                # A start, a test and a step on one variable: a `for`.
                self.lines.pop()
                work.pop()
                self.line(f"for ({start.rstrip(';')}; {test}; {step.rstrip(';')}) {{")
            else:
                self.line(self.open_while(test))
        else:
            self.line(self.forever)
            self.lines += head
            test = self.condition(closing.operands[0], True)[0]
            if leaving:
                self.line(INDENT + self.open_if(test))
                self.lines += leaving
                self.line(f"{INDENT}{INDENT}break;")
                self.line(f"{INDENT}}}")
            else:
                self.line(INDENT + self.break_if(test))
        self.lines += entering
        self.lines += work
        self.line("}")

    # The whole function

    def emit(self) -> str:
        region = self.function.body
        ops = ops_of(region)
        self.classify(ops)
        self.find_signs(ops)
        signature = self.context.notes.get("signature", {"params": 0, "returns": False})
        keys = self.context.notes.get("parameters", [])
        self.find_reals(ops, real_places(self.context))
        first = region.blocks.first
        assert first is not None
        if first.next_block is None:
            self.body(first)
        else:
            self.blocks(region)
        returned = next(
            (op.values[0] for op in ops if isinstance(op, ReturnOp) and op.values),
            None,
        )
        kind = None
        if returned is not None:
            kind = self.kind(bits_of(returned), bool(signature.get("return_signed")))
            if signature.get("returns_real"):
                kind = self.real_kind(bits_of(returned))
        pointers = self.context.notes.get("parameter_structures", {})
        parameters = []
        for i in range(int(signature["params"])):
            name, bits = self.parameters.get(i, (f"param_{i + 1}", 64))
            if i in signature.get("reals", ()):
                wide = self.real_kind(bits)
            elif i in pointers:
                wide = self.structure_pointer(pointers[i])
            else:
                signed = i in self.parameters and ("input", *keys[i][:2]) in self.signed_keys
                wide = self.kind(bits, signed)
            parameters.append(self.parameter(wide, name))
        self.settle()
        out = [
            *self.structures(),
            *self.heading(kind, self.spelled(self.function.sym_name.data), parameters),
        ]
        for name, declared in self.declared.items():
            out.append(INDENT + self.declaration(name, declared))
        if self.declared:
            out.append("")
        note = self.context.notes.get("structured")
        if note:
            out.append(f"{INDENT}/* not structured: {note} */")
        return "\n".join([*out, *self.lines, "}"]) + "\n"
