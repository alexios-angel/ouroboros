"""State machines with their dispatcher taken out: where the blocks then go to, and that the
functions give what they gave before."""

from pathlib import Path

from tests.unit.test_c_source import needs_clang
from tests.unit.test_reals import back, function, number
from tests.unit.test_straighten import changed
from xdsl.ir import Region

from ouroboros.passes.graph.simplify_regions import simplify_regions
from ouroboros.passes.pcode.unflatten import _unflatten


def unflattened(region: Region) -> None:
    simplify_regions([region])
    _unflatten(region)
    simplify_regions([region])


START = "int s = 0, r = 0; top: "
MACHINES = {
    # Each handler goes to the one its state names, and one that chooses between two
    # states goes to either, by way of a merge that hands more than the state on.
    "if (s == 0) { r += b; s = 1; goto top; } if (s == 1) { if (a > 3) { r ^= a; s = 2; } else"
    " s = 3; goto top; } if (s == 2) { r *= 3; s = 3; goto top; } return r;": (
        "1 | 2 | 3 | INT_SLESS 4 5 | 6 | 7 | 7 | return"
    ),
    # What a merge does itself cannot be left out,
    "if (s == 0) { if (a > 3) s = 1; else s = 2; r += b; goto top; }"
    " if (s == 1) { r ^= a; s = 2; goto top; } if (s == 2) { r *= 3; s = 3; goto top; }"
    " return r;": (
        "1 | 2 | INT_EQUAL 3 7 | INT_SLESS 4 5 | 6 | 6 | 2 | INT_EQUAL 8 9 | 2"
        " | INT_EQUAL 10 11 | 2 | return"
    ),
    # nor can its test.
    "if (s == 0) { if (a > 3) s = 1; else s = 2; if (b > 1) goto top; return a; }"
    " if (s == 1) { r ^= a; s = 2; goto top; } if (s == 2) { r *= 3; s = 3; goto top; }"
    " r += 5; return r;": (
        "1 | 2 | INT_EQUAL 3 9 | INT_SLESS 4 5 | 6 | 6 | INT_SLESS 7 8 | 2 | return"
        " | INT_EQUAL 10 11 | 2 | INT_EQUAL 12 13 | 2 | return"
    ),
    # Two handlers that go on in the same block each have values of their own there.
    "if (s == 0) { r += b; a--; s = 1; goto top; } if (s == 1) { r ^= a; if (a > 3) goto out;"
    " a ^= b; s = 2; goto top; } if (s == 2) { r *= 3; if (b > 1) goto out; a++; s = 3; goto top; }"
    " r += 5; return r; out: return r + a * b;": (
        "1 | 2 | INT_EQUAL 3 4 | 2 | INT_EQUAL 5 8 | INT_SLESS 6 7 | 12 | 2"
        " | INT_EQUAL 9 11 | INT_SLESS 6 10 | 2 | return | return"
    ),
    # So does one that is gone to from another as well.
    "if (s == 0) { r += b; s = 1; goto top; } if (s == 1) { if (a > 3) goto two; r ^= a; s = 2;"
    " goto top; } if (s == 2) { two: r *= 3; s = 3; goto top; } return r;": (
        "1 | 2 | INT_EQUAL 3 4 | 2 | INT_EQUAL 5 8 | INT_SLESS 6 7 | 9 | 2"
        " | INT_EQUAL 6 10 | 2 | return"
    ),
    # A handler that leaves the state as it is comes back to itself, which no constant says,
    # also where that is all it does.
    "if (s == 0) { a--; if (a & 1) { r += b; goto top; } if (a & 2) { r ^= a; goto top; } s = 1;"
    " goto top; } return r;": (
        "1 | 2 | INT_EQUAL 3 8 | INT_NOTEQUAL 4 5 | 2 | INT_NOTEQUAL 6 7 | 2 | 2 | return"
    ),
    "if (s == 0) { a--; if (a & 1) goto top; if (a & 2) { r ^= a; goto top; } s = 1; goto top; }"
    " return r;": "1 | 2 | INT_EQUAL 3 7 | INT_NOTEQUAL 4 5 | 2 | INT_NOTEQUAL 6 4 | 2 | return",
    # One that sets the state and does nothing else is a handler as well.
    "if (s == 0) { s = b & 1 ? 1 : 2; goto top; } if (s == 1) { s = 2; goto top; }"
    " if (s == 2) { r = a * 3; s = 3; goto top; } return r;": (
        "1 | 2 | INT_NOTEQUAL 3 4 | 4 | 5 | 6 | return"
    ),
}


@needs_clang
def test_a_dispatcher_goes_where_every_way_through_it_is_known(tmp_path: Path) -> None:
    wanted = {START + body: form for body, form in MACHINES.items()}
    assert changed(tmp_path, wanted, unflattened) == wanted


def asks(state: int, then: str, otherwise: str) -> str:
    """The end of a block of a dispatcher: whether the state is this one."""
    same = f'%is{state} = "pcode.int_equal"(%s, %n{state}) : (i32, i32) -> i8\n'
    same += f'%so{state} = "pcode.bool"(%is{state}) : (i8) -> i1\n'
    return f"{same}cf.cond_br %so{state}, ^{then}, ^{otherwise}\n"


def machine(first: str) -> Region:
    """A dispatcher of three states whose first handler ends in `first`."""
    body = "".join(number(f"n{one}", one, 4) for one in range(4)) + "cf.br ^hub(%n0 : i32)\n"
    body += f"^hub(%s : i32):\n{asks(0, 'a', 'one')}^one:\n{asks(1, 'b', 'two')}"
    body += f"^two:\n{asks(2, 'c', 'out')}^a:\n{first}\n"
    body += "^b:\ncf.br ^hub(%n2 : i32)\n^c:\ncf.br ^hub(%n3 : i32)\n^out:\n"
    return function(body + back("rax"))


def test_a_state_out_of_a_table_of_jumps_is_left_to_the_dispatcher() -> None:
    assert _unflatten(machine("cf.br ^hub(%n1 : i32)"))
    # Neither is one that a handler hands back by way of a block that does nothing.
    other = number("low", 1, 1) + '%other = "pcode.bool"(%low) : (i8) -> i1\n'
    back_by = "cf.cond_br %other, ^e, ^b\n^e:\ncf.br ^hub(%s : i32)"
    assert not _unflatten(machine(other + back_by))
    table = "cf.switch %n3 : i32, [default: ^hub(%n1 : i32), 7: ^hub(%n2 : i32)]"
    assert not _unflatten(machine(table))
