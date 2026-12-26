"""State machines with their dispatcher taken out: where the blocks then go to, and that the
functions give what they gave before."""

from pathlib import Path

from tests.unit.test_c_source import needs_clang
from tests.unit.test_straighten import changed
from xdsl.ir import Region

from ouroboros.passes.simplify_regions import simplify_regions
from ouroboros.passes.unflatten import _unflatten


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
