"""Deep parts of a function made functions of their own, on functions built by hand."""

from __future__ import annotations

import re
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast

import pytest
from tests.unit.test_clike_passes import U32, Built, either, element, member
from xdsl.dialects.builtin import ArrayAttr, IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.codegen.c_high import Writer
from ouroboros.core.registry import registry
from ouroboros.dialects import clike
from ouroboros.passes.clike import parts as cs_parts
from ouroboros.passes.pipeline import ABSTRACT_PASSES


class Deep(Built):
    """A function with work that stands in loops on `n` and branches on `t`."""

    def __init__(self) -> None:
        super().__init__(U32)
        self.n, self.t = self.local("n"), self.local("t")

    @contextmanager
    def branches(self, count: int) -> Generator[None]:
        if not count:
            yield
            return
        with self.branch(self.read(self.t)), self.branches(count - 1):
            yield

    @contextmanager
    def loops(self, count: int) -> Generator[None]:
        if not count:
            yield
            return
        with self.loop(self.read(self.n)), self.loops(count - 1):
            yield

    @contextmanager
    def deep(self, branches: int = 3, loops: int = 3, reads: Sequence[SSAValue] = ()) -> Generator:
        """`while (n) { while (n) { while (n) { if (t) { if (t) { if (t) { ... } } } return
        vfork(reads); } } }`: the call keeps all but what the branches hold in place."""
        with self.loops(loops):
            with self.branches(branches):
                yield
            self.returning(self.call("vfork", *(self.read(place) for place in reads)))

    def set(self, *places: SSAValue) -> None:
        for place in places:
            self.statement(self.assign(place, self.const(1)))

    def tell(self, *places: SSAValue, callee: str = "g") -> None:
        """A call that is given what each of these variables holds."""
        self.statement(self.call(callee, *(self.read(place) for place in places)))

    def locals(self, names: str, kind: Attribute = U32) -> list[SSAValue]:
        return [self.local(name, kind) for name in names.split()]

    def table(self, name: str) -> SSAValue:
        """A table of constants, which the function declares."""
        kind = clike.LValueType(clike.ArrayType(U32, IntAttr(4)))
        properties = {"sym_name": StringAttr(name), "constant": IntAttr(1)}
        made = clike.LocalOp(properties=properties, regions=[Region()], result_types=[kind])
        self.body.add_op(made)
        return made.result

    def item(self, table: SSAValue) -> SSAValue:
        """`table[1]`."""
        kinds = [clike.PointerType(U32)]
        return element(self, self.add(clike.ReadOp(operands=[table], result_types=kinds)))

    def address(self, place: SSAValue) -> SSAValue:
        return self.add(clike.AddrOp(operands=[place], result_types=[clike.PointerType(U32)]))


def split(
    f: Built, function: str | None = None, symbol: str | None = None, passes: Sequence[str] = ()
) -> list[str]:
    """The function, and after it those taken out of it, as they are printed; the program
    has `exit`, and a function and a symbol of these names. `passes` run after that."""
    module = ModuleOp([f.function])
    own = {"exit": SimpleNamespace(noreturn=True, thunk=None), function: True}
    program = SimpleNamespace(
        function_named=own.get, symbol_named=lambda name: name == symbol or None
    )
    context = SimpleNamespace(analysis=SimpleNamespace(program=program))
    for name in ("cs_parts", *passes):
        registry.get("passes", name).apply(module, cast(Any, context))
    module.verify()
    functions = [op for op in module.ops if isinstance(op, clike.FuncOp)]
    return [Writer(op, cplusplus=False).text({}) for op in functions]


def test_deep_work_is_told_what_it_reads_and_gives_back_what_it_sets() -> None:
    f = Deep()
    x, y = f.locals("x y")
    with f.deep(reads=[y]):
        f.statement(f.assign(y, f.binary("+", f.read(x), f.const(1))))
    whole, part = split(f)
    assert whole.split("\n\n")[1] == (
        "    while (n) {\n"
        "        while (n) {\n"
        "            while (n) {\n"
        "                y = f_part_1(t, x, y);\n"
        "                return vfork(y);\n"
        "            }\n"
        "        }\n"
        "    }\n"
        "}\n"
    )
    assert part == (
        "uint32_t f_part_1(uint32_t t, uint32_t x, uint32_t y)\n"
        "{\n"
        "    if (t) {\n"
        "        if (t) {\n"
        "            if (t) {\n"
        "                y = x + 1;\n"
        "            }\n"
        "        }\n"
        "    }\n"
        "    return y;\n"
        "}\n"
    )


