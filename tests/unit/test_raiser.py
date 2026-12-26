"""What a front end has to say of its operations to have its functions written as statements.

The language here is made up. Nothing of machine code is in it, so that what the raising
shares stays free of that.
"""

from __future__ import annotations

from functools import partial

import pytest
from xdsl.context import Context
from xdsl.dialects.arith import Arith
from xdsl.dialects.builtin import Builtin, StringAttr
from xdsl.dialects.cf import Cf
from xdsl.dialects.func import Func, FuncOp, ReturnOp
from xdsl.dialects.scf import Scf
from xdsl.ir import Attribute, Operation, Region, SSAValue
from xdsl.parser import Parser

from ouroboros.codegen.c_high import Writer
from ouroboros.dialects import clike
from ouroboros.passes.clike.nested import Nested
from ouroboros.passes.clike.raiser import Raiser
from ouroboros.passes.clike.structure import Shaper

NUMBER = clike.IntType.of(32, True)


class Made(Raiser):
    """Every operation is a call of what it is named after, and every value a number."""

    def kind_of(self, value: SSAValue) -> Attribute:
        return NUMBER

    def value(self, value: SSAValue) -> SSAValue:
        if value in self.inline:
            assert isinstance(value.owner, Operation)
            return self.written(value.owner)
        return self.read(self.variable(value))

    def written(self, op: Operation) -> SSAValue:
        name = op.attributes["name"]
        assert isinstance(name, StringAttr)
        kind = NUMBER if op.results else clike.VoidType()
        values = [self.value(value) for value in op.operands]
        made = clike.CallOp(operands=[values], properties={"callee": name}, result_types=[kind])
        return self.add(made)

    def statement(self, op: Operation) -> None:
        if isinstance(op, ReturnOp):
            self.emit(clike.ReturnOp(regions=[Region()]))
        elif self.is_statement(op):
            self.compute(partial(self.written, op))
        else:
            self.kept(op)

    def is_statement(self, op: Operation) -> bool:
        return not op.results


def raised(body: str, blocks: bool) -> str:
    """The text of a function that is given `%a` and `%b`."""
    context = Context(allow_unregistered=True)
    for dialect in (Builtin, Func, Cf, Scf, Arith):
        context.load_dialect(dialect)
    head = "^start:\n" if body.lstrip().startswith("^") else ""
    text = f"func.func @f() {{\n{head}{body}\nfunc.return\n}}"
    function = Parser(context, text).parse_op()
    assert isinstance(function, FuncOp)
    raiser = Made()
    for op in function.walk():
        # A test is written where it is asked.
        raiser.inline.update(result for result in op.results if str(result.type) == "i1")
    region = function.body
    statements = (
        Shaper(raiser, region).statements() if blocks else Nested(raiser).statements(region)
    )
    made = raiser.finished(statements, function.sym_name, clike.VoidType())
    made.verify()
    return Writer(made, cplusplus=False).text({})


def does(name: str, gives: str = "", *takes: str) -> str:
    """An operation of the made-up language."""
    values = ", ".join(f"%{value}" for value in takes)
    into, _, kind = gives.partition(":")
    given = f"%{into} = " if into else ""
    types = ", ".join(["i32"] * len(takes))
    return f'{given}"made.op"({values}) {{name = "{name}"}} : ({types}) -> ({kind})\n'


LOOP = (
    does("first", "n:i32")
    + "cf.br ^turn(%n : i32)\n^turn(%i: i32):\n"
    + does("more", "t:i1", "i")
    + "cf.cond_br %t, ^work, ^done\n^work:\n"
    + does("use", "", "i")
    + does("next", "m:i32", "i")
    + "cf.br ^turn(%m : i32)\n^done:\n"
)
CHOICE = (
    does("odd", "t:i1")
    + "cf.cond_br %t, ^one, ^other\n^one:\n"
    + does("yes", "x:i32")
    + "cf.br ^end(%x : i32)\n^other:\n"
    + does("no", "y:i32")
    + "cf.br ^end(%y : i32)\n^end(%z: i32):\n"
    + does("use", "", "z")
)
NESTED = (
    does("odd", "t:i1")
    + "%z = scf.if %t -> (i32) {\n"
    + does("yes", "x:i32")
    + "scf.yield %x : i32\n} else {\n"
    + does("no", "y:i32")
    + "scf.yield %y : i32\n}\n"
    + does("use", "", "z")
)


@pytest.mark.parametrize(
    ("body", "blocks", "wanted"),
    [
        (LOOP, True, "while (more(local_2)) {"),
        (CHOICE, True, "if (odd()) {"),
        (NESTED, False, "if (odd()) {"),
    ],
    ids=["a loop", "a choice", "a structured choice"],
)
def test_a_front_end_of_five_methods_has_its_functions_written(
    body: str, blocks: bool, wanted: str
) -> None:
    text = raised(body, blocks)
    assert wanted in text, text
    assert "goto" not in text and text.count("use(") == 1
