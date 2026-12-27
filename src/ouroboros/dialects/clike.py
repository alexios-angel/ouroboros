"""A function as the syntax tree of a language of C's family: the last level raised to.

What reads a program ends in this dialect, and what writes C, C++ or another such language
starts from it, so the passes between are shared (`passes/clike/`). It has what those
languages have in common, and what only some of them have (`goto`, pointers); a language
without one of these is given a pass that takes it away.
After Trail of Bits' VAST (its `hl` dialect) and rev.ng's Clift, read for their
ideas; none of their code is here. A function is a `clike.func` whose body holds
its parameters, its locals and its statements, in order. A statement that
reads an expression holds it in a region of its own, a tree of operations
ending in `clike.yield`, each value read once and in the order C evaluates it;
so a statement moved or removed takes its expressions with it, and a loop's
test is worked out again on every turn.

A place (a variable, `*p`, `p->f`, `a[i]`) has a type `clike.lvalue` of what it
holds, and is told apart from the value read from it (`clike.read`) and from its
address (`clike.addr`), as VAST's value categories are. A variable is the value
its `clike.local` or `clike.param` gives, so renaming it is changing one name.

Types are attributes: `clike.int`, `clike.float`, `clike.ptr`, `clike.array`,
`clike.struct`, `clike.void`, and `clike.named` for a type written by a name of its own
(`size_t`, `code`), which keeps that name above the type it stands for, as VAST keeps
typedefs.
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

    name = "clike.int"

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

    name = "clike.float"

    width: IntAttr

    @staticmethod
    def of(width: int) -> FloatType:
        return FloatType(IntAttr(width))


@irdl_attr_definition
class VoidType(ParametrizedAttribute, TypeAttribute):
    name = "clike.void"


@irdl_attr_definition
class PointerType(ParametrizedAttribute, TypeAttribute):
    name = "clike.ptr"

    pointee: Attribute


@irdl_attr_definition
class ArrayType(ParametrizedAttribute, TypeAttribute):
    name = "clike.array"

    element: Attribute
    count: IntAttr


@irdl_attr_definition
class FunctionType(ParametrizedAttribute, TypeAttribute):
    """A function's type: what it gives back and the types of what it takes, in order."""

    name = "clike.function"

    returns: Attribute
    params: ArrayAttr[Attribute]


@irdl_attr_definition
class StructType(ParametrizedAttribute, TypeAttribute):
    """A structure, by its name; its fields are the model's."""

    name = "clike.struct"

    tag: StringAttr


@irdl_attr_definition
class NamedType(ParametrizedAttribute, TypeAttribute):
    """A type written by a name of its own, kept above the type it stands for."""

    name = "clike.named"

    spelled: StringAttr
    canonical: Attribute


# What an address is called through: C has no type for code of unknown shape.
CODE = PointerType(NamedType(StringAttr("code"), VoidType()))
# A signed number of 32 bits where the source is sure to say `int`.
INT = NamedType(StringAttr("int"), IntType.of(32, True))


@irdl_attr_definition
class LValueType(ParametrizedAttribute, TypeAttribute):
    """The type of a place that holds a value of type `of`."""

    name = "clike.lvalue"

    of: Attribute


def held(value: SSAValue) -> Attribute:
    """The type a place holds, or a value's own type."""
    kind = value.type
    return kind.of if isinstance(kind, LValueType) else kind


def bare(kind: Attribute) -> Attribute:
    """A type without the name it is written by: `int` is a signed number of 32 bits."""
    return kind.canonical if isinstance(kind, NamedType) else kind


# What an operation is, said by the class it is made from. A pass that asks for one of these
# holds for an operation added later, without a list of its own to add it to.


class Variable(IRDLOperation):
    """What declares a variable, the place `result` gives. One that is `exposed` may be read
    or set at any time by what the tree does not show, such as a handler of exceptions."""

    sym_name = prop_def(StringAttr)
    exposed = opt_prop_def(IntAttr)
    result = result_def(LValueType)


class Statement(IRDLOperation):
    """What stands in a block of statements, which run one after the other."""


class Leave(Statement):
    """A statement that goes elsewhere: none after it in its block runs."""


class Nest(Statement):
    """A statement that holds others, and decides whether, or how often, they run."""

    traits = traits_def(NoTerminator())

    @property
    def bodies(self) -> tuple[Region, ...]:
        """The regions that hold statements; the others work out expressions."""
        raise NotImplementedError


class Loop(Nest):
    """A statement that runs those it holds again for as long as `cond` is true."""

    cond = region_def()
    body = region_def()

    @property
    def bodies(self) -> tuple[Region, ...]:
        return (self.body,)


class Plain(IRDLOperation):
    """An expression that only works out a value, or a place, and that gives the same
    again, from the same operands, where nothing was stored in between. One that `throws`
    may throw instead, as Java does for a division by 0; C leaves open what happens then."""

    throws = opt_prop_def(IntAttr)


class Effect(IRDLOperation):
    """An expression that does something besides what it gives."""