# What stands in the loops and branches of `Deep.deep`, with the variables read right after.
# Each that is taken out stands beside one that is not, for one reason alone.
Work = Callable[[Deep], None]


def told(names: str, **deep: int) -> Work:
    def made(f: Deep) -> None:
        places = f.locals(names)
        with f.deep(**deep):
            f.tell(*places)

    return made


def giving(names: str, read: int) -> Work:
    """Sets these variables, the first `read` of which are read after it."""

    def made(f: Deep) -> None:
        places = f.locals(names)
        with f.deep(reads=places[:read]):
            f.set(*places)

    return made


def asked(f: Deep, way: Callable[[Deep], None]) -> None:
    with f.branch(f.read(f.t)):
        way(f)


def leaving(*ways: Callable[[Deep], None], **deep: int) -> Work:
    """Goes on, or leaves in one of these ways."""

    def made(f: Deep) -> None:
        with f.deep(**deep):
            for way in ways:
                asked(f, way)
            f.tell()
        f.label("L1")
        f.label("L2")

    return made


def leap(label: str) -> Callable[[Deep], None]:
    return lambda f: f.leap(label)


def stop(f: Deep) -> None:
    f.jump(clike.BreakOp)


def proceed(f: Deep) -> None:
    f.jump(clike.ContinueOp)


def giving_back(number: int) -> Callable[[Deep], None]:
    return lambda f: f.returning(f.const(number))


def always(first: Callable[[Deep], None], *others: Callable[[Deep], None], loops: int = 3) -> Work:
    """Leaves the innermost of some loops in one of these ways, the last if in no other."""

    def made(f: Deep) -> None:
        def leave() -> None:
            with f.branches(2):
                first(f)
            for way in others[:-1]:
                asked(f, way)
            others[-1](f)

        with f.loops(loops):
            either(f, f.read(f.t), leave, lambda: others[-1](f))
        f.label("L1")

    return made


def forked(f: Deep) -> None:
    """Jumps to one place on both ways of a branch."""
    with f.loops(3):
        either(f, f.read(f.t), lambda: f.leap("L1"), lambda: f.leap("L1"))
    f.label("L1")


def returning(names: str, read: int = 0, number: int | None = None, **deep: int) -> Work:
    """Reads these, but for the first `read`, which it sets and which are read after it, and
    returns a variable, or a `number`, on one way."""

    def made(f: Deep) -> None:
        places = f.locals(names)
        with f.deep(reads=places[:read], **deep):
            f.set(*places[:read])
            f.tell(*places[read:])
            with f.branch(f.read(f.t)):
                f.returning(f.read(f.t) if number is None else f.const(number))
            f.tell()

    return made


def calling(callee: str) -> Work:
    def made(f: Deep) -> None:
        with f.deep():
            f.tell(callee=callee)

    return made


def naming(text: str, address: int | None) -> Work:
    def made(f: Deep) -> None:
        properties = {"text": StringAttr(text)}
        if address is not None:
            properties["address"] = IntAttr(address)
        with f.deep():
            place = clike.NameOp(properties=properties, result_types=[clike.LValueType(U32)])
            f.statement(f.call("g", f.read(f.add(place))))

    return made


def handing(names: str) -> Work:
    """Works out a variable, which is read after it, from these."""

    def made(f: Deep) -> None:
        places = f.locals(names)
        (y,) = f.locals("y")
        with f.deep(loops=4, reads=[y]):
            f.statement(f.assign(y, f.call("g", *(f.read(place) for place in places))))

    return made


