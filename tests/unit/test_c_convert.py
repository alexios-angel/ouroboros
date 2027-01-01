"""The casts C needs written, so that what is printed is what the tree means."""

from __future__ import annotations

import itertools
import json
import operator
import random
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from functools import partialmethod
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from tests.unit.test_clike_passes import COMPARES, Built, param
from xdsl.dialects.builtin import ArrayAttr, IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Region, SSAValue

from ouroboros.codegen.c_spelling import c_type
from ouroboros.core.registry import registry
from ouroboros.dialects import clike, cs
from ouroboros.passes.c.convert import literal, literal_type, written_type
from ouroboros.passes.clike.numbers import COMPARE, Kind, common, divided, fit, promoted

CONTEXT = SimpleNamespace(
    analysis=SimpleNamespace(program=None, pointer_size=8), options={}, notes={}
)
NUMBERS = [clike.IntType.of(bits, signed) for bits in (8, 16, 32, 64) for signed in (False, True)]
ARITHMETIC = {
    "+": operator.add, "-": operator.sub, "*": operator.mul,
    "&": operator.and_, "|": operator.or_, "^": operator.xor,
}  # fmt: skip


def shape(kind: Attribute) -> tuple[int, bool, int]:
    assert isinstance(kind, clike.IntType)
    return kind.bits.data, bool(kind.signed.data), 0


# The largest number of 64 bits.
MOST = (1 << 64) - 1
# How often each function made at random is called.
CALLS = 6
needs_gcc = pytest.mark.skipif(shutil.which("gcc") is None, reason="needs gcc")


class Made(Built):
    """A function that gives back an expression made at random, and what it means: each part
    of it worked out in the type the tree gives it, and not in the one C would."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)
        super().__init__(self.random.choice(NUMBERS))
        self.function.properties["sym_name"] = StringAttr(f"f{seed}")
        # Few types to a function, so that what is made in one is often used in it, and more
        # of those C makes an `int` of.
        self.kinds = self.random.choices(NUMBERS, weights=(3, 3, 3, 3, 2, 2, 1, 1), k=3)
        self.params = []
        for index, kind in enumerate(self.kinds):
            properties = {"sym_name": StringAttr(f"p{index}")}
            param = clike.ParamOp(properties=properties, result_types=[clike.LValueType(kind)])
            self.body.add_op(param)
            self.params.append(param.result)
        self.root = self.made(4)
        self.returning(self.root)

    def constant(self, value: int, kind: Attribute) -> SSAValue:
        value = fit(value, shape(kind))
        return self.add(clike.ConstOp(properties={"value": IntAttr(value)}, result_types=[kind]))

    def cast(self, value: SSAValue, kind: Attribute) -> SSAValue:
        return self.add(clike.CastOp(operands=[value], result_types=[kind]))

    def made(self, depth: int, kind: Attribute | None = None) -> SSAValue:
        """An expression, of the type `kind` where one is asked for."""
        value = self.any(depth)
        return value if kind in (None, value.type) else self.cast(value, kind)

    def leaf(self, kind: Attribute) -> SSAValue:
        """A parameter, or a number near an end of the type `kind`."""
        if self.random.random() < 0.3:
            top = 1 << (shape(kind)[0] - 1)
            near = self.random.choice((0, 1, 7, 255, top - 1, top, 2 * top - 1))
            return self.constant(near, kind)
        return self.read(self.random.choice(self.params))

    def any(self, depth: int) -> SSAValue:
        pick = self.random.random()
        kind = self.random.choice(self.kinds)
        if not depth or pick < 0.1:
            return self.leaf(kind)
        if pick < 0.2:
            return self.cast(self.made(depth - 1), self.random.choice([*NUMBERS, clike.BOOL]))
        if pick < 0.27:
            symbol = self.random.choice("-~!")
            value = self.made(depth - 1, None if symbol == "!" else kind)
            return self.operated(
                clike.UnaryOp, symbol, clike.BOOL if symbol == "!" else kind, value
            )
        if pick < 0.35:
            # An arm may be of another type than the choice, which converts it.
            kinds = (None, *self.random.choices((None, kind), k=2))
            parts = [self.made(depth - 1, asked) for asked in kinds]
            return self.add(clike.SelectOp(operands=parts, result_types=[kind]))
        if pick < 0.47:
            sides = self.made(depth - 1), self.made(depth - 1)
            symbol = self.random.choice([*COMPARES, "&&", "||"])
            return self.operated(clike.BinaryOp, symbol, clike.BOOL, *sides)
        lhs = self.made(depth - 1, kind)
        if pick < 0.57:
            by = self.constant(self.random.randrange(shape(kind)[0]), clike.IntType.of(32, True))
            return self.operated(clike.BinaryOp, self.random.choice(("<<", ">>")), kind, lhs, by)
        if pick < 0.67:
            by = self.constant(self.random.choice((1, 3, 10, 100)), kind)
            return self.operated(clike.BinaryOp, self.random.choice("/%"), kind, lhs, by)
        rhs = self.made(depth - 1, kind)
        return self.operated(clike.BinaryOp, self.random.choice(list(ARITHMETIC)), kind, lhs, rhs)

    def operated(self, op: Any, symbol: str, kind: Attribute, *sides: SSAValue) -> SSAValue:
        return self.add(
            op(operands=list(sides), properties={"op": StringAttr(symbol)}, result_types=[kind])
        )

    def asked(self) -> tuple[str, int]:
        """A call of the function with numbers made at random, and what it has to give."""
        sizes = [shape(kind) for kind in self.kinds]
        values = [self.number(size) for size in sizes]
        found = meaning(self.root, dict(zip(self.params, values, strict=True)))
        passed = ", ".join(
            f"({c_type(size[0], size[1])}){value & MOST:#x}ull"
            for size, value in zip(sizes, values, strict=True)
        )
        name = self.function.sym_name.data
        return f"{name}({passed})", fit(found, shape(self.function.returns)) & MOST

    def number(self, size: Kind) -> int:
        """Any number of a type, or, more often, one at an end of it."""
        if self.random.random() < 0.7:
            top = 1 << size[0] - 1
            return fit(self.random.choice((0, 1, -1, top, top - 1, 77)), size)
        return fit(self.random.getrandbits(64), size)


def meaning(value: SSAValue, given: dict[SSAValue, int]) -> int:
    """What an expression means where the parameters are as `given`."""
    op, kind = value.owner, shape(value.type)
    if isinstance(op, clike.ConstOp):
        return op.value.data
    if isinstance(op, clike.ReadOp):
        return given[op.place]
    sides = [meaning(side, given) for side in op.operands]
    if isinstance(op, clike.CastOp):
        return fit(sides[0], kind)
    if isinstance(op, clike.SelectOp):
        return fit(sides[1] if sides[0] else sides[2], kind)
    assert isinstance(op, clike.UnaryOp | clike.BinaryOp)
    symbol = op.op.data
    if isinstance(op, clike.UnaryOp):
        return fit({"-": -sides[0], "~": ~sides[0], "!": not sides[0]}[symbol], kind)
    if symbol in ("&&", "||"):
        return int(all(sides) if symbol == "&&" else any(sides))
    if symbol in COMPARE:
        shared = common(shape(op.lhs.type), shape(op.rhs.type))
        return int(COMPARE[symbol](*(fit(side, shared) for side in sides)))
    if symbol in ("/", "%"):
        made = divided(*(fit(side, promoted(kind)) for side in sides), symbol)
        assert made is not None
        return fit(made, kind)
    if symbol in ("<<", ">>"):
        return fit(sides[0] << sides[1] if symbol == "<<" else sides[0] >> sides[1], kind)
    return fit(ARITHMETIC[symbol](*sides), kind)


def ran(tmp_path: Path, text: str) -> list[int]:
    """The numbers a program of C prints."""
    head = "#include <stdbool.h>\n#include <stdint.h>\n#include <stdio.h>\n"
    wide = "typedef unsigned __int128 uint128_t;\n"
    (tmp_path / "f.c").write_text(head + wide + text)
    made = ["gcc", "-w", "-fno-strict-overflow", "-o", tmp_path / "f", tmp_path / "f.c"]
    subprocess.run(made, check=True)
    done = subprocess.run([tmp_path / "f"], capture_output=True, text=True, check=True)
    return [int(line) for line in done.stdout.split()]


# What C has for each type of number, by a number that tells it from the others.
SHOWN = """\
#define SHOW(x) printf("%llu %llu %d\\n", (unsigned long long)((uint128_t)(x) >> 64), \\
    (unsigned long long)(x), 10 * (int)sizeof(x) + ((__typeof__(x))-1 < 0))
