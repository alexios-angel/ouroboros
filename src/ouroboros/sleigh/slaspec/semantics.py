"""Compiles semantic blocks into p-code templates.

A template is a list of operations over varnode templates, whose space, offset
and size may each be a number or stand for something known only when an
instruction is decoded: an operand's handle, the instruction's address.

The rules here follow the reference compiler closely, down to the order
temporaries are numbered in, because the templates must come out the same.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from lark import Token, Tree

from ouroboros.sleigh.slaspec.errors import SleighError
from ouroboros.sleigh.slaspec.model import (
    FIXED_KINDS,
    Constructor,
    Operand,
    Specification,
    Symbol,
    number,
)
from ouroboros.sleigh.types import OPCODE_NUMBERS, TPL_BUILD, TPL_LABEL

Const = tuple[Any, ...]
ZERO: Const = ("real", 0)
CONST: Const = ("spaceid", 0)
UNIQUE: Const = ("spaceid", 2)
# Stands for a macro call until the macro is expanded into the constructor.
MACRO = -1
TEMPORARY_STEP = 0x100
SPACE, OFFSET, SIZE, OFFSET_PLUS = 0, 1, 2, 3

N = OPCODE_NUMBERS
COPY, LOAD, STORE, SUBPIECE = N["COPY"], N["LOAD"], N["STORE"], N["SUBPIECE"]
_SAME_SIZE = {
    N[name]
    for name in (
        "COPY", "INT_2COMP", "INT_NEGATE", "INT_ADD", "INT_SUB", "INT_XOR", "INT_AND", "INT_OR",
        "INT_MULT", "INT_DIV", "INT_SDIV", "INT_REM", "INT_SREM", "FLOAT_ADD", "FLOAT_DIV",
        "FLOAT_MULT", "FLOAT_SUB", "FLOAT_NEG", "FLOAT_ABS", "FLOAT_SQRT", "CEIL", "FLOOR",
        "ROUND",
    )
}  # fmt: skip
_BOOLEAN = {
    N[name]
    for name in (
        "INT_EQUAL", "INT_NOTEQUAL", "INT_SLESS", "INT_SLESSEQUAL", "INT_LESS", "INT_LESSEQUAL",
        "INT_CARRY", "INT_SCARRY", "INT_SBORROW", "FLOAT_EQUAL", "FLOAT_NOTEQUAL", "FLOAT_LESS",
        "FLOAT_LESSEQUAL", "FLOAT_NAN", "BOOL_NEGATE", "BOOL_XOR", "BOOL_AND", "BOOL_OR",
    )
}  # fmt: skip
_SHIFTS = {N["INT_LEFT"], N["INT_RIGHT"], N["INT_SRIGHT"]}
# Operations another value may arrive through, so nothing is carried across them.
_BARRIERS = {
    TPL_BUILD, N["INDIRECT"], N["PTRSUB"], MACRO, LOAD, STORE, N["BRANCH"], N["CBRANCH"],
    N["BRANCHIND"], N["CALL"], N["CALLIND"], N["CALLOTHER"], N["RETURN"], TPL_LABEL,
}  # fmt: skip
# Grammar alias to opcode, and whether the operands swap (a > b is b < a).
_BINARY = {
    "bool_or": ("BOOL_OR", False), "bool_and": ("BOOL_AND", False), "bool_xor": ("BOOL_XOR", False),
    "int_or": ("INT_OR", False), "int_xor": ("INT_XOR", False), "int_and": ("INT_AND", False),
    "int_equal": ("INT_EQUAL", False), "int_notequal": ("INT_NOTEQUAL", False),
    "float_equal": ("FLOAT_EQUAL", False), "float_notequal": ("FLOAT_NOTEQUAL", False),
    "int_less": ("INT_LESS", False), "int_greater": ("INT_LESS", True),
    "int_lessequal": ("INT_LESSEQUAL", False), "int_greaterequal": ("INT_LESSEQUAL", True),
    "int_sless": ("INT_SLESS", False), "int_sgreater": ("INT_SLESS", True),
    "int_slessequal": ("INT_SLESSEQUAL", False), "int_sgreaterequal": ("INT_SLESSEQUAL", True),
    "float_less": ("FLOAT_LESS", False), "float_greater": ("FLOAT_LESS", True),
    "float_lessequal": ("FLOAT_LESSEQUAL", False), "float_greaterequal": ("FLOAT_LESSEQUAL", True),
    "int_left": ("INT_LEFT", False), "int_right": ("INT_RIGHT", False),
    "int_sright": ("INT_SRIGHT", False), "int_add": ("INT_ADD", False),
    "int_sub": ("INT_SUB", False), "float_add": ("FLOAT_ADD", False),
    "float_sub": ("FLOAT_SUB", False), "int_mult": ("INT_MULT", False),
    "int_div": ("INT_DIV", False), "int_rem": ("INT_REM", False), "int_sdiv": ("INT_SDIV", False),
    "int_srem": ("INT_SREM", False), "float_mult": ("FLOAT_MULT", False),
    "float_div": ("FLOAT_DIV", False),
}  # fmt: skip
_UNARY = {
    "bool_negate": "BOOL_NEGATE", "int_negate": "INT_NEGATE", "int_2comp": "INT_2COMP",
    "float_neg": "FLOAT_NEG",
}  # fmt: skip
_FUNCTIONS = {
    "zext": "INT_ZEXT", "sext": "INT_SEXT", "carry": "INT_CARRY", "scarry": "INT_SCARRY",
    "sborrow": "INT_SBORROW", "nan": "FLOAT_NAN", "abs": "FLOAT_ABS", "sqrt": "FLOAT_SQRT",
    "int2float": "INT2FLOAT", "float2float": "FLOAT2FLOAT", "trunc": "TRUNC", "ceil": "CEIL",
    "floor": "FLOOR", "round": "ROUND", "popcount": "POPCOUNT", "lzcount": "LZCOUNT",
    "cpool": "CPOOLREF", "newobject": "NEW",
}  # fmt: skip


class V:
    """A varnode template."""

    __slots__ = ("offset", "size", "space", "unnamed")

    def __init__(self, space: Const, offset: Const, size: Const, unnamed: bool = False) -> None:
        self.space = space
        self.offset = offset
        self.size = size
        # True for the result of an operation nobody has named yet.
        self.unnamed = unnamed

    def copy(self) -> V:
        return V(self.space, self.offset, self.size)

    @property
    def zero(self) -> bool:
        return self.size == ZERO

    @property
    def local(self) -> bool:
        return self.space == UNIQUE and self.offset[0] == "real"

    def as_tuple(self) -> tuple[Const, Const, Const]:
        return (self.space, self.offset, self.size)


def constant(value: int, size: int = 0) -> V:
    return V(CONST, ("real", value & 0xFFFFFFFFFFFFFFFF), ("real", size))


def handle(index: int, zero_size: bool = False) -> V:
    size: Const = ZERO if zero_size else ("handle", index, SIZE)
    return V(("handle", index, SPACE), ("handle", index, OFFSET), size)


class Op:
    __slots__ = ("code", "ins", "out")

    def __init__(self, code: int, out: V | None, ins: list[V]) -> None:
        self.code = code
        self.out = out
        self.ins = ins

    @property
    def zero(self) -> bool:
        return (self.out is not None and self.out.zero) or any(v.zero for v in self.ins)


@dataclass(slots=True)
class Template:
    ops: list[Op] = field(default_factory=list)
    labels: int = 0
    # The exported handle: space, size, pointer space, offset and size, temporary space and offset.
    result: list[Const] | None = None


@dataclass(slots=True)
class _Scope:
    operands: dict[str, Operand] = field(default_factory=dict)
    parameters: dict[str, int] = field(default_factory=dict)
    # A named temporary: its offset and the size it was declared with.
    locals: dict[str, tuple[int, int]] = field(default_factory=dict)
    labels: dict[str, int] = field(default_factory=dict)


def force_size(varnode: V, size: Const, ops: list[Op]) -> None:
    """Give a varnode with no size one, and with it every use of the same temporary."""
    if not varnode.zero:
        return
    varnode.size = size
    if not varnode.local:
        return
    for op in ops:
        for other in (op.out, *op.ins):
            if other is not None and other.local and other.offset == varnode.offset:
                if (
                    size[0] == "real"
                    and other.size[0] == "real"
                    and other.size[1] not in (0, size[1])
                ):
                    raise SleighError("a temporary is used with two sizes")
                other.size = size


def _match(slot: int, op: Op, inputs_only: bool, ops: list[Op]) -> None:
    target = op.out if slot < 0 else op.ins[slot]
    assert target is not None
    found = None
    if not inputs_only and op.out is not None and not op.out.zero:
        found = op.out
    for varnode in op.ins:
        if found is not None:
            break
        if not varnode.zero:
            found = varnode
    if found is not None:
        force_size(target, found.size, ops)


def fill_sizes(op: Op, ops: list[Op]) -> None:
    """Work out the sizes one operation leaves open from the ones it states."""
    code = op.code
    if code in _SAME_SIZE:
        if op.out is not None and op.out.zero:
            _match(-1, op, False, ops)
        for slot, varnode in enumerate(op.ins):
            if varnode.zero:
                _match(slot, op, False, ops)
    elif code in _BOOLEAN:
        assert op.out is not None
        if op.out.zero:
            force_size(op.out, ("real", 1), ops)
        for slot, varnode in enumerate(op.ins):
            if varnode.zero:
                _match(slot, op, True, ops)
    elif code in _SHIFTS or code == SUBPIECE:
        if code in _SHIFTS:
            assert op.out is not None
            if op.out.zero:
                if not op.ins[0].zero:
                    force_size(op.out, op.ins[0].size, ops)
            elif op.ins[0].zero:
                force_size(op.ins[0], op.out.size, ops)
        # A shift amount or a byte count nobody sized is four bytes.
        if op.ins[1].zero:
            force_size(op.ins[1], ("real", 4), ops)
    elif code == N["CPOOLREF"]:
        assert op.out is not None
        if op.out.zero and not op.ins[0].zero:
            force_size(op.out, op.ins[0].size, ops)
        if op.ins[0].zero and not op.out.zero:
            force_size(op.ins[0], op.out.size, ops)
        for varnode in op.ins[1:]:
            if varnode.zero:
                force_size(varnode, ("real", 8), ops)


def propagate_sizes(ops: list[Op]) -> bool:
    open_ops = []
    for op in ops:
        if op.zero:
            fill_sizes(op, ops)
            if op.zero:
                open_ops.append(op)
    before = len(open_ops) + 1
    while len(open_ops) < before:
        before = len(open_ops)
        still = []
        for op in open_ops:
            fill_sizes(op, ops)
            if op.zero:
                still.append(op)
        open_ops = still
    return not open_ops


class Semantics:
    def __init__(self, spec: Specification, where: Any, enforce_local: bool = False) -> None:
        self.spec = spec
        self.where = where
        # Ghidra's `-e`: a temporary must be made with `local`.
        self.enforce_local = enforce_local
        self.unique = 0
        self.macros: dict[str, tuple[int, Template]] = {}
        self.macro_list: list[Template] = []
        self.scope = _Scope()
        default = spec.space_index(spec.default_space)
        self.pointer_size = spec.spaces[default][2]
        self.default_space: Const = ("spaceid", default)

    def temporary(self) -> V:
        made = V(UNIQUE, ("real", self.unique), ZERO, unnamed=True)
        self.unique += TEMPORARY_STEP
        return made

    # Names.

    def symbol_varnode(self, symbol: Symbol) -> V:
        if symbol.kind == "varnode":
            return V(("spaceid", symbol.space), ("real", symbol.offset), ("real", symbol.size))
        kind = {"start": "start", "end": "next", "next2": "next2"}[symbol.kind]
        return V(CONST, (kind,), ZERO)

    def operand_varnode(self, operand: Operand) -> V:
        symbol = operand.symbol
        if symbol is None or symbol.kind in ("value", "context"):
            return handle(operand.index, True)
        if symbol.kind in FIXED_KINDS:
            return self.symbol_varnode(symbol)
        if symbol.kind.removeprefix("context") in ("valuemap", "name"):
            return handle(operand.index, True)
        return handle(operand.index)

    def variable(self, name: Token) -> V:
        text = str(name)
        scope = self.scope
        if text in scope.locals:
            offset, size = scope.locals[text]
            return V(UNIQUE, ("real", offset), ("real", size))
        if text in scope.parameters:
            return handle(scope.parameters[text])
        if text in scope.operands:
            return self.operand_varnode(scope.operands[text])
        symbol = self.spec.symbols.get(text)
        if symbol is not None and symbol.kind in FIXED_KINDS:
            return self.symbol_varnode(symbol)
        raise SleighError(f"{self.where(name)}: {text} has no value in a semantic block")

    def space(self, name: Token | None) -> Const:
        if name is None:
            return self.default_space
        if name == "const":
            return CONST
        return ("spaceid", self.spec.space_index(str(name)))

    # Expressions. Each returns the operations it needs and the varnode holding its value.

    def operation(self, code: int, *parts: tuple[list[Op], V]) -> tuple[list[Op], V]:
        ops = [op for part in parts for op in part[0]]
        out = self.temporary()
        ops.append(Op(code, out, [part[1] for part in parts]))
        return ops, out

    def append(
        self, code: int, value: tuple[list[Op], V], number_: int, size: int
    ) -> tuple[list[Op], V]:
        ops, varnode = value
        out = self.temporary()
        ops.append(Op(code, out, [varnode, constant(number_, size)]))
        return ops, out

    def bit_range(self, varnode: V, low: int, count: int, at: Any) -> tuple[list[Op], V]:
        """Bits `low` to `low + count` of a varnode, as cheaply as they can be had."""
        if count == 0:
            raise SleighError(f"{self.where(at)}: a bit range of no bits")
        final = (count + 7) // 8
        mask_needed = count % 8 != 0
        truncate = True
        if low == 0 and not mask_needed and varnode.space[0] == "handle" and varnode.zero:
            varnode.size = ("real", final)
            return [], varnode
        shorter = self.truncated(varnode, low, count)
        if shorter is not None:
            return [], shorter
        if varnode.size[0] == "real" and varnode.size[1] > 0:
            bits = varnode.size[1] * 8
            truncate = final < varnode.size[1]
            if low >= bits or low + count > bits:
                raise SleighError(f"{self.where(at)}: bit range past the end of the value")
            if mask_needed and low + count == bits:
                mask_needed = False
        shift = 0
        if truncate and low % 8 == 0:
            shift, low = low // 8, 0
        if low == 0 and not truncate and not mask_needed:
            raise SleighError(f"{self.where(at)}: a bit range that changes nothing")
        value: tuple[list[Op], V] = ([], varnode)
        if low:
            value = self.append(N["INT_RIGHT"], value, low, 4)
        if truncate:
            value = self.append(SUBPIECE, value, shift, 4)
        if mask_needed:
            value = self.append(N["INT_AND"], value, (1 << count) - 1, final)
        force_size(value[1], ("real", final), value[0])
        return value

    def truncated(self, base: V, low: int, count: int) -> V | None:
        """Part of a register or operand named directly, when it falls on whole bytes."""
        first, size = low // 8, count // 8
        full = 0
        if base.size[0] == "real":
            full = base.size[1]
            if full == 0:
                return None
            if first + size > full:
                raise SleighError("bit range out of bounds")
        if low % 8 or count % 8:
            return None
        if base.offset[0] == "handle":
            # Counted from the least significant byte until operand sizes are known.
            offset: Const = ("handle", base.offset[1], OFFSET_PLUS, first)
        elif base.offset[0] == "real":
            if base.size[0] != "real":
                raise SleighError("could not take a bit range of this value")
            plus = full - (first + size) if self.spec.big_endian else first
            offset = ("real", base.offset[1] + plus)
        else:
            return None
        return V(base.space, offset, ("real", size))

    def expression(self, tree: Any) -> tuple[list[Op], V]:
        kind = tree.data
        children = tree.children
        if kind == "primary":
            return self.expression(children[1])
        if kind == "integer_const":
            return [], constant(number(children[0]))
        if kind == "name_ref":
            name = children[0]
            if self.is_bit_range(name):
                register, low, count = self.spec.bit_ranges[str(name)]
                return self.bit_range(self.symbol_varnode(register), low, count, name)
            return [], self.variable(name)
        if kind == "truncate":
            inner, _, size = children
            if inner.data == "integer_const":
                return [], constant(number(inner.children[0]), number(size))
            if inner.data != "name_ref":
                raise SleighError(f"{self.where(tree)}: only a name or a number takes a size")
            return self.bit_range(self.variable(inner.children[0]), 0, number(size) * 8, tree)
        if kind == "bits":
            name, _, low, _, count, _ = children
            return self.bit_range(self.variable(name), number(low), number(count), tree)
        if kind == "subpiece":
            value = self.expression(children[0])
            return self.operation(SUBPIECE, value, ([], constant(number(children[2]))))
        if kind == "address_of":
            _, _, size, name = children
            return [], self.address_of(self.variable(name), 0 if size is None else number(size))
        if kind == "load":
            return self.load(children[1], self.expression(children[2]))
        if kind == "apply":
            return self.apply(tree)
        if kind in _BINARY:
            name, swap = _BINARY[kind]
            left, right = self.expression(children[0]), self.expression(children[2])
            return (
                self.operation(N[name], right, left)
                if swap
                else self.operation(N[name], left, right)
            )
        if kind in _UNARY:
            return self.operation(N[_UNARY[kind]], self.expression(children[1]))
        raise SleighError(f"{self.where(tree)}: unknown expression form {kind}")

    def is_bit_range(self, name: Token) -> bool:
        text = str(name)
        scope = self.scope
        return (
            text in self.spec.bit_ranges
            and text not in scope.locals
            and text not in scope.operands
            and text not in scope.parameters
        )

    def address_of(self, varnode: V, size: int) -> V:
        if size == 0 and varnode.space[0] == "spaceid":
            size = self.spec.spaces[varnode.space[1]][2]
        if varnode.offset[0] == "real" and varnode.space[0] == "spaceid":
            word = self.spec.spaces[varnode.space[1]][3]
            return constant(varnode.offset[1] // word, size)
        return V(CONST, varnode.offset, ("real", size))

    def star(self, star: Any) -> tuple[Const, int]:
        _, name, _, _, size = star.children
        return self.space(name), 0 if size is None else number(size)

    def load(self, star: Any, pointer: tuple[list[Op], V]) -> tuple[list[Op], V]:
        space, size = self.star(star)
        ops, address = pointer
        out = self.temporary()
        ops.append(Op(LOAD, out, [V(CONST, space, ("real", 8)), address]))
        if size:
            force_size(out, ("real", size), ops)
        return ops, out

    def arguments(self, tree: Any) -> list[tuple[list[Op], V]]:
        return [self.expression(child) for child in tree.children if isinstance(child, Tree)]

    def apply(self, tree: Any) -> tuple[list[Op], V]:
        name = tree.children[0]
        arguments = self.arguments(tree)
        text = str(name)
        if text in _FUNCTIONS:
            return self.operation(N[_FUNCTIONS[text]], *arguments)
        symbol = self.spec.symbols.get(text)
        if symbol is not None and symbol.kind == "userop":
            return self.operation(N["CALLOTHER"], ([], constant(symbol.index, 4)), *arguments)
        # A value followed by a number in parentheses drops that many low bytes.
        if len(arguments) == 1 and arguments[0][1].space == CONST and not arguments[0][0]:
            return self.operation(SUBPIECE, ([], self.variable(name)), arguments[0])
        raise SleighError(f"{self.where(name)}: {text} is not a function")

    # Statements.

    def set_output(self, value: tuple[list[Op], V], target: V) -> list[Op]:
        """Make `target` hold the value: the last operation writes it, or a copy does."""
        ops, varnode = value
        if varnode.unnamed:
            ops[-1].out = target
        else:
            ops.append(Op(COPY, target, [varnode]))
        return ops

    def new_local(self, name: Token, value: tuple[list[Op], V], size: int) -> list[Op]:
        made = self.temporary()
        made.unnamed = False
        if size:
            made.size = ("real", size)
        elif value[1].size[0] == "real" and value[1].size[1]:
            made.size = value[1].size
        self.scope.locals[str(name)] = (made.offset[1], made.size[1])
        return self.set_output(value, made)

    def known(self, name: Token) -> bool:
        text = str(name)
        scope = self.scope
        if text in scope.locals or text in scope.operands or text in scope.parameters:
            return True
        symbol = self.spec.symbols.get(text)
        return symbol is not None and symbol.kind in FIXED_KINDS

    def label(self, name: Token) -> int:
        labels = self.scope.labels
        return labels.setdefault(str(name), len(labels))

    def target(self, tree: Any) -> V:
        kind = tree.data
        children = tree.children
        if kind == "to_label":
            return V(CONST, ("relative", self.label(children[1])), ("real", 4))
        if kind == "to_constant":
            return V(("curspace",), ("real", number(children[0])), ("curspace_size",))
        if kind == "to_address":
            space = self.spec.space_index(str(children[2]))
            return V(
                ("spaceid", space),
                ("real", number(children[0])),
                ("real", self.spec.spaces[space][2]),
            )
        name = children[0]
        text = str(name)
        if text in self.scope.operands and text not in self.scope.locals:
            operand = self.scope.operands[text]
            operand.is_code = True
            return self.operand_varnode(operand)
        symbol = self.spec.symbols.get(text)
        if symbol is not None and symbol.kind in ("start", "end", "next2"):
            kind = {"start": "start", "end": "next", "next2": "next2"}[symbol.kind]
            return V(("curspace",), (kind,), ("curspace_size",))
        return self.variable(name)

    def statement(self, tree: Any, ops: list[Op]) -> None:
        kind = tree.data
        c = tree.children
        if kind in ("assign", "assign_local", "assign_sized", "assign_local_sized"):
            name = c[1] if "local" in kind else c[0]
            size = number(c[-4]) if "sized" in kind else 0
            value = self.expression(c[-2])
            if "local" in kind or not self.known(name):
                if self.is_bit_range(name) and "local" not in kind:
                    raise SleighError(f"{self.where(name)}: assignment to a bit range")
                if self.enforce_local and "local" not in kind:
                    raise SleighError(
                        f"{self.where(name)}: Must use 'local' keyword to define symbol '{name}'"
                    )
                ops += self.new_local(name, value, size)
            elif size:
                raise SleighError(f"{self.where(name)}: {name} already has a size")
            else:
                ops += self.set_output(value, self.variable(name))
        elif kind in ("declare", "declare_sized"):
            made = self.temporary()
            size = number(c[3]) if kind == "declare_sized" else 0
            self.scope.locals[str(c[1])] = (made.offset[1], size)
        elif kind == "store":
            space, size = self.star(c[1])
            pointer, value = self.expression(c[2]), self.expression(c[4])
            ops += pointer[0] + value[0]
            ops.append(Op(STORE, None, [V(CONST, space, ("real", 8)), pointer[1], value[1]]))
            force_size(value[1], ("real", size), ops)
        elif kind == "assign_bits":
            ops += self.assign_bits(self.variable(c[0]), number(c[2]), number(c[4]), c[7])
        elif kind == "invoke":
            self.invoke(tree, ops)
        elif kind == "build":
            operand = self.scope.operands.get(str(c[1]))
            if operand is None:
                raise SleighError(f"{self.where(tree)}: {c[1]} is not an operand")
            ops.append(Op(TPL_BUILD, None, [constant(operand.index, 4)]))
        elif kind == "goto":
            ops.append(Op(N["BRANCH"], None, [self.target(c[1])]))
        elif kind == "branch_if":
            condition = self.expression(c[1])
            ops += condition[0]
            ops.append(Op(N["CBRANCH"], None, [self.target(c[3]), condition[1]]))
        elif kind == "call":
            ops.append(Op(N["CALL"], None, [self.target(c[1])]))
        elif kind in ("goto_indirect", "call_indirect", "return_indirect"):
            code = {"goto_indirect": "BRANCHIND", "call_indirect": "CALLIND"}.get(kind, "RETURN")
            value = self.expression(c[2])
            ops += value[0]
            ops.append(Op(N[code], None, [value[1]]))
        elif kind == "label":
            ops.append(Op(TPL_LABEL, None, [constant(self.label(c[1]), 4)]))
        else:
            raise SleighError(f"{self.where(tree)}: {kind} is not supported")

    def assign_bits(self, target: V, low: int, count: int, tree: Any) -> list[Op]:
        """Write a value into bits `low` to `low + count` of a varnode."""
        if count == 0:
            raise SleighError(f"{self.where(tree)}: a bit range of no bits")
        small = (count + 7) // 8
        widen = True
        if target.size[0] == "real":
            full = target.size[1]
            if full:
                widen = full > small
            if low + count > full * 8 or (low == 0 and count == full * 8):
                raise SleighError(f"{self.where(tree)}: a bad bit range to assign to")
        value = self.expression(tree)
        force_size(value[1], ("real", small), value[0])
        whole = self.truncated(target, low, count)
        if whole is not None:
            return [*value[0], Op(COPY, whole, [value[1]])]
        if low + count > 64:
            raise SleighError(f"{self.where(tree)}: a bit range past the first 64 bits")
        keep = ~(((1 << count) - 1) << low) & 0xFFFFFFFFFFFFFFFF
        kept = self.append(N["INT_AND"], ([], target), keep, 0)
        if widen:
            value = self.operation(N["INT_ZEXT"], value)
        if low:
            value = self.append(N["INT_LEFT"], value, low, 4)
        joined = Op(N["INT_OR"], target.copy(), [kept[1], value[1]])
        return [*kept[0], *value[0], joined]

    def invoke(self, tree: Any, ops: list[Op]) -> None:
        name = tree.children[0]
        text = str(name)
        arguments = self.arguments(tree)
        for argument in arguments:
            ops += argument[0]
        if text in self.macros:
            index = self.macros[text][0]
            ops.append(Op(MACRO, None, [constant(index), *(a[1] for a in arguments)]))
            return
        symbol = self.spec.symbols.get(text)
        if symbol is None or symbol.kind != "userop":
            raise SleighError(f"{self.where(name)}: {text} is neither a macro nor an operation")
        ops.append(
            Op(N["CALLOTHER"], None, [constant(symbol.index, 4), *(a[1] for a in arguments)])
        )

    def block(self, statements: list[Any]) -> Template:
        """Compile statements in the current scope; an export must come last."""
        made = Template()
        for tree in statements:
            if tree.data == "export":
                made.result = self.export(tree.children[1], made.ops)
            else:
                self.statement(tree, made.ops)
        made.labels = len(self.scope.labels)
        return made

    def export(self, tree: Any, ops: list[Op]) -> list[Const]:
        if tree.data == "load" and tree.children[2].data == "name_ref":
            name = tree.children[2].children[0]
            if not self.is_bit_range(name):
                # The value lives in memory at an address: a handle the user can read or write.
                space, size = self.star(tree.children[1])
                pointer = self.variable(name)
                made = self.temporary()
                return [space, ("real", size), pointer.space, pointer.offset, pointer.size,
                        UNIQUE, made.offset]  # fmt: skip
        value_ops, varnode = self.expression(tree)
        ops += value_ops
        return [varnode.space, varnode.size, ZERO, varnode.offset, ZERO, ZERO, ZERO]

    # Macros.

    def macro(self, tree: Any) -> None:
        children = tree.children
        name = str(children[1])
        parameters = [str(t) for t in children[3:] if isinstance(t, Token) and t.type == "IDENT"]
        statements = [child for child in children if isinstance(child, Tree)]
        self.scope = _Scope(parameters={text: index for index, text in enumerate(parameters)})
        made = self.block(statements)
        self.expand(made)
        propagate_sizes(made.ops)
        self.macros[name] = (len(self.macro_list), made)
        self.macro_list.append(made)

    def expand(self, template: Template) -> None:
        """Put each macro's operations where it was called, with its arguments."""
        result: list[Op] = []
        for op in template.ops:
            if op.code != MACRO:
                result.append(op)
                continue
            macro = self.macro_list[op.ins[0].offset[1]]
            arguments = op.ins[1:]
            base = template.labels
            for inner in macro.ops:
                if inner.code == TPL_LABEL:
                    result.append(Op(TPL_LABEL, None, [constant(inner.ins[0].offset[1] + base, 4)]))
                    continue
                out = None
                if inner.out is not None:
                    out, plus = self.transfer(inner.out, arguments, base)
                    if plus is not None:
                        raise SleighError("a macro writes part of an argument that is a temporary")
                ins = []
                for varnode in inner.ins:
                    made, plus = self.transfer(varnode, arguments, base)
                    if plus is not None:
                        # Part of a temporary is taken with an operation of its own.
                        if varnode.size[0] != "real":
                            raise SleighError("a macro takes part of an argument of no known size")
                        whole = arguments[varnode.offset[1]]
                        part = self.temporary()
                        part.size = varnode.size
                        result.append(Op(SUBPIECE, part, [whole.copy(), constant(plus, 4)]))
                        made = part.copy()
                    ins.append(made)
                result.append(Op(inner.code, out, ins))
            template.labels += macro.labels
        template.ops = result

    def transfer(self, varnode: V, arguments: list[V], base: int) -> tuple[V, int | None]:
        """A macro's varnode with the call's arguments put in.

        The number is the byte offset the caller must take with an operation,
        when the varnode was part of an argument that has no place of its own.
        """
        if varnode.offset[0] == "relative":
            return V(varnode.space, ("relative", varnode.offset[1] + base), varnode.size), None
        made = varnode.copy()
        made.space = self.transfer_const(made.space, arguments)
        plus = made.offset[0] == "handle" and made.offset[2] == OFFSET_PLUS
        made.offset = self.transfer_const(made.offset, arguments)
        made.size = self.transfer_const(made.size, arguments)
        if plus and (made.local or arguments[varnode.offset[1]].zero):
            return made, varnode.offset[3]
        return made, None

    @staticmethod
    def transfer_const(const: Const, arguments: list[V]) -> Const:
        if const[0] != "handle":
            return const
        argument = arguments[const[1]]
        select = const[2]
        if select == SPACE:
            return argument.space
        if select == SIZE:
            return argument.size
        if select == OFFSET:
            return argument.offset
        offset = argument.offset
        if offset[0] == "real":
            return ("real", offset[1] + const[3])
        if offset[0] == "handle" and offset[2] == OFFSET:
            return ("handle", offset[1], OFFSET_PLUS, const[3])
        raise SleighError("a macro takes part of an argument it cannot")

    # Constructors.

    def constructor(self, made: Constructor) -> None:
        if made.body is None:
            return
        self.scope = _Scope(operands={operand.name: operand for operand in made.operands})
        statements = [child for child in made.body.children if isinstance(child, Tree)]
        try:
            template = self.block(statements)
            if not template.ops and template.result is None:
                self.spec.nops.append(f"{self.spec.source_files[made.source]}:{made.line}")
            if template.result is not None and made.table.name == "instruction":
                raise SleighError("Cannot have export statement in root constructor")
            self.expand(template)
            # Every table operand is built: where the block says, or else first.
            built = {op.ins[0].offset[1] for op in template.ops if op.code == TPL_BUILD}
            # The reference numbers operands as the display names them, then the rest,
            # and puts each missing build in front of the ones before it.
            shown = [piece for piece in made.pieces if isinstance(piece, Operand)]
            for operand in shown + [o for o in made.operands if o not in shown]:
                table = operand.symbol is not None and operand.symbol.kind == "subtable"
                if table and operand.index not in built:
                    template.ops.insert(0, Op(TPL_BUILD, None, [constant(operand.index, 4)]))
            if not propagate_sizes(template.ops):
                raise SleighError("could not work out the size of every value")
            self.force_export_size(template)
        except SleighError as error:
            # Most errors say their own line; the rest are given the constructor's.
            file = self.spec.source_files[made.source]
            if str(error).startswith(f"{file}:"):
                raise
            raise SleighError(f"{file}:{made.line}: {error}") from None
        made.template = template

    def force_export_size(self, template: Template) -> None:
        result = template.result
        if result is None:
            return
        if result[2] == UNIQUE and result[4] == ZERO:
            size: Const = ("real", self.pointer_size)
            pointer = V(result[2], result[3], result[4])
            force_size(pointer, size, template.ops)
            result[4] = size
        elif result[0] == UNIQUE and result[1] == ZERO:
            for op in template.ops:
                for varnode in (op.out, *op.ins):
                    named = varnode is not None and varnode.local and varnode.offset == result[3]
                    if named and not varnode.zero:
                        result[1] = varnode.size
                        return


