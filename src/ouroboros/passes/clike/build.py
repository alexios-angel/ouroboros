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
