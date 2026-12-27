"""Builds functions of the `clike` dialect: the expressions of C, and the statements that hold them.

An expression is made operation by operation into the block `expressions`, and a statement
takes it from there into a region of its own.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.dialects import clike


class TreeBuilder:
    """Makes one function's expressions and statements."""

    def __init__(self) -> None:
        super().__init__()
        # Where statements go now, and the operations of the expression being made.
        self.statements = Block()
        self.expressions = Block()

    # Expressions

    def add(self, op: Operation) -> SSAValue:
        self.expressions.add_op(op)
        return op.results[0]

    def const(self, number: int, bits: int, signed: bool = False) -> SSAValue:
        kind = clike.IntType.of(bits, signed)
        return self.add(clike.ConstOp(properties={"value": IntAttr(number)}, result_types=[kind]))

    def name(self, text: str, kind: Attribute) -> SSAValue:
        return self.add(clike.NameOp(properties={"text": StringAttr(text)}, result_types=[kind]))

    def read(self, place: SSAValue) -> SSAValue:
        kind = clike.held(place)
        if isinstance(kind, clike.ArrayType):
            # An array is read as the address of its first element.
            kind = clike.PointerType(kind.element)
        return self.add(clike.ReadOp(operands=[place], result_types=[kind]))

    def address(self, place: SSAValue) -> SSAValue:
        kind = clike.PointerType(clike.held(place))
        return self.add(clike.AddrOp(operands=[place], result_types=[kind]))

    def cast(self, kind: Attribute, value: SSAValue) -> SSAValue:
        return self.add(clike.CastOp(operands=[value], result_types=[kind]))

    def deref(self, pointer: SSAValue) -> SSAValue:
        kind = pointer.type
        held = kind.pointee if isinstance(kind, clike.PointerType) else clike.VoidType()
        return self.add(clike.DerefOp(operands=[pointer], result_types=[clike.LValueType(held)]))

    def binary(
        self, symbol: str, lhs: SSAValue, rhs: SSAValue, kind: Attribute, floating: bool = False
    ) -> SSAValue:
        properties: dict[str, Attribute] = {"op": StringAttr(symbol)}
        if floating:
            properties["floating"] = IntAttr(1)
        return self.add(
            clike.BinaryOp(operands=[lhs, rhs], properties=properties, result_types=[kind])
        )

    def unary(self, symbol: str, operand: SSAValue) -> SSAValue:
        kind = clike.BOOL if symbol == "!" else operand.type
        return self.add(
            clike.UnaryOp(
                operands=[operand], properties={"op": StringAttr(symbol)}, result_types=[kind]
            )
        )

    def assignment(self, place: SSAValue, value: SSAValue) -> SSAValue:
        return self.add(
            clike.AssignOp(
                operands=[place, value],
                properties={"op": StringAttr("")},
                result_types=[clike.held(place)],
            )
        )

    def intrinsic(self, name: str, arguments: Sequence[SSAValue], kind: Attribute) -> SSAValue:
        properties = {"callee": StringAttr(name)}
        operands = [list(arguments)]
        made = clike.IntrinsicOp(operands=operands, properties=properties, result_types=[kind])
        return self.add(made)

    def member_of(self, whole: SSAValue, name: str, kind: Attribute) -> SSAValue:
        """The place of a field of what `whole` points to."""
        return self.add(
            clike.MemberOp(
                operands=[self.deref(whole)],
                properties={"field": StringAttr(name)},
                result_types=[kind],
            )
        )

    def invoke(self, callee: str | None, given: Sequence[SSAValue], kind: Attribute) -> SSAValue:
        """A call of what has a name, or of the first value given."""
        properties = {} if callee is None else {"callee": StringAttr(callee)}
        return self.add(
            clike.CallOp(operands=[list(given)], properties=properties, result_types=[kind])
        )

    # Statements

    def emit(self, op: Operation) -> None:
        self.statements.add_op(op)

    def built(self, build: Callable[[], SSAValue]) -> tuple[Block, SSAValue]:
        """The expression `build` makes, in a block of its own."""
        outer = self.expressions
        self.expressions = Block()
        value = build()
        block = self.expressions
        self.expressions = outer
        return block, value

    def collected(self, build: Callable[[], object]) -> Block:
        """The statements `build` makes, in a block of their own."""
        outer = self.statements
        self.statements = Block()
        build()
        block = self.statements
        self.statements = outer
        return block

    @staticmethod
    def region(block: Block, value: SSAValue) -> Region:
        block.add_op(clike.YieldOp(operands=[value]))
        return Region(block)

    def expressed(self, build: Callable[[], SSAValue]) -> Region:
        return self.region(*self.built(build))

    def compute(self, build: Callable[[], SSAValue]) -> None:
        """A statement that works out an expression for what it does."""
        self.emit(clike.ExprOp(regions=[self.expressed(build)]))


def declared(function: clike.FuncOp, name: str, kind: Attribute) -> SSAValue:
    """A new local variable, put after the function's parameters and other variables."""
    local = clike.LocalOp(
        properties={"sym_name": StringAttr(name)},
        regions=[Region()],
        result_types=[clike.LValueType(kind)],
    )
    block = function.body.block
    first = next(op for op in block.ops if not isinstance(op, clike.Variable))
    block.insert_op_before(local, first)
    return local.result


def copy_of(value: SSAValue, into: list[Operation]) -> SSAValue:
    """A copy of the expression that works out `value`, its operations added to `into`."""
    owner = value.owner
    if not isinstance(owner, Operation) or isinstance(owner, clike.Variable):
        return value
    mapping = {old: copy_of(old, into) for old in dict.fromkeys(owner.operands)}
    made = owner.clone(value_mapper=mapping)
    into.append(made)
    return made.results[0]


def load(place: SSAValue, into: list[Operation]) -> SSAValue:
    """A read of `place`, added to `into`."""
    read = clike.ReadOp(operands=[place], result_types=[clike.held(place)])
    into.append(read)
    return read.result


def binary(symbol: str, lhs: SSAValue, rhs: SSAValue | int, into: list[Operation]) -> SSAValue:
    """`lhs symbol rhs`, added to `into`. A number given as an int is one of the type of
    `lhs`; two whole numbers are worked out in the wider type, the unsigned one where both
    are as wide, as C works out numbers as wide as an `int` or wider."""
    if isinstance(rhs, int):
        constant = clike.ConstOp(properties={"value": IntAttr(rhs)}, result_types=[lhs.type])
        into.append(constant)
        rhs = constant.result
    kind = lhs.type
    if isinstance(kind, clike.IntType) and isinstance(rhs.type, clike.IntType):
        kind = max(kind, rhs.type, key=lambda t: (t.bits.data, not t.signed.data))
    properties = {"op": StringAttr(symbol)}
    op = clike.BinaryOp(operands=[lhs, rhs], properties=properties, result_types=[kind])
    into.append(op)
    return op.result


def put(ops: Sequence[Operation], before: Operation) -> None:
    """`ops` put right before `before`, in its block."""
    block = before.parent_block()
    assert block is not None
    block.insert_ops_before(ops, before)