def reading_a_table(after: bool) -> Work:
    """In the first of two statements that are taken out together."""

    def made(f: Deep) -> None:
        table = f.table("table")
        with f.deep(branches=0):
            with f.branches(3):
                f.statement(f.call("g", f.read(f.item(table))))
            with f.branches(1):
                f.tell()
        if after:
            f.returning(f.read(f.item(table)))

    return made


def branched(f: Deep, count: int, chained: bool, more: bool) -> None:
    """`if (t) { g(); }` some times, one after another or each in the `else` of the last,
    alone there or with more after it."""
    if not count:
        return
    with f.branch(f.read(f.t)):
        f.tell()
    with f.inside(cast(clike.IfOp, f.block.last_op).otherwise.block if chained else f.block):
        branched(f, count - 1, chained, more)
        if more:
            f.tell()


def choosing(chained: bool, more: bool = False, count: int = 4) -> Work:
    def made(f: Deep) -> None:
        with f.deep(branches=0):
            branched(f, count, chained, more)

    return made


def choices(count: int) -> Work:
    """`g(t ? 1 : 0);` some times over."""

    def made(f: Deep) -> None:
        with f.deep(branches=0):
            for _ in range(count):
                chosen = f.select(f.read(f.t), f.const(1), f.const(0))
                f.statement(f.call("g", chosen))

    return made


def nested(f: Deep, kind: type[Operation], count: int) -> None:
    """`count` loops or branches of one kind, each in the one before, around `g();`."""
    if not count:
        f.tell()
        return
    test, inside = f.region(f.read(f.t)), Block()
    with f.inside(inside):
        nested(f, kind, count - 1)
    held = Region(inside)
    regions: list[Region | list[Region]] = {
        clike.IfOp: [test, held, Region(Block())],
        clike.WhileOp: [test, held],
        clike.DoOp: [held, test],
        clike.ForOp: [Region(), test, Region(), held],
        clike.SwitchOp: [test, held, []],
    }[kind]
    properties = {"values": ArrayAttr([])} if kind is clike.SwitchOp else {}
    f.block.add_op(kind(regions=regions, properties=properties))


def nesting(kind: type[Operation], count: int) -> Work:
    def made(f: Deep) -> None:
        with f.deep(branches=0):
            nested(f, kind, count)

    return made


PAIRS: dict[str, tuple[Work, Work]] = {
    # A function of two in one another costs 1 + 2, one of one 1.
    **{
        f"too few of `{kind.name}`": (nesting(kind, 2), nesting(kind, 1))
        for kind in (clike.IfOp, clike.WhileOp, clike.DoOp, clike.ForOp, clike.SwitchOp)
    },
    "too few choices": (choices(2), choices(1)),
    "branches that go on with one another": (choosing(False), choosing(True)),
    "branches alone in an `else`": (choosing(True, True, 3), choosing(True, False, 3)),
    "a jump out of a loop and one on to its next turn": (leaving(stop), leaving(stop, proceed)),
    "too little saved for two labels": (
        leaving(*[leap("L1")] * 3, branches=0, loops=1),
        leaving(leap("L1"), leap("L2"), leap("L1"), branches=0, loops=1),
    ),
    "too little saved for a jump to each label": (
        leaving(*[leap("L1")] * 3, *[giving_back(7)] * 2, branches=0, loops=1),
        leaving(leap("L2"), *[leap("L1")] * 2, *[giving_back(7)] * 2, branches=0, loops=1),
    ),
    "too little saved for two ways": (
        leaving(proceed, proceed, branches=1, loops=2),
        leaving(proceed, giving_back(7), branches=1, loops=2),
    ),
    "too little saved for two ways of which it goes one": (
        always(leap("L1"), leap("L1"), loops=1),
        always(leap("L1"), giving_back(7), loops=1),
    ),
    "a number it returns, and a jump": (
        leaving(giving_back(1), giving_back(2), branches=2),
        leaving(giving_back(1), stop, branches=2),
    ),
    # The caller's test costs two in one loop, and each jump but the caller's is saved.
    "too little saved for the test": (told("", loops=1), leaving(stop, branches=2, loops=1)),
    "no jump saved": (
        leaving(*[leap("L1")] * 3, branches=0, loops=1),
        leaving(*[stop] * 3, branches=0, loops=1),
    ),
    # What there is to return is set where the caller says.
    "more than six with what it returns": (
        returning("a b c d", loops=5),
        returning("a b c d e", loops=5),
    ),
    "more than two set where they lie with what it returns": (
        returning("a b", 1, loops=5),
        returning("a b", 2, loops=5),
    ),
    "too little saved with what it returns": (
        returning("a", number=1, branches=3, loops=1),
        returning("a", branches=3, loops=1),
    ),
    "a call that is about its caller": (calling("jump"), calling("setjmp")),
    "a register nobody set": (naming("in_use", 0x1000), naming("in_RDI", None)),
    "a table read elsewhere": (reading_a_table(False), reading_a_table(True)),
    "more than three variables that go on": (giving("a b c d", 3), giving("a b c d", 4)),
    "more than six variables": (told("a b c d e", loops=5), told("a b c d e f", loops=6)),
    "more than six with the one that goes on": (handing("a b c d"), handing("a b c d e")),
    "too little saved": (
        told("a b c", branches=2, loops=2),
        told("a b c d", branches=2, loops=2),
    ),
    "too little work": (told("", branches=2), told("", branches=1)),
    "too little work but for jumps that leave": (
        leaving(*[leap("L1")] * 2, branches=0),
        forked,
    ),
}


