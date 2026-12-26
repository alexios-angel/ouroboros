"""C at the level of its syntax tree: the last level the decompiler raises to.

After Trail of Bits' VAST (its `hl` dialect) and rev.ng's Clift, read for their
ideas; none of their code is here. A function is a `c.func` whose body holds
its parameters, its locals and its statements, in order. A statement that
reads an expression holds it in a region of its own, a tree of operations
ending in `c.yield`, each value read once and in the order C evaluates it;
so a statement moved or removed takes its expressions with it, and a loop's
test is worked out again on every turn.

A place (a variable, `*p`, `p->f`, `a[i]`) has a type `c.lvalue` of what it
holds, and is told apart from the value read from it (`c.read`) and from its
address (`c.addr`), as VAST's value categories are. A variable is the value
its `c.local` or `c.param` gives, so renaming it is changing one name.

C's types are attributes: `c.int`, `c.float`, `c.ptr`, `c.array`, `c.struct`, `c.void`,
and `c.named` for a type written by a name of its own (`size_t`, `code`),
which keeps that name above the type it stands for, as VAST keeps typedefs.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ArrayAttr, IntAttr, StringAttr
from xdsl.ir import (
    Attribute,
    Block,
    Dialect,
    Operation,
    ParametrizedAttribute,
    Region,
    SSAValue,
    TypeAttribute,
)
from xdsl.irdl import (
    IRDLOperation,
    irdl_attr_definition,
    irdl_op_definition,
    operand_def,
    opt_prop_def,
    prop_def,
    region_def,
    result_def,
    traits_def,
    var_operand_def,
    var_region_def,
)
from xdsl.traits import IsTerminator, NoTerminator, Pure
from xdsl.utils.exceptions import VerifyException

# Types


@irdl_attr_definition
class IntType(ParametrizedAttribute, TypeAttribute):
    """A whole number of `bits` bits, signed or not; one bit is `bool`."""

    name = "c.int"

    bits: IntAttr
    signed: IntAttr

    @staticmethod
    def of(bits: int, signed: bool = False) -> IntType:
        return IntType(IntAttr(bits), IntAttr(int(signed)))


# A truth, 0 or 1: what a comparison, `!`, `&&` and `||` give.
BOOL = IntType.of(1)


@irdl_attr_definition
class FloatType(ParametrizedAttribute, TypeAttribute):
    """A floating-point number `width` bits wide: a `float`, a `double` or the x87's `long
    double`. A constant of the type is written down as the whole number its bits are."""

    name = "c.float"

    width: IntAttr

    @staticmethod
    def of(width: int) -> FloatType:
        return FloatType(IntAttr(width))


@irdl_attr_definition
class VoidType(ParametrizedAttribute, TypeAttribute):
    name = "c.void"


@irdl_attr_definition
class PointerType(ParametrizedAttribute, TypeAttribute):
    name = "c.ptr"

    pointee: Attribute


@irdl_attr_definition
class ArrayType(ParametrizedAttribute, TypeAttribute):
    name = "c.array"

    element: Attribute
    count: IntAttr


@irdl_attr_definition
class FunctionType(ParametrizedAttribute, TypeAttribute):
    """A function's type: what it gives back and the types of what it takes, in order."""

    name = "c.function"

    returns: Attribute
    params: ArrayAttr[Attribute]


@irdl_attr_definition
class StructType(ParametrizedAttribute, TypeAttribute):
    """A structure, by its name; its fields are the model's."""

    name = "c.struct"

    tag: StringAttr


@irdl_attr_definition
class NamedType(ParametrizedAttribute, TypeAttribute):
    """A type written by a name of its own, kept above the type it stands for."""

    name = "c.named"

    spelled: StringAttr
    canonical: Attribute


@irdl_attr_definition
class LValueType(ParametrizedAttribute, TypeAttribute):
    """The type of a place that holds a value of type `of`."""

    name = "c.lvalue"

    of: Attribute


def held(value: SSAValue) -> Attribute:
    """The type a place holds, or a value's own type."""
    kind = value.type
    return kind.of if isinstance(kind, LValueType) else kind


def bare(kind: Attribute) -> Attribute:
    """A type without the name it is written by: `int` is a signed number of 32 bits."""
    return kind.canonical if isinstance(kind, NamedType) else kind


# The function and its variables


@irdl_op_definition
class FuncOp(IRDLOperation):
    """A function: what it gives back (`c.void` for nothing) and its body."""

    name = "c.func"

    sym_name = prop_def(StringAttr)
    returns = prop_def(Attribute)
    body = region_def()

    traits = traits_def(NoTerminator())

    def verify_(self) -> None:
        for op in self.body.walk():
            if not all(made_before(value, op) for value in op.operands):
                raise VerifyException(f"{op.name} reads a value made after it or out of reach")
            readers = [use.operation for result in op.results for use in result.uses]
            if not all(self.is_ancestor(reader) for reader in readers):
                raise VerifyException(f"{op.name} is read by an operation outside the function")


def made_before(value: SSAValue, user: Operation) -> bool:
    """Whether `value` is made before `user`, in its block or in one around it."""
    owner = value.owner
    if not isinstance(owner, Operation):
        return True
    block = owner.parent_block()
    current: Operation | None = user
    while current is not None:
        if current.parent_block() is block:
            return current is not owner and owner.is_before_in_block(current)
        holder = current.parent_op()
        if isinstance(holder, ForOp) and block is holder.init.blocks.first:
            # What the start of a `for` declares, its test, step and body see.
            return True
        current = holder
    return False


@irdl_op_definition
class ParamOp(IRDLOperation):
    """A parameter, in the order the function takes them."""

    name = "c.param"

    sym_name = prop_def(StringAttr)
    result = result_def(LValueType)


@irdl_op_definition
class LocalOp(IRDLOperation):
    """A local variable, with the expression it starts as in `init`, if it has one.
    `constant` marks a table the program holds in data nothing writes, written `static
    const`: the same on every call, and only read."""

    name = "c.local"

    sym_name = prop_def(StringAttr)
    init = region_def()
    constant = opt_prop_def(IntAttr)
    result = result_def(LValueType)


# Statements


@irdl_op_definition
class ExprOp(IRDLOperation):
    """An expression worked out for what it does: `x = y;`, `f(x);`."""

    name = "c.expr"

    value = region_def()


@irdl_op_definition
class ReturnOp(IRDLOperation):
    """`return`, with the value in `value` unless it is empty."""

    name = "c.return"

    value = region_def()


@irdl_op_definition
class IfOp(IRDLOperation):
    """`if (cond) then else otherwise`; an empty `otherwise` has no `else`."""

    name = "c.if"

    cond = region_def()
    then = region_def()
    otherwise = region_def()

    traits = traits_def(NoTerminator())


@irdl_op_definition
class WhileOp(IRDLOperation):
    name = "c.while"

    cond = region_def()
    body = region_def()

    traits = traits_def(NoTerminator())


@irdl_op_definition
class DoOp(IRDLOperation):
    name = "c.do"

    body = region_def()
    cond = region_def()

    traits = traits_def(NoTerminator())


@irdl_op_definition
class ForOp(IRDLOperation):
    """`for (init; cond; step) body`; any of the first three may be empty."""

    name = "c.for"

    init = region_def()
    cond = region_def()
    step = region_def()
    body = region_def()

    traits = traits_def(NoTerminator())


@irdl_op_definition
class SwitchOp(IRDLOperation):
    """`switch (value)`: case `values[i]` runs `cases[i]`, and `default` runs when none
    matches; as in C, a case that does not end in `c.break` goes on into the next."""

    name = "c.switch"

    values = prop_def(ArrayAttr[IntAttr])
    value = region_def()
    default = region_def()
    cases = var_region_def()

    traits = traits_def(NoTerminator())


@irdl_op_definition
class BreakOp(IRDLOperation):
    name = "c.break"


@irdl_op_definition
class ContinueOp(IRDLOperation):
    name = "c.continue"


@irdl_op_definition
class GotoOp(IRDLOperation):
    """`goto label;`, or with `value`, a jump to the address it works out."""

    name = "c.goto"

    label = prop_def(StringAttr)
    value = region_def()


@irdl_op_definition
class LabelOp(IRDLOperation):
    name = "c.label"

    label = prop_def(StringAttr)


@irdl_op_definition
class CommentOp(IRDLOperation):
    name = "c.comment"

    text = prop_def(StringAttr)


# Expressions


@irdl_op_definition
class YieldOp(IRDLOperation):
    """What an expression region works out."""

    name = "c.yield"

    value = operand_def()

    traits = traits_def(IsTerminator())


@irdl_op_definition
class ConstOp(IRDLOperation):
    name = "c.const"

    value = prop_def(IntAttr)
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class StringOp(IRDLOperation):
    name = "c.string"

    text = prop_def(StringAttr)
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class ListOp(IRDLOperation):
    """The values an array starts as, first to last: `{3, 9, 2}`. The elements after them
    start as zeros."""

    name = "c.list"

    elements = var_operand_def()
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class NameOp(IRDLOperation):
    """A thing C knows by its name: a global, a function, a named constant, or a value
    from outside the function (`in_RAX`). A global is a place. `address` is where the
    program keeps what the program itself names."""

    name = "c.name"

    text = prop_def(StringAttr)
    address = opt_prop_def(IntAttr)
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class UndefinedOp(IRDLOperation):
    """A value nothing gave."""

    name = "c.undefined"

    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class ReadOp(IRDLOperation):
    """The value a place holds."""

    name = "c.read"

    place = operand_def(LValueType)
    result = result_def()


@irdl_op_definition
class AddrOp(IRDLOperation):
    """`&place`."""

    name = "c.addr"

    place = operand_def(LValueType)
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class DerefOp(IRDLOperation):
    """`*pointer`, a place."""

    name = "c.deref"

    pointer = operand_def()
    result = result_def(LValueType)

    traits = traits_def(Pure())


@irdl_op_definition
class MemberOp(IRDLOperation):
    """A field of the structure a place holds: `s.f`, written `p->f` for `(*p).f`."""

    name = "c.member"

    base = operand_def(LValueType)
    field = prop_def(StringAttr)
    result = result_def(LValueType)

    traits = traits_def(Pure())


@irdl_op_definition
class SubscriptOp(IRDLOperation):
    """`base[index]`, a place."""

    name = "c.subscript"

    base = operand_def()
    index = operand_def()
    result = result_def(LValueType)

    traits = traits_def(Pure())


@irdl_op_definition
class CompoundOp(IRDLOperation):
    """`(type){value}`: a place made to hold a value, of the type the result holds."""

    name = "c.compound"

    value = operand_def()
    result = result_def(LValueType)


@irdl_op_definition
class AssignOp(IRDLOperation):
    """`place = value`, or `place op= value` with `op` one of C's binary operators."""

    name = "c.assign"

    place = operand_def(LValueType)
    value = operand_def()
    op = prop_def(StringAttr)
    result = result_def()


@irdl_op_definition
class StepOp(IRDLOperation):
    """`++place` or `--place` (`op` is `+` or `-`), or `place++` with `post`."""

    name = "c.step"

    place = operand_def(LValueType)
    op = prop_def(StringAttr)
    post = prop_def(IntAttr)
    result = result_def()


@irdl_op_definition
class BinaryOp(IRDLOperation):
    """`lhs op rhs`, `op` as C writes it; `&&` and `||` only over values with no effect.
    `floating` marks a comparison of floating-point numbers, which `!` does not turn into
    the opposite comparison: a NaN is neither less than a number nor not less."""

    name = "c.binary"

    lhs = operand_def()
    rhs = operand_def()
    op = prop_def(StringAttr)
    floating = opt_prop_def(IntAttr)
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class UnaryOp(IRDLOperation):
    """`-x`, `~x` or `!x`."""

    name = "c.unary"

    operand = operand_def()
    op = prop_def(StringAttr)
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class CastOp(IRDLOperation):
    """`(type)value`, the type being the result's; one C makes anyway is `implicit`, and
    not written."""

    name = "c.cast"

    operand = operand_def()
    implicit = opt_prop_def(IntAttr)
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class SelectOp(IRDLOperation):
    """`cond ? then : otherwise`, over values with no effect but that of a call one of them is."""

    name = "c.select"

    cond = operand_def()
    then = operand_def()
    otherwise = operand_def()
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class ChooseOp(IRDLOperation):
    """`cond ? then : otherwise` where only the side chosen is worked out, each in a region of
    its own, so that it may have effects. `&&` and `||` over such a side are this as well."""

    name = "c.choose"

    cond = operand_def()
    then = region_def()
    otherwise = region_def()
    result = result_def()


@irdl_op_definition
class CallOp(IRDLOperation):
    """A call of the function `callee` names, or, with no `callee`, of the address its
    first argument works out. A `pure` call changes nothing its caller could see but
    what it gives back; it may read memory."""

    name = "c.call"

    callee = opt_prop_def(StringAttr)
    arguments = var_operand_def()
    pure = opt_prop_def(IntAttr)
    result = result_def()


@irdl_op_definition
class IntrinsicOp(IRDLOperation):
    """An operation C has no operator for, written as a call of its name: the one p-code
    has for it, or `FROM_BITS` and `TO_BITS`, which read the bits of a whole number as a
    floating-point one and the other way round."""

    name = "c.intrinsic"

    callee = prop_def(StringAttr)
    arguments = var_operand_def()
    result = result_def()

    traits = traits_def(Pure())


def lone(block: Block) -> Operation | None:
    """The one statement of a block that has exactly one."""
    first = block.first_op
    return first if first is not None and first.next_op is None else None


def expression_of(region: Region) -> SSAValue | None:
    """What an expression region works out, or None for an empty one."""
    block = region.blocks.first
    if block is None or not isinstance(block.last_op, YieldOp):
        return None
    return block.last_op.value


C = Dialect(
    "c",
    [
        FuncOp, ParamOp, LocalOp, ExprOp, ReturnOp, IfOp, WhileOp, DoOp, ForOp, SwitchOp,
        BreakOp, ContinueOp, GotoOp, LabelOp, CommentOp, YieldOp, ConstOp, StringOp, ListOp, NameOp,
        UndefinedOp, ReadOp, AddrOp, DerefOp, MemberOp, SubscriptOp, CompoundOp, AssignOp,
        StepOp, BinaryOp, UnaryOp, CastOp, SelectOp, ChooseOp, CallOp, IntrinsicOp,
    ],
    [
        IntType, FloatType, VoidType, PointerType, ArrayType, FunctionType, StructType,
        NamedType, LValueType,
    ],
)  # fmt: skip