class Store(Effect):
    """An expression that changes what the place `place` holds, with the operator `op`, and
    gives what it holds then."""

    place = operand_def(LValueType)
    op = prop_def(StringAttr)
    result = result_def()


# The function and its variables


@irdl_op_definition
class FuncOp(IRDLOperation):
    """A function: what it gives back (`clike.void` for nothing) and its body."""

    name = "clike.func"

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
class ParamOp(Variable):
    """A parameter, in the order the function takes them."""

    name = "clike.param"


@irdl_op_definition
class LocalOp(Variable):
    """A local variable, with the expression it starts as in `init`, if it has one.
    `constant` marks a table the program holds in data nothing writes, written `static
    const`: the same on every call, and only read."""

    name = "clike.local"

    init = region_def()
    constant = opt_prop_def(IntAttr)


# Statements


@irdl_op_definition
class ExprOp(Statement):
    """An expression worked out for what it does: `x = y;`, `f(x);`."""

    name = "clike.expr"

    value = region_def()


@irdl_op_definition
class ReturnOp(Leave):
    """`return`, with the value in `value` unless it is empty."""

    name = "clike.return"

    value = region_def()


@irdl_op_definition
class ThrowOp(Leave):
    """`throw`, with what is thrown in `value`."""

    name = "clike.throw"

    value = region_def()


@irdl_op_definition
class IfOp(Nest):
    """`if (cond) then else otherwise`; an empty `otherwise` has no `else`."""

    name = "clike.if"

    cond = region_def()
    then = region_def()
    otherwise = region_def()

    @property
    def bodies(self) -> tuple[Region, ...]:
        return (self.then, self.otherwise)


@irdl_op_definition
class WhileOp(Loop):
    name = "clike.while"


@irdl_op_definition
class DoOp(Loop):
    name = "clike.do"

    body = region_def()
    cond = region_def()


@irdl_op_definition
class ForOp(Loop):
    """`for (init; cond; step) body`; any of the first three may be empty."""

    name = "clike.for"

    init = region_def()
    cond = region_def()
    step = region_def()
    body = region_def()


@irdl_op_definition
class SwitchOp(Nest):
    """`switch (value)`: case `values[i]` runs `cases[i]`, and `default` runs when none
    matches; as in C, a case that does not end in `clike.break` goes on into the next."""

    name = "clike.switch"

    values = prop_def(ArrayAttr[IntAttr])
    value = region_def()
    default = region_def()
    cases = var_region_def()

    @property
    def bodies(self) -> tuple[Region, ...]:
        return (self.default, *self.cases)


@irdl_op_definition
class LabelledOp(Nest):
    """`label: { body }`, which a `break` with its label within goes to the end of."""

    name = "clike.labelled"

    label = prop_def(StringAttr)
    body = region_def()

    @property
    def bodies(self) -> tuple[Region, ...]:
        return (self.body,)


@irdl_op_definition
class BreakOp(Leave):
    """`break;`, out of the loop or `switch` it stands in, or `break label;`, out of the block
    of that name (`clike.labelled`)."""

    name = "clike.break"

    label = opt_prop_def(StringAttr)


@irdl_op_definition
class ContinueOp(Leave):
    name = "clike.continue"


@irdl_op_definition
class GotoOp(Leave):
    """`goto label;`, or with `value`, a jump to the address it works out."""

    name = "clike.goto"

    label = prop_def(StringAttr)
    value = region_def()


@irdl_op_definition
class LabelOp(Statement):
    name = "clike.label"

    label = prop_def(StringAttr)


@irdl_op_definition
class CommentOp(Statement):
    name = "clike.comment"

    text = prop_def(StringAttr)


# Expressions


@irdl_op_definition
class YieldOp(IRDLOperation):
    """What an expression region works out."""

    name = "clike.yield"

    value = operand_def()

    traits = traits_def(IsTerminator())


@irdl_op_definition
class ConstOp(Plain):
    name = "clike.const"

    value = prop_def(IntAttr)
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class StringOp(Plain):
    name = "clike.string"

    text = prop_def(StringAttr)
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class ListOp(IRDLOperation):
    """The values an array starts as, first to last: `{3, 9, 2}`. The elements after them
    start as zeros."""

    name = "clike.list"

    elements = var_operand_def()
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class NameOp(Plain):
    """A thing C knows by its name: a global, a function, a named constant, or a value
    from outside the function (`in_RAX`). A global is a place. `address` is where the
    program keeps what the program itself names."""

    name = "clike.name"

    text = prop_def(StringAttr)
    address = opt_prop_def(IntAttr)
    result = result_def()

    traits = traits_def(Pure())


# How the names begin of what was in a register or on the stack when the function was
# entered and is no parameter: a variable nothing was put in.
UNSET = ("in_", "stack_", "uninit_")


@irdl_op_definition
class UndefinedOp(IRDLOperation):
    """A value nothing gave."""

    name = "clike.undefined"

    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class ReadOp(Plain):
    """The value a place holds."""

    name = "clike.read"

    place = operand_def(LValueType)
    result = result_def()


