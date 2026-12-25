"""The C a listing defines for operations the language has no sign for, compiled and run."""

from __future__ import annotations

import itertools
import shutil
import subprocess
from collections.abc import Callable, Iterator
from functools import partial, reduce
from pathlib import Path

import pytest

from ouroboros.codegen.helpers import ACROSS_LANES, BY_LANE, OPERATIONS, helpers, is_defined
from ouroboros.dialects.cs import ABSTRACTIONS
from ouroboros.emulation.vm import evaluate
from ouroboros.sleigh.types import OPCODE_NUMBERS

needs_gcc = pytest.mark.skipif(shutil.which("gcc") is None, reason="needs gcc")


def prints(tmp_path: Path, called: set[str], lines: list[str]) -> list[int]:
    """What a program with the helpers `called` prints for each of `lines`, a number."""
    body = "\n".join(f'    printf("%llu\\n", (unsigned long long)({line}));' for line in lines)
    source = tmp_path / "helpers.c"
    head = "#include <stdbool.h>\n#include <stdint.h>\n#include <stdio.h>\n"
    source.write_text(
        f"{head}{chr(10).join(helpers(called, ('uint128_t',)))}\nint main(void)\n{{\n{body}\n}}\n"
    )
    # What C leaves undefined ends the program, whatever this processor makes of it.
    strict = ("-Wall", "-Werror", "-fsanitize=undefined", "-fsanitize-undefined-trap-on-error")
    subprocess.run(["gcc", *strict, "-o", tmp_path / "helpers", source], check=True)
    ran = subprocess.run([tmp_path / "helpers"], capture_output=True, text=True, check=True)
    return [int(line) for line in ran.stdout.split()]


