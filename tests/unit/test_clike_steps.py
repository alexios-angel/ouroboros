"""`p++` and `++p` for a global that is read and set to one more or one less."""

from __future__ import annotations

import pytest
from test_clike_passes import U32, Built, global_place
from xdsl.ir import Attribute, SSAValue

from ouroboros.dialects import clike

U8, S8 = clike.IntType.of(8), clike.IntType.of(8, True)


def converted(f: Built, value: SSAValue, kind: Attribute) -> SSAValue:
    if value.type == kind:
        return value
    return f.add(clike.CastOp(operands=[value], result_types=[kind]))


def stepped(kinds: tuple[Attribute, Attribute], after: bool, symbol: str = "+", by: int = 1) -> str:
    """What is left of `t = g; g = t + 1; h(t);`, or, where not `after`, of `t = g + 1; g = t;
    h(t);`, with a `g` and a `t` of these types."""
    f = Built()
    t = f.local("t", kinds[1])

    def more(value: SSAValue) -> SSAValue:
        return f.binary(symbol, converted(f, value, U32), f.const(by))

    g = global_place(f, kinds[0])
    value = f.read(g) if after else more(f.read(g))
    f.statement(f.assign(t, converted(f, value, kinds[1])))
    g = global_place(f, kinds[0])
    value = more(f.read(t)) if after else f.read(t)
    f.statement(f.assign(g, converted(f, value, kinds[0])))
    f.statement(f.call("h", f.read(t)))
    lines = f.printed("c_copies").split("{\n")[1].splitlines()
    return " ".join(line.strip() for line in lines if line.strip() not in ("", "}"))


@pytest.mark.parametrize(
    ("given", "left"),
    [
        (((U32, U32), True), "h(g++);"),
        (((U32, U32), True, "-"), "h(g--);"),
        (((U32, U32), False), "h(++g);"),
        (((U32, U32), False, "-"), "h(--g);"),
        # The lowest bits are the same, whatever sign and size the sum is worked out with.
        (((U8, S8), True, "-"), "h((int8_t)g--);"),
        (((U8, U32), True), "h((uint32_t)g++);"),
        (((U8, S8), False), "h((int8_t)++g);"),
        # `t` is 256 where `++g` is 0, and holds no more than a byte of `g`.
        (((U8, U32), False), "uint32_t t; t = (uint32_t)g + 1; g = (uint8_t)t; h(t);"),
        (((U32, U8), True), "uint8_t t; t = (uint8_t)g; g = (uint32_t)t + 1; h(t);"),
        (((U32, U32), True, "+", 2), "uint32_t t; t = g; g = t + 2; h(t);"),
        (((U32, U32), True, "*"), "uint32_t t; t = g; g = t * 1; h(t);"),
    ],
)
def test_a_global_read_and_set_to_one_more_is_a_step(given: tuple, left: str) -> None:
    assert stepped(*given) == left


@pytest.mark.parametrize("case", ["a variable", "another place", "another value", "cut short"])
def test_what_is_no_step_stays(case: str) -> None:
    f = Built()
    x, y = f.local("x"), f.local("y")
    # Setting a byte to a number of 32 bits keeps the lowest 8 without a cast.
    t = f.local("t", U8 if case == "cut short" else U32)
    f.statement(f.assign(t, f.read(x if case == "a variable" else global_place(f))))
    to = {"a variable": x, "another place": y}.get(case) or global_place(f)
    f.statement(
        f.assign(to, f.binary("+", f.read(y if case == "another value" else t), f.const(1)))
    )
    f.statement(f.call("h", f.read(t)))
    text = f.printed("c_copies")
    assert "++" not in text and "+ 1;" in text


@pytest.mark.parametrize(
    ("symbol", "by", "left"),
    [("+", 1, "h(++g);"), ("+", 2, "h(g++ + 2);"), ("-", 1, "h(g++ - 1);")],
)
def test_one_more_than_a_step_gives_is_the_step_done_first(symbol: str, by: int, left: str) -> None:
    f = Built()
    t = f.local("t")
    f.statement(f.assign(t, f.read(global_place(f))))
    f.statement(f.assign(global_place(f), f.binary("+", f.read(t), f.const(1))))
    f.statement(f.call("h", f.binary(symbol, f.read(t), f.const(by))))
    assert left in f.printed("c_copies", "c_operators")