@pytest.mark.parametrize(("taken", "kept"), PAIRS.values(), ids=PAIRS)
def test_what_is_taken_out_and_what_stays(taken: Work, kept: Work) -> None:
    for work, functions in ((taken, 2), (kept, 1)):
        f = Deep()
        work(f)
        assert len(split(f)) == functions, work


# Ways to leave, with what the caller does where the work left in that one.
LEAVES: dict[str, Callable[[Deep], None]] = {
    "break;": stop,
    "continue;": proceed,
    "goto L1;": leap("L1"),
    "return 7;": giving_back(7),
}


@pytest.mark.parametrize(("then", "way"), LEAVES.items(), ids=LEAVES)
def test_work_that_leaves_in_one_way_tells_whether_it_did(
    then: str, way: Callable[[Deep], None]
) -> None:
    f = Deep()
    leaving(way)(f)
    whole, part = split(f)
    assert f"            while (n) {{\n                if (f_part_1(t)) {then}\n" in whole
    assert part.startswith("bool f_part_1(uint32_t t)\n")
    assert body(part) == "if (t) return true;\ng();\n}\n}\n}\nreturn false;\n}\n"


def test_work_that_leaves_in_several_ways_tells_which() -> None:
    f = Deep()
    leaving(leap("L2"), leap("L1"), giving_back(7), leap("L2"), branches=0)(f)
    whole, part = split(f)
    assert "switch (f_part_1(t)) { case 1: goto L2; case 2: goto L1; case 3: return 7; }" in (
        " ".join(whole.split())
    )
    assert part.startswith("int32_t f_part_1(uint32_t t)\n")
    assert re.findall(r"return \d;", part) == [f"return {way};" for way in (1, 2, 3, 1, 0)]


def test_of_ways_to_leave_one_needs_no_test_where_work_never_goes_on() -> None:
    def left(*ways: Callable[[Deep], None]) -> tuple[str, list[str]]:
        always(*ways)(f := Deep())
        whole, part = split(f)
        inside = " ".join(whole.split()).partition("while (n) { while (n) { while (n) { ")[2]
        return inside.partition(" } } }")[0], re.findall(r"return \w+;", part)

    assert left(leap("L1"), giving_back(7)) == (
        "if (f_part_1(t)) return 7; goto L1;",
        ["return true;", "return false;", "return true;"],
    )
    # A `break` is that one where there is one,
    assert left(leap("L1"), proceed, stop) == (
        "switch (f_part_1(t)) { case 1: goto L1; case 2: continue; } break;",
        ["return 0;", "return 1;", "return 2;", "return 0;"],
    )
    # and what is returned is not which way it went.
    always(giving_back(7), leap("L1"))(f := Deep())
    assert "return f_part_1(" not in split(f)[0]


