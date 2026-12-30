"""Whether `tools/behave` tells C that does what a program does from C that does not.

A small program is made here from its own source. Then the tool is given C for its functions,
right in some cases and wrong in others, each wrong in one way only.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from tests.support import analysed

pytest.importorskip("unicorn")
pytestmark = pytest.mark.skipif(
    shutil.which("clang") is None or shutil.which("gcc") is None, reason="needs clang and gcc"
)

from tools.behave import pair  # noqa: E402
from tools.behave.listing import Listing  # noqa: E402
from tools.behave.program import Program  # noqa: E402

# What each function is there for is said by the cases below.
ORIGINAL = """
#include <stdint.h>
#define CALLED __attribute__((noinline, noclone, noipa))

uint32_t count, last;
const char text[] = "a text";
void (*hook)(uint32_t);

CALLED uint32_t square(uint32_t a) { return a * a; }
CALLED uint32_t note(uint32_t a) { last = a; return count++; }
CALLED uint32_t many(uint64_t a, uint64_t b, uint64_t c, uint64_t d, uint64_t e, uint64_t f,
                     uint32_t g, uint8_t h) { return last = a + b + c + d + e + f + g + h; }
CALLED double half(double a) { count++; return a / 2; }
CALLED void say(const char *what, ...) { last = *what; }
CALLED __attribute__((noreturn)) void stop(uint32_t a) { last = a; for (;;); }

uint32_t twice(uint32_t a) { return a * 2; }
uint32_t rare(uint32_t a) { return a == 0x12345 ? 7 : a; }
uint8_t low(uint64_t a) { return a + 1; }
int32_t wider(signed char a) { return a; }
uint32_t calls(uint32_t a) { return note(a + 1); }
uint32_t two_squares(uint32_t a, uint32_t b) { return square(a) - square(b); }
uint32_t two_notes(uint32_t a, uint32_t b) { uint32_t c = note(a); return c + note(b); }
uint32_t written_out(uint32_t a) { return a * a + 1; }
void stores(uint32_t *to, uint32_t a) { to[1] = a; }
uint32_t stores_first(uint32_t a) { count = a; return note(a); }
uint32_t reads(void) { return count ? 1 : 2; }
uint32_t down(uint32_t a) { return a < 2 ? a : down(a / 2) + down(a / 3); }
uint32_t passes_many(uint32_t a) { return many(1, 2, 3, 4, 5, 6, a, 8); }
double real(double a, float b) { return half(a) + b; }
double no_number(double a) { return (a - a) / (a - a); }
void says(uint32_t a) { say(text); say("two", a, 5); }
uint32_t through(uint32_t a) { hook(a); return a; }
uint64_t wide(uint64_t a, uint64_t b, uint64_t c) { return (unsigned __int128)a * b / c; }
uint32_t picks(int32_t a) { uint32_t of[3] = {5, 6, 7}; count = of[1]; return of[a % 3]; }
uint32_t nowhere(uint32_t a) { return a + *(volatile uint32_t *)8; }
uint32_t stops(uint32_t a) { if (a > 5) stop(a); return a; }
void copies(uint64_t *to, const uint64_t *from) { for (int i = 0; i < 9; i++) to[i] = from[i]; }
void _start(void) { }
"""

# What stands before the functions in each case, and which of these change nothing.
BEFORE = """
#include <stdbool.h>
#include <stdint.h>

uint32_t count;
uint32_t last;
uint64_t hook;
uint32_t square(uint32_t a);
uint32_t note(uint32_t a);
uint32_t many(uint64_t a, uint64_t b, uint64_t c, uint64_t d, uint64_t e, uint64_t f,
              uint32_t g, uint8_t h);
double half(double a);
void say(const char *what, ...);
void stop(uint32_t a);
typedef void by_number(uint32_t);
struct both { uint64_t a, b, c; };
static inline uint32_t helped(uint32_t a)
{
    return a + 1;
}