@needs_gcc
def test_a_helper_does_what_the_operation_does(tmp_path: Path) -> None:
    meant = {
        "carry": "INT_CARRY", "scarry": "INT_SCARRY", "sborrow": "INT_SBORROW",
        "popcount": "POPCOUNT", "lzcount": "LZCOUNT",
    }  # fmt: skip
    assert not meant.keys() ^ OPERATIONS.keys() ^ MOVED.keys()
    lines, wanted = [], []
    for name, bits in itertools.product(meant, (8, 16, 32, 64, 128)):
        top = 1 << (bits - 1)
        numbers = (0, 1, 3, top - 1, top, top + 1, 2 * top - 1)
        for pair in itertools.product(
            numbers, repeat=2 if name[-1] == "y" or name == "sborrow" else 1
        ):
            lines.append(f"{name}{bits}({', '.join(map(wide, pair))})")
            code = OPCODE_NUMBERS[meant[name]]
            wanted.append(evaluate(code, pair, [bits // 8] * len(pair), 4))
    lines += [
        "as_uint32(1.5f)",
        "as_uint64(-2.0)",
        "as_float(0x40400000) == 3.0f",
        "as_double(0) == 0.0",
    ]
    wanted += [0x3FC00000, 0xC000000000000000, 1, 1]
    called = {line.partition("(")[0] for line in lines}
    assert all(is_defined(name) for name in called)
    assert prints(tmp_path, called, lines) == wanted


# The operations the table of abstractions says the work of, by the counts each is given.
MOVED: dict[str, tuple[int, ...]] = {
    "clz": (), "ctz": (), "bswap": (), "rotl": (0, 1, 7), "rotr": (0, 1, 7),
}  # fmt: skip


def worked(name: str, *values: int, bits: int = 32, held: bytes = b"") -> int:
    """What the table of abstractions says `name` makes of `values`, as 64 bits show it."""
    found = ABSTRACTIONS[name].work([*values], bits, lambda at: (*held, 0)[at])
    assert found is not None
    return found & (1 << 64) - 1


def moved() -> Iterator[tuple[str, int]]:
    """Calls of the operations that move the bits of a number, with what each gives."""
    for name, bits in itertools.product(MOVED, (8, 16, 32, 64, 128)):
        if name == "bswap" and bits in (8, 128):
            continue  # what is swapped is 2, 4 or 8 bytes long
        numbers = (0, 1, 6, 1 << bits - 1, (1 << bits) - 2)
        for number, by in itertools.product(numbers, MOVED[name] or (None,)):
            values = [number] if by is None else [number, by]
            yield f"{name}{bits}({', '.join(map(wide, values))})", worked(name, *values, bits=bits)


@needs_gcc
def test_an_abstraction_does_what_the_table_of_them_says(tmp_path: Path) -> None:
    asked = dict(moved())
    for a, b in ((-3, 2), (2, -3), (5, 5)):
        for name in ("min", "max"):
            asked[f"{name}({a}, {b})"] = worked(name, a, b)
            asked[f"{name.upper()}({a}, {b})"] = worked(name, a, b)
        asked[f"clamp({a}, -1, 4)"] = worked("clamp", a, -1, 4)
    # Each type of number has a function of its own, as -1 is the largest there is of some.
    for kind, bits in (("_u32", 32), ("_i64", 64), ("_u64", 64)):
        top = -1 if "i" in kind else (1 << bits) - 1
        asked[f"max{kind}(-1, 2)"] = worked("max", top, 2)
        asked[f"MIN{kind.upper()}(-1, 2)"] = worked("min", top, 2)
        asked[f"clamp{kind}(-1, 3, 9)"] = worked("clamp", top, 3, 9)
    asked |= {
        "gcd(48, 36)": worked("gcd", 48, 36),
        "gcd(0, 7)": worked("gcd", 0, 7),
        'fnv1a32("hello")': worked("fnv1a32", 0, held=b"hello"),
        # Each value is worked out once, and a swap is one statement.
        "({ int i = 0; int j = max(i++, -1); i * 10 + j; })": 10,
        "({ int a = 1, b = 2; if (a) swap(a, b); else a = 0; a * 10 + b; })": 21,
    }
    called = {line.partition("(")[0] for line in asked if line[0] != "("} | {"swap"}
    assert all(is_defined(name) for name in called)
    assert prints(tmp_path, called, [*asked]) == [*asked.values()]


def signed(value: int, bits: int) -> int:
    return value - (1 << bits) if value >> (bits - 1) else value


def shifted(value: int, by: int, bits: int) -> int:
    by = signed(by & 0xFF, 8)
    return value >> -by if by < 0 else value << by if by < bits else 0


LANES: dict[str, Callable[[int, int, int], int]] = {
    "smax": lambda a, b, bits: max(signed(a, bits), signed(b, bits)),
    "smin": lambda a, b, bits: min(signed(a, bits), signed(b, bits)),
    "umax": lambda a, b, _: max(a, b),
    "umin": lambda a, b, _: min(a, b),
    "add": lambda a, b, _: a + b,
    "sshl": lambda a, b, bits: shifted(signed(a, bits), b, bits),
    "ushl": lambda a, b, bits: shifted(a, b, bits),
}


def lanes(number: int, bits: int) -> list[int]:
    return [number >> at & (1 << bits) - 1 for at in range(0, 128, bits)]


def on_lane(name: str, bits: int, a: int, b: int) -> int:
    return LANES[name](a, b, bits) & (1 << bits) - 1


def wide(number: int) -> str:
    """`number` as C writes it, one of more than 64 bits in two halves."""
    if number < 1 << 64:
        return f"{number}ull"
    return f"((uint128_t){number >> 64:#x} << 64 | {number & (1 << 64) - 1:#x})"


def by_lane(a: int, b: int) -> Iterator[tuple[str, int]]:
    """Calls of the operations on each lane of two vectors, half by half."""
    for name, size in itertools.product(BY_LANE, (1, 2, 4, 8)):
        bits = 8 * size
        pairs = zip(lanes(a, bits), lanes(b, bits), strict=True)
        does = partial(on_lane, name.removeprefix("NEON_"), bits)
        made = sum(does(*pair) << at * bits for at, pair in enumerate(pairs))
        for half in (0, 64):
            called = f"{name}({wide(a)}, {wide(b)}, {size})"
            yield f"(uint64_t)({called} >> {half})", made >> half & (1 << 64) - 1


def across_lanes(a: int) -> Iterator[tuple[str, int]]:
    """Calls of the operations that make one number of all lanes of a vector, or of those
    of its lower half."""
    for name, size in itertools.product(ACROSS_LANES, (1, 2, 4, 8)):
        does = partial(on_lane, name.removeprefix("NEON_").removesuffix("v"), 8 * size)
        for kind, count in (("uint64_t", 8 // size), ("uint128_t", 16 // size)):
            yield f"{name}(({kind}){wide(a)}, {size})", reduce(does, lanes(a, 8 * size)[:count])


def test_only_what_is_asked_for_is_defined() -> None:
    assert not any(helpers((), ()))
    assert not any(helpers(("strlen", "carry", "NEON_fmax"), ("uint64_t",)))
    (wide,) = filter(None, helpers((), ("int128_t",)))
    # A program may keep such a number at any address.
    assert wide == "typedef __int128 int128_t __attribute__((aligned(1)));"


@needs_gcc
def test_a_helper_does_what_the_vector_operation_does(tmp_path: Path) -> None:
    a, b = 0x80FF017F_00000003_FFFFFFFE_7F000180, 0x017F80FF_FFFFFFFD_00000004_80FE0310
    # Shifts by more than a lane has, each way.
    far = 0x00000000_00000041_00000080_00000041
    asked = dict([*by_lane(a, b), *by_lane(a, far), *across_lanes(a)])
    assert all(is_defined(name) for name in (*BY_LANE, *ACROSS_LANES))
    assert not is_defined("NEON_fmax") and not is_defined("carry") and not is_defined("strlen")
    assert prints(tmp_path, {*BY_LANE, *ACROSS_LANES}, [*asked]) == [*asked.values()]