def test_what_work_may_return_is_set_where_the_caller_says() -> None:
    """A part of the part sets the same, and one of another type is converted."""
    f = Deep()
    wide = f.local("wide", clike.IntType.of(64))
    leaving(giving_back(1), lambda f: f.returning(f.read(wide)), loops=5, branches=2)(f)
    whole, *parts = split(f)
    assert "    uint32_t local_result;\n" in whole
    assert "if (f_part_1(t, wide, &local_result)) return local_result;\n" in whole
    assert parts[0].startswith("bool f_part_1(uint32_t t, uint64_t wide, uint32_t *local_result)\n")
    assert "*local_result = 1;\n" in parts[0] and "*local_result = wide;\n" in parts[0]
    assert body(parts[0]).endswith("return false;\n}\n")


def test_a_part_of_a_part_that_returns_sets_the_same_variable() -> None:
    f = Deep()
    leaving(giving_back(1), giving_back(2))(f)
    whole, inner, outer = split(f)
    assert whole.count("local_result") == 3
    assert "if (f_part_1(t, local_result)) return true;\n" in outer
    assert "*local_result = 2;\n" in inner


@pytest.mark.parametrize(
    ("returns", "held", "set_to"),
    [
        (U32, U32, "local_result = 1;"),
        (U32, clike.IntType.of(64), "local_result_1 = 1;"),
        (clike.IntType.of(64), U32, "local_result_1 = 1;"),
        (clike.PointerType(U32), U32, "local_result_1 = (uint32_t *)1;"),
    ],
    ids=["the same", "wider", "narrower", "a pointer"],
)
def test_the_variable_to_return_is_one_of_the_type_that_is_returned(
    returns: Attribute, held: Attribute, set_to: str
) -> None:
    f = Deep()
    f.function.properties["returns"] = returns
    f.local("local_result", held)
    leaving(giving_back(1), giving_back(2), branches=2, loops=2)(f)
    whole, part = split(f)
    assert f"*{set_to}" in part and f"return {set_to.split()[0]};" in whole


def test_work_that_always_leaves_has_nothing_to_tell() -> None:
    f = Deep()
    with f.loops(3):
        with f.branches(3):
            f.tell()
            f.leap("L1")
        f.leap("L1")
    f.label("L1")
    whole, part = split(f)
    assert "                f_part_1(t);\n                goto L1;\n" in whole
    assert part.startswith("void f_part_1(uint32_t t)\n")
    assert body(part) == "g();\nreturn;\n}\n}\n}\n}\n"


def test_work_that_always_leaves_gives_back_what_it_sets() -> None:
    f = Deep()
    (x,) = f.locals("x")
    with f.loops(3):
        with f.branches(3):
            f.set(x)
            f.leap("L1")
        f.leap("L1")
    f.label("L1")
    f.tell(x)
    whole, part = split(f)
    assert "                x = f_part_1(t, x);\n                goto L1;\n" in whole
    assert part.startswith("uint32_t f_part_1(uint32_t t, uint32_t x)\n")
    assert "if (t) return 1;\n" in part and part.endswith("\n    return x;\n}\n")


def test_what_work_that_always_returns_gives_is_returned() -> None:
    f = Deep()
    with f.loops(3):
        with f.branches(3):
            f.returning(f.read(f.n))
        f.returning(f.read(f.t))
    whole, part = split(f)
    assert "            while (n) {\n                return f_part_1(n, t);\n" in whole
    assert part.startswith("uint32_t f_part_1(uint32_t n, uint32_t t)\n")
    assert "if (t) return n;\n" in part and part.endswith("\n    return t;\n}\n")


@pytest.mark.parametrize("way", [stop, proceed, leap("L1")])
def test_what_is_read_where_work_leaves_to_is_set_where_it_lies(
    way: Callable[[Deep], None],
) -> None:
    """As what is read after it is: the function gives back only whether it left."""
    f = Deep()
    (x,) = f.locals("x")
    with f.loops(3):
        with f.branches(3):
            f.set(x)
            way(f)
        f.set(x)
        f.statement(f.call("vfork"))
    f.tell(x)
    f.label("L1")
    f.returning(f.call("vfork", f.read(x)))
    whole, part = split(f)
    assert "if (f_part_1(t, &x)) " in whole and "*x = 1;" in part