"""


@pytest.fixture(scope="module")
def scratch(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("behave")


@pytest.fixture(scope="module")
def program(scratch: Path) -> Iterator[Program]:
    source, built = scratch / "small.c", scratch / "small"
    source.write_text(ORIGINAL, encoding="utf-8")
    options = ["-O1", "-w", "-fwrapv", "-nostdlib", "-static", "-fno-stack-protector"]
    subprocess.run(["gcc", *options, "-o", built, source, "-lgcc"], check=True)
    with analysed(scratch, built) as analysis:
        square = analysis.program.function_named("square")
        assert square is not None
        analysis.program.set_function(square.entry, signature='{"changes": false}')
        analysis.program.commit()
    yield Program(scratch / "small.ouro")


Told = Callable[[str], pair.Verdict]


@pytest.fixture
def told(program: Program) -> Told:
    """What the tool says of one function, given as C."""

    def tell(text: str) -> pair.Verdict:
        listing = Listing.read(f"{BEFORE}{text}\n")
        (name,) = listing.functions
        return pair.verdict_on(program, listing, name)

    return tell


RIGHT = {
    "a number": "uint32_t twice(uint32_t a)\n{\n    return a + a;\n}",
    "a branch that is hardly ever taken": (
        "uint32_t rare(uint32_t a)\n{\n    if (a == 0x12345) return 7;\n    return a;\n}"
    ),
    "a number of which only a part counts": "uint8_t low(uint8_t a)\n{\n    return a + 1;\n}",
    "a small number with a sign": "uint32_t wider(int8_t a)\n{\n    return (int32_t)a;\n}",
    "a call": "uint32_t calls(uint32_t a)\n{\n    return note(helped(a));\n}",
    "calls that change nothing, in another order": (
        "uint32_t two_squares(uint32_t a, uint32_t b)\n"
        "{\n    uint32_t c = square(b);\n    return square(a) - c;\n}"
    ),
    "a call of what the original has written out": (
        "uint32_t written_out(uint32_t a)\n{\n    return square(a) + 1;\n}"
    ),
    "memory": "void stores(uint32_t *to, uint32_t a)\n{\n    *(to + 1) = a;\n}",
    "memory before a call": (
        "uint32_t stores_first(uint32_t a)\n{\n    count = a;\n    return note(a);\n}"
    ),
    "memory that is zero at the start": (
        "uint32_t reads(void)\n{\n    return count == 0 ? 2 : 1;\n}"
    ),
    "a function that calls itself": (
        "uint32_t down(uint32_t a)\n"
        "{\n    if (a < 2) return a;\n    uint32_t b = down(a / 2);\n    return b + down(a / 3);\n}"
    ),
    "arguments on the stack": (
        "uint32_t passes_many(uint32_t a)\n{\n    return many(1, 2, 3, 4, 5, 6, a, 8);\n}"
    ),
    "real numbers": "double real(double a, float b)\n{\n    return (double)b + half(a);\n}",
    "what is no number": "double no_number(double a)\n{\n    return -((a - a) / (a - a));\n}",
    "texts, and a call that passes more than another": (
        'void says(uint32_t a)\n{\n    say("a text");\n    say("two", a, 5);\n}'
    ),
    "a call of an address": (
        "uint32_t through(uint32_t a)\n{\n    ((by_number *)hook)(a);\n    return a;\n}"
    ),
    "an argument the C knows nothing of": (
        "uint32_t calls(uint32_t a)\n{\n    return note(0 /* undefined */);\n}"
    ),
    "numbers of 128 bits": (
        "uint64_t wide(uint64_t a, uint64_t b, uint64_t c)\n"
        "{\n    return (unsigned __int128)b * a / c;\n}"
    ),
    "an array that a strange number leads out of": (
        "uint32_t picks(int32_t a)\n"
        "{\n    uint32_t of[3];\n    of[0] = 5;\n    of[1] = 6;\n    of[2] = 7;\n"
        "    count = 6;\n    return of[a % 3];\n}"
    ),
    "a call that never comes back": (
        "uint32_t stops(uint32_t a)\n{\n    if (a >= 6) stop(a);\n    return a;\n}"
    ),
    "a copy": (
        "void copies(uint64_t *to, uint64_t *from)\n"
        "{\n    for (int i = 0; i != 9; i++) {\n        to[i] = from[i];\n    }\n}"
    ),
}

# The C, and what has to stand in the reason.
WRONG = {
    "a number": ("uint32_t twice(uint32_t a)\n{\n    return a * 3;\n}", "gives back"),
    "a branch that is hardly ever taken": (
        "uint32_t rare(uint32_t a)\n{\n    if (a == 0x12345) return 8;\n    return a;\n}",
        "a = 0x12345: gives back 7, and the C 8",
    ),
    "how wide the result is": (
        "uint64_t low(uint64_t a)\n{\n    return a + 1;\n}", "gives back",
    ),
    "the sign of an argument": ("uint32_t wider(uint8_t a)\n{\n    return a;\n}", "gives back"),
    "what is passed": (
        "uint32_t calls(uint32_t a)\n{\n    return note(a);\n}",
        "a = 0: call 1: the original has note(1), and the C note(0)",
    ),
    "who is called": ("uint32_t calls(uint32_t a)\n{\n    return square(a + 1);\n}", "note("),
    "a call that is missing": (
        "uint32_t calls(uint32_t a)\n{\n    return 0;\n}",
        "only the original goes on to call note(...)",
    ),
    "a call too many": (
        "uint32_t twice(uint32_t a)\n{\n    ((by_number *)hook)(a);\n    return a * 2;\n}",
        "only the C goes on to call",
    ),
    "a call too many of a function of the program": (
        "uint32_t twice(uint32_t a)\n{\n    note(a);\n    return a * 2;\n}", "at the end",
    ),
    "calls that change something, in another order": (
        "uint32_t two_notes(uint32_t a, uint32_t b)\n"
        "{\n    uint32_t c = note(b);\n    return c + note(a);\n}",
        "call 1: the original has note(",
    ),
    "what is passed to what the original has written out": (
        "uint32_t written_out(uint32_t a)\n{\n    return square(a + 1) + 1;\n}", "gives back",
    ),
    "where something is stored": (
        "void stores(uint32_t *to, uint32_t a)\n{\n    to[2] = a;\n}", "at the end 0x62",
    ),
    "memory that is written after a call": (
        "uint32_t stores_first(uint32_t a)\n"
        "{\n    uint32_t b = note(a);\n    count = a;\n    return b;\n}",
        "holds",
    ),
    "memory that is not zero any more": (
        "uint32_t reads(void)\n{\n    return 2;\n}", "gives back 1, and the C 2",
    ),
    "a call of itself": (
        "uint32_t down(uint32_t a)\n"
        "{\n    if (a < 2) return a;\n"
        "    uint32_t b = down(a / 2);\n    return b + down(a / 4);\n}",
        "down(",
    ),
    "an argument on the stack": (
        "uint32_t passes_many(uint32_t a)\n{\n    return many(1, 2, 3, 4, 5, 6, a, 9);\n}",
        "6, 0, 8), and the C",
    ),
    "a real argument": (
        "double real(double a, float b)\n{\n    return (double)b + half(a + 1);\n}", "half(",
    ),
    "a real result": (
        "double real(double a, float b)\n{\n    return (double)b - half(a);\n}", "gives back",
    ),
    "a text": (
        'void says(uint32_t a)\n{\n    say("a test");\n    say("two", a, 5);\n}',
        'say("a text"), and the C say("a test")',
    ),
    "what one call passes more than another": (
        'void says(uint32_t a)\n{\n    say("a text");\n    say("two", a, 6);\n}', "5), and the C",
    ),
    "what is passed to an address": (
        "uint32_t through(uint32_t a)\n{\n    ((by_number *)hook)(a + 1);\n    return a;\n}",
        "(0), and the C",
    ),
    "a number of 128 bits": (
        "uint64_t wide(uint64_t a, uint64_t b, uint64_t c)\n{\n    return a * b / c;\n}",
        "gives back",
    ),
    "an element of an array": (
        "uint32_t picks(int32_t a)\n"
        "{\n    uint32_t of[3];\n    of[0] = 5;\n    of[1] = 6;\n    of[2] = 8;\n"
        "    count = 6;\n    return of[a % 3];\n}",
        "gives back 7, and the C 8",
    ),
    "a loop without an end": (
        "uint32_t twice(uint32_t a)\n{\n    while (a > 9) count = a;\n    return a * 2;\n}",
        "the original returns, and the C runs for more than",
    ),
    "what comes before a call that never comes back": (
        "uint32_t stops(uint32_t a)\n{\n    if (a >= 6) stop(a + 1);\n    return a;\n}", "stop(",
    ),
    "how much is copied": (
        "void copies(uint64_t *to, uint64_t *from)\n"
        "{\n    for (int i = 0; i != 8; i++) {\n        to[i] = from[i];\n    }\n}",
        "at the end",
    ),
}  # fmt: skip

NOT_TOLD = {
    "C that is none": (
        "uint32_t twice(uint32_t a)\n{\n    return b;\n}",
        "does not compile: use of undeclared identifier 'b'",
    ),
    "a function that never ends well": (
        "uint32_t nowhere(uint32_t a)\n{\n    return a;\n}", "no start is worth anything",
    ),
    "a function that is not there": (
        "uint32_t other(uint32_t a)\n{\n    return a;\n}",
        "the program has no function of this name",
    ),
    "a structure that is passed": (
        "struct both twice(uint32_t a)\n"
        "{\n    return (struct both){a, a, a};\n}",
        "a value of type `struct both`",
    ),
}  # fmt: skip


@pytest.mark.parametrize("case", RIGHT)
def test_what_does_the_same_is_the_same(told: Told, case: str) -> None:
    verdict = told(RIGHT[case])
    assert (verdict.said, verdict.why) == (pair.SAME, "")
    assert verdict.tries > 3 and verdict.seen > 0.9


@pytest.mark.parametrize("case", WRONG)
def test_what_does_something_else_is_different(told: Told, case: str) -> None:
    text, reason = WRONG[case]
    verdict = told(text)
    assert verdict.said == pair.DIFFERENT, verdict
    assert reason in verdict.why


@pytest.mark.parametrize("case", NOT_TOLD)
def test_what_cannot_be_told_has_a_reason(told: Told, case: str) -> None:
    text, reason = NOT_TOLD[case]
    verdict = told(text)
    assert verdict.said == pair.NOT_TOLD, verdict
    assert reason in verdict.why


def test_a_verdict_is_the_same_each_time(told: Told) -> None:
    text, _reason = WRONG["what is passed"]
    assert told(text) == told(text)


def test_the_command_tells_of_each_function(scratch: Path, program: Program) -> None:
    listing = scratch / "both.c"
    wrong, _reason = WRONG["a number of 128 bits"]
    listing.write_text(f"{BEFORE}{RIGHT['a number']}\n\n{wrong}\n", encoding="utf-8")
    given = ["--c", listing, "--project", scratch / "small.ouro", "--jobs", "2"]
    ran = subprocess.run(
        [sys.executable, "-m", "tools.behave", scratch / "small", *given],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    said = ran.stdout.splitlines()
    assert ran.returncode == 1, ran.stderr
    assert said[1] == "  twice: same in 20 tries, 100% of its code run"
    assert said[2].startswith("  wide: different: seed ")
    assert [line.split() for line in said[3:]] == [
        ["same", "1", "50.0%"], ["different", "1", "50.0%"], ["not", "told", "0", "0.0%"],
    ]  # fmt: skip