def mark_truncations(spec: Specification, made: Constructor, exports: dict[str, int]) -> None:
    """Give each part of an operand the two byte offsets the decoder reads.

    The high half is the shift for a constant, counted from the least significant
    byte. The low half is the offset into a place in memory or a register, which a
    big-endian target counts from the other end of the operand.
    """
    for op in made.template.ops:
        for varnode in (op.out, *op.ins):
            if varnode is None or varnode.offset[0] != "handle":
                continue
            if varnode.offset[2] != OFFSET_PLUS:
                continue
            _, index, _, first = varnode.offset
            whole = known_size(("handle", index, SIZE), made, exports)
            part = varnode.size[1] if varnode.size[0] == "real" else whole + 1
            if whole <= 0 or first + part > whole:
                where = f"{spec.source_files[made.source]}:{made.line}"
                raise SleighError(f"{where}: part of an operand past its end")
            low = whole - (first + part) if spec.big_endian else first
            varnode.offset = ("handle", index, OFFSET_PLUS, first << 16 | low)


def _may_overlap(a: V, b: V) -> bool:
    if CONST in (a.space, b.space):
        return False
    if (a.space == UNIQUE) != (b.space == UNIQUE):
        return False
    if a.space[0] != "spaceid" or b.space[0] != "spaceid":
        return True
    if a.space != b.space:
        return False
    if a.offset[0] != "real" or b.offset[0] != "real" or a.size[0] != "real" or b.size[0] != "real":
        return True
    return not (
        b.offset[1] + b.size[1] - 1 < a.offset[1] or b.offset[1] > a.offset[1] + a.size[1] - 1
    )