def test_a_loop_nothing_leaves_does_not_go_on() -> None:
    f = Deep()
    with f.loops(3), f.loop(f.const(1)), f.branches(3):
        f.returning(f.const(0))
    whole, part = split(f)
    assert "return f_part_1(t);" in whole and "true" not in part


def test_what_only_it_reads_goes_along_and_what_it_always_sets_is_not_handed_to_it() -> None:
    """A call of `h` that has nothing to do with it stays, and what is given back is read
    where the call stands, as it is read once."""
    f = Deep()
    x, y, z = f.locals("x y z")
    with f.deep(branches=0, reads=[z]):
        f.tell(callee="h")
        f.set(x, y, z)
        with f.branches(3):
            f.statement(f.assign(z, f.binary("+", f.read(x), f.read(y))))
    whole, part = split(f)
    assert "                h();\n                return vfork(f_part_1(t));\n" in whole
    assert part.startswith(
        "uint32_t f_part_1(uint32_t t)\n"
        "{\n"
        "    uint32_t x;\n"
        "    uint32_t y;\n"
        "    uint32_t z;\n"
        "\n"
        "    x = 1;\n"
        "    y = 1;\n"
        "    z = 1;\n"
        "    if (t) {\n"
    )
    assert part.endswith("    }\n    return z;\n}\n")


def test_a_way_that_ends_the_program_gives_nothing_back() -> None:
    """Nor is the function told what the value was, as if one could go on from there."""
    f = Deep()
    (y,) = f.locals("y")

    def ending() -> None:
        f.tell(callee="exit")

    def setting() -> None:
        either(f, f.read(f.t), lambda: f.set(y), ending)

    with f.deep(branches=0, reads=[y]):
        either(f, f.read(f.t), setting, lambda: (f.tell(), setting()))
    _, part = split(f)
    assert part == (
        "uint32_t f_part_1(uint32_t t)\n"
        "{\n"
        "    if (t) {\n"
        "        if (!t) {\n"
        "            exit();\n"
        "        }\n"
        "        return 1;\n"
        "    }\n"
        "    g();\n"
        "    if (!t) {\n"
        "        exit();\n"
        "    }\n"
        "    return 1;\n"
        "}\n"
    )


@pytest.fixture
def one_part(monkeypatch: pytest.MonkeyPatch) -> None:
    """Has a part hold more, so that none is taken out of what these take out."""
    monkeypatch.setattr(cs_parts, "ALONE", 4)


@pytest.mark.usefixtures("one_part")
def test_what_is_read_only_past_the_end_of_the_program_is_not_given_back() -> None:
    f = Deep()
    (x,) = f.locals("x")
    with f.deep(branches=0, reads=[x]), f.branches(1):
        with f.branches(4):
            f.set(x)
            f.tell(x)
        f.tell(callee="exit")
    whole, part = split(f)
    assert "                    f_part_1(t);\n                    exit();\n" in whole
    assert part.startswith("void f_part_1(uint32_t t)\n")


def test_all_but_one_of_what_goes_on_are_set_where_they_lie() -> None:
    """What is given back is one that need not be told, where there is such a one."""
    f = Deep()
    x, y = f.locals("x y")
    with f.deep(branches=0, reads=[x, y]):
        f.set(y)
        with f.branches(3):
            f.statement(f.assign(x, f.binary("+", f.read(x), f.const(1))))
            f.set(y)
    whole, part = split(f)
    assert "y = f_part_1(t, &x);\n                return vfork(x, y);\n" in whole
    assert part.startswith("uint32_t f_part_1(uint32_t t, uint32_t *x)\n{\n    uint32_t y;\n")
    assert "                *x = *x + 1;\n" in part and part.endswith("    return y;\n}\n")