int main(void)
{
"""


@needs_gcc
def test_a_number_is_written_as_c_reads_it(tmp_path: Path) -> None:
    ends = [1 << at for at in (0, 7, 10, 31, 32, 40, 63, 64, 100, 127)]
    near = {sign * end + by for end in ends for by in (-1, 0, 1, 86399) for sign in (1, -1)}
    asked, wanted = [], []
    for kind in (*NUMBERS, clike.IntType.of(128), clike.IntType.of(128, True)):
        held = {fit(value, shape(kind)) for value in near}
        for value, mask in itertools.product(sorted(held), (False, True)):
            found = shape(literal_type(value, kind, mask))
            asked.append(f"    SHOW({literal(value, kind, mask)});")
            wanted += [value >> 64 & MOST, value & MOST, 10 * (found[0] // 8) + found[1]]
    assert ran(tmp_path, SHOWN + "\n".join(asked) + "\n}\n") == wanted


@needs_gcc
@pytest.mark.parametrize("before", [(), ("operators", "c_casts")], ids=["", "with casts left out"])
def test_what_c_makes_of_the_text_is_what_the_tree_means(
    before: tuple[str, ...], tmp_path: Path
) -> None:
    texts: list[str] = []
    asked: list[tuple[str, int]] = []
    for seed in range(1000):
        f = Made(seed)
        asked += [f.asked() for _ in range(CALLS)]
        texts.append(f.printed(*before, "c_convert", context=CONTEXT))
    lines = "\n".join(f'    printf("%llu\\n", (unsigned long long)({call}));' for call, _ in asked)
    found = ran(tmp_path, f"{''.join(texts)}int main(void)\n{{\n{lines}\n}}\n")
    wrong = [
        (call, hex(gave), hex(meant), texts[at // CALLS])
        for at, ((call, meant), gave) in enumerate(zip(asked, found, strict=True))
        if gave != meant
    ]
    assert not wrong, f"{len(wrong)} of {len(asked)}\n" + "\n".join(map(str, wrong[0]))


class Program:
    """A program with one function of its own, and the type it was written with."""

    @staticmethod
    def function_named(name: str) -> SimpleNamespace | None:
        signature = json.dumps({"params": 2, "returns": True, "clike": str(OWN)})
        return SimpleNamespace(thunk=None, signature=signature) if name == "own" else None

    @staticmethod
    def meta(key: str) -> str | None:
        return None


U8, U32, U64 = (clike.IntType.of(bits) for bits in (8, 32, 64))
I8, I32, I64 = (clike.IntType.of(bits, True) for bits in (8, 32, 64))
REAL = clike.FloatType.of(32)
BYTES, NUMBERS_AT, LETTERS = (clike.PointerType(kind) for kind in (U8, U32, I8))
OWN = clike.FunctionType(U32, ArrayAttr([NUMBERS_AT, U8]))
HELD = {
    "byte": U8, "low": I8, "n": U32, "s": I32, "x": U64, "y": I64, "real": REAL, "p": BYTES,
    "q": NUMBERS_AT, "a": clike.ArrayType(U32, IntAttr(4)), "to": clike.PointerType(OWN),
}  # fmt: skip


@dataclass(frozen=True)
class Term:
    """An expression, made of others with Python's operators: each has the type of its left
    side, and a number put to one is of its type."""

    f: Built
    value: SSAValue

    def side(self, other: Term | int) -> SSAValue:
        if isinstance(other, Term):
            return other.value
        kind = self.value.type if isinstance(self.value.type, clike.IntType) else U64
        return self.f.add(clike.ConstOp(properties={"value": IntAttr(other)}, result_types=[kind]))

    def made(self, symbol: str, other: Term | int) -> Term:
        kind = clike.BOOL if symbol in (*COMPARES, "&&", "||") else self.value.type
        operands, properties = [self.value, self.side(other)], {"op": StringAttr(symbol)}
        made = clike.BinaryOp(operands=operands, properties=properties, result_types=[kind])
        return Term(self.f, self.f.add(made))

    def unary(self, symbol: str) -> Term:
        operands, properties = [self.value], {"op": StringAttr(symbol)}
        kinds = [clike.BOOL if symbol == "!" else self.value.type]
        made = clike.UnaryOp(operands=operands, properties=properties, result_types=kinds)
        return Term(self.f, self.f.add(made))

    def to(self, kind: Attribute) -> Term:
        return Term(self.f, self.f.add(clike.CastOp(operands=[self.value], result_types=[kind])))

    def left_out(self, kind: Attribute) -> Term:
        """A cast that is not written, as C makes it by itself."""
        operands, properties = [self.value], {"implicit": IntAttr(1)}
        made = clike.CastOp(operands=operands, properties=properties, result_types=[kind])
        return Term(self.f, self.f.add(made))

    def at(self, kind: Attribute) -> Term:
        """What it points at, read as a `kind`."""
        place = clike.DerefOp(operands=[self.value], result_types=[clike.LValueType(kind)])
        return Term(self.f, self.f.read(self.f.add(place)))

    def item(self, index: Term, kind: Attribute) -> Term:
        """The number of the type `kind` that lies `index` past the one it points at."""
        sides, kinds = [self.value, index.value], [clike.LValueType(kind)]
        place = clike.SubscriptOp(operands=sides, result_types=kinds)
        return Term(self.f, self.f.read(self.f.add(place)))

    def select(self, then: Term, otherwise: Term, kind: Attribute | None = None) -> Term:
        """A choice, of the type of its first arm where no `kind` is given."""
        operands, kinds = [self.value, then.value, otherwise.value], [kind or then.kind]
        return Term(self.f, self.f.add(clike.SelectOp(operands=operands, result_types=kinds)))

    @property
    def kind(self) -> Attribute:
        return self.value.type

    __add__ = partialmethod(made, "+")
    __sub__ = partialmethod(made, "-")
    __mul__ = partialmethod(made, "*")
    __truediv__ = partialmethod(made, "/")
    __mod__ = partialmethod(made, "%")
    __and__ = partialmethod(made, "&")
    __lshift__ = partialmethod(made, "<<")
    __lt__ = partialmethod(made, "<")


class Terms:
    """The variables of `HELD` in a function, and what is made of more than operators."""

    def __init__(self, f: Built) -> None:
        self.f = f
        self.places = {name: f.local(name, kind) for name, kind in HELD.items()}

    def __getattr__(self, name: str) -> Term:
        return Term(self.f, self.f.read(self.places[name]))

    def read(self, name: str, kind: Attribute) -> Term:
        """A variable whose type is not the `kind` it is read as."""
        made = clike.ReadOp(operands=[self.places[name]], result_types=[kind])
        return Term(self.f, self.f.add(made))

    def number(self, value: int, kind: Attribute) -> Term:
        made = clike.ConstOp(properties={"value": IntAttr(value)}, result_types=[kind])
        return Term(self.f, self.f.add(made))

    def name(self, text: str, kind: Attribute) -> Term:
        made = clike.NameOp(properties={"text": StringAttr(text)}, result_types=[kind])
        return Term(self.f, self.f.add(made))

    def text(self, text: str) -> Term:
        made = clike.StringOp(properties={"text": StringAttr(text)}, result_types=[LETTERS])
        return Term(self.f, self.f.add(made))

    def let(self, name: str, value: Term, op: str = "") -> Term:
        return Term(self.f, self.f.assign(self.places[name], value.value, op))

    def call(self, callee: str, *arguments: Term, gives: Attribute = U64) -> Term:
        """A call of `callee`, or, without one, of the first of the arguments."""
        properties = {"callee": StringAttr(callee)} if callee else {}
        operands = [[term.value for term in arguments]]
        made = clike.CallOp(operands=operands, properties=properties, result_types=[gives])
        return Term(self.f, self.f.add(made))

    def apply(self, name: str, *arguments: Term, gives: Attribute = U32) -> Term:
        """An abstraction, or else an operation C has no sign for."""
        values = [term.value for term in arguments]
        if name in cs.ABSTRACTIONS:
            return Term(self.f, self.f.add(cs.applied(name, values, gives)))
        properties = {"callee": StringAttr(name)}
        made = clike.IntrinsicOp(operands=[values], properties=properties, result_types=[gives])
        return Term(self.f, self.f.add(made))


CODE = clike.PointerType(clike.NamedType(StringAttr("code"), clike.VoidType()))

# A statement, and how it is written for C and, where the casts are others, for C++, which is
# spelled as C here as well.
WRITTEN: dict[str, tuple[Callable[[Terms], Term], str, str]] = {
    # Addresses and numbers
    "a number something is read through": (
        lambda v: v.let("n", v.x.at(U32)), "n = *(uint32_t *)x;", "",
    ),
    "an address read as of another type": (
        lambda v: v.let("n", v.p.at(U32)), "n = *(uint32_t *)p;", "",
    ),
    "a number put in a pointer": (lambda v: v.let("q", v.x), "q = (uint32_t *)x;", ""),
    "a constant put in a pointer": (
        lambda v: v.let("q", v.number(4096, U64)), "q = (uint32_t *)0x1000;", "",
    ),
    "nothing put in a pointer": (lambda v: v.let("q", v.number(0, U64)), "q = 0;", ""),
    "a sum of bytes put in a pointer": (
        lambda v: v.let("q", v.byte + 1), "q = (uint32_t *)(uint8_t)(byte + 1);", "",
    ),
    "a pointer put in a number": (lambda v: v.let("x", v.q), "x = (uint64_t)q;", ""),
    "a pointer made a number and one again": (
        lambda v: v.let("q", v.p.to(U64)), "q = (uint32_t *)p;", "",
    ),
    "a pointer cut and made one again": (
        lambda v: v.let("q", v.p.to(U32)), "q = (uint32_t *)(uint32_t)(uint64_t)p;", "",
    ),
    "a pointer moved by a sum of bytes": (
        lambda v: v.let("q", v.q + (v.byte + 1)), "q = q + (uint8_t)(byte + 1);", "",
    ),
    "a difference of addresses": (
        lambda v: v.let("x", (v.p.to(U64)) - v.q), "x = (uint64_t)p - (uint64_t)q;", "",
    ),
    "an address added": (lambda v: v.let("x", v.p, "+"), "x += (uint64_t)p;", ""),
    "a pointer that is chosen": (
        lambda v: v.let("q", (v.s < 1).select(v.q, v.p)), "q = s < 1 ? q : (uint32_t *)p;", "",
    ),
    "addresses compared": (
        lambda v: v.let("n", v.p.made("==", v.q)), "n = p == (uint8_t *)q;", "",
    ),
    "an address compared with nothing": (
        lambda v: v.let("n", v.p.made("!=", 0)), "n = p != 0;", "",
    ),
    "an address compared with a number": (
        lambda v: v.let("n", v.p.made("==", v.x)), "n = (uint64_t)p == x;", "",
    ),
    "an address asked whether it is below a number": (
        lambda v: v.let("n", v.p < 0), "n = (uint64_t)p < 0;", "",
    ),
    "the block of the thread that runs": (
        lambda v: v.let("x", v.name("NtCurrentTeb()", U64)), "x = (uint64_t)NtCurrentTeb();", "",
    ),
    "a function put where its like goes": (
        lambda v: v.let("to", v.name("own", CODE)), "to = own;", "",
    ),
    "an address with a sign before it": (
        lambda v: v.let("x", v.read("p", U64).unary("-")), "x = -(uint64_t)p;", "",
    ),
    "a sum of bytes made an address": (
        lambda v: v.let("q", (v.byte + 1).to(NUMBERS_AT)),
        "q = (uint32_t *)(uint8_t)(byte + 1);", "",
    ),
    "an array put in a pointer": (lambda v: v.let("q", v.read("a", NUMBERS_AT)), "q = a;", ""),
    "a sum of bytes for an index": (
        lambda v: v.let("n", v.q.item(v.byte + 1, U32)), "n = q[(uint8_t)(byte + 1)];", "",
    ),
    "a variable read as another type": (
        lambda v: v.let("x", v.read("s", U32).to(U64)), "x = (uint64_t)(uint32_t)s;", "",
    ),
    "a large number that reads best in tens": (
        lambda v: v.let("n", v.n % 4_000_000_000), "n = n % 4000000000U;", "",
    ),
    "a large number on the left of a mask": (
        lambda v: v.let("y", v.number(4_000_000_000, I64) & v.y), "y = 4000000000 & y;", "",
    ),
    # Numbers narrower than an `int`, and what is made of them
    "a sum of bytes widened": (
        lambda v: v.let("x", (v.byte + 1).to(U64)), "x = (uint64_t)(uint8_t)(byte + 1);", "",
    ),
    "a sum of bytes put in a byte": (
        lambda v: v.let("byte", v.byte + 1), "byte = byte + 1;", "",
    ),
    "a sum no byte is too small for": (
        lambda v: v.let("x", ((v.byte & 7) + (v.byte & 3)).to(U64)),
        "x = (uint64_t)((byte & 0x7) + (byte & 0x3));", "",
    ),
    "a product that is one too many": (
        lambda v: v.let("x", ((v.byte & 128) * 2).to(U64)),
        "x = (uint64_t)(uint8_t)((byte & 0x80) * 2);", "",
    ),
    "a sum too large for its sign": (
        lambda v: v.let("x", (v.number(100, I8) + (v.byte & 100)).to(I64)),
        "x = (int64_t)(int8_t)(100 + (byte & 0x64));", "",
    ),
    "a sum of one that has a sign and is not below 0": (
        lambda v: v.let("x", (v.number(20, I8) + (v.byte & 100)).to(I64)),
        "x = (int64_t)(20 + (byte & 0x64));", "",
    ),
    "the low bits of a sum of bytes": (
        lambda v: v.let("x", ((v.byte + 1) & 7).to(U64)),
        "x = (uint64_t)((byte + 1) & 0x7);", "",
    ),
    "the bits two sums of bytes share": (
        lambda v: v.let("x", ((v.byte + 1) & (v.byte + 2)).to(U64)),
        "x = (uint64_t)(uint8_t)((byte + 1) & (byte + 2));", "",
    ),
    "a difference never below 0": (
        lambda v: v.let("x", (v.number(8, U8) - (v.byte & 7)).to(U64)),
        "x = (uint64_t)(8 - (byte & 0x7));", "",
    ),
    "a difference that may be": (
        lambda v: v.let("x", (v.number(4, U8) - (v.byte & 7)).to(U64)),
        "x = (uint64_t)(uint8_t)(4 - (byte & 0x7));", "",
    ),
    "a product of a remainder": (
        lambda v: v.let("x", ((v.byte % 10) * 28).to(U64)), "x = (uint64_t)(byte % 10 * 28);", "",
    ),
    "a mask of what may be negative": (
        lambda v: v.let("x", (v.low.to(U8) & 7).to(U64)),
        "x = (uint64_t)((uint8_t)low & 0x7);", "",
    ),
    "a count that is a sum of bytes": (
        lambda v: v.let("n", v.byte + 1, "<<"), "n <<= (uint8_t)(byte + 1);", "",
    ),
    "a number moved by a sum of bytes": (
        lambda v: v.let("n", v.n << (v.byte + 1)), "n = n << ((uint8_t)(byte + 1));", "",
    ),
    "a sum of bytes asked whether it is nothing": (
        lambda v: v.let("n", (v.byte + 1).unary("!")), "n = !(uint8_t)(byte + 1);", "",
    ),
    "a sum of bytes made a truth": (
        lambda v: v.let("n", (v.byte + 1).to(clike.BOOL)), "n = (bool)(uint8_t)(byte + 1);", "",
    ),
    "a choice of bytes widened": (
        lambda v: v.let("x", (v.s < 1).select(v.byte, v.byte).to(U64)),
        "x = (uint64_t)(s < 1 ? byte : byte);", "",
    ),
    "a division by a byte": (lambda v: v.let("n", v.byte, "/"), "n /= byte;", ""),
    "a division by a sum of bytes": (
        lambda v: v.let("n", v.byte + 1, "/"), "n /= (uint8_t)(byte + 1);", "",
    ),
    "a division of the other sign": (lambda v: v.let("s", v.n, "/"), "s /= (int32_t)n;", ""),
    # Casts that are left out, as C makes them by itself
    "a sum wider than what is added": (
        lambda v: v.let("y", v.n.left_out(I64) + 1), "y = (int64_t)n + 1;", "",
    ),
    "a number below 0 once it is wider": (
        lambda v: v.let("y", v.n.left_out(I64).unary("-")), "y = -(int64_t)n;", "",
    ),
    "a number cut and widened": (
        lambda v: v.let("x", v.n.left_out(U8).to(U64)), "x = (uint64_t)(uint8_t)n;", "",
    ),
    "a byte widened twice": (
        lambda v: v.let("x", v.byte.left_out(U32).to(U64)), "x = (uint64_t)byte;", "",
    ),
    "bytes compared as wider numbers": (
        lambda v: v.let("n", v.byte.left_out(U32) < v.byte.left_out(U32)), "n = byte < byte;", "",
    ),
    "a number compared with one of a sign, as wider ones": (
        lambda v: v.let("n", v.n < v.s.left_out(I64)), "n = (int64_t)n < s;", "",
    ),
    "a number of a sign compared with one of none, as wider ones": (
        lambda v: v.let("n", v.s.left_out(I64) < v.n.left_out(I64)), "n = (int64_t)s < n;", "",
    ),
    "a number of a sign compared as one of none": (
        lambda v: v.let("n", v.s.left_out(U64) < 5), "n = (uint64_t)s < 5;", "",
    ),
    "a comparison moved past an int": (
        lambda v: v.let("x", (v.x < 1).left_out(U64) << 40), "x = (uint64_t)(x < 1) << 40;", "",
    ),
    "a choice that would lose a sign": (
        lambda v: v.let("y", (v.s < 1).select(v.n.left_out(I64), v.number(-1, I64))),
        "y = s < 1 ? (int64_t)n : -1;", "",
    ),
    # Choices of another type than their arms
    "bytes chosen as numbers of a sign": (
        lambda v: v.let("y", (v.s < 1).select(v.byte, v.byte, I8).left_out(I64)),
        "y = (int8_t)(s < 1 ? byte : byte);", "",
    ),
    "bytes chosen as wider numbers": (
        lambda v: v.let("y", (v.s < 1).select(v.byte, v.byte, I32).left_out(I64)),
        "y = s < 1 ? byte : byte;", "",
    ),
    "numbers of a sign chosen as wider ones of none": (
        lambda v: v.let("x", (v.s < 1).select(v.low, v.low, U32).left_out(U64)),
        "x = (uint32_t)(s < 1 ? low : low);", "",
    ),
    "a sum of bytes chosen as a wider number": (
        lambda v: v.let("n", (v.s < 1).select(v.byte + 1, v.n, U32)),
        "n = s < 1 ? (uint8_t)(byte + 1) : n;", "",
    ),
    "a constant of a sign chosen as one of none": (
        lambda v: v.let("x", (v.s < 1).select(v.number(5, I8), v.byte, U8).left_out(U64)),
        "x = s < 1 ? 5 : byte;", "",
    ),
    "a constant below 0 chosen as a number of no sign": (
        lambda v: v.let("x", (v.s < 1).select(v.number(-5, I8), v.byte, U8).left_out(U64)),
        "x = (uint8_t)(s < 1 ? -5 : byte);", "",
    ),
    # Numbers of another type than C has for what they are read from
    "equal whatever their sign": (
        lambda v: v.let("n", v.read("s", U32).made("==", v.read("s", U32))), "n = s == s;", "",
    ),
    "a number of the other sign made a real": (
        lambda v: v.let("real", v.read("s", U32).to(REAL)), "real = (float)(uint32_t)s;", "",
    ),
    "a macro moved past an int": (
        lambda v: v.let("x", v.name("FLAG", U64) << 40), "x = (uint64_t)FLAG << 40;", "",
    ),
    "what was in a register moved as far": (
        lambda v: v.let("x", v.name("in_RAX", U64) << 40), "x = in_RAX << 40;", "",
    ),
    "a sum of bytes made a real": (
        lambda v: v.let("real", (v.byte + 1).to(REAL)),
        "real = (float)(uint8_t)(byte + 1);", "",
    ),
    "a real by a sum of bytes": (
        lambda v: v.let("real", v.real * (v.byte + 1)), "real = real * (uint8_t)(byte + 1);", "",
    ),
    # Calls
    "a pointer to a number of the other sign": (
        lambda v: v.call("strlen", v.p), "strlen(p);", "strlen((const char *)p);",
    ),
    "text": (lambda v: v.call("strlen", v.text("a")), 'strlen("a");', ""),
    "a pointer to something else": (
        lambda v: v.call("strlen", v.q), "strlen((const char *)q);", "",
    ),
    "any pointer where one to nothing said goes": (
        lambda v: v.call("free", v.q), "free(q);", "",
    ),
    "a pointer to nothing said where any goes": (
        lambda v: v.let("q", v.call("malloc", v.x, gives=BYTES)),
        "q = malloc(x);", "q = (uint32_t *)malloc(x);",
    ),
    "what a header says is signed": (
        lambda v: v.let("x", v.call("atoi", v.p, gives=I32).to(I64)),
        "x = (int64_t)atoi(p);", "x = (int64_t)atoi((const char *)p);",
    ),
    "what is signed taken for what is not": (
        lambda v: v.let("x", v.call("atoi", v.text("7"), gives=U32).to(U64)),
        'x = (uint64_t)(uint32_t)atoi("7");', "",
    ),
    "a function of the program": (
        lambda v: v.call("own", v.x, v.x), "own((uint32_t *)x, x);", "",
    ),
    "arguments as wide as the format reads them": (
        lambda v: v.call("printf", v.text("%d %ld %u %c"), v.x, v.n, v.text("own"), v.byte),
        'printf("%d %ld %u %c", (uint32_t)x, (uint64_t)n, "own", byte);', "",
    ),
    "a number of the size that is read": (
        lambda v: v.call("printf", v.text("%d %s %f %lu"), v.s, v.p, v.real, v.x),
        'printf("%d %s %f %lu", s, p, real, x);', "",
    ),
    "a wide number a format reads the low half of": (
        lambda v: v.call("printf", v.text("%d"), v.n.to(U64) + v.byte),
        'printf("%d", (uint32_t)((uint64_t)n + byte));', "",
    ),
    "a wide number of the other sign a format reads the low half of": (
        lambda v: v.call("printf", v.text("%d"), v.read("y", U64)),
        'printf("%d", (uint32_t)y);', "",
    ),
    "a sum of bytes a format reads": (
        lambda v: v.call("printf", v.text("%d"), v.byte + 1),
        'printf("%d", (uint8_t)(byte + 1));', "",
    ),
    "a byte nothing says the width of": (lambda v: v.call("unknown", v.byte), "unknown(byte);", ""),
    "arguments nothing says the width of": (
        # The file declares that it takes numbers.
        lambda v: v.call("unknown", v.n, v.p, v.x), "unknown(n, (uint64_t)p, x);", "",
    ),
    "a macro for numbers of any type": (
        lambda v: v.call("atomic_exchange", v.p, v.x), "atomic_exchange(p, x);", "",
    ),
    "a call of an address": (
        lambda v: v.call("", v.x.to(CODE), v.n), "((uint64_t (*)(uint32_t))x)(n);", "",
    ),
    # Abstractions, and operations C has no sign for
    "the least of numbers of one sign": (
        lambda v: v.let("n", v.apply("min", v.byte, v.n)),
        "n = min_u32(byte, n);", "n = min_u32((uint32_t)byte, n);",
    ),
    "the least of numbers of two signs": (
        lambda v: v.let("s", v.apply("min", v.n, v.s, gives=I32)),
        "s = min((int32_t)n, s);", "",
    ),
    "the least of a sum of bytes": (
        lambda v: v.let("n", v.apply("min", v.byte + 1, v.byte, gives=U8)),
        "n = min((uint8_t)(byte + 1), byte);", "",
    ),
    "a divisor of what is no number of 64 bits": (
        lambda v: v.let("n", v.apply("gcd", v.byte + 1, v.p.to(U64))),
        "n = gcd((uint8_t)(byte + 1), (uint64_t)p);", "",
    ),
    "a divisor as wide as the function gives it": (
        lambda v: v.call("printf", v.text("%u"), v.apply("gcd", v.n, v.n)),
        'printf("%u", (uint32_t)gcd(n, n));', 'printf("%u", gcd(n, n));',
    ),
    "a count of bits moved past an int": (
        lambda v: v.let("x", v.apply("popcount", v.x, gives=U64) << 40),
        "x = (uint64_t)popcount64(x) << 40;", "",
    ),
    "the bits of a sum of bytes": (
        lambda v: v.let("n", v.apply("popcount", v.byte + 1)),
        "n = popcount8(byte + 1);", "n = popcount8((uint8_t)(byte + 1));",
    ),
    "the size of a byte widened": (
        lambda v: v.let("x", v.apply("abs", v.low, gives=I8).to(I64)),
        "x = (int64_t)(int8_t)abs(low);", "",
    ),
    "the length of what is no text": (
        lambda v: v.let("x", v.apply("strlen", v.q, gives=U64)),
        "x = strlen((const char *)q);", "",
    ),
    "a number turned by a sum of bytes": (
        lambda v: v.let("n", v.apply("rotl", v.n, v.byte + 1)),
        "n = rotl32(n, (uint8_t)(byte + 1));", "",
    ),
    "an operation on an address": (
        lambda v: v.let("n", v.apply("INT_CARRY", v.read("p", U64), v.x, gives=clike.BOOL)),
        "n = carry64((uint64_t)p, x);", "",
    ),
    "a count moved past an int": (
        lambda v: v.let("x", v.apply("LZCOUNT", v.x, gives=U64) << 40),
        "x = (uint64_t)lzcount64(x) << 40;", "",
    ),
}  # fmt: skip


@pytest.mark.parametrize("cplusplus", [False, True], ids=["c", "c++"])
@pytest.mark.parametrize("case", WRITTEN.values(), ids=WRITTEN)
def test_a_statement_is_written_as_the_compiler_takes_it(
    case: tuple[Callable[[Terms], Term], str, str], cplusplus: bool
) -> None:
    build, in_c, in_cplusplus = case
    f = Built()
    f.statement(build(Terms(f)).value)
    text = converted(f, cplusplus)
    assert text.splitlines()[-2].strip() == ((cplusplus and in_cplusplus) or in_c)


def converted(f: Built, cplusplus: bool = False) -> str:
    analysis = SimpleNamespace(program=Program(), pointer_size=8)
    options = {"c_convert": {"cplusplus": cplusplus}}
    context = SimpleNamespace(analysis=analysis, options=options, notes={})
    return f.printed("c_convert", context=context)


def test_a_variable_starts_as_what_goes_into_it() -> None:
    f = Built()
    v = Terms(f)
    pair = clike.ArrayType(BYTES, IntAttr(2))
    listed = clike.ListOp(operands=[[v.x.value, v.number(0, U64).value]], result_types=[pair])
    for name, kind, start in (("a", pair, f.add(listed)), ("b", NUMBERS_AT, None)):
        region = f.region(start or v.x.value)
        properties = {"sym_name": StringAttr(name)}
        f.body.add_op(
            clike.LocalOp(
                properties=properties, regions=[region], result_types=[clike.LValueType(kind)]
            )
        )
    text = converted(f)
    assert "uint8_t *a[2] = {(uint8_t *)x, 0};" in text and "uint32_t *b = (uint32_t *)x;" in text


def test_a_global_array_is_handed_on_as_bytes_with_a_cast() -> None:
    """What its elements are is settled by the whole program, once every function is written."""
    f = Built()
    v = Terms(f)

    def table() -> Term:
        place = v.name("table", clike.LValueType(clike.ArrayType(U8, IntAttr(36)))).value
        return Term(f, f.add(clike.ReadOp(operands=[place], result_types=[BYTES])))

    f.statement(v.let("p", table()).value)
    f.statement(v.let("x", v.call("memset", table())).value)
    f.statement(v.let("p", v.name("next", BYTES)).value)
    assert [line.strip() for line in converted(f).splitlines()[-4:-1]] == [
        "p = (uint8_t *)table;",
        "x = (uint64_t)memset(table);",
        "p = next;",
    ]


def test_a_variable_that_is_only_read_is_no_larger_than_it_starts() -> None:
    """`uint8_t few = 3;`, and `few + 250`, which no byte is too small for unless `few` is
    set again."""
    for sets, written in ((False, "(few + 250)"), (True, "(uint8_t)(few + 250)")):
        f = Built()
        v = Terms(f)
        properties, kinds = {"sym_name": StringAttr("few")}, [clike.LValueType(U8)]
        regions = [f.region(v.number(3, U8).value)]
        few = clike.LocalOp(properties=properties, regions=regions, result_types=kinds)
        f.body.add_op(few)
        v.places["few"] = few.result
        if sets:
            f.statement(v.let("few", v.byte).value)
        f.statement(v.let("x", (v.few + 250).to(U64)).value)
        assert converted(f).splitlines()[-2].strip() == f"x = (uint64_t){written};"


def test_a_statement_asks_for_no_more_of_its_value_than_there_is() -> None:
    f = Built(returns=U64)
    named, kinds = {"sym_name": StringAttr("a")}, [clike.LValueType(NUMBERS_AT)]
    f.body.add_op(clike.ParamOp(properties=named, result_types=kinds))
    v = Terms(f)
    with f.branch((v.byte + 1).value):
        f.returning(v.p.value)
    with f.loop((v.byte + 1).made("&&", v.byte + 1).value):
        f.jump(clike.BreakOp)
    regions = [f.region((v.byte + 1).value), Region(Block()), [Region(Block([clike.BreakOp()]))]]
    f.body.add_op(clike.SwitchOp(properties={"values": ArrayAttr([IntAttr(1)])}, regions=regions))
    f.statement(v.call("f", v.x).value)
    f.body.add_op(clike.GotoOp(properties={"label": StringAttr("")}, regions=[f.region(v.x.value)]))
    assert [line.strip() for line in converted(f).splitlines() if "(" in line] == [
        "uint64_t f(uint32_t *a)",
        "uint32_t (*to)(uint32_t *, uint8_t);",
        "if ((uint8_t)(byte + 1)) return (uint64_t)p;",
        "while ((uint8_t)(byte + 1) && (uint8_t)(byte + 1)) {",
        "switch ((uint8_t)(byte + 1)) {",
        "f((uint32_t *)x);",
        "goto *(void *)x;",
    ]


def test_functions_written_together_know_what_each_takes() -> None:
    """The first is the one the text is of: it stands last, and the others are its own."""
    made = []
    for name, callee, kind in (("f", "f_part_1", NUMBERS_AT), ("f_part_1", "f", BYTES)):
        f = Built()
        f.function.properties["sym_name"] = StringAttr(name)
        f.statement(f.call(callee, f.read(param(f, "a", kind))))
        made.append(f.function)
    analysis = SimpleNamespace(program=Program(), pointer_size=8)
    context = cast(Any, SimpleNamespace(analysis=analysis, options={}, notes={}, version=""))
    module = ModuleOp(made)
    registry.get("passes", "c_convert").apply(module, context)
    assert registry.get("emitters", "c-high").emit(module, context) == (
        "static void f_part_1(uint8_t *a)\n{\n    f((uint32_t *)a);\n}\n\n"
        "void f(uint32_t *a)\n{\n    f_part_1((uint8_t *)a);\n}\n"
    )
    assert context.notes["signature"]["clike"] == str(
        clike.FunctionType(clike.VoidType(), ArrayAttr([NUMBERS_AT]))
    )


def test_the_types_a_function_was_written_with_are_kept_for_its_callers() -> None:
    f = Built(returns=U64)
    f.returning(f.const(0))
    context = SimpleNamespace(analysis=CONTEXT.analysis, options={}, notes={})
    f.printed("c_convert", context=context)
    kept = SimpleNamespace(thunk=None, signature=json.dumps(context.notes["signature"]))
    program = SimpleNamespace(function_named=lambda _: kept)
    assert written_type(cast(Any, program), "f") == clike.FunctionType(U64, ArrayAttr([]))