def _interferes(varnode: V, op: Op, check_reads: bool) -> bool:
    if op.code in _BARRIERS:
        return True
    if check_reads and any(_may_overlap(varnode, other) for other in op.ins):
        return True
    return op.out is not None and _may_overlap(varnode, op.out)


def export_size(table: Symbol, exports: dict[str, int]) -> int:
    """The size the constructors of a table export, or 0 when it is not known."""
    if table.name not in exports:
        exports[table.name] = 0
        for made in table.constructors:
            template = made.template
            if template is not None and template.result is not None:
                exports[table.name] = known_size(template.result[1], made, exports)
                if exports[table.name]:
                    break
    return exports[table.name]


def known_size(const: Const, made: Constructor, exports: dict[str, int]) -> int:
    """A size in bytes, looked up through the operand it names; 0 when not known."""
    if const[0] == "real":
        return const[1]
    if const[0] != "handle" or const[2] != SIZE:
        return 0
    symbol = made.operands[const[1]].symbol
    if symbol is None:
        return 0
    if symbol.kind == "varnode":
        return symbol.size
    if symbol.kind.endswith("varlist"):
        return next((register.size for register in symbol.attached if register is not None), 0)
    if symbol.kind == "subtable":
        return export_size(symbol, exports)
    return 0


def optimize(made: Constructor, exports: dict[str, int]) -> None:
    """Remove copies to and from temporaries that are written once and read once.

    `exports` remembers the export size of each table between calls.
    """
    template: Template = made.template
    ops = template.ops
    # An extension or truncation that changes no size is a copy.
    for op in ops:
        size = 0 if op.out is None else known_size(op.out.size, made, exports)
        same = size != 0 and size == known_size(op.ins[0].size, made, exports)
        if same and op.code in (N["INT_ZEXT"], N["INT_SEXT"]):
            op.code = COPY
        elif same and op.code == SUBPIECE and op.ins[1].offset == ("real", 0):
            op.code = COPY
            del op.ins[1]
    while True:
        records: dict[int, list[int]] = {}
        # A temporary used in parts, or at two sizes, is left alone.
        shapes: dict[int, set[tuple[Const, Const]]] = {}
        # Per temporary: write position, write count, read position, read slot, read count.
        for place, op in enumerate(ops):
            for slot, varnode in enumerate(op.ins):
                if varnode.local:
                    whole = varnode.offset[1] & ~0xFF
                    shapes.setdefault(whole, set()).add((varnode.offset, varnode.size))
                    record = records.setdefault(whole, [0, 0, 0, 0, 0])
                    record[2], record[3] = place, slot
                    record[4] += 1
            if op.out is not None and op.out.local:
                whole = op.out.offset[1] & ~0xFF
                shapes.setdefault(whole, set()).add((op.out.offset, op.out.size))
                record = records.setdefault(whole, [0, 0, 0, 0, 0])
                record[0] = place
                record[1] += 1
        result = template.result
        if result is not None:
            # A temporary the export names is never folded away.
            if result[2] == UNIQUE and result[3][0] == "real":
                records.setdefault(result[3][1] & ~0xFF, [0, 0, 0, 0, 0])[4] += 2
            if result[0] == UNIQUE and result[2][0] == "real" and result[3][0] == "real":
                records.setdefault(result[3][1] & ~0xFF, [0, 0, 0, 0, 0])[4] += 2
        change = None
        for offset in sorted(records):
            write, writes, read, slot, reads = records[offset]
            if writes != 1 or reads != 1 or len(shapes[offset]) != 1:
                continue
            if write >= read:
                raise SleighError("a temporary is read before it is written")
            between = ops[write + 1 : read]
            if ops[read].code == COPY:
                target = ops[read].out
                assert target is not None
                if not any(_interferes(target, op, True) for op in between):
                    change = ("back", write, read, slot)
                    break
            if ops[write].code == COPY:
                source = ops[write].ins[0]
                if not any(_interferes(source, op, False) for op in between):
                    change = ("forward", write, read, slot)
                    break
        if change is None:
            return
        direction, write, read, slot = change
        if direction == "back":
            out = ops[read].out
            assert out is not None
            ops[write].out = out.copy()
            del ops[read]
        else:
            ops[read].ins[slot] = ops[write].ins[0].copy()
            del ops[write]