def test_what_it_sets_on_every_way_and_never_reads_is_still_told_where_to_lie() -> None:
    f = Deep()
    x, y = f.locals("x y")

    def setting() -> None:
        f.set(x, y)
        with f.branches(2):
            f.tell()

    with f.deep(branches=0, reads=[x, y]):
        either(f, f.read(f.t), setting, lambda: f.set(x, y))
    whole, part = split(f)
    assert "x = f_part_1(t, &y);\n                return vfork(x, y);\n" in whole
    assert part.startswith("uint32_t f_part_1(uint32_t t, uint32_t *y)\n{\n    uint32_t x;\n")
    assert part.count("*y = 1;") == 2


@pytest.mark.usefixtures("one_part")
def test_a_test_that_stands_alone_once_a_part_is_out_joins_the_one_around_it() -> None:
    f = Deep()
    (y,) = f.locals("y")
    with f.deep(branches=0), f.branch(f.read(f.t)):
        f.set(y)
        with f.branches(3):
            f.statement(f.assign(y, f.const(2)))
        with f.branch(f.read(y)):
            f.jump(clike.ContinueOp)
    first = ABSTRACT_PASSES.index("cs_parts") + 1
    after = ABSTRACT_PASSES[first : ABSTRACT_PASSES.index("c_guards", first)]
    whole, _ = split(f, passes=after)
    assert "if (t && f_part_1(t)) continue;\n                return vfork();" in whole


def clearing(size: int, first: bool = True, after: bool = False, kept: bool = False) -> list[str]:
    """What becomes of an array of 16 bytes that is cleared in part or whole and then read,
    or the other way round, with an item read after it or its address handed on."""
    f = Deep()
    table = f.local("table", clike.ArrayType(U32, IntAttr(4)))

    def start() -> SSAValue:
        return f.add(clike.ReadOp(operands=[table], result_types=[clike.PointerType(U32)]))

    def clear() -> None:
        f.statement(f.call("memset", start(), f.const(0), f.const(size)))

    with f.deep(branches=0):
        if first:
            clear()
        with f.branches(3):
            used = [f.read(f.item(table)), *([start()] if kept else [])]
            f.statement(f.call("g", *used))
        if not first:
            clear()
    if after:
        f.returning(f.read(f.item(table)))
    return split(f)


def test_an_array_it_clears_first_and_alone_uses_is_its_own() -> None:
    whole, part = clearing(16)
    assert "f_part_1(t);" in whole
    assert part.startswith(
        "void f_part_1(uint32_t t)\n{\n    uint32_t table[4];\n\n    memset(table, 0, 16);\n"
    )


@pytest.mark.parametrize(
    "parts",
    [clearing(12), clearing(16, first=False), clearing(16, after=True), clearing(16, kept=True)],
    ids=["cleared in part", "read before", "read after", "its address kept"],
)
def test_any_other_array_is_handed_to_it(parts: list[str]) -> None:
    assert "f_part_1(t, table);" in parts[0]


def body(text: str) -> str:
    """What a function's three branches hold, and what stands after them."""
    return text.partition("            if (t) {\n")[2].replace("    ", "")


def test_an_array_a_structure_and_what_an_address_is_taken_of_are_handed_by_address() -> None:
    f = Deep()
    table = f.local("table", clike.ArrayType(U32, IntAttr(4)))
    pair = f.local("pair", clike.StructType(StringAttr("pair")))
    (x,) = f.locals("x")
    with f.deep(loops=4):
        f.statement(f.assign(f.item(table), f.const(1)))
        f.statement(f.assign(member(f, pair), f.read(x)))
        f.statement(f.call("g", f.address(x), f.address(pair)))
    whole, part = split(f)
    assert "f_part_1(t, table, &pair, &x);" in whole
    heading, _, _ = part.partition("\n")
    assert heading == ("void f_part_1(uint32_t t, uint32_t *table, struct pair *pair, uint32_t *x)")
    assert body(part) == "table[1] = 1;\npair->x = *x;\ng(x, (uint32_t *)pair);\n}\n}\n}\n}\n"


