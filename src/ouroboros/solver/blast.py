"""Turns bit-vector expressions into clauses, one variable per bit."""

from __future__ import annotations

from ouroboros.solver.expr import CONST, VAR, Expr, post_order
from ouroboros.solver.sat import Sat

Bits = list[int]


class Blaster:
    """Builds the clauses of expressions in a `Sat`. Bit 0 of a list is the lowest."""

    def __init__(self) -> None:
        self.sat = Sat()
        self.true = self.sat.new()
        self.sat.add([self.true])
        self.done: dict[int, Bits] = {}
        self.unknowns: dict[str, Bits] = {}
        self._gates: dict[tuple[str, int, int], int] = {}
        # A quotient and its remainder are one division, built once.
        self._divisions: dict[tuple[int, int], tuple[Bits, Bits]] = {}

    # Gates

    def and2(self, a: int, b: int) -> int:
        t = self.true
        if a == -t or b == -t or a == -b:
            return -t
        if a in (t, b):
            return b
        if b == t:
            return a
        key = ("and", min(a, b), max(a, b))
        out = self._gates.get(key)
        if out is None:
            out = self.sat.new()
            self._gates[key] = out
            self.sat.add([-out, a])
            self.sat.add([-out, b])
            self.sat.add([out, -a, -b])
        return out

    def or2(self, a: int, b: int) -> int:
        return -self.and2(-a, -b)

    def xor2(self, a: int, b: int) -> int:
        t = self.true
        if a == t:
            return -b
        if a == -t:
            return b
        if b == t:
            return -a
        if b == -t:
            return a
        if a == b:
            return -t
        if a == -b:
            return t
        # One gate serves a pair whatever the signs: the sign moves to the output.
        flip = (a < 0) != (b < 0)
        key = ("xor", min(abs(a), abs(b)), max(abs(a), abs(b)))
        out = self._gates.get(key)
        if out is None:
            out = self.sat.new()
            self._gates[key] = out
            x, y = abs(a), abs(b)
            for clause in ([-out, x, y], [-out, -x, -y], [out, -x, y], [out, x, -y]):
                self.sat.add(clause)
        return -out if flip else out

    def mux(self, test: int, then: int, other: int) -> int:
        if then == other:
            return then
        return self.or2(self.and2(test, then), self.and2(-test, other))

    def any_of(self, bits: Bits) -> int:
        found = -self.true
        for bit in bits:
            found = self.or2(found, bit)
        return found

    # Words

    def number(self, value: int, width: int) -> Bits:
        return [self.true if value >> at & 1 else -self.true for at in range(width)]

    def add(self, a: Bits, b: Bits, carry: int) -> tuple[Bits, int]:
        """The sum of two words and a carry in, and the carry out."""
        out = []
        for x, y in zip(a, b, strict=True):
            both = self.xor2(x, y)
            out.append(self.xor2(both, carry))
            carry = self.or2(self.and2(x, y), self.and2(both, carry))
        return out, carry

    def less(self, a: Bits, b: Bits) -> int:
        """Whether a is below b, unsigned: subtracting b from a borrows."""
        _, carry = self.add(a, [-bit for bit in b], self.true)
        return -carry

    def mul(self, a: Bits, b: Bits) -> Bits:
        # One order for both ways round, so a product and its mirror are the same gates.
        if b < a:
            a, b = b, a
        width = len(a)
        total = self.number(0, width)
        for at, bit in enumerate(b):
            row = self.number(0, at) + [self.and2(x, bit) for x in a[: width - at]]
            total, _ = self.add(total, row, -self.true)
        return total

    def shift(self, a: Bits, by: Bits, op: str) -> Bits:
        """A barrel shifter: one stage per bit of the amount, and zero or sign past the width."""
        width = len(a)
        fill = a[-1] if op == "ashr" else -self.true
        out = a
        stages = max(1, (width - 1).bit_length())
        for stage in range(min(stages, len(by))):
            step = 1 << stage
            if op == "shl":
                moved = [-self.true] * min(step, width) + out[: max(width - step, 0)]
            else:
                moved = out[step:] + [fill] * min(step, width)
            out = [self.mux(by[stage], m, o) for m, o in zip(moved, out, strict=True)]
        # An amount of the width or more leaves only the fill.
        over = self.any_of(by[stages:])
        if (1 << stages) > width:
            over = self.or2(over, -self.less(by[:stages], self.number(width, stages)))
        return [self.mux(over, fill, bit) for bit in out]

    def divide(self, a: Bits, b: Bits) -> tuple[Bits, Bits]:
        """Quotient and remainder, fixed by: a = q * b + r with r below b, when b is not zero."""
        width = len(a)
        q = [self.sat.new() for _ in range(width)]
        r = [self.sat.new() for _ in range(width)]
        zero = -self.any_of(b)
        wide = 2 * width
        pad = self.number(0, width)
        product = self.mul(q + pad, b + pad)
        total, _ = self.add(product, r + pad, -self.true)
        for got, want in zip(total, a + pad, strict=True):
            self.sat.add([zero, -self.xor2(got, want)])
        self.sat.add([zero, self.less(r, b)])
        assert len(total) == wide
        # By zero: the quotient is all ones and the remainder is the dividend.
        for bit in q:
            self.sat.add([-zero, bit])
        for kept, bit in zip(r, a, strict=True):
            self.sat.add([-zero, -self.xor2(kept, bit)])
        return q, r

    def bits(self, root: Expr) -> Bits:
        """The bits of an expression, building whatever of it is not built yet."""
        done = self.done
        for node in post_order([root]):
            if node.number in done:
                continue
            got = [done[arg.number] for arg in node.args]
            op = node.op
            if op == CONST:
                out = self.number(node.const, node.width)
            elif op == VAR:
                assert isinstance(node.value, str)
                out = [self.sat.new() for _ in range(node.width)]
                self.unknowns[node.value] = out
            elif op == "not":
                out = [-bit for bit in got[0]]
            elif op in ("and", "or", "xor"):
                gate = {"and": self.and2, "or": self.or2, "xor": self.xor2}[op]
                out = [gate(x, y) for x, y in zip(got[0], got[1], strict=True)]
            elif op == "add":
                out, _ = self.add(got[0], got[1], -self.true)
            elif op == "sub":
                out, _ = self.add(got[0], [-bit for bit in got[1]], self.true)
            elif op == "mul":
                out = self.mul(got[0], got[1])
            elif op in ("shl", "lshr", "ashr"):
                out = self.shift(got[0], got[1], op)
            elif op in ("udiv", "urem"):
                pair = (node.args[0].number, node.args[1].number)
                if pair not in self._divisions:
                    self._divisions[pair] = self.divide(got[0], got[1])
                out = self._divisions[pair][op == "urem"]
            elif op == "eq":
                differ = [self.xor2(x, y) for x, y in zip(got[0], got[1], strict=True)]
                out = [-self.any_of(differ)]
            elif op == "ult":
                out = [self.less(got[0], got[1])]
            elif op == "slt":
                # Signed order is unsigned order with the top bits flipped.
                a, b = got[0], got[1]
                out = [self.less([*a[:-1], -a[-1]], [*b[:-1], -b[-1]])]
            elif op == "ite":
                out = [self.mux(got[0][0], x, y) for x, y in zip(got[1], got[2], strict=True)]
            elif op == "extract":
                assert isinstance(node.value, int)
                out = got[0][node.value : node.value + node.width]
            elif op == "concat":
                out = got[1] + got[0]
            elif op == "zext":
                out = got[0] + self.number(0, node.width - len(got[0]))
            elif op == "sext":
                out = got[0] + [got[0][-1]] * (node.width - len(got[0]))
            else:
                raise ValueError(op)
            assert len(out) == node.width, node
            done[node.number] = out
        return done[root.number]