@irdl_op_definition
class AddrOp(Plain):
    """`&place`."""

    name = "clike.addr"

    place = operand_def(LValueType)
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class DerefOp(Plain):
    """`*pointer`, a place."""

    name = "clike.deref"

    pointer = operand_def()
    result = result_def(LValueType)

    traits = traits_def(Pure())


@irdl_op_definition
class MemberOp(Plain):
    """A field of the structure a place holds: `s.f`, written `p->f` for `(*p).f`."""

    name = "clike.member"

    base = operand_def(LValueType)
    field = prop_def(StringAttr)
    result = result_def(LValueType)

    traits = traits_def(Pure())


@irdl_op_definition
class SubscriptOp(Plain):
    """`base[index]`, a place."""

    name = "clike.subscript"

    base = operand_def()
    index = operand_def()
    result = result_def(LValueType)

    traits = traits_def(Pure())


@irdl_op_definition
class CompoundOp(IRDLOperation):
    """`(type){value}`: a place made to hold a value, of the type the result holds."""

    name = "clike.compound"

    value = operand_def()
    result = result_def(LValueType)


@irdl_op_definition
class AssignOp(Store):
    """`place = value`, or `place op= value` with `op` one of C's binary operators."""

    name = "clike.assign"

    place = operand_def(LValueType)
    value = operand_def()


@irdl_op_definition
class StepOp(Store):
    """`++place` or `--place` (`op` is `+` or `-`), or `place++` with `post`."""

    name = "clike.step"

    post = prop_def(IntAttr)


@irdl_op_definition
class BinaryOp(Plain):
    """`lhs op rhs`, `op` as C writes it; `&&` and `||` only over values with no effect.
    `floating` marks a comparison of floating-point numbers, which `!` does not turn into
    the opposite comparison: a NaN is neither less than a number nor not less."""

    name = "clike.binary"

    lhs = operand_def()
    rhs = operand_def()
    op = prop_def(StringAttr)
    floating = opt_prop_def(IntAttr)
    result = result_def()

    traits = traits_def(Pure())


# The comparison that is true exactly when another is false.
OPPOSITE = {"==": "!=", "!=": "==", "<": ">=", "<=": ">", ">": "<=", ">=": "<"}


@irdl_op_definition
class UnaryOp(Plain):
    """`-x`, `~x` or `!x`."""

    name = "clike.unary"

    operand = operand_def()
    op = prop_def(StringAttr)
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class CastOp(Plain):
    """`(type)value`, the type being the result's; one C makes anyway is `implicit`, and
    not written."""

    name = "clike.cast"

    operand = operand_def()
    implicit = opt_prop_def(IntAttr)
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class SelectOp(Plain):
    """`cond ? then : otherwise`, over values with no effect but that of a call one of them is."""

    name = "clike.select"

    cond = operand_def()
    then = operand_def()
    otherwise = operand_def()
    result = result_def()

    traits = traits_def(Pure())


@irdl_op_definition
class ChooseOp(IRDLOperation):
    """`cond ? then : otherwise` where only the side chosen is worked out, each in a region of
    its own, so that it may have effects. `&&` and `||` over such a side are this as well."""

    name = "clike.choose"

    cond = operand_def()
    then = region_def()
    otherwise = region_def()
    result = result_def()


@irdl_op_definition
class CallOp(Effect):
    """A call of the function `callee` names, or, with no `callee`, of the address its
    first argument works out. A `pure` call changes nothing its caller could see but
    what it gives back; it may read memory."""

    name = "clike.call"

    callee = opt_prop_def(StringAttr)
    arguments = var_operand_def()
    pure = opt_prop_def(IntAttr)
    result = result_def()


@irdl_op_definition
class NewOp(Effect):
    """`new T(a, b)`, a pointer to the object it makes; or with `sized` an array with as many
    elements as each of `arguments` says, `new T[n]`, and a pointer to its first."""

    name = "clike.new"

    arguments = var_operand_def()
    sized = opt_prop_def(IntAttr)
    result = result_def(PointerType)


@irdl_op_definition
class IntrinsicOp(Plain):
    """An operation C has no operator for, written as a call of its name: the one p-code
    has for it, or `FROM_BITS` and `TO_BITS`, which read the bits of a whole number as a
    floating-point one and the other way round."""

    name = "clike.intrinsic"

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


CLike = Dialect(
    "clike",
    [
        FuncOp, ParamOp, LocalOp, ExprOp, ReturnOp, ThrowOp, IfOp, WhileOp, DoOp, ForOp, SwitchOp,
        LabelledOp, BreakOp, ContinueOp, GotoOp, LabelOp, CommentOp, YieldOp, ConstOp, StringOp,
        ListOp, NameOp, UndefinedOp, ReadOp, AddrOp, DerefOp, MemberOp, SubscriptOp, CompoundOp,
        AssignOp, StepOp, BinaryOp, UnaryOp, CastOp, SelectOp, ChooseOp, CallOp, NewOp, IntrinsicOp,
    ],
    [
        IntType, FloatType, VoidType, PointerType, ArrayType, FunctionType, StructType,
        NamedType, LValueType,
    ],
)  # fmt: skip