def test_a_structure_that_is_read_after_it_is_set_where_it_lies() -> None:
    """Handed by address, it does not count as what the function gives back."""
    f = Deep()
    pair, other = f.locals("pair other", clike.StructType(StringAttr("pair")))
    (x,) = f.locals("x")
    with f.loop(f.read(f.n)), f.loop(f.read(f.n)), f.loop(f.read(f.n)):
        with f.branches(2):
            f.set(x)
        # Whatever way is taken, so that nothing asks what it was before.
        f.statement(f.assign(pair, f.read(other)))
        with f.branches(2):
            f.set(x)
        f.returning(f.call("vfork", f.read(pair), f.read(x)))
    whole, part = split(f)
    assert "x = f_part_1(t, &pair, &other, x);" in whole
    assert "    *pair = *other;\n" in part


def test_what_the_next_turn_goes_on_with_is_given_back() -> None:
    f = Deep()
    x, y = f.locals("x y")
    with f.loop(f.read(f.n)), f.loop(f.read(f.n)), f.branches(3):
        f.statement(f.assign(y, f.binary("+", f.read(x), f.const(1))))
        f.statement(f.assign(x, f.binary("*", f.read(y), f.read(y))))
    whole, part = split(f)
    assert "x = f_part_1(t, x);" in whole
    assert part.startswith("uint32_t f_part_1(uint32_t t, uint32_t x)\n{\n    uint32_t y;\n\n")
    assert body(part) == "y = x + 1;\nx = y * y;\n}\n}\n}\nreturn x;\n}\n"


def test_a_function_that_is_made_declares_what_only_it_uses() -> None:
    """In the order it uses them in, and with the numbers of a table."""
    f = Deep()
    x, y, z = f.locals("x y z")
    table = f.table("table")
    with f.deep():
        f.statement(f.assign(z, f.read(f.item(table))))
        f.statement(f.assign(x, f.read(z)))
        f.statement(f.assign(y, f.read(x)))
        f.tell(y)
    whole, part = split(f)
    assert "table" not in whole
    assert part.split("\n\n")[0] == (
        "void f_part_1(uint32_t t)\n"
        "{\n"
        "    static const uint32_t table[4];\n"
        "    uint32_t z;\n"
        "    uint32_t x;\n"
        "    uint32_t y;"
    )


def called(texts: Sequence[str]) -> list[tuple[str, int, list[str]]]:
    """Each function by its name, with how many branches it holds and which it calls."""
    found = []
    for text in texts:
        name, _, rest = text.partition(" ")[2].partition("(")
        calls = [line.strip().partition("(")[0] for line in rest.split("\n") if line[-1:] == ";"]
        found.append((name, rest.count("if (t)"), [one for one in calls if "_part_" in one]))
    return found


def test_a_part_of_a_part_comes_before_it_and_has_a_name_of_its_own() -> None:
    f = Deep()
    with f.deep(branches=5):
        f.tell()
    assert called(split(f, function="f_part_1", symbol="f_part_3")) == [
        ("f", 0, ["f_part_4"]),
        ("f_part_2", 3, []),
        ("f_part_4", 2, ["f_part_2"]),
    ]


def test_what_is_taken_out_first_is_what_leaves_the_least_in_the_end() -> None:
    """Cut in the middle, which saves the most at first, six branches would end as three and
    three. The functions made are left more than a test and a call."""
    f = Deep()
    with f.branches(6):
        f.tell()
    assert called(split(f)) == [
        ("f", 2, ["f_part_2"]),
        ("f_part_1", 2, []),
        ("f_part_2", 2, ["f_part_1"]),
    ]


def test_nothing_is_taken_out_of_a_function_that_jumps_back() -> None:
    f = Deep()
    with f.deep():
        f.tell()
    f.label("L1")
    f.leap("L1")
    assert len(split(f)) == 1


def test_a_label_stays_with_what_jumps_to_it() -> None:
    """Of `if (t) goto L1; work L1: work` the work is taken out, before the label and after."""
    f = Deep()
    with f.loops(3):
        with f.branch(f.read(f.t)):
            f.leap("L1")
        with f.branches(2):
            f.tell()
        f.label("L1")
        with f.branches(2):
            f.tell()
        f.returning(f.const(0))
    whole, *parts = split(f)
    assert len(parts) == 2 and not any("L1" in part for part in parts)
    assert whole.count("goto L1;") == whole.count("L1:") == 1
